# Research Notes

## Infrastructure

- K3s is a lightweight Kubernetes distribution and is a strong fit when the model fleet is meant to run on small clusters or edge-style hardware.
- `llama.cpp` is a practical serving backend for quantized GGUF models because it exposes an HTTP server with OpenAI-compatible chat, embeddings, and health endpoints.
- Hugging Face Text Embeddings Inference is a dedicated serving stack for embedding and reranker models and publishes official CPU and accelerator-specific container images.

## Model Selection

The example fleet favors small specialists instead of one medium generalist:

- `HuggingFaceTB/SmolLM2-1.7B-Instruct` for general chat and summary work because the model family is explicitly positioned as lightweight enough for on-device execution.
- `Qwen/Qwen2.5-Coder-1.5B-Instruct` for code work because the series includes a small 1.5B instruct checkpoint and is purpose-built for code generation, reasoning, and fixing tasks.
- `Qwen/Qwen2.5-Math-1.5B-Instruct` for numeric and symbolic reasoning because it is a dedicated math-specialized variant of the Qwen line.
- `BAAI/bge-small-en-v1.5` for retrieval because it keeps the retrieval path separate from the generative path and lowers cost for semantic search workloads.

## Practical Deployment Notes

- The chat examples in this repository assume GGUF artifacts are prepared ahead of time and mounted into `/models`.
- The TEI example mounts `/data` for Hugging Face cache persistence.
- The router scores efficiency directly, so smaller models stay competitive for easy tasks even when larger specialists are available.

## Useful Sources

- K3s docs: https://docs.k3s.io/
- llama.cpp docs: https://github.com/ggml-org/llama.cpp
- llama.cpp Docker guide: https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md
- TEI docs: https://huggingface.co/docs/text-embeddings-inference
- SmolLM2 model card: https://huggingface.co/HuggingFaceTB/SmolLM2-1.7B-Instruct
- Qwen2.5-Coder model card: https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct
- Qwen2.5-Math model card: https://huggingface.co/Qwen/Qwen2.5-Math-1.5B-Instruct
- BGE Small model card: https://huggingface.co/BAAI/bge-small-en-v1.5
