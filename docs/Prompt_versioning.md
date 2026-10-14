>Prompt Versioning

uv run python -m agent_evals.run_phoenix {suite/dataset} --name {experiment-name} --prompt {saved prompt name}={current tag to use}

uv run python -m agent_evals.run_phoenix multi_turn_regression --name analysis-v2 --prompt analysis=staging

uv run python -m agent_evals.run_phoenix regression --name analysis-v2 --prompt analysis=staging

## Steps

Each prompt is stored in Phoenix as `inventory-<name>` (analysis, chatting, email, decompose,
compare, route). Every push adds a new version. Tags point at one version each:
`production` is what the agent runs, `staging` is the candidate under test, and a custom tag
(e.g. `analysis-v3`) labels one version permanently.

### 1. Register the prompts (once)

Imports every prompt from `src/prompts` and tags it `production`.

```
uv run python -m agent_evals.phoenix_prompts seed
```

### 2. Edit the prompt and push it as a new version

Edit the constant in `src/prompts`, then push it. `-m` is the version's description (its commit
message). `--tag` defaults to `staging`.

```
uv run python -m agent_evals.phoenix_prompts push analysis -m "Ask only for a missing horizon; safety stock is 0"
uv run python -m agent_evals.phoenix_prompts push analysis --tag analysis-v3 -m "v3: unknown branch/product named, ask proposal ID for execution"
uv run python -m agent_evals.phoenix_prompts push chatting -m "Draft edits are email requests; no false edit claims"
```

### 3. Run the baseline and the candidate

Without `--prompt`, every prompt uses its `production` version. Each `--prompt NAME=TAG` swaps one
prompt to another tag; repeat it to test several prompts together.

```
uv run python -m agent_evals.run_phoenix multi_turn_regression --repeat 3 --name prod-r3
uv run python -m agent_evals.run_phoenix multi_turn_regression --repeat 3 --name analysis-staging-r3 --prompt analysis=staging
uv run python -m agent_evals.run_phoenix multi_turn_regression --repeat 3 --name chat-staging-analysis-v3-r3 --prompt chatting=staging --prompt analysis=analysis-v3
uv run python -m agent_evals.run_phoenix regression --repeat 3 --name chat-staging-analysis-v3-r3 --prompt chatting=staging --prompt analysis=analysis-v3
```

### 4. Promote or discard

Promote moves `production` to the version tagged `staging`, or to an exact version with
`--version`. It prints the previous production version for a rollback. Then commit the edited
constant in `src/prompts` so the file and Phoenix agree.

```
uv run python -m agent_evals.phoenix_prompts promote chatting
uv run python -m agent_evals.phoenix_prompts promote analysis --version UHJvbXB0VmVyc2lvbjo5
```

To discard a candidate, leave it (versions are never deleted) and push the next one as `staging`.

### 5. Roll back

Move `production` back to the previous version ID that promote printed.

```
uv run python -m agent_evals.phoenix_prompts promote analysis --version UHJvbXB0VmVyc2lvbjox
```