# inference-lab

A set of small, measured inference-infrastructure projects. Each one is a slice you can reproduce on a single laptop GPU, with the raw numbers, the chart, and what broke along the way.

Every number in this repo is a **laptop number** (RTX 3050 Laptop, 4 GB, Qwen2.5-0.5B-Instruct) unless a project says otherwise. They show how the system behaves, not how fast a data-centre GPU is.

| Day | Project | Status |
|---|---|---|
| 1 | [Observability spine](day1/) — vLLM + Prometheus + OpenTelemetry + Jaeger + Alertmanager, tested with fault runs | done |

More projects will land here one slice at a time.
