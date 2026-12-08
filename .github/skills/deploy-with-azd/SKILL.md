---
name: deploy-with-azd
description: 'Deploy, update, verify and tear down the Smart Shipyard Azure environment with the Azure Developer CLI: prerequisites, azd environment settings, the preprovision checks, the azd up sequence (Bicep provisioning, AI Search index, remote image builds, data seeding jobs), redeploying a single service, verification with warm-up, the cloud end-to-end test, evaluations and rehearsal, troubleshooting and azd down. Use when asked to deploy, provision, redeploy or update the Azure environment, run azd up, azd deploy or azd down, verify or troubleshoot a deployment, or tear it down.'
argument-hint: 'Environment name and region, or the service to redeploy, or the deployment error'
---

# Deploy with azd

`azure.yaml` deploys the whole system: `infra/main.bicep` at subscription scope, six container images that build
remotely in Azure Container Registry (five container apps and the seeding jobs), two Flex Consumption function apps
and the Python hooks in `infra/hooks/` (CON-04, DEP-01, DEP-03). Neither the Azure CLI nor Docker is needed.

## When to use

- To create, update or remove an Azure environment of the demo.
- To verify a deployment (warm-up, end-to-end test, evaluations, rehearsal).
- To diagnose a failed provisioning, hook or seeding job.

## Procedure

1. **Confirm the request.** Deploying creates billable resources: about USD 150/month for API Management Basic v2
   and USD 75/month for AI Search Basic, plus consumption. Run `azd up`, `azd provision`, `azd deploy` and `azd down`
   only when the user asked for it, and name the environment and subscription first.
2. **Validate offline:** all gates with the [`run-tests`](../run-tests/SKILL.md) skill, and the
   [`validate-bicep`](../validate-bicep/SKILL.md) skill after infrastructure changes.
3. **Check the prerequisites:** azd 1.25.0 or later, Python 3.12, *Owner* (or *Contributor* plus *User Access
   Administrator*) on the subscription, permission to register Entra applications (otherwise `ENTRA_MODE=existing`),
   and quota for both models in the region.
4. **Create the environment:**

   ```bash
   azd auth login                                   # --use-device-code in a container or remote session
   azd env new shipyard-demo --subscription <subscription-id> --location japaneast   # name: at most 20 characters
   azd env set LLM_MODE offline                     # optional; see README "Configuration" for every setting
   azd hooks run preprovision                       # model availability and quota, soft-deleted resources
   azd provision --preview                          # optional: the changes, without deploying
   ```

   The preprovision hook changes nothing except resource provider registration. If a model is missing, follow the
   [`update-model-deployments`](../update-model-deployments/SKILL.md) skill.
5. **Deploy** with `azd up`. It runs, in order: the preprovision hook, provisioning, the postprovision hook (AI Search
   index from `data/knowledge`), the deployment of every service (the function apps vendor `shipyard_common` in
   their `prepackage` hook), and the postdeploy hook of `data-seed`, which starts the two seeding jobs and waits for
   them. Every hook logs `[hook] <step>: <result>` and can be re-run alone.
6. **Verify.** `azd env get-value UI_URL` prints the demo URL. Open it, sign in (the deploying user has the
   `Planner` and `SafetyOfficer` roles) and press **Warm up**: every component and model deployment reports OK. Then:

   ```bash
   URL="$(azd env get-value UI_URL)"
   SHIPYARD_E2E=1 SHIPYARD_BASE_URL="$URL" python -m pytest tests/e2e -m azure -s   # SHIPYARD_DEVICE_CODE=1 in a container
   python -m evals.run_evals --base-url "$URL" --warmup                              # add --device-code or --token
   python scripts/rehearse.py --runs 20 --base-url "$URL" --warmup \
       --price small=<usd-in>/<usd-out> --price reasoning=<usd-in>/<usd-out>
   ```

   The numbers must equal Specification/05 §8 in every mode (NFR-02).
7. **Update** after a change:

   | Changed | Command |
   |---|---|
   | Code of one service | `azd deploy <service>`: `ui`, `orchestrator`, `solver`, `design-agent`, `partners`, `data-seed`, `yard-tools`, `commit-api` |
   | Code of `src/shared` | `azd deploy` (every service bundles it) |
   | `infra/` or an azd setting | `azd provision` |
   | Mock data | The [`seed-data`](../seed-data/SKILL.md) skill |

8. **Troubleshoot** with the table in [README "Troubleshooting"](../../../README.md#troubleshooting). Also:
   - A container app shows *ActivationFailed* right after provisioning: it still runs the placeholder image (port 80,
     target port 8000). `azd deploy <service>` fixes it.
   - The postdeploy hook says to deploy the seed image first: run `azd deploy data-seed`.
   - Component errors right after `azd up`: role assignments and perimeter associations take minutes; wait and warm
     up again before you change anything.
9. **Tear down** with `azd down --purge --force`. It deletes the three resource groups and purges Key Vault, the
   Foundry resources and API Management; the postdown hook removes the Entra applications of `ENTRA_MODE=create`.

## Rules

- Never deploy, redeploy or tear down without an explicit request, and never touch an environment that the user
  didn't name.
- Change infrastructure in Bicep, not in the portal or with ad-hoc commands; a manual change drifts and the next
  `azd provision` reverts it.
- Don't open public access, firewall rules or public IPs to work around the private data plane (SEC-10). Data is
  loaded only by the seeding jobs.
- Never print, log or commit tokens, keys or connection strings. `.azure/` (the azd environments) is git-ignored.

## References

- [README "Live demo: deploy and run"](../../../README.md#live-demo-deploy-and-run): prerequisites, deploy,
  configuration, demo, tear down and troubleshooting.
- [Specification/08-infrastructure.md](../../../Specification/08-infrastructure.md) §10 (`azure.yaml` and hooks),
  §11 (footprint and cost) and §12 (verified facts and open risks).
- [`azure.yaml`](../../../azure.yaml) and [`infra/hooks/`](../../../infra/hooks).
