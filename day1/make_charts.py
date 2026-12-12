"""Charts and the results table from results/*. Needs matplotlib.

  python make_charts.py [results_dir]     # writes hero.png, time_breakdown.png, down_drill.png, summary.md

Inputs (written by fault_run.py and down_drill.py): {flood,trickle}-{1,2}-{summary.json,timeseries.csv}, down-{1,2}-summary.json
"""
import csv
import json
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

R = sys.argv[1] if len(sys.argv) > 1 else "results"
BG, FG, GRID = "#0d1117", "#e6edf3", "#30363d"
ORANGE, BLUE, RED, GREY, GREEN, PURPLE = "#f0883e", "#58a6ff", "#f85149", "#8b949e", "#3fb950", "#bc8cff"
plt.rcParams.update({"figure.facecolor": BG, "axes.facecolor": BG, "savefig.facecolor": BG, "text.color": FG,
                     "axes.labelcolor": FG, "xtick.color": FG, "ytick.color": FG, "axes.edgecolor": GRID,
                     "font.family": "DejaVu Sans", "font.size": 15, "axes.titlesize": 17})
SUB = "RTX 3050 laptop GPU (4 GB)  ·  Qwen2.5-0.5B  ·  vLLM 0.35  ·  laptop numbers, 2 runs each"
ALERT_OF = {"flood": ("VllmTTFTp95High", "alert_ttft_firing"), "trickle": ("VllmCostPerTokenSpike", "alert_cost_firing")}


def load(sc, i):
    s = json.load(open(f"{R}/{sc}-{i}-summary.json"))
    rows = list(csv.DictReader(open(f"{R}/{sc}-{i}-timeseries.csv")))
    w = s["windows_epoch"]
    t0, fs, fe = w["baseline"][0], w[sc][0], w[sc][1]
    cols = {k: np.array([float(r[k]) if r[k] != "" else np.nan for r in rows]) for k in rows[0]}
    cols["t"] = cols["t_rel_s"] - (fs - t0)
    return s, cols, fe - fs


def style(ax):
    ax.grid(True, color=GRID, lw=0.7)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)


def hero():
    fig, axes = plt.subplots(2, 2, figsize=(16, 9), sharex=True)
    fig.suptitle("Same GPU, two faults, two different alarms", fontsize=30, fontweight="bold", x=0.05, ha="left", y=0.975)
    fig.text(0.05, 0.895, SUB, fontsize=14, color=GREY, ha="left")
    spec = [("ttft_p95_s", "p95 time to first token (s)", 0.25, "alert at 0.25 s", ORANGE, (0.008, 3)),
            ("usd_per_1m_tokens", "\\$ per 1M tokens (placeholder \\$0.50/h)", 3, "alert at \\$3", BLUE, (0.005, 100))]
    titles = {"flood": "Fault 1: flood of ~1,840-token prompts", "trickle": "Fault 2: a trickle of tiny requests"}
    for c, sc in enumerate(("flood", "trickle")):
        axes[0, c].set_title(titles[sc], loc="left", pad=10)
        runs = [load(sc, i) for i in (1, 2)]
        for r, (col, ylabel, thr, thr_label, color, ylim) in enumerate(spec):
            ax = axes[r, c]
            style(ax)
            ax.set_yscale("log")
            ax.set_ylim(*ylim)
            ax.set_xlim(-120, 420)
            ax.axvspan(0, runs[0][2], color=GREY, alpha=0.12, lw=0)
            for k, (s, d, dur) in enumerate(runs):
                ax.plot(d["t"], d[col], color=color, lw=2.6 if k == 0 else 1.6, ls="-" if k == 0 else "--",
                        alpha=1 if k == 0 else 0.75, label=f"run {k + 1}")
                flag = d[ALERT_OF[sc][1]] == 1 if r == (0 if sc == "flood" else 1) else None
                if flag is not None:
                    ax.fill_between(d["t"], 0, 1, where=flag, color=RED, alpha=0.22, lw=0, transform=ax.get_xaxis_transform())
            ax.axhline(thr, color=RED, ls=":", lw=2)
            ax.text(415, thr * 1.12, thr_label, color=RED, ha="right", va="bottom", fontsize=13)
            if c == 0:
                ax.set_ylabel(ylabel, fontsize=13)
            fires_here = (r == 0 and sc == "flood") or (r == 1 and sc == "trickle")
            a = runs[0][0]["alerts"][ALERT_OF[sc][0]]
            if fires_here:
                secs = [x[0]["alerts"][ALERT_OF[sc][0]]["first_firing_s_after_fault_start"] for x in runs]
                if all(v is not None for v in secs):
                    ax.text(0.02, 0.93, "ALERT FIRED  +%s s after the fault began" % " / +".join(f"{v:.0f}" for v in secs),
                            transform=ax.transAxes, color=RED, fontsize=14, fontweight="bold", va="top")
                else:
                    ax.text(0.02, 0.93, "ALERT DID NOT FIRE in every run", transform=ax.transAxes, color=RED, fontsize=14, fontweight="bold", va="top")
            else:
                quiet = all(x[0]["alerts"][ALERT_OF[sc][0] if False else ("VllmTTFTp95High" if r == 0 else "VllmCostPerTokenSpike")]["first_firing_s_after_fault_start"] is None for x in runs)
                ax.text(0.02, 0.93, "alert stayed silent" if quiet else "alert fired (unexpected)", transform=ax.transAxes,
                        color=GREEN if quiet else RED, fontsize=14, fontweight="bold", va="top")
    for ax in axes[1]:
        ax.set_xlabel("seconds since the fault started  (shaded = fault running)")
    axes[0, 0].legend(loc="lower left", frameon=False, fontsize=12, ncols=2)
    fig.tight_layout(rect=(0.02, 0, 1, 0.9))
    fig.savefig(f"{R}/hero.png", dpi=100)
    plt.close(fig)


def breakdown():
    keys = ("queue_s", "prefill_s", "decode_s")
    res = {}
    for ph in ("baseline", "flood"):
        vals = {k: np.mean([json.load(open(f"{R}/flood-{i}-summary.json"))["jaeger_per_phase"][ph][k]["p50"] for i in (1, 2)]) for k in keys + ("e2e_s",)}
        vals["other"] = max(vals["e2e_s"] - sum(vals[k] for k in keys), 0)
        res[ph] = vals
    fig, ax = plt.subplots(figsize=(16, 6))
    style(ax)
    ax.grid(False)
    cols = {"queue_s": (PURPLE, "waiting in queue"), "prefill_s": (ORANGE, "prefill (reading the prompt)"),
            "decode_s": (BLUE, "decode (writing the answer)"), "other": (GREY, "other (e2e minus the three)")}
    labels = {"baseline": "quiet traffic\n(40-token prompts, 32 tokens out)", "flood": "flood\n(1,840-token prompts, 8 tokens out)"}
    for y, ph in enumerate(("flood", "baseline")):
        left = 0
        for k in ("queue_s", "prefill_s", "decode_s", "other"):
            v = res[ph][k]
            ax.barh(y, v, left=left, color=cols[k][0], height=0.55, label=cols[k][1] if y == 0 else None)
            if v > 0.1 and k != "other":
                ax.text(left + v / 2, y, f"{v * 1000:.0f} ms", ha="center", va="center", color="#0d1117", fontsize=15 if v > 0.2 else 11, fontweight="bold")
            left += v
        ax.text(left + 0.02, y, f"{res[ph]['e2e_s'] * 1000:.0f} ms total", va="center", fontsize=16, fontweight="bold")
    ax.set_yticks([0, 1], [labels["flood"], labels["baseline"]])
    ax.set_xlim(0, 2.2)
    ax.set_xlabel("seconds (median of Jaeger spans, mean of 2 runs; segments are medians so they do not add exactly)")
    fig.suptitle("Where one request's time goes (median)", fontsize=26, fontweight="bold", x=0.02, ha="left", y=0.975)
    fig.text(0.02, 0.885, SUB, fontsize=13, color=GREY)
    fl = res["flood"]
    fig.text(0.02, 0.825, f"In the flood, waiting in the queue is only {fl['queue_s'] * 1000:.0f} ms of {fl['e2e_s'] * 1000:.0f} ms. Most is decode and prefill.", fontsize=17, color=FG)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), frameon=False, fontsize=13, ncols=4)
    fig.tight_layout(rect=(0, 0, 1, 0.8))
    fig.savefig(f"{R}/time_breakdown.png", dpi=100)
    plt.close(fig)


def drill():
    runs = [json.load(open(f"{R}/down-{i}-summary.json")) for i in (1, 2)]
    steps = [("s_after_kill_health_endpoint_refuses", "server dies"), ("s_after_kill_alert_pending", "alert pending"),
             ("s_after_kill_alert_firing", "alert FIRING"), ("s_after_kill_webhook_FIRING", "webhook gets it")]
    fig, ax = plt.subplots(figsize=(16, 5))
    style(ax)
    for y, s in enumerate(runs):
        xs = [s[k] for k, _ in steps]
        ax.plot([0] + [x for x in xs if x is not None], [y] * (1 + len([x for x in xs if x is not None])), color=GREY, lw=2)
        for (k, lab), x in zip(steps, xs):
            if x is not None:
                ax.scatter(x, y, s=170, color=RED if "FIRING" in lab or "webhook" in lab else BLUE, zorder=3)
                ax.text(x, y + 0.2, f"{x:.0f}s", ha="center", fontsize=13)
        ax.scatter(0, y, s=170, color=ORANGE, zorder=3)
    ax.set_yticks([0, 1], ["run 1", "run 2"])
    ax.set_ylim(-0.6, 1.7)
    det = [s[k] for s in runs for k, _ in steps if s[k] is not None]
    ax.set_xlim(-3, max(det) * 1.12)
    ax.set_xlabel("seconds after I killed vLLM    (orange = kill, blue = waiting, red = alert fired / delivered)")
    fw = [s["s_after_kill_webhook_FIRING"] for s in runs]
    fig.suptitle("Kill the server: VllmDown reached the webhook after " + " s and ".join(f"{v:.0f}" for v in fw if v is not None) + " s", fontsize=24, fontweight="bold", x=0.02, ha="left", y=0.975)
    fig.text(0.02, 0.85, SUB.replace("2 runs each", "2 drills"), fontsize=13, color=GREY)
    fig.tight_layout(rect=(0, 0, 1, 0.82))
    fig.savefig(f"{R}/down_drill.png", dpi=100)
    plt.close(fig)


def table():
    f = lambda v, n=1: "never" if v is None else (f"{v:.{n}f}" if isinstance(v, (int, float)) else str(v))
    out = ["# Results (laptop numbers: RTX 3050 4 GB, Qwen2.5-0.5B, vLLM 0.35)", "",
           "Generated by `make_charts.py` from the files in this folder. Two runs of each fault; spread = |run 1 - run 2|.", ""]
    for sc, title in (("flood", "Fault 1: flood of ~1,840-token prompts (12 workers, 8 output tokens)"),
                      ("trickle", "Fault 2: trickle (1 worker, one short request every ~3.7 s)")):
        s1, s2 = (json.load(open(f"{R}/{sc}-{i}-summary.json")) for i in (1, 2))
        rows = []

        def add(label, a, b, n=1):
            sp = "" if not all(isinstance(x, (int, float)) for x in (a, b)) else f"{abs(a - b):.{n}f}"
            rows.append(f"| {label} | {f(a, n)} | {f(b, n)} | {sp} |")

        out += [f"## {title}", "", "| | run 1 | run 2 | spread |", "|---|---|---|---|"]
        for al in ("VllmTTFTp95High", "VllmCostPerTokenSpike"):
            a1, a2 = s1["alerts"][al], s2["alerts"][al]
            add(f"{al}: fired during baseline?", str(a1["fired_in_baseline"]), str(a2["fired_in_baseline"]))
            add(f"{al}: first firing, s after fault start (5 s resolution)", a1["first_firing_s_after_fault_start"], a2["first_firing_s_after_fault_start"])
            add(f"{al}: webhook FIRING, s after fault start", a1["webhook_FIRING_s_after_fault_start"], a2["webhook_FIRING_s_after_fault_start"])
            d1, d2 = s1["fault_duration_s"], s2["fault_duration_s"]
            r1, r2 = a1["webhook_RESOLVED_s_after_fault_start"], a2["webhook_RESOLVED_s_after_fault_start"]
            add(f"{al}: webhook RESOLVED, s after fault end", None if r1 is None else r1 - d1, None if r2 is None else r2 - d2)
        for ph in ("baseline", sc, "recovery"):
            p1, p2 = s1["phases"][ph], s2["phases"][ph]
            add(f"[{ph}] requests (errors)", f"{p1['requests']} ({p1['errors']})", f"{p2['requests']} ({p2['errors']})")
            add(f"[{ph}] Jaeger TTFT p50, ms", 1000 * s1["jaeger_per_phase"][ph]["ttft_s"]["p50"], 1000 * s2["jaeger_per_phase"][ph]["ttft_s"]["p50"], 0)
            add(f"[{ph}] Jaeger prefill p50, ms", 1000 * s1["jaeger_per_phase"][ph]["prefill_s"]["p50"], 1000 * s2["jaeger_per_phase"][ph]["prefill_s"]["p50"], 0)
            add(f"[{ph}] Jaeger decode p50, ms", 1000 * s1["jaeger_per_phase"][ph]["decode_s"]["p50"], 1000 * s2["jaeger_per_phase"][ph]["decode_s"]["p50"], 0)
            add(f"[{ph}] Jaeger queue p50, ms", 1000 * s1["jaeger_per_phase"][ph]["queue_s"]["p50"], 1000 * s2["jaeger_per_phase"][ph]["queue_s"]["p50"], 2)
            add(f"[{ph}] steady tokens/s processed (prompt+generated)", p1["steady_tokens_per_s_processed_median"], p2["steady_tokens_per_s_processed_median"], 0)
            add(f"[{ph}] steady $ per 1M tokens (placeholder $0.50/h)", p1["steady_usd_per_1m_tokens_median"], p2["steady_usd_per_1m_tokens_median"], 3)
        out += rows + [""]
    out += ["## Kill drill (VllmDown)", "", "| | run 1 | run 2 | spread |", "|---|---|---|---|"]
    d = [json.load(open(f"{R}/down-{i}-summary.json")) for i in (1, 2)]
    for k, lab in (("s_after_kill_health_endpoint_refuses", "health endpoint refuses, s after kill"), ("s_after_kill_alert_pending", "alert pending, s after kill"),
                   ("s_after_kill_alert_firing", "alert firing, s after kill"), ("s_after_kill_webhook_FIRING", "webhook FIRING, s after kill"),
                   ("restart_to_healthy_s", "restart to healthy, s"), ("s_after_restart_healthy_alert_inactive", "alert inactive, s after healthy"),
                   ("s_after_kill_webhook_RESOLVED", "webhook RESOLVED, s after kill")):
        a, b = d[0][k], d[1][k]
        out.append(f"| {lab} | {f(a)} | {f(b)} | {'' if None in (a, b) else f'{abs(a - b):.1f}'} |")
    open(f"{R}/summary.md", "w").write("\n".join(out) + "\n")


hero()
breakdown()
drill()
table()
print("wrote hero.png, time_breakdown.png, down_drill.png, summary.md in", R)
