---
name: validate-bicep
description: 'Validate the Smart Shipyard Bicep infrastructure and azd project without deploying: bicep build and lint, the offline conformance tests against Specification/08 (file layout, parameters, outputs, RBAC matrix, service settings, networking), the azd reserved resource name check, existing-reference clashes, azure.yaml, the hooks and the APIM allowlist policy. Use when asked to validate, lint or review Bicep, check infrastructure changes before provisioning, fix bicep build or lint errors, fix an azd preflight warning such as a reserved word in a resource name, or check that infra/ matches the specification.'
argument-hint: 'What changed in infra/ or azure.yaml, or the error message to fix'
---

# Validate the Bicep infrastructure

The templates in `infra/` must build and lint without errors (DEP-02, VAL-S01) and match
[Specification/08-infrastructure.md](../../../Specification/08-infrastructure.md), which the tests in `tests/infra`
check offline. Validate before `azd provision` and after every change to `infra/`, `azure.yaml`, `infra/hooks/` or the
APIM policies.

## When to use

- After editing a Bicep module, `main.parameters.json`, `bicepconfig.json`, `azure.yaml`, a hook or an APIM policy.
- When the azd preflight warns about a resource name, or ARM rejects the template (for example "defined multiple
  times").
- Before you ask someone to run `azd provision` or `azd up`.

## Procedure

1. **Build and lint** (CI uses Bicep v0.48.1):

   ```bash
   bicep build infra/main.bicep --stdout > /dev/null        # PowerShell: > $null
   bicep lint infra/main.bicep
   ```

   CI fails on errors. `tests/infra` is stricter and expects no diagnostics at all: fix warnings, or suppress one with
   `#disable-next-line <rule>` and a comment that gives the reason (08 §1.1). `bicepconfig.json` raises rules such as
   `outputs-should-not-contain-secrets`, `secure-secrets-in-params` and `no-hardcoded-env-urls` to errors.
2. **Run the conformance tests:**

   ```bash
   python -m pytest tests/infra -rs
   ```

   | Test file | Checks |
   |---|---|
   | `test_bicep.py` | Build and lint without diagnostics; file layout (08 §1), `bicepconfig.json` (§1.1), parameter bindings (§2.1), RBAC matrix (§4), service settings (§7), outputs (§9) and networking (§3.10); reserved words in declared names and in the names that `bicep snapshot` predicts; no `existing` reference to a resource of the same file; no SQL firewall rule and no public IP |
   | `test_azure_yaml.py` | `azure.yaml` equals the YAML block of 08 §10.1; projects, Dockerfiles, ports and `.dockerignore` |
   | `test_hooks.py`, `test_hooklib.py` | The hooks against fake ARM and Microsoft Graph endpoints (`httpx.MockTransport`) |
   | `test_allowlist_policy.py` | The APIM policy templates mirror `allowlist.py` and `wp_allowlist.json` |
   | `test_vendor_shared.py` | The `prepackage` hook of the function apps |

   The Bicep tests skip without the Bicep CLI. The build and snapshot tests also skip when `bicep restore` can't
   download the Microsoft Graph extension (offline).
3. **Check resource names** when you add or rename a resource, including child resources. Azure rejects names that
   contain `MICROSOFT` or `WINDOWS`, start with `LOGIN`, or are a reserved word such as `AZURE` or `OFFICE` (08 §2.2);
   the tests apply the rules of azd's preflight check. Follow the naming table of 08 §2.2 (`<prefix>-<role>-<token>`,
   `cr<token>`, `st<token>`, `stenc<token>`; container apps and jobs have at most 32 characters).
4. **Compile the APIM policy expressions** when `infra/modules/tower/policies/*.xml` or `allowlist.py` changed. With
   the .NET SDK installed:

   ```bash
   SHIPYARD_APIM_DOTNET=1 python -m pytest tests/infra/test_allowlist_policy.py -rs
   ```

   The test compiles the C# expressions and runs the cases of the Python allowlist against them.
5. **Preview against Azure** (optional; needs an azd environment and `azd auth login`): `azd provision --preview`
   shows the changes that a deployment would make, without changing resources.
6. **Keep the specification in sync.** A new resource, parameter, output, role assignment, setting or network path
   updates its table in Specification/08 in the same change. Keep the table headings and column order: the tests parse
   them.

## Rules

- Infrastructure is Bicep only, deployed from `azure.yaml` (CON-04). Hooks are Python without the Azure CLI (DEP-03).
- No secrets in templates, parameters or outputs (SEC-01). Cosmos DB, SQL, Key Vault and the storage accounts stay
  private: no public network access, no SQL firewall rule, no public IP (SEC-10).
- Don't put a Container Apps environment into a virtual network. The two function apps join `snet-functions` one after
  the other (08 §3.10, §12).
- Never declare an `existing` reference to a resource that the same file deploys; use the deployed symbol.
- Every role assignment is a row of the RBAC matrix in 08 §4 (least privilege, SEC-02).

## References

- [Specification/08-infrastructure.md](../../../Specification/08-infrastructure.md): resources, naming, RBAC, outputs,
  `azure.yaml` and hooks.
- [Bicep and azd instructions](../../instructions/bicep.instructions.md).
- [Reserved resource name errors](https://learn.microsoft.com/azure/azure-resource-manager/templates/error-reserved-resource-name).
