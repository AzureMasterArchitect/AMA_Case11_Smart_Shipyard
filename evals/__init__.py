"""Evaluation set and runner of the Smart Shipyard demo (FR-20, VAL-I04) and the rehearsal support (FR-21, VAL-C04).

* ``scenarios.json`` - the scenario set: change order, planner decision and expected results per scenario.
* ``targets`` - runs a scenario in-process (offline, local data) or over HTTP through the UI BFF (``--serve`` or Azure).
* ``invariants`` - the run invariants and the determinism fingerprint (NFR-02).
* ``run_evals`` - the command line runner that writes the JSON + Markdown report: ``python -m evals.run_evals``.

``scripts/rehearse.py`` reuses the targets and invariants to run one scenario *N* times.
"""
