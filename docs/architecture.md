# Architecture

## Goal

Run a small fleet of specialized open-source models behind one routing runtime so an agent can choose the cheapest model that is still good enough for a given task.

## Control Plane

`fleet.example.yaml` is the contract between planning and deployment:

- `skills` describe expert task classes such as code generation, math, or retrieval.
- `models` describe the backends, capabilities, sizing, latency expectations, and Kubernetes settings for each model pod.
- `fleet.routing` defines the scoring weights used by the runtime.
- `fleet.runtime` defines how the router itself is deployed inside the cluster.

## Request Flow

1. A client sends a request to the runtime with `model: "auto"` or directly to `/v1/route`.
2. The runtime infers the likely skill from task type, keywords, optional hints, and prompt shape.
3. Candidate models are filtered by mode and context window.
4. Each candidate receives a weighted score across specialization, capability fit, latency fit, context fit, efficiency, and health.
5. The runtime returns the decision or proxies the request to the selected model service.

## Kubernetes Layout

The renderer produces:

- One `Namespace`
- One router `ConfigMap`
- One router `Deployment` and `Service`
- One `Deployment` and `Service` per model
- Optional `HorizontalPodAutoscaler` objects when min and max replicas differ

The current renderer supports:

- `llama_cpp` pods for quantized GGUF chat models
- `tei` pods for embeddings and reranking-style services

## Design Tradeoffs

- Routing is heuristic-first rather than benchmark-trained so it is easy to inspect and change.
- The runtime assumes OpenAI-compatible chat and embedding APIs because that keeps client integration simple.
- Model deployment is intentionally config-driven so the cluster can evolve without code changes.

## Next Steps

- Add offline evaluation traces to calibrate routing weights with real workloads.
- Feed live Prometheus or queue metrics into the router instead of per-request telemetry.
- Add support for more backends such as vLLM or SGLang for larger GPU pools.
- Add a benchmark harness that verifies skill-to-model mappings before rollout.

