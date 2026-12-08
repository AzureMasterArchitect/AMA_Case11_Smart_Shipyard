"""azd postdeploy hook of the ``data-seed`` service (Specification/08-infrastructure.md §10.2, DATA-01, SEC-10).

Cosmos DB, Azure SQL and the enclave storage admit only managed identities of the subscription (network security
perimeters, §3.10), so two Container Apps jobs seed them with their own identities (§3.11). After ``azd deploy`` has put
the data-seed image on the tower job, this hook:

1. reads the image of the tower job; the placeholder image means that the service has not been deployed yet;
2. starts the tower job: Cosmos DB baseline, SQL ledger schema and the database user of ``id-commit-api``;
3. starts the enclave job with the same image and the files of ``data/enclave`` in ``SEED_ENCLAVE_DOCUMENTS``
   (they never enter an image or a build context, SEC-05);
4. waits for both executions and reports their status; a failed execution makes the hook exit 1.

Idempotent and re-runnable: ``azd hooks run postdeploy --service data-seed``.
"""

from __future__ import annotations

import copy
import os
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

import hooklib
from hooklib import HookError, log

JOBS_API_VERSION = "2025-01-01"
PLACEHOLDER_JOB_IMAGE = "mcr.microsoft.com/k8se/quickstart-jobs:latest"
REQUIRED_OUTPUTS: tuple[str, ...] = (
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_TENANT_ID",
    "AZURE_TOWER_RESOURCE_GROUP",
    "AZURE_ENCLAVE_RESOURCE_GROUP",
    "SEED_TOWER_JOB_NAME",
    "SEED_ENCLAVE_JOB_NAME",
)
SUCCEEDED = "Succeeded"
TERMINAL_STATUSES = frozenset({"Succeeded", "Failed", "Stopped", "Degraded"})
WAIT_TIMEOUT_SECONDS = 1800.0
POLL_SECONDS = 15.0
_PARAMS = {"api-version": JOBS_API_VERSION}


def job_path(subscription_id: str, resource_group: str, name: str) -> str:
    return f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}/providers/Microsoft.App/jobs/{name}"


def main_container(job: Mapping[str, Any]) -> dict[str, Any]:
    containers = ((job.get("properties") or {}).get("template") or {}).get("containers") or []
    if not containers:
        raise HookError(f"Container Apps job {job.get('name', '?')} has no container")
    return dict(containers[0])


def deployed_image(job: Mapping[str, Any]) -> str:
    """The data-seed image that ``azd deploy`` put on the tower job."""
    image = str(main_container(job).get("image") or "")
    if not image or image == PLACEHOLDER_JOB_IMAGE:
        raise HookError(
            f"job {job.get('name', '?')} still runs the placeholder image; deploy the seed image first with "
            "`azd deploy data-seed` (this hook then runs again)"
        )
    return image


def enclave_documents_value() -> str:
    """``SEED_ENCLAVE_DOCUMENTS`` for the files of ``data/enclave`` (05 §5 blob layout)."""
    hooklib.use_seed_code()
    from shipyard_seed import documents

    return documents.encode_documents(
        documents.Document(target.container, target.blob, target.content_type, target.path.read_bytes())
        for target in hooklib.enclave_blob_targets()
    )


def enclave_template(job: Mapping[str, Any], image: str, documents_value: str) -> dict[str, Any]:
    """Execution template of the enclave job: its own container with the seed image and the enclave documents."""
    hooklib.use_seed_code()
    from shipyard_seed.documents import ENVIRONMENT_VARIABLE

    container = copy.deepcopy(main_container(job))
    env = [entry for entry in container.get("env") or [] if entry.get("name") != ENVIRONMENT_VARIABLE]
    env.append({"name": ENVIRONMENT_VARIABLE, "value": documents_value})
    execution = {key: container[key] for key in ("name", "resources", "command", "args") if container.get(key)}
    return {"containers": [{**execution, "image": image, "env": env}]}


def start_execution(
    arm: Any,
    path: str,
    template: Mapping[str, Any] | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 300.0,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """``POST <job>/start`` (optionally with an execution template); returns the execution name."""
    response = arm.request("POST", f"{path}/start", params=_PARAMS, body=template, expected=(200, 202))
    deadline = clock() + timeout
    while response.status_code == 202:
        location = response.headers.get("Location")
        if not location:
            raise HookError(f"POST {path}/start was accepted without a Location header")
        if clock() >= deadline:
            raise HookError(f"the start of {path.rsplit('/', 1)[-1]} did not complete within {timeout:.0f}s")
        sleep(hooklib.retry_after_seconds(response.headers.get("Retry-After"), 0))
        response = arm.request("GET", location, expected=(200, 202))
    name = str((response.json() or {}).get("name") or "")
    if not name:
        raise HookError(f"POST {path}/start returned no execution name")
    return name


def wait_for_executions(
    arm: Any,
    executions: Mapping[str, tuple[str, str]],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    timeout: float = WAIT_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Poll ``label -> (job path, execution name)`` until every execution has a terminal status."""
    deadline = clock() + timeout
    statuses: dict[str, str] = {}
    while True:
        for label, (path, name) in executions.items():
            if statuses.get(label) in TERMINAL_STATUSES:
                continue
            execution = arm.get_json(f"{path}/executions/{name}", params=_PARAMS)
            statuses[label] = str((execution.get("properties") or {}).get("status") or "Unknown")
            if statuses[label] in TERMINAL_STATUSES:
                log(f"seed {label}", f"execution {name} {statuses[label]}")
        if all(status in TERMINAL_STATUSES for status in statuses.values()) and len(statuses) == len(executions):
            return statuses
        if clock() >= deadline:
            return statuses
        sleep(POLL_SECONDS)


def logs_hint(env: Mapping[str, str], label: str) -> str:
    job = env["SEED_TOWER_JOB_NAME" if label == "tower" else "SEED_ENCLAVE_JOB_NAME"]
    group = env["AZURE_TOWER_RESOURCE_GROUP" if label == "tower" else "AZURE_ENCLAVE_RESOURCE_GROUP"]
    return f"see Azure portal > {group} > {job} > Execution history > the execution's console logs"


def run(
    env: Mapping[str, str],
    credential: Any = None,
    *,
    arm: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    missing = hooklib.missing_settings(REQUIRED_OUTPUTS, env)
    if missing:
        log("postdeploy", f"FAILED - missing azd environment values {', '.join(missing)}; run `azd provision`")
        return False
    own_arm = arm is None
    if own_arm:
        try:
            arm = hooklib.RestClient(credential or hooklib.azd_credential(env["AZURE_TENANT_ID"].strip()))
        except HookError as error:
            log("credential", f"FAILED - {error}")
            return False
    subscription = env["AZURE_SUBSCRIPTION_ID"].strip()
    jobs = {
        "tower": job_path(subscription, env["AZURE_TOWER_RESOURCE_GROUP"].strip(), env["SEED_TOWER_JOB_NAME"].strip()),
        "enclave": job_path(
            subscription, env["AZURE_ENCLAVE_RESOURCE_GROUP"].strip(), env["SEED_ENCLAVE_JOB_NAME"].strip()
        ),
    }
    executions: dict[str, tuple[str, str]] = {}
    try:
        image = ""

        def read_image() -> str:
            nonlocal image
            image = deployed_image(arm.get_json(jobs["tower"], params=_PARAMS))
            return image

        if not hooklib.run_step("seed image", read_image):
            return False

        def start_tower() -> str:
            executions["tower"] = (jobs["tower"], start_execution(arm, jobs["tower"], sleep=sleep, clock=clock))
            return f"execution {executions['tower'][1]} started (Cosmos DB baseline, SQL ledger schema and user)"

        def start_enclave() -> str:
            template = enclave_template(arm.get_json(jobs["enclave"], params=_PARAMS), image, enclave_documents_value())
            name = start_execution(arm, jobs["enclave"], template, sleep=sleep, clock=clock)
            executions["enclave"] = (jobs["enclave"], name)
            return f"execution {name} started (data/enclave documents)"

        started = [hooklib.run_step("seed tower", start_tower), hooklib.run_step("seed enclave", start_enclave)]
        statuses: dict[str, str] = {}
        if executions:
            log("seed", f"waiting for {len(executions)} job execution(s); this takes a few minutes")
            try:
                statuses = wait_for_executions(arm, executions, sleep=sleep, clock=clock)
            except Exception as error:
                log("seed", f"FAILED - cannot read the job executions ({hooklib.short_error(error)})")
                statuses = dict.fromkeys(executions, "Unknown")
    finally:
        if own_arm:
            arm.close()

    failed = [label for label, ok in zip(("tower", "enclave"), started, strict=True) if not ok]
    for label, status in statuses.items():
        if status != SUCCEEDED:
            failed.append(label)
            outcome = f"ended {status}" if status in TERMINAL_STATUSES else f"is still {status} after the wait"
            log(f"seed {label}", f"FAILED - execution {executions[label][1]} {outcome}; {logs_hint(env, label)}")
    if failed:
        log(
            "summary",
            f"FAILED seeding: {', '.join(failed)}. Fix the cause, then re-run "
            "`azd hooks run postdeploy --service data-seed` (idempotent)",
        )
        return False
    log("summary", "Cosmos DB, SQL ledger and enclave storage seeded by the seeding jobs")
    return True


def main() -> int:
    return 0 if run(os.environ) else 1


if __name__ == "__main__":
    sys.exit(main())
