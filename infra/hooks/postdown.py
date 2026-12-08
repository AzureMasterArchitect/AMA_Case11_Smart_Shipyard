"""azd postdown hook (Specification/08-infrastructure.md §10.2, DEP-05).

Deletes the Entra applications created by ``entraMode=create`` (``ENTRA_APP_UNIQUE_NAMES``) and removes them
permanently from the deleted items, so their ``uniqueName`` can be reused. ``ENTRA_MODE=existing`` applications are
never touched. Failures print the manual cleanup steps and never fail ``azd down`` (exit code 0).
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

import hooklib
from hooklib import log

PERMANENT_DELETE_ATTEMPTS = 6
PERMANENT_DELETE_DELAY_SECONDS = 5.0
MANUAL_STEPS = (
    "Delete the applications manually: Microsoft Entra admin center > App registrations > All applications > "
    "select the application > Delete; then App registrations > Deleted applications > select it > "
    "Delete permanently."
)


def delete_application(graph: Any, unique_name: str, sleep: Callable[[float], None] = time.sleep) -> str:
    """Delete one application by ``uniqueName`` and purge it from ``/directory/deletedItems``."""
    response = graph.request(
        "GET", hooklib.graph_application_url(unique_name), params={"$select": "id"}, expected=(200, 404)
    )
    if response.status_code == 404:
        return "not found (already deleted)"
    object_id = response.json()["id"]
    graph.request("DELETE", f"/applications/{object_id}", expected=(204, 404))
    for attempt in range(PERMANENT_DELETE_ATTEMPTS):
        response = graph.request("DELETE", f"/directory/deletedItems/{object_id}", expected=(204, 404))
        if response.status_code == 204:
            return f"application {object_id} deleted permanently"
        if attempt < PERMANENT_DELETE_ATTEMPTS - 1:
            sleep(PERMANENT_DELETE_DELAY_SECONDS)
    return f"application {object_id} deleted; not yet in deleted items (Entra purges it after 30 days)"


def run(env: Mapping[str, str], graph: Any = None, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Returns False when an application could not be deleted (the hook still exits 0)."""
    defaults = hooklib.parameter_defaults()
    if hooklib.setting("ENTRA_MODE", env, defaults) != "create":
        log("entra apps", "ENTRA_MODE=existing; the applications are managed by an administrator and kept")
        return True
    names = hooklib.unique_names(env.get("ENTRA_APP_UNIQUE_NAMES"))
    if not names:
        log("entra apps", "ENTRA_APP_UNIQUE_NAMES is empty; nothing to delete")
        return True
    own_client = graph is None
    if own_client:
        try:
            credential = hooklib.azd_credential((env.get("AZURE_TENANT_ID") or "").strip())
            graph = hooklib.RestClient(credential, hooklib.GRAPH_ENDPOINT, hooklib.GRAPH_SCOPE)
        except Exception as error:
            log("entra apps", f"FAILED - {hooklib.short_error(error, 800)}. {MANUAL_STEPS} Names: {', '.join(names)}")
            return False
    try:
        succeeded = [
            hooklib.run_step(f"entra app {name}", lambda name=name: delete_application(graph, name, sleep))
            for name in names
        ]
    finally:
        if own_client:
            graph.close()
    if not all(succeeded):
        failed = [name for name, ok in zip(names, succeeded, strict=True) if not ok]
        log("entra apps", f"WARNING not deleted: {', '.join(failed)}. {MANUAL_STEPS}")
        return False
    log("entra apps", f"{len(names)} applications removed")
    return True


def main() -> int:
    try:
        run(os.environ)
    except Exception as error:
        log("entra apps", f"FAILED - {type(error).__name__}: {hooklib.short_error(error, 800)}. {MANUAL_STEPS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
