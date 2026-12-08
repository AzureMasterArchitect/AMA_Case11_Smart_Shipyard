"""Design-Change Impact Agent (component C07): A2A server inside the client enclave (FR-02, SEC-05).

* ``impact_service.derive_impact``: the impact derivation used by the A2A executor and by the Orchestrator's
  in-process mode.
* ``app.app``: the ASGI application (agent card, A2A JSON-RPC ``SendMessage``, ``/healthz``).
"""
