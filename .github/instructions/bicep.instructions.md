---
description: "Rules for the Smart Shipyard Bicep templates, azure.yaml, APIM policies and the Python azd hooks"
applyTo: "infra/**,azure.yaml"
---
# Bicep, azd and hooks

- `Specification/08-infrastructure.md` is the contract. A new or changed resource, parameter, role assignment,
  setting, output or network path updates its table in 08 in the same change. `tests/infra` parses those tables and
  the `azure.yaml` block of §10.1; keep their headings and column order.
- Infrastructure is Bicep only, deployed by azd from `azure.yaml` with one `azd up` (CON-04, DEP-01). `bicep build`
  and `bicep lint` report no diagnostics; suppress a rule only with `#disable-next-line <rule>` and the reason.
- Names follow 08 §2.2 (`<prefix>-<role>-<token>`; container apps and jobs have at most 32 characters) and never
  contain Azure reserved words: `MICROSOFT` or `WINDOWS` anywhere, a `LOGIN` prefix, or whole words such as `AZURE`.
  Child resource names count too.
- Never declare an `existing` reference to a resource that the same file deploys; use the deployed symbol.
- No secrets in parameters, outputs or app settings (SEC-01). Services use managed identities and Entra RBAC with
  local authentication disabled; only the APIM partner subscription keys live in Key Vault.
- Private data plane (SEC-10): Cosmos DB, SQL, Key Vault and the storage accounts have no public network access. The
  function apps use private endpoints; everything else goes through the tower or enclave network security perimeter.
  No SQL firewall rule, no public IP, no Container Apps environment in a virtual network. The two function apps join
  `snet-functions` one after the other (`dependsOn`).
- Least privilege (SEC-02): one identity per service and agent, and every role assignment is a row of the RBAC matrix
  in 08 §4.
- The model deployments are named `reasoning` and `small`; models, versions and capacities are parameters
  (`update-model-deployments` skill).
- `policies/partner-inbound.xml` mirrors `shipyard_common/allowlist.py`, and each key of `wp_allowlist.json` maps to
  an `__ALLOWED_*__` token in `apim.bicep`.
- Hooks in `infra/hooks/` are cross-platform Python with pinned `infra/hooks/requirements.txt` (DEP-03): no Azure
  CLI, no `shipyard_common` imports, `AzureDeveloperCliCredential` and `httpx` against ARM, one
  `[hook] <step>: <result>` line per step, idempotent and re-runnable. `preprovision` only validates and registers
  resource providers; `postdown` never fails teardown.
- Validate with the `validate-bicep` skill. Never run `azd up`, `azd provision`, `azd deploy` or `azd down` unless
  the user asks.
