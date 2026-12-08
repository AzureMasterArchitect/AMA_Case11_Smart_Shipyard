"""azd postprovision hook (Specification/08-infrastructure.md §10.2, DATA-01).

Idempotent and re-runnable (``azd hooks run postprovision``):

1. AI Search: create or update the index ``shipyard-knowledge`` and merge-or-upload the knowledge documents.
2. ``ENTRA_MODE=existing``: the administrator checklist of 08 §6.
3. Summary.

Cosmos DB, the SQL ledger and the enclave storage have no public endpoint (SEC-10). They are seeded inside the virtual
networks by the data seeding jobs, which the postdeploy hook of the ``data-seed`` service starts (08 §3.11).
Step 1 retries on HTTP 403 for up to 10 minutes while data-plane role assignments propagate. A failed step does not
stop the others; the hook then exits 1.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from typing import Any

import hooklib
from hooklib import HookError, log

REQUIRED_OUTPUTS: tuple[str, ...] = (
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_TENANT_ID",
    "SEARCH_ENDPOINT",
)


# ---------------------------------------------------------------------------------------------------------------------
# 1. AI Search
# ---------------------------------------------------------------------------------------------------------------------


def load_knowledge_index(
    env: Mapping[str, str], credential: Any, index_client: Any = None, search_client: Any = None
) -> str:
    name = (env.get("SEARCH_INDEX") or hooklib.SEARCH_INDEX_NAME).strip()
    documents = hooklib.knowledge_documents()
    if index_client is None:
        from azure.search.documents.indexes import SearchIndexClient

        index_client = SearchIndexClient(env["SEARCH_ENDPOINT"], credential)
    if search_client is None:
        from azure.search.documents import SearchClient

        search_client = SearchClient(env["SEARCH_ENDPOINT"], name, credential)
    index_client.create_or_update_index(hooklib.knowledge_index_definition(name))
    results = search_client.merge_or_upload_documents(documents)
    failed = [str(getattr(result, "key", "?")) for result in results if not getattr(result, "succeeded", False)]
    if failed:
        raise HookError(f"{len(failed)} knowledge documents were not indexed: {', '.join(failed)}")
    return f"index {name} (semantic configuration default): {len(documents)} documents merged or uploaded"


# ---------------------------------------------------------------------------------------------------------------------
# 2. ENTRA_MODE=existing checklist and 3. summary
# ---------------------------------------------------------------------------------------------------------------------


def entra_checklist(env: Mapping[str, str], defaults: Mapping[str, str]) -> str:
    if hooklib.setting("ENTRA_MODE", env, defaults) != "existing":
        return "ENTRA_MODE=create; applications, federated credential and app-role assignments were created"
    for line in hooklib.existing_mode_checklist(env):
        log("entra checklist", line)
    return "ENTRA_MODE=existing; an administrator must complete the steps above (08 §6) before the first sign-in"


def summary_lines(env: Mapping[str, str], defaults: Mapping[str, str], failed: list[str]) -> list[str]:
    principal_type = hooklib.setting("AZURE_PRINCIPAL_TYPE", env, defaults)
    entra_mode = hooklib.setting("ENTRA_MODE", env, defaults)
    lines = [
        f"UI_URL {env.get('UI_URL') or '<not set>'} (LLM_MODE={hooklib.setting('LLM_MODE', env, defaults)})",
        "next: `azd up` deploys the services now and the data-seed postdeploy hook seeds Cosmos DB, the SQL ledger "
        "and the enclave storage; after `azd provision` alone, run `azd deploy`",
        "then: open UI_URL, sign in and run the warm-up in the presenter panel",
        "deployer roles: " + "; ".join(hooklib.deployer_roles(principal_type, entra_mode)),
    ]
    if failed:
        lines.append(
            f"FAILED steps: {', '.join(failed)}. Fix the cause above, then re-run `azd hooks run postprovision` "
            "(idempotent)"
        )
    return lines


def run(env: Mapping[str, str], credential: Any = None) -> bool:
    defaults = hooklib.parameter_defaults()
    missing = hooklib.missing_settings(REQUIRED_OUTPUTS, env)
    if missing:
        log("postprovision", f"FAILED - missing azd environment values {', '.join(missing)}; run `azd provision`")
        return False
    if credential is None:
        try:
            credential = hooklib.azd_credential(env["AZURE_TENANT_ID"].strip())
        except HookError as error:
            log("credential", f"FAILED - {error}")
            return False

    def with_retry(step: str, action: Callable[[], str]) -> Callable[[], str]:
        return lambda: hooklib.retry(step, action)

    steps: list[tuple[str, Callable[[], str]]] = [
        ("search index", with_retry("search index", lambda: load_knowledge_index(env, credential))),
    ]
    failed = [name for name, action in steps if not hooklib.run_step(name, action)]
    hooklib.run_step("entra checklist", lambda: entra_checklist(env, defaults))
    for line in summary_lines(env, defaults, failed):
        log("summary", line)
    return not failed


def main() -> int:
    return 0 if run(os.environ) else 1


if __name__ == "__main__":
    sys.exit(main())
