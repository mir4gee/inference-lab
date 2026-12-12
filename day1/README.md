# Day 1: an observability spine for vLLM, broken on purpose

I put Prometheus, OpenTelemetry, Jaeger and Alertmanager around a vLLM server on a laptop GPU, then caused two faults and one outage to see whether the alerts would fire, and whether the traces would explain why.

![Same GPU, two faults, two different alarms](results/hero.png)

**All numbers here are laptop numbers**: RTX 3050 Laptop GPU (4 GB), Qwen2.5-0.5B-Instruct, vLLM 0.35.0. Every fault was run twice; the tables show both runs. They describe how the system behaves, not how fast a real serving GPU is.

## What I found

1. **The latency alert caught a flood, and the trace said where the time went.** Median time to first token went from 13 ms to 624 ms (run 2: 629 ms). Only 157 ms of the 1.73 s request was queueing. The rest was prefill (320 ms) and decode (1,098 ms for 8 tokens).
2. **Cost per token is really a utilisation metric.** During the flood the cost per million tokens dropped to $0.011 (baseline $0.69), because the GPU was busy, even though latency was terrible. It only went up, to $6.98, when traffic was a thin trickle and the GPU sat idle. A cost alert catches the trickle, not the flood, and the latency alert does the opposite. You need both.
3. **A dead server is found in about 35 s.** Kill vLLM, the health endpoint refuses at 1 s, `VllmDown` fires at 34 to 35 s (30 s of that is the `for:` hold I set on purpose), and the webhook gets it about 38 s after the kill.

![Where one request's time goes](results/time_breakdown.png)

## The setup

```mermaid
flowchart LR
  L[load generator] --> V[vLLM :8100]
  V -- /metrics --> P[Prometheus :9090]
  V -- OTLP spans --> C[OTel Collector :4317] --> J[Jaeger :16686]
  P -- alert rules --> A[Alertmanager :9093] --> W[webhook receiver :5001]
```

- vLLM exports one span per request, with queue, prefill, decode and time-to-first-token as attributes. In 0.35.0 there are no child spans, so Jaeger shows one bar per request and the timings sit in its tags.
- Prometheus scrapes `/metrics` every 5 s and evaluates the rules every 10 s.
- Alertmanager sends to a small local webhook that appends to a log, which is how the scripts measure when an alert actually arrived.

| Alert | Fires when | Why it is built that way |
|---|---|---|
| `VllmDown` | `up == 0` for 30 s | the plain one |
| `VllmTTFTp95High` | p95 TTFT over 1 min > 0.25 s, for 1 min, and traffic > 0.1 req/s | without the traffic guard, a handful of requests give a noisy p95 estimate (I saw 0.2 s in a quiet baseline when the real p95 was 21 ms) |
| `VllmCostPerTokenSpike` | cost > $3 per million tokens, for 2 min, while requests are arriving | uses a **placeholder** $0.50/hour GPU price, so only the shape of the curve means anything |

The rules are unit-tested with `promtool test rules` (10 cases). I checked the tests can fail: loosening the cost threshold or removing the traffic guard each broke the case that depends on it.

## The runs

Each fault run is 120 s baseline, 270 s fault, 150 s recovery, started only after the server has been quiet for a minute. Alert timings are at about 5 s resolution (the query step).

### Fault 1: a flood of ~1,840-token prompts (12 workers)

| | run 1 | run 2 |
|---|---|---|
| `VllmTTFTp95High` during baseline | silent | silent |
| first firing, s after flood start | 74.5 | 69.6 |
| webhook FIRING, s after flood start | 78.7 | 71.8 |
| webhook RESOLVED, s after flood end | 78.1 | 71.2 |
| TTFT p50 baseline → flood (Jaeger) | 13 → 624 ms | 17 → 629 ms |
| prefill p50 baseline → flood | 10 → 319 ms | 12 → 321 ms |
| decode p50 baseline → flood | 201 → 1,095 ms | 219 → 1,101 ms |
| queue p50 in flood | 157 ms | 158 ms |
| `VllmCostPerTokenSpike` | never fired | never fired |
| requests (errors) | 2,564 (0) | 2,553 (0) |

I expected a queue. There was some, but most of the slowdown was prefill and decode. My explanation is that with chunked prefill every decode step also carries a chunk of other requests' prompts, so the 8 output tokens each wait behind prefill work. I did not isolate that, so treat it as the likely cause.

### Fault 2: a trickle (one tiny request every ~3.7 s)

| | run 1 | run 2 |
|---|---|---|
| `VllmCostPerTokenSpike` first firing, s after fault start | 179.6 | 179.3 |
| webhook FIRING, s after fault start | 179.9 | 181.0 |
| cost during the trickle | $6.98 per 1M tokens | $6.98 |
| cost during baseline | $0.71 | $0.69 |
| `VllmTTFTp95High` | silent | silent |
| requests (errors) | 816 (0) | 820 (0) |

Latency is fine in a trickle (TTFT p50 14 to 15 ms). The cost is bad only because the GPU is mostly idle.

### Fault 3: kill the server (VllmDown)

| | run 1 | run 2 |
|---|---|---|
| health endpoint refuses, s after kill | 1.0 | 1.0 |
| alert pending | 4.0 | 5.0 |
| alert firing | 34.1 | 35.1 |
| webhook FIRING | 38.0 | 38.7 |
| restart to healthy, s | 48.1 | 78.2 |
| webhook RESOLVED, s after kill | 98.0 | 128.7 |

The detection time is steady. The restart time was not: 48 s in one run, 78 s in the other. I did not find out why.

![Kill drill timeline](results/down_drill.png)

## In Jaeger and Prometheus

One request from the flood. Every timing is a tag on a single span:

![Jaeger trace detail](docs/jaeger-trace-detail.png)

Flood-phase requests in the Jaeger search view, all between 1.7 and 1.96 s:

![Jaeger search during the flood](docs/jaeger-search-flood.png)

Prometheus over the whole session: p95 TTFT, cost per million tokens, and which alerts were firing (flood 1, flood 2, then the trickles):

![Prometheus graphs](docs/prometheus-graphs.png)

All the numbers in the tables are generated into [results/summary.md](results/summary.md) from the raw files in `results/` (per-request CSVs, 5 s time series, per-run JSON).

## What broke along the way

- **vLLM would not start.** With the default batch limits (1,024 sequences, 8,192 batched tokens) it reserved about 2 GB for activations and left no KV-cache blocks on a 4 GB card, so it died with "No available memory for the cache blocks" at both 0.7 and 0.8 GPU utilisation. `--max-num-seqs 64 --max-num-batched-tokens 2048` fixed it.
- **My first cost alert was useless.** I defined cost per generated token. In the flood the server generated 54 tokens/s against 89 in the quiet baseline, so the cost rose only a little (in my first development run about $2.5 against $1.6 per million, under the $5 threshold I had picked). The alert could not tell the flood from normal traffic and never fired. I changed it to cost per processed token (prompt plus generated) and added the second fault, the trickle, to prove the alert can fire.
- **A recording rule returned nothing.** It divided a labelled vector by an unlabelled one. `promtool test rules` caught it; adding `on()` fixed it.
- **Prometheus kept reading an old rules file.** Rewriting a single file that is bind-mounted into a container leaves the container with the old inode. `docker restart` fixes it and keeps the data; `docker compose up -d` recreates the container and wipes Prometheus history, because there is no volume.

## Limits

- One small model on one small GPU. The shape of the results should carry over; the numbers will not.
- The $0.50/hour price is a placeholder, not a real cost.
- Two runs per fault, so the spread is a rough idea, not a confidence interval.
- Jaeger stores spans in memory and Prometheus has no volume, so nothing survives a restart of the stack.
- vLLM 0.35.0 emits one span per request. If a later version adds child spans for queue, prefill and decode, the Jaeger view will look different.

## Reproduce

You need Docker, an NVIDIA GPU with about 4 GB free, and Python 3.12 with [uv](https://docs.astral.sh/uv/). Port 8100 must be free. Run everything from this folder.

```bash
uv venv ../.venv --python 3.12
uv pip install --python ../.venv/bin/python -r ../requirements.txt

make up            # Prometheus, Alertmanager, OTel Collector, Jaeger
make webhook       # local alert receiver, binds to the Docker bridge address 172.17.0.1:5001
make serve         # vLLM on :8100, waits until healthy (first run downloads the model)
make test-rules    # promtool unit tests, no GPU needed
make fault         # both faults, two runs each, about 45 minutes
make drill         # kill the server twice, measure time to alert
make chart         # results/*.png and results/summary.md
```

Do not run anything else on the GPU during `make fault`; it changes the numbers. `make down` stops the containers.

## Versions tested

Prometheus 3.17.0, Alertmanager 0.35.1, OpenTelemetry Collector (contrib) 0.167.0, Jaeger all-in-one (pinned by digest in `docker-compose.yml`), vLLM 0.35.0, torch 2.14.0+cu130, Python 3.12.7, OpenTelemetry Python 1.46.1, NVIDIA driver 595.84, Linux 7.0, Docker 29.4.2.

## Files

| | |
|---|---|
| `docker-compose.yml`, `prometheus.yml`, `otel-collector.yaml`, `alertmanager.yml` | the stack |
| `rules.yml`, `rules_test.yml` | alert and recording rules, and their tests |
| `serve.sh` | starts vLLM with the flags that work on 4 GB |
| `fault_run.py`, `down_drill.py` | the fault runs and the kill drill |
| `webhook_receiver.py` | logs every alert Alertmanager sends |
| `make_charts.py` | builds the charts and `results/summary.md` from `results/` |
