"""Kill-the-server drill: how fast does VllmDown fire, reach the webhook, and clear after a restart?

  python down_drill.py --run-id 1        # kills vLLM (SIGINT), waits for the alert, restarts it with serve.sh

Writes <out>/down-<id>-summary.json. Times are seconds after the kill. Laptop numbers.
"""
import argparse
import datetime
import json
import re
import subprocess
import time
import urllib.request

PROM = "http://localhost:9090"


def get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def healthy():
    try:
        urllib.request.urlopen("http://localhost:8100/health", timeout=2)
        return True
    except Exception:
        return False


def alert_state(name):
    for a in get(f"{PROM}/api/v1/alerts")["data"]["alerts"]:
        if a["labels"]["alertname"] == name:
            return a["state"]
    return "inactive"


def listener_pid(port=8100):
    out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
    m = re.search(r"pid=(\d+)", out)
    return int(m.group(1)) if m else None


def webhook_time(path, since, status, name):
    today = datetime.date.today()
    for line in open(path):
        m = re.match(rf"^(\d\d):(\d\d):(\d\d) {status}\s+{name}", line)
        if m:
            h, mi, s = map(int, m.groups())
            t = datetime.datetime.combine(today, datetime.time(h, mi, s)).timestamp()
            if t >= since - 1:
                return t
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="1")
    ap.add_argument("--out", default="results")
    ap.add_argument("--webhook-log", default="../logs/webhook.log")
    a = ap.parse_args()
    name = "VllmDown"

    assert healthy(), "vLLM is not healthy; start it with ./serve.sh first"
    while get(f"{PROM}/api/v1/alerts")["data"]["alerts"]:  # clean start
        time.sleep(5)
    pid = listener_pid()
    assert pid, "could not find the process listening on :8100"
    t0 = time.time()
    subprocess.run(["kill", "-INT", str(pid)], check=True)
    print(f"killed pid {pid}", flush=True)

    seen = {}
    while time.time() - t0 < 240 and "firing" not in seen:
        st = alert_state(name)
        if st != "inactive":
            seen.setdefault(st, round(time.time() - t0, 1))
        if "up0" not in seen and not healthy():
            seen["up0"] = round(time.time() - t0, 1)  # health endpoint refuses
        time.sleep(1)
    time.sleep(8)  # let Alertmanager group_wait (5 s) pass and the webhook land
    t_restart = time.time()
    subprocess.run(["./serve.sh"], check=True, stdout=subprocess.DEVNULL)
    t_healthy = time.time()
    while time.time() - t0 < 600 and alert_state(name) != "inactive":
        time.sleep(1)
    t_clear = time.time()
    time.sleep(35)  # Alertmanager group_interval is 30 s
    wf = webhook_time(a.webhook_log, t0, "FIRING", name)
    wr = webhook_time(a.webhook_log, t0, "RESOLVED", name)
    s = {"run_id": a.run_id, "hardware": "laptop RTX 3050 4GB, Qwen2.5-0.5B",
         "s_after_kill_health_endpoint_refuses": seen.get("up0"),
         "s_after_kill_alert_pending": seen.get("pending"),
         "s_after_kill_alert_firing": seen.get("firing"),
         "s_after_kill_webhook_FIRING": round(wf - t0, 1) if wf else None,
         "restart_to_healthy_s": round(t_healthy - t_restart, 1),
         "s_after_restart_healthy_alert_inactive": round(t_clear - t_healthy, 1),
         "s_after_kill_webhook_RESOLVED": round(wr - t0, 1) if wr else None}
    json.dump(s, open(f"{a.out}/down-{a.run_id}-summary.json", "w"), indent=2)
    print(json.dumps(s, indent=2))


main()
