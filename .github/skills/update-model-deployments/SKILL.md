---
name: update-model-deployments
description: 'Change the Azure OpenAI model deployments of Smart Shipyard (the reasoning deployment for the decision briefing and the small deployment for narratives, run summary, warm-up and the enclave change summary): per azd environment with azd env set, or as new repository defaults kept in sync across main.bicep, main.parameters.json, Specification/08 and the README. Use when asked to switch, upgrade or change a model, model version, capacity or SKU, or when preprovision reports that a model or its quota is not available in the region.'
argument-hint: 'Deployment (reasoning or small), model name and version, and whether to change one environment or the defaults'
---

# Update the model deployments

Code addresses the models only by deployment name: `reasoning` and `small` in the tower Foundry resource and `small`
in the enclave one (Specification/08 §3.4). The model behind a deployment is configuration. Prompts never produce
numbers, so a model change can change wording but never a golden number (NFR-02).

| azd setting | Bicep parameter | Used for |
|---|---|---|
| `REASONING_MODEL_NAME` / `_VERSION` / `_CAPACITY` | `reasoningModel*` | Decision briefing |
| `SMALL_MODEL_NAME` / `_VERSION` / `_CAPACITY` | `smallModel*` | Option narratives, run summary, warm-up; the enclave uses the same model |
| `ENCLAVE_MODEL_CAPACITY` | `enclaveModelCapacity` | Enclave change summary |
| `MODEL_SKU_NAME` | `modelSkuName` | Deployment type of all three (`GlobalStandard`) |

## When to use

- The preprovision hook reports that a model, version or quota is not available in the region.
- A newer model should become the default, or one environment should try another model.

## Procedure

1. **Choose the model.** The narration sends `reasoning_effort` and `max_tokens` (as `max_completion_tokens`) and
   never `temperature` (Specification/07 §8), so pick reasoning-capable GPT models. Another model family needs a
   specification change to those options first.
2. **One environment only:** set the values and provision; the repository stays unchanged.

   ```bash
   azd env set SMALL_MODEL_NAME <model> && azd env set SMALL_MODEL_VERSION <version>
   azd env set REASONING_MODEL_NAME <model> && azd env set REASONING_MODEL_VERSION <version>
   azd hooks run preprovision      # checks availability and quota of all three deployments in AZURE_LOCATION
   azd provision
   ```

   No redeployment of the services is needed: they use the deployment names.
3. **New repository defaults:** change every place in the same commit (CON-07). Find them with
   `git grep -nE "<old-model>|<old-version>"`:
   - `infra/main.bicep`: the parameter defaults;
   - `infra/main.parameters.json`: the `${NAME=default}` bindings (must equal the Bicep defaults);
   - `Specification/08-infrastructure.md`: §2.1 parameters, §3.4 models and the quota row of §12;
   - `README.md`: the prerequisites and the configuration table.
4. **Validate:** `python -m pytest tests/infra` checks that the Bicep defaults, the azd bindings and 08 §2.1 agree;
   then run all gates with the [`run-tests`](../run-tests/SKILL.md) skill. With an azd environment and no
   overriding `azd env set` values, `azd hooks run preprovision` checks the new defaults against the region.
5. **Verify online** after `azd provision` (only when asked to deploy): press **Warm up**, then run the evaluation set
   against the deployment (see the [`deploy-with-azd`](../deploy-with-azd/SKILL.md) skill). The narration check
   rejects any output with a number that is not in the facts; the run then uses the template, and the
   `agent.message` event carries the `fallbackReason`. Many fallbacks mean that the model doesn't suit the prompts.

## Rules

- Never set `temperature`, and never let a prompt compute or round a number.
- Keep the deployment names `reasoning` and `small`; the Bicep modules and `shipyard_common/config.py` use them.
- Use `LLM_MODE=offline` when no suitable model is available; the demo then runs with templates.

## References

- [Specification/08-infrastructure.md](../../../Specification/08-infrastructure.md) §2.1, §3.4 and §12.
- [Specification/07-agents.md](../../../Specification/07-agents.md) §8 (narration and model use).
- [README "Configuration"](../../../README.md#configuration).
