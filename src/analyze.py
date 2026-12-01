"""Summarise a run directory into a CSV and charts.

    python -m src.analyze                  # latest run in data/runs/
    python -m src.analyze <run-name>

Writes data/runs/<name>/summary.csv, per_run.csv and charts/*.png.
"""
import csv
import json
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import config as C

# reference palette, first three categorical slots (validated all-pairs, light mode)
COLORS = {"h1": "#257de0", "h2": "#f47230", "h3": "#00b894"}
LABELS = {"h1": "HTTP/1.1", "h2": "HTTP/2", "h3": "HTTP/3"}
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
rng = np.random.default_rng(C.SEED)


def pct(xs, q):
    return float(np.percentile(xs, q)) if len(xs) else float("nan")


def run_metrics(row: dict, sizes: dict) -> dict:
    t = [x for x in row["timings"] if x["responseEnd"] is not None]
    lat = [x["responseEnd"] - x["startTime"] for x in t]
    small = [x["responseEnd"] - x["startTime"] for x in t if sizes.get(x["url"].split(":", 2)[-1].split("/", 1)[-1], 0) < C.SMALL_IMAGE_KB * 1024]
    queue = [x["requestStart"] - x["startTime"] for x in t if x["requestStart"] is not None]
    done = sorted(p["done"] for p in row["per"] if p.get("done") is not None)
    total_bytes = sum(p.get("bytes", 0) for p in row["per"])
    net = C.NETWORKS[row["network"]]
    return {
        "protocol": row["protocol"], "network": row["network"], "rep": row["rep"],
        "total_ms": row["totalMs"],
        "lat_p50_ms": pct(lat, 50), "lat_p95_ms": pct(lat, 95),
        "small_lat_p50_ms": pct(small, 50),
        "queue_p50_ms": pct(queue, 50), "queue_p95_ms": pct(queue, 95),
        "t50_ms": done[len(done) // 2] if done else None,
        "t90_ms": done[int(len(done) * 0.9)] if done else None,
        "throughput_mbit": total_bytes * 8 / 1000 / row["totalMs"] if row["totalMs"] else None,
        "link_utilization": (total_bytes * 8 / 1000 / row["totalMs"]) / net.down_mbit if row["totalMs"] else None,
        "longtask_ms": sum(lt["dur"] for lt in row["longtasks"]),
        "frame_blocked_ms": row["frameGaps"]["blockedMs"],
        "frame_max_gap_ms": row["frameGaps"]["max"],
        "latencies": lat,
    }


def boot_ci(xs, n=2000):
    xs = np.asarray(xs)
    meds = np.median(rng.choice(xs, (n, len(xs))), axis=1)
    return float(np.percentile(meds, 2.5)), float(np.percentile(meds, 97.5))


def style(ax, title):
    ax.set_title(title, color=TEXT, fontsize=11, loc="left")
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=TEXT2, labelsize=9)


def strip(rows, metric, ylabel, title, path, networks, protocols, scale=1 / 1000):
    fig, axes = plt.subplots(1, len(networks), figsize=(4 * len(networks), 3.6), squeeze=False)
    for ax, net in zip(axes[0], networks):
        for i, p in enumerate(protocols):
            ys = [r[metric] * scale for r in rows if r["network"] == net and r["protocol"] == p and r[metric] == r[metric]]
            if not ys:
                continue
            xs = i + rng.uniform(-0.12, 0.12, len(ys))
            ax.scatter(xs, ys, s=22, color=COLORS[p], alpha=0.55, linewidths=0)
            m = float(np.median(ys))
            ax.hlines(m, i - 0.28, i + 0.28, color=TEXT, linewidth=2)
            ax.annotate(f"{m:.2f}", (i + 0.3, m), va="center", fontsize=8, color=TEXT2)
        ax.set_xticks(range(len(protocols)), [LABELS[p] for p in protocols])
        ax.set_xlim(-0.5, len(protocols) - 0.3)
        ax.set_ylim(bottom=0)
        style(ax, net)
    axes[0][0].set_ylabel(ylabel, color=TEXT2)
    fig.suptitle(title + "  (dots: runs, bar: median)", x=0.01, ha="left", color=TEXT, fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def cdf(rows, path, networks, protocols):
    fig, axes = plt.subplots(1, len(networks), figsize=(4 * len(networks), 3.6), squeeze=False)
    for ax, net in zip(axes[0], networks):
        for p in protocols:
            lat = np.sort([x / 1000 for r in rows if r["network"] == net and r["protocol"] == p for x in r["latencies"]])
            if len(lat):
                ax.plot(lat, np.arange(1, len(lat) + 1) / len(lat), color=COLORS[p], linewidth=2, label=LABELS[p])
        ax.set_ylim(0, 1.02)
        ax.set_xlim(left=0)
        ax.set_xlabel("per-image latency (s)", color=TEXT2)
        style(ax, net)
    axes[0][0].set_ylabel("share of images loaded", color=TEXT2)
    axes[0][-1].legend(frameon=False, fontsize=9, loc="lower right", labelcolor=TEXT)
    fig.suptitle("Per-image latency, all runs pooled", x=0.01, ha="left", color=TEXT, fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    runs = sorted(p for p in C.RUNS_DIR.iterdir() if (p / "runs.jsonl").exists())
    out = C.RUNS_DIR / sys.argv[1] if len(sys.argv) > 1 else runs[-1]
    manifest = json.loads((out / "manifest.json").read_text())
    sizes = {i["path"].lstrip("/"): i["bytes"] for i in manifest["images"]}
    raw = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    valid = [r for r in raw if r["valid"]]
    rows = [run_metrics(r, sizes) for r in valid]
    networks = [n for n in C.NETWORKS if any(r["network"] == n for r in rows)]
    protocols = [p for p in C.PROTOCOLS if any(r["protocol"] == p for r in rows)]
    print(f"{out.name}: {len(raw)} runs, {len(valid)} valid")
    for r in raw:
        if not r["valid"]:
            print(f"  invalid: {r['protocol']} {r['network']} rep {r['rep']}: {r['problems']}")

    fields = [k for k in rows[0] if k != "latencies"]
    with open(out / "per_run.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    metrics = ["total_ms", "lat_p50_ms", "lat_p95_ms", "small_lat_p50_ms", "queue_p50_ms", "t50_ms", "t90_ms",
               "throughput_mbit", "link_utilization", "longtask_ms", "frame_blocked_ms"]
    summary = []
    for net in networks:
        for p in protocols:
            cell = [r for r in rows if r["network"] == net and r["protocol"] == p]
            if not cell:
                continue
            s = {"network": net, "protocol": p, "n": len(cell)}
            for m in metrics:
                xs = [r[m] for r in cell if r[m] is not None and r[m] == r[m]]
                s[f"{m}_median"] = round(float(np.median(xs)), 3) if xs else None
                s[f"{m}_iqr"] = round(pct(xs, 75) - pct(xs, 25), 3) if xs else None
            lo, hi = boot_ci([r["total_ms"] for r in cell])
            s["total_ms_ci95"] = f"{lo:.0f}-{hi:.0f}"
            summary.append(s)
    with open(out / "summary.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0]))
        w.writeheader()
        w.writerows(summary)

    print(f"\n{'network':8} {'proto':5} {'n':>3} {'total s (95% CI)':>22} {'small p50 s':>12} {'p95 s':>7} {'link use':>9} {'blocked ms':>11}")
    for s in summary:
        lo, hi = (int(x) / 1000 for x in s["total_ms_ci95"].split("-"))
        print(f"{s['network']:8} {s['protocol']:5} {s['n']:3} {s['total_ms_median'] / 1000:8.2f} ({lo:.2f}-{hi:.2f})"
              f"   {s['small_lat_p50_ms_median'] / 1000:10.2f} {s['lat_p95_ms_median'] / 1000:7.2f}"
              f" {s['link_utilization_median'] * 100:8.0f}% {s['frame_blocked_ms_median']:10.0f}")

    charts = out / "charts"
    charts.mkdir(exist_ok=True)
    strip(rows, "total_ms", "seconds", "Total load time, all images", charts / "total_load_time.png", networks, protocols)
    strip(rows, "small_lat_p50_ms", "seconds", f"Median latency of small images (< {C.SMALL_IMAGE_KB} KB)",
          charts / "small_image_latency.png", networks, protocols)
    strip(rows, "frame_blocked_ms", "ms", "Main-thread blocking (frame gaps > 50 ms)",
          charts / "main_thread_blocked.png", networks, protocols, scale=1)
    cdf(rows, charts / "latency_cdf.png", networks, protocols)
    print(f"\ncharts -> {charts}")


if __name__ == "__main__":
    main()
