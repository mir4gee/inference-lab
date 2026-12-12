#!/usr/bin/env bash
# Start vLLM on port 8100 in the background with tracing on. Settings are the ones that fit a 4 GB laptop GPU
# shared with the desktop: the default batch limits (1024 seqs / 8192 tokens) leave no room for the KV cache.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p ../logs
OTEL_SERVICE_NAME=vllm-laptop nohup ../.venv/bin/vllm serve "${MODEL:-Qwen/Qwen2.5-0.5B-Instruct}" \
  --port 8100 \
  --gpu-memory-utilization 0.8 \
  --max-model-len 2048 \
  --max-num-seqs 64 \
  --max-num-batched-tokens 2048 \
  --otlp-traces-endpoint http://localhost:4317 \
  --collect-detailed-traces all > ../logs/vllm-8100.log 2>&1 &
echo "vllm starting (pid $!), log: logs/vllm-8100.log"
until curl -sf localhost:8100/health >/dev/null; do
  if grep -q "Engine core initialization failed" ../logs/vllm-8100.log; then echo "vllm failed to start, see logs/vllm-8100.log"; exit 1; fi
  sleep 3
done
echo "vllm healthy on :8100"
