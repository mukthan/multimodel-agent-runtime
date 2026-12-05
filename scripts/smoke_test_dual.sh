#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

python3 -m multimodel_runtime smoke-test \
  --config config/minikube.cpu-dual.yaml \
  "$@"

