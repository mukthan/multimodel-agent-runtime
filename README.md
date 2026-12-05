# Multimodel Agent Runtime

This repository implements a framework for running a fleet of lightweight open-source specialist models on Kubernetes, routing each task to the best available model, and layering an agent workflow on top for coding tasks that need generation, repair, deployment, and validation.

The project has four core parts:

- A typed fleet configuration format for models, skills, node pools, and routing policy.
- A Python routing runtime that infers task intent and selects the best model using specialization, capability, latency, context, efficiency, and health signals.
- A Kubernetes manifest generator for deploying the runtime plus `llama.cpp` and TEI-backed model services.
- An agent orchestration package that can route a coding task, generate a workspace, run build and test commands, repair failures, and optionally deploy a preview app into Minikube.

## Why this design

Instead of pushing every task through one larger general-purpose model, this framework lets us keep a small generalist for triage and summary work, then add narrow experts for code, math, and retrieval-heavy workflows. That keeps the fleet cheaper, easier to scale, and better aligned to task shape. The separate agent layer means we can keep `multimodel_runtime` focused on serving and routing, while `multimodel_agent` handles longer code-job workflows.

## Repo Layout

- `config/fleet.example.yaml`: Example specialist fleet with four lightweight models.
- `config/minikube.cpu-small.yaml`: CPU-only Minikube profile for local specialist-model experiments.
- `config/minikube.cpu-dual.yaml`: Two-model CPU-only smoke-test profile for Minikube.
- `docs/agent-orchestration.md`: How coding tasks flow through routing, generation, repair, deployment, and validation.
- `docs/architecture.md`: Control-plane and runtime architecture.
- `docs/research.md`: Research notes and source-backed rationale for the selected stack.
- `docs/minikube-cpu.md`: Step-by-step local setup for the CPU-only Minikube profiles.
- `multimodel_agent/`: Agent orchestration for coding-task generation, repair, deployment, and validation.
- `multimodel_runtime/`: Runtime, router, config loader, and Kubernetes renderer.
- `tests/`: Routing and manifest validation tests.

## Quick Start

Create a local virtual environment and install the package:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e '.[dev]'
```

Validate the example fleet:

```bash
./.venv/bin/python -m multimodel_runtime validate --config config/fleet.example.yaml
```

See how the router chooses a model:

```bash
./.venv/bin/python -m multimodel_runtime route \
  --config config/fleet.example.yaml \
  --task "Refactor this Python API handler and add tests for the failing stack trace"
```

Render Kubernetes manifests:

```bash
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/fleet.example.yaml \
  --output deploy/edge-expert-fleet.yaml
```

Render the CPU-only Minikube profile:

```bash
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/minikube.cpu-small.yaml \
  --output deploy/minikube-cpu-small.yaml
```

Render the two-model Minikube smoke-test profile:

```bash
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/minikube.cpu-dual.yaml \
  --output deploy/minikube-cpu-dual.yaml
```

Run the live two-model smoke test after `kubectl apply`:

```bash
./.venv/bin/python -m multimodel_runtime smoke-test --config config/minikube.cpu-dual.yaml
```

Run the router locally:

```bash
./.venv/bin/python -m multimodel_runtime serve \
  --config config/fleet.example.yaml \
  --host 0.0.0.0 \
  --port 9000
```

Build the router container image:

```bash
docker build -t multimodel-agent-runtime:local .
```

If Docker is provided by Rancher Desktop on macOS and `docker` is not already on `PATH`, prefix Docker and Minikube commands with:

```bash
RD_BIN="/Applications/Rancher Desktop.app/Contents/Resources/resources/darwin/bin"
PATH="$RD_BIN:$PATH"
```

If you want the installed console scripts such as `multimodel-runtime` and `multimodel-agent`, rerun the editable install after package changes:

```bash
./.venv/bin/python -m pip install -e '.[dev]'
```

## Example Fleet

The example fleet includes:

- `smollm-general`: fast general assistant for summarization and triage.
- `qwen-coder`: code specialist for generation, repair, and review.
- `qwen-math`: math and structured reasoning specialist.
- `bge-embed`: embedding service for retrieval and semantic routing.

The chat models are configured for `llama.cpp` and expect quantized GGUF artifacts mounted into `/models`. The embedder runs with TEI and downloads or mounts Hugging Face weights into `/data`.

For a fully CPU-driven local cluster, use the Minikube profile in `config/minikube.cpu-small.yaml`. It swaps the edge-oriented sample for smaller CPU-sized specialists and uses Minikube host mounts for model and cache storage.

If you want the lightest end-to-end routing demo, `config/minikube.cpu-dual.yaml` trims that down to just a general model and a code model. The currently tested pair is:

- `qwen-general-cpu`: `SmolLM2-360M-Instruct-Q4_K_M.gguf`
- `qwen-coder-cpu`: `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`

## Tested CPU-Only Minikube Setup

The dual-model profile in `config/minikube.cpu-dual.yaml` has been validated end to end on a small local Minikube cluster with:

- Minikube using the Docker driver
- 2 vCPU
- about 5.5 GiB RAM
- `multimodel-agent-runtime:local` for the router
- one tiny general model plus one code specialist

This profile uses `deployment_strategy: Recreate` for both model deployments so small single-node clusters do not briefly try to schedule both old and new model pods during rollouts.

Start Minikube:

```bash
minikube start --driver=docker --cpus=2 --memory=5500 --disk-size=20g
```

Build and load the router image:

```bash
docker build -t multimodel-agent-runtime:local .
minikube image load multimodel-agent-runtime:local
```

Place these GGUF files in `models/`:

- `models/SmolLM2-360M-Instruct-Q4_K_M.gguf`
- `models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`

Copy them into the Minikube node:

```bash
docker exec minikube sh -lc 'mkdir -p /var/lib/minikube-models'
docker cp models/SmolLM2-360M-Instruct-Q4_K_M.gguf \
  minikube:/var/lib/minikube-models/SmolLM2-360M-Instruct-Q4_K_M.gguf
docker cp models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf \
  minikube:/var/lib/minikube-models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf
```

Render and apply the two-model manifests:

```bash
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/minikube.cpu-dual.yaml \
  --output deploy/minikube-cpu-dual.yaml

kubectl apply -f deploy/minikube-cpu-dual.yaml
```

Run the live smoke test:

```bash
./.venv/bin/python -m multimodel_runtime smoke-test \
  --config config/minikube.cpu-dual.yaml
```

Expected outcome:

- the general prompt routes to `qwen-general-cpu`
- the code prompt routes to `qwen-coder-cpu`

You can also validate routing decisions without waiting for live model proxying:

```bash
./.venv/bin/python -m multimodel_runtime smoke-test \
  --config config/minikube.cpu-dual.yaml \
  --route-only \
  --skip-model-wait
```

## Agentic Coding Jobs

`multimodel_runtime` stays focused on routing and model serving. `multimodel_agent` is the higher-level workflow for coding tasks:

- it routes the prompt to the best skill and model
- it asks the routed runtime to generate a strict JSON workspace bundle
- it writes the generated files into an isolated job workspace
- it runs generated build and test commands
- it asks the runtime to repair the workspace if a build or test step fails
- it runs a task-specific local validation command when the bundle is not being preview-deployed
- it optionally builds a Docker image, loads it into Minikube, deploys a preview, and validates it over HTTP

Generic coding tasks such as libraries, scripts, CLIs, APIs, workers, and data jobs are supported. Preview deployment only runs when the generated bundle includes both a Dockerfile and deployment metadata such as a container port. Non-deployable tasks can still finish in a `validated` state when the generated bundle includes a local validation command.

Example: generate a non-deployable coding task and keep everything local.

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Create a Python CLI that scans a log file for HTTP 500 errors and add pytest coverage." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs \
  --skip-deploy
```

Example: generate a deployable HTTP service and let the agent build, deploy, and validate it.

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Build a small FastAPI service that exposes /health and /items and package it for preview validation." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs
```

Each job writes a dedicated workspace under `generated-jobs/` with:

- generated source files
- `job.json` with routing, command, and validation metadata
- `deploy/preview.yaml` when the bundle is deployable
- optional local validation command metadata for non-deployable tasks

There is a deterministic fallback only for obvious website or HTTP-server prompts when the runtime is unavailable. For all other coding tasks, start the routed runtime first. Full usage is in `docs/agent-orchestration.md`.

## Runtime API

The runtime exposes:

- `GET /healthz`
- `GET /v1/models`
- `POST /v1/route`
- `POST /v1/chat/completions`
- `POST /v1/embeddings`

`/v1/chat/completions` and `/v1/embeddings` accept `model: "auto"` and will route automatically. If you set `route_only: true`, the runtime returns the routing decision without proxying upstream.

## Extension Points

- Add more specialist skills in `skills`.
- Add more backends by extending `multimodel_runtime/k8s.py` and `multimodel_runtime/service.py`.
- Extend `multimodel_agent/` if you want more agent workflows than code generation, repair, preview deployment, and validation.
- Replace heuristic task inference with a classifier or offline benchmark-driven policy.
- Feed live telemetry into `/v1/route` to penalize overloaded or degraded pods.
# multimodel-agent-runtime
# multimodel-agent-runtime
