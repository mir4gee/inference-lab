# Observability spine: run from this folder. Needs Docker, an NVIDIA GPU, and ../.venv (see README, "Reproduce").
PY := ../.venv/bin/python -I

.PHONY: up down webhook serve test-rules fault drill chart all

up:            ## Prometheus, Alertmanager, OpenTelemetry Collector, Jaeger
	docker compose up -d

down:
	docker compose down

webhook:       ## local receiver that logs every alert Alertmanager sends (background)
	mkdir -p ../logs results
	nohup $(PY) webhook_receiver.py 172.17.0.1 5001 ../logs/webhook.log > ../logs/webhook-stdout.log 2>&1 &

serve:         ## vLLM on :8100 with tracing (waits until healthy)
	./serve.sh

test-rules:    ## unit-test the alert rules with synthetic data (no GPU needed)
	docker run --rm -v "$$PWD":/w --entrypoint promtool prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c test rules /w/rules_test.yml

fault:         ## two runs of each fault, ~45 min on a laptop. Do not run anything else on the GPU meanwhile.
	mkdir -p results
	for sc in flood trickle; do for id in 1 2; do $(PY) fault_run.py --scenario $$sc --run-id $$id || exit 1; done; done

drill:         ## kill vLLM twice, measure time to the VllmDown alert, restart
	mkdir -p results
	for id in 1 2; do $(PY) down_drill.py --run-id $$id || exit 1; done

chart:         ## results/*.png from results/*.csv|json (needs matplotlib in ../.venv)
	$(PY) make_charts.py

all: up webhook serve test-rules fault drill chart
