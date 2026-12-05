# Agent Orchestration

This document covers the higher-level coding workflow that sits on top of `multimodel_runtime`.

## What Lives Where

- `multimodel_runtime/` is the routing and serving layer. It validates fleet configs, renders Kubernetes manifests, serves `/v1/route` and `/v1/chat/completions`, and proxies to the selected open model.
- `multimodel_agent/` is the coding-task workflow layer. It asks the routed runtime to generate code, writes a job workspace, runs build and test commands, repairs failed workspaces, and optionally deploys a preview into Minikube.

That split is intentional. The runtime stays reusable for any routed model-serving use case, while the agent module owns longer task execution loops.

## End-to-End Flow

When you run:

```bash
./.venv/bin/python -m multimodel_agent run ...
```

the agent does this:

1. Routes the prompt through `Router` to choose the best skill and specialist model.
2. Calls the routed runtime at `--runtime-url` and asks it to return one strict JSON workspace bundle.
3. Writes the generated files into a fresh workspace under `--workspace-root`.
4. Writes `job.json` with routing, command, and validation metadata.
5. Runs generated build and test commands if they exist and the step is enabled.
6. If a build or test step fails, asks the runtime to regenerate the workspace and retries up to `--max-repair-attempts`.
7. If the bundle includes a local validation command and no preview deployment is used, runs that command inside the generated workspace.
8. If the bundle includes a Dockerfile and deployment metadata, optionally:
   builds a Docker image
   loads it into Minikube
   applies `deploy/preview.yaml`
   waits for rollout
   port-forwards the service
   validates the HTTP endpoint

## Supported Task Shapes

The agent is not limited to websites. The routed model can generate workspaces for:

- libraries and SDK helpers
- CLI tools
- scripts and batch jobs
- APIs and HTTP services
- background workers
- data-processing utilities
- small multi-file applications

Preview deployment only runs for bundles that are explicitly deployable. That means the generated JSON must include:

- a Dockerfile path that exists in the generated file set
- a container port
- optional service port and validation path

If the task is not a service, the job can still complete as a generated, built, tested, or validated workspace through a local validation command returned by the routed model.

## Bring Up the Runtime First

For generic coding tasks, the agent needs a live routed runtime.

Create the environment:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e '.[dev]'
```

Bring up the dual CPU Minikube profile:

```bash
minikube start --driver=docker --cpus=2 --memory=5500 --disk-size=20g
docker build -t multimodel-agent-runtime:local .
minikube image load multimodel-agent-runtime:local
./.venv/bin/python -m multimodel_runtime render-k8s \
  --config config/minikube.cpu-dual.yaml \
  --output deploy/minikube-cpu-dual.yaml
kubectl apply -f deploy/minikube-cpu-dual.yaml
./.venv/bin/python -m multimodel_runtime smoke-test \
  --config config/minikube.cpu-dual.yaml
```

Expose the routed runtime locally:

```bash
kubectl port-forward service/router-runtime -n minikube-open-models-dual 9001:9000
```

Keep that port-forward running while you execute agent jobs.

## Usage Examples

Generate a local coding workspace without deployment:

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Create a Python package that normalizes CSV headers and add pytest coverage." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs \
  --skip-deploy
```

Generate a deployable API service and validate it in Minikube:

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Build a small FastAPI inventory service with /health and /items and package it for preview validation." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs
```

Run with more repair attempts for harder tasks:

```bash
./.venv/bin/python -m multimodel_agent run \
  --config config/minikube.cpu-dual.yaml \
  --prompt "Create a CLI that parses nginx logs and prints the top failing endpoints, with tests." \
  --runtime-url http://127.0.0.1:9001 \
  --workspace-root generated-jobs \
  --skip-deploy \
  --max-repair-attempts 2
```

## Workspace Output

Each job creates a fresh directory under `generated-jobs/` such as:

```text
generated-jobs/
  create-a-python-package-that-normaliz-20260420101500/
    job.json
    <generated files>
    deploy/
      preview.yaml
```

The agent reserves `job.json` and `deploy/preview.yaml` for its own metadata. Model output cannot overwrite those paths.

## Fallback Behavior

There is one deterministic fallback: prompts that clearly ask for a website or HTTP-server-style preview can still produce a small Python static-site workspace if the routed runtime is unavailable or returns invalid JSON.

All other coding tasks require a live runtime. If you see an error saying runtime generation is required, start the routed runtime and retry.

## Operational Notes

- Use `./.venv/bin/python -m multimodel_agent ...` if the `multimodel-agent` console script is missing. Re-run `./.venv/bin/python -m pip install -e '.[dev]'` to refresh entry points.
- Preview deployment and HTTP validation require `docker`, `minikube`, and `kubectl` on `PATH`.
- The job workspace is agent-owned. On each repair attempt the agent rewrites the workspace so stale files from earlier attempts do not leak into later builds.
- Validation supports both HTTP preview checks and local workspace validation commands.

## Cleanup

Delete generated preview apps:

```bash
kubectl delete namespace generated-previews --ignore-not-found
```

Stop the local cluster:

```bash
minikube stop
```
