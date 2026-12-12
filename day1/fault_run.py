"""Fault runs for the observability spine (laptop). Stdlib only.

Each run is baseline -> fault -> recovery, then it reads back what Prometheus, Jaeger and the
webhook saw. Two faults:

  flood    12 workers send ~1,840-token prompts back to back (prefill-heavy; users wait, GPU is busy)
  trickle  1 worker sends one short request every ~3.7 s (GPU is paid for but idle)

  python fault_run.py --smoke                      # 1 short + 1 long request, prints token counts
  python fault_run.py --scenario flood   --run-id 1
  python fault_run.py --scenario trickle --run-id 1

Writes <out>/<scenario>-<id>-{requests.csv,summary.json,timeseries.csv}.
Every number is a LAPTOP number (RTX 3050 4 GB, Qwen2.5-0.5B, one GPU job at a time).
"""
import argparse
import csv
import datetime
import json
import math
import random
import re
import statistics
import threading
import time
import urllib.parse
import urllib.request

VLLM, PROM, JAEGER = "http://localhost:8100", "http://localhost:9090", "http://localhost:16686"
MODEL, SERVICE = "Qwen/Qwen2.5-0.5B-Instruct", "vllm-laptop"
SYL = ["ka", "to", "mi", "ren", "lo", "vas", "qui", "dor", "nel", "pha", "zu", "bex", "tar", "ish", "om", "ul"]
ALERTS = {"ttft": "VllmTTFTp95High", "cost": "VllmCostPerTokenSpike"}
SERIES = {  # name -> PromQL, sampled every 5 s for the charts
    "ttft_p95_s": "histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[1m])))",
    "requests_running": "sum(vllm:num_requests_running)",
    "requests_waiting": "sum(vllm:num_requests_waiting)",
    "kv_cache_usage": "max(vllm:kv_cache_usage_perc)",
    "prompt_tok_s": "sum(rate(vllm:prompt_tokens_total[1m]))",
    "gen_tok_s": "sum(rate(vllm:generation_tokens_total[1m]))",
    "usd_per_1m_tokens": "lab:usd_per_million_tokens",
    "alert_ttft_firing": f'max(ALERTS{{alertname="{ALERTS["ttft"]}",alertstate="firing"}}) or vector(0)',
    "alert_cost_firing": f'max(ALERTS{{alertname="{ALERTS["cost"]}",alertstate="firing"}}) or vector(0)',
}
SCENARIOS = {"flood": dict(workers=12, pace=0.0, kind="long"), "trickle": dict(workers=1, pace=3.5, kind="short")}


def http_json(url, body=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def chat(content, max_tokens):
    return http_json(VLLM + "/v1/chat/completions", {
        "model": MODEL, "max_tokens": max_tokens, "temperature": 0,
        "messages": [{"role": "user", "content": content}]})


def gibberish(rng, words):
    return " ".join("".join(rng.choice(SYL) for _ in range(rng.randint(1, 3))) for _ in range(words))


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None


def calibrate(target_tokens):
    """Words per prompt so that usage.prompt_tokens is about target_tokens (measured, not guessed)."""
    probe = 600
    used = chat(gibberish(random.Random(0), probe), 1)["usage"]["prompt_tokens"]
    return int(target_tokens * probe / used)


def prom_now(expr):
    q = urllib.parse.urlencode({"query": expr})
    r = http_json(f"{PROM}/api/v1/query?{q}")["data"]["result"]
    return float(r[0]["value"][1]) if r else None


def wait_quiet(max_wait=300):
    """Start only from a clean state: no alert firing/pending and no request in the last minute."""
    t0 = time.time()
    while time.time() - t0 < max_wait:
        alerts = http_json(f"{PROM}/api/v1/alerts")["data"]["alerts"]
        rate = prom_now("sum(rate(vllm:time_to_first_token_seconds_count[1m]))")
        if not alerts and rate == 0:
            return round(time.time() - t0)
        time.sleep(5)
    raise SystemExit("system never went quiet (alert still active or traffic still flowing)")


def worker(phase, stop_at, make_body, rows, lock, pace):
    while time.time() < stop_at:
        t0, status, pt, ct = time.time(), 200, None, None
        try:
            u = http_json(VLLM + "/v1/chat/completions", make_body(), timeout=180)["usage"]
            pt, ct = u["prompt_tokens"], u["completion_tokens"]
        except Exception as e:  # keep going; errors are data
            status = getattr(e, "code", -1)
        with lock:
            rows.append((phase, t0, time.time() - t0, status, pt, ct))
        if pace:
            time.sleep(pace)


def run_phase(name, conc, seconds, make_body, rows, pace):
    lock, stop_at = threading.Lock(), time.time() + seconds
    start = time.time()
    ts = [threading.Thread(target=worker, args=(name, stop_at, make_body, rows, lock, pace)) for _ in range(conc)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    print(f"  phase {name:9} {conc:2} workers {time.time() - start:5.0f}s", flush=True)
    return start, time.time()


def prom_range(expr, start, end, step=5):
    q = urllib.parse.urlencode({"query": expr, "start": start, "end": end, "step": step})
    res = http_json(f"{PROM}/api/v1/query_range?{q}")["data"]["result"]
    return [(float(t), float(v)) for t, v in (res[0]["values"] if res else [])]


def finite(series, lo, hi):
    return [v for t, v in series if lo <= t <= hi and math.isfinite(v)]


def jaeger_phase_stats(start, end, windows):
    q = urllib.parse.urlencode({"service": SERVICE, "start": int((start - 5) * 1e6), "end": int((end + 5) * 1e6), "limit": 5000})
    keys = {"queue_s": "time_in_queue", "prefill_s": "time_in_model_prefill", "decode_s": "time_in_model_decode",
            "ttft_s": "time_to_first_token", "e2e_s": "e2e"}
    out = {ph: {"n": 0, **{k: [] for k in keys}} for ph in windows}
    for tr in http_json(f"{JAEGER}/api/traces?{q}")["data"]:
        for sp in tr["spans"]:
            t = sp["startTime"] / 1e6
            tags = {k["key"]: k["value"] for k in sp["tags"]}
            for ph, w in windows.items():
                if w[0] <= t <= w[1] and "gen_ai.latency.e2e" in tags:
                    out[ph]["n"] += 1
                    for k, name in keys.items():
                        out[ph][k].append(tags[f"gen_ai.latency.{name}"])
    return {ph: {"n": o["n"], **{k: {"p50": pct(o[k], .5), "p95": pct(o[k], .95)} for k in keys}} for ph, o in out.items()}


def webhook_events(since, path):
    ev, today = [], datetime.date.today()
    try:
        for line in open(path):
            m = re.match(r"^(\d\d):(\d\d):(\d\d) (FIRING|RESOLVED)\s+(\w+)", line)
            if m:
                h, mi, s = map(int, m.groups()[:3])
                t = datetime.datetime.combine(today, datetime.time(h, mi, s)).timestamp()
                if t >= since - 5:
                    ev.append((t, m.group(4), m.group(5)))
    except FileNotFoundError:
        pass
    return ev


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--scenario", choices=SCENARIOS, default="flood")
    ap.add_argument("--run-id", default="1")
    ap.add_argument("--baseline-s", type=int, default=120)
    ap.add_argument("--fault-s", type=int, default=270)
    ap.add_argument("--recovery-s", type=int, default=150)
    ap.add_argument("--target-prompt-tokens", type=int, default=1800)
    ap.add_argument("--out", default="results")
    ap.add_argument("--webhook-log", default="../logs/webhook.log")
    ap.add_argument("--no-wait", action="store_true", help="skip the clean-start wait (smoke tests only)")
    a = ap.parse_args()
    sc = SCENARIOS[a.scenario]

    words = calibrate(a.target_prompt_tokens)
    ctr, lk = [0], threading.Lock()

    def uniq():
        with lk:
            ctr[0] += 1
            return ctr[0]

    short = lambda: {"model": MODEL, "max_tokens": 32, "temperature": 0.7,
                     "messages": [{"role": "user", "content": f"Give one fun fact about the number {uniq()}."}]}
    long_ = lambda: {"model": MODEL, "max_tokens": 8, "temperature": 0,
                     "messages": [{"role": "user", "content": gibberish(random.Random(uniq() + 10_000), words) + "\nSummarise in 5 words."}]}

    if a.smoke:
        for nm, mk in (("short", short), ("long", long_)):
            t0 = time.time()
            u = http_json(VLLM + "/v1/chat/completions", mk())["usage"]
            print(f"{nm:5} prompt_tokens={u['prompt_tokens']:5} completion_tokens={u['completion_tokens']:3} latency={time.time() - t0:.3f}s")
        print(f"words per long prompt: {words} (target {a.target_prompt_tokens} tokens, max_model_len 2048)")
        return

    waited = 0 if a.no_wait else wait_quiet()
    rows, t_start = [], time.time()
    print(f"{a.scenario} run {a.run_id} start {time.strftime('%H:%M:%S')}  words/prompt={words}  clean-start wait {waited}s", flush=True)
    mid = a.scenario
    win = {"baseline": run_phase("baseline", 2, a.baseline_s, short, rows, 0.5)}
    win[mid] = run_phase(mid, sc["workers"], a.fault_s, long_ if sc["kind"] == "long" else short, rows, sc["pace"])
    win["recovery"] = run_phase("recovery", 2, a.recovery_s, short, rows, 0.5)
    t_end = time.time()
    print("  waiting 25 s for the last scrape and alert evaluation", flush=True)
    time.sleep(25)

    pre = f"{a.out}/{a.scenario}-{a.run_id}"
    with open(f"{pre}-requests.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["phase", "start_epoch", "client_latency_s", "http_status", "prompt_tokens", "completion_tokens"])
        w.writerows(rows)

    ts = {k: prom_range(q, t_start - 10, t_end + 25) for k, q in SERIES.items()}
    times = sorted({t for s in ts.values() for t, _ in s})
    lookup = {k: dict(s) for k, s in ts.items()}
    with open(f"{pre}-timeseries.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_rel_s"] + list(SERIES))
        for t in times:
            w.writerow([round(t - t_start, 1)] + [(lookup[k].get(t) if math.isfinite(lookup[k].get(t, math.nan)) else "") for k in SERIES])

    ev = webhook_events(t_start, a.webhook_log)
    fs, fe = win[mid]
    summary = {"scenario": a.scenario, "run_id": a.run_id, "hardware": "laptop RTX 3050 4GB, Qwen2.5-0.5B",
               "words_per_long_prompt": words, "clean_start_wait_s": waited, "windows_epoch": win, "phases": {}}
    for ph, w in win.items():
        rs = [r for r in rows if r[0] == ph]
        ok = [r for r in rs if r[3] == 200]
        lo = w[0] + 60  # rate()[1m] needs a minute to reflect the phase, so 'steady' skips the first 60 s
        tok = [p + g for (_, p), (_, g) in zip(ts["prompt_tok_s"], ts["gen_tok_s"])]
        steady_tok = [v for (t, _), v in zip(ts["prompt_tok_s"], tok) if lo <= t <= w[1] and math.isfinite(v)]
        summary["phases"][ph] = {
            "requests": len(rs), "errors": len(rs) - len(ok),
            "client_latency_p50_s": pct([r[2] for r in ok], .5), "client_latency_p95_s": pct([r[2] for r in ok], .95),
            "prompt_tokens_median": statistics.median([r[4] for r in ok]) if ok else None,
            "prom_ttft_p95_max_s": max(finite(ts["ttft_p95_s"], w[0], w[1]), default=None),
            "steady_tokens_per_s_processed_median": statistics.median(steady_tok) if steady_tok else None,
            "steady_gen_tokens_per_s_median": statistics.median(finite(ts["gen_tok_s"], lo, w[1])) if finite(ts["gen_tok_s"], lo, w[1]) else None,
            "steady_usd_per_1m_tokens_median": statistics.median(finite(ts["usd_per_1m_tokens"], lo, w[1])) if finite(ts["usd_per_1m_tokens"], lo, w[1]) else None,
            "max_waiting": max(finite(ts["requests_waiting"], w[0], w[1]), default=None),
            "median_running": statistics.median(finite(ts["requests_running"], lo, w[1])) if finite(ts["requests_running"], lo, w[1]) else None,
            "max_kv_usage": max(finite(ts["kv_cache_usage"], w[0], w[1]), default=None)}
    summary["jaeger_per_phase"] = jaeger_phase_stats(t_start, t_end, win)
    summary["alerts"] = {}
    for key, name in ALERTS.items():
        fired = [t for t, v in ts[f"alert_{key}_firing"] if v == 1]
        evs = [(round(t - fs, 1), s) for t, s, n in ev if n == name]
        summary["alerts"][name] = {
            "fired_in_baseline": any(win["baseline"][0] <= t <= win["baseline"][1] for t in fired),
            "first_firing_s_after_fault_start": round(fired[0] - fs, 1) if fired else None,
            "last_firing_s_after_fault_end": round(fired[-1] - fe, 1) if fired else None,
            "webhook_FIRING_s_after_fault_start": next((t for t, s in evs if s == "FIRING"), None),
            "webhook_RESOLVED_s_after_fault_start": next((t for t, s in evs if s == "RESOLVED"), None)}
    summary["fault_duration_s"] = round(fe - fs, 1)
    with open(f"{pre}-summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps({"phases": summary["phases"], "alerts": summary["alerts"]}, indent=2))


main()
