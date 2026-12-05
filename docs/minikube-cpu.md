# CPU-Only Minikube Fleet

This repo has two local CPU-first Minikube profiles:

- `config/minikube.cpu-dual.yaml`: the recommended starting point and the profile validated end to end on a small single-node cluster.
- `config/minikube.cpu-small.yaml`: a larger experimental local profile with code, math, and embedding specialists that needs much more headroom.

Use the dual profile first. Once routing and smoke tests are working, scale up to the larger profile if you want more specialists.

## Recommended Starting Point: Two-Model Dual Profile

The dual profile keeps the fleet intentionally small:

- `qwen-general-cpu`: `SmolLM2-360M-Instruct-Q4_K_M.gguf`
- `qwen-coder-cpu`: `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`

This is the easiest way to verify that the runtime can route between a cheap generalist and a code expert on CPU only.

Both model deployments use `deployment_strategy: Recreate` so tiny single-node clusters do not briefly try to schedule both old and new model pods during rollouts.

## Tested Cluster Shape

The dual profile has been validated with:

- Minikube using the Docker driver
- 2 vCPU
- 5500 MiB RAM
- 20 GiB disk

Start Minikube:

```bash
minikube start --driver=docker --cpus=2 --memory=5500 --disk-size=20g
```

If you are using Rancher Desktop on macOS and `docker` is not already on `PATH`, export:

```bash
RD_BIN="/Applications/Rancher Desktop.app/Contents/Resources/resources/darwin/bin"
PATH="$RD_BIN:$PATH"
```

## Model Storage for the Dual Profile

The validated dual-model flow uses direct file copy into the Minikube node instead of `minikube mount`.

Place these files in `models/`:

- `models/SmolLM2-360M-Instruct-Q4_K_M.gguf`
- `models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`

Copy them into the node:

```bash
docker exec minikube sh -lc 'mkdir -p /var/lib/minikube-models'
docker cp models/SmolLM2-360M-Instruct-Q4_K_M.gguf \
  minikube:/var/lib/minikube-models/SmolLM2-360M-Instruct-Q4_K_M.gguf
docker cp models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf \
  minikube:/var/lib/minikube-models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf
```

## Deploy and Test the Dual Profile

Build and load the router image:

```bash
docker build -t multimodel-agent-runtime:local .
minikube image load multimodel-agent-runtime:local
```

Render and apply the manifests:

```bash
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/minikube.cpu-dual.yaml \
  --output deploy/minikube-cpu-dual.yaml

kubectl apply -f deploy/minikube-cpu-dual.yaml
```

Run quick routing checks:

```bash
./.venv/bin/python -m multimodel_runtime route \
  --config config/minikube.cpu-dual.yaml \
  --task "Summarize this incident ticket into three bullet points"

./.venv/bin/python -m multimodel_runtime route \
  --config config/minikube.cpu-dual.yaml \
  --task "Fix this Python API bug and add a unit test for the stack trace"
```

Run the live smoke test:

```bash
./.venv/bin/python -m multimodel_runtime smoke-test \
  --config config/minikube.cpu-dual.yaml
```

There is also a thin wrapper script:

```bash
./scripts/smoke_test_dual.sh
```

If the router is up but you only want to validate routing decisions first:

```bash
./.venv/bin/python -m multimodel_runtime smoke-test \
  --config config/minikube.cpu-dual.yaml \
  --route-only \
  --skip-model-wait
```

Expected result:

- the general prompt routes to `qwen-general-cpu`
- the code prompt routes to `qwen-coder-cpu`

## Run Agent Coding Jobs on the Dual Profile

Once the dual profile is healthy, expose the routed runtime locally:

```bash
kubectl port-forward service/router-runtime -n minikube-open-models-dual 9001:9000
```

Keep that command running in one terminal. Then, in another terminal, you can execute coding jobs through `multimodel_agent`.

For a generic coding task that should stay local and skip deployment:

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Create a Python CLI that scans nginx logs for HTTP 500 spikes and add pytest coverage." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs \
  --skip-deploy
```

For a deployable HTTP service that should be built, deployed into Minikube, and validated:

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Build a small FastAPI service with /health and /orders and package it for preview validation." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs
```

The agent will:

- route the task to the right specialist model
- generate a fresh workspace
- run build and test commands if present
- run a local validation command for non-deployable tasks when one is generated
- retry with a repaired workspace if a step fails
- deploy and validate only when the generated bundle includes Docker and port metadata

Each job writes its own workspace under `generated-jobs/` with `job.json` and, for deployable apps, `deploy/preview.yaml`.

## Larger Four-Service CPU Profile

`config/minikube.cpu-small.yaml` expands the fleet to:

- `qwen-general-cpu`: `qwen3-0.6b-q4_k_m.gguf`
- `qwen-coder-cpu`: `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`
- `qwen-math-cpu`: `qwen2.5-math-1.5b-instruct-q4_k_m.gguf`
- `bge-small-cpu`: `BAAI/bge-small-en-v1.5` through TEI

This profile is heavier and is not the laptop-sized smoke-test path. Start with more capacity:

```bash
minikube start --driver=docker --cpus=8 --memory=16384 --disk-size=40g
```

It expects Minikube-visible storage at:

- `/var/lib/minikube-models`
- `/var/lib/minikube-hf-cache`

You can either copy the GGUF files into the node as shown above and create the Hugging Face cache directory inside the node, or mount local directories into Minikube:

```bash
mkdir -p models hf-cache
minikube mount "$PWD/models:/var/lib/minikube-models" &
minikube mount "$PWD/hf-cache:/var/lib/minikube-hf-cache" &
```

Expected GGUF file names:

- `models/qwen3-0.6b-q4_k_m.gguf`
- `models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`
- `models/qwen2.5-math-1.5b-instruct-q4_k_m.gguf`

Render and apply the larger profile:

```bash
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/minikube.cpu-small.yaml \
  --output deploy/minikube-cpu-small.yaml

kubectl apply -f deploy/minikube-cpu-small.yaml
```

TEI will use `hf-cache/` for the embedding model cache.

## Notes

- Every profile is conservative by default: each model runs as a single replica.
- The dual profile is the fastest way to prove routing on a laptop-sized CPU-only cluster.
- The larger four-service profile needs substantially more CPU, memory, and disk headroom than the dual smoke-test setup.
- `bge-small-cpu` is English-focused. If you need multilingual retrieval, swap it for a larger embedding model and increase memory.
