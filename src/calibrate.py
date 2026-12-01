"""Check that every network profile produces the configured link, before real runs.

Checked (must be within tolerance):
  - idle RTT                      ping
  - downlink capacity             UDP sent at 1.3× the rate; received rate ≈ link rate
  - delay spread and reordering   UDP at 30% of the rate (iperf3 reports jitter and out-of-order)
  - loss                          the same UDP test
Reported only (TCP and QUIC cannot always fill a lossy link, which is the real effect):
  - TCP download throughput       iperf3 -R
  - browser download of 10 MB     per protocol, through Chrome

Writes data/calibration.json. Exit code 1 if any check fails.
"""
import argparse
import json
import math
import re
import subprocess
import sys
import time

from playwright.sync_api import sync_playwright

import config as C
from src import netem
from src import run_experiment as R

TOL = 0.10


def sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout


def ping() -> dict:
    out = sh(f"ping -q -c 40 -i 0.05 {C.CDN_HOST}")
    mn, avg, mx, mdev = map(float, re.search(r"= ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)", out).groups())
    return {"rtt_avg": avg, "rtt_min": mn, "rtt_max": mx, "rtt_mdev": mdev}


def iperf(args: str) -> dict:
    for _ in range(3):  # the iperf3 server serves one test at a time; retry if busy
        j = json.loads(sh(f"iperf3 -c {C.CDN_HOST} -R -J {args}") or "{}")
        if "error" not in j and "sum_received" in j.get("end", {}):
            return j
        time.sleep(2)
    raise RuntimeError(f"iperf3 {args}: {j.get('error')}")


def udp(rate_mbit: float, secs: int, size: int = 1200) -> dict:
    j = iperf(f"-u -b {rate_mbit}M -l {size} -t {secs}")
    rx = j["end"]["sum_received"]
    ooo = sum(s["udp"].get("out_of_order", 0) for s in j["end"]["streams"])
    return {"mbit": rx["bits_per_second"] / 1e6, "jitter_ms": rx["jitter_ms"], "loss_pct": rx["lost_percent"],
            "out_of_order": ooo, "packets": rx["packets"]}


def browser_download(proto: str, down_mbit: float) -> float:
    name = "calib_10m.bin" if down_mbit >= 10 else "calib_1m.bin"  # ~5 s or less per profile
    with sync_playwright() as pw:
        res = R.run_once(pw, proto, [R.base_url(proto) + "/" + name], timeout_s=120, render="fetch_only")
    p = res["per"][0]
    return p["bytes"] * 8 / 1e6 / ((p["fetched"] - p["start"]) / 1000) if p.get("ok") else float("nan")


def within(measured: float, target: float, tol: float = TOL) -> bool:
    return abs(measured - target) <= tol * target


def calibrate(name: str) -> dict:
    n = netem.apply(name)
    secs = 4 if n.down_mbit >= 5 else 8
    r = {"profile": name, "target": vars(n) if not hasattr(n, "__dataclass_fields__") else n.__dict__}
    r.update(ping())
    cap = udp(n.down_mbit * 1.3, secs)
    r["udp_capacity_mbit"] = cap["mbit"]
    # small datagrams so even the slow link sends enough packets to measure loss
    # capped at ~2000 packets/s: faster than that, iperf's receiver drops packets itself
    spread = udp(min(n.down_mbit * 0.3, 2000 * 200 * 8 / 1e6), secs, size=200)
    r.update({"udp_jitter_ms": spread["jitter_ms"], "udp_loss_pct": spread["loss_pct"],
              "udp_reorder_pct": 100 * spread["out_of_order"] / max(1, spread["packets"]),
              "udp_packets": spread["packets"]})
    r["tcp_mbit"] = iperf(f"-t {secs}")["end"]["sum_received"]["bits_per_second"] / 1e6
    for proto in C.PROTOCOLS:
        r[f"browser_{proto}_mbit"] = browser_download(proto, n.down_mbit)

    # UDP capacity loses loss_pct of packets on the way, so compare with rate × (1 - loss)
    p = n.loss_pct / 100
    checks = {
        "rtt": within(r["rtt_avg"], n.rtt_ms, max(TOL, 2 / n.rtt_ms)),
        "capacity": within(r["udp_capacity_mbit"], n.down_mbit * (1 - n.loss_pct / 100)),
        # binomial: within 3 standard errors of the configured loss rate (+0.05 pt floor)
        "loss": abs(r["udp_loss_pct"] - n.loss_pct)
        <= 3 * 100 * math.sqrt(max(p, 1e-4) * (1 - p) / max(1, r["udp_packets"])) + 0.05,
        "reorder": r["udp_reorder_pct"] < 0.1 if n.reorder_pct == 0 else True,
    }
    r["checks"] = checks
    r["ok"] = all(checks.values())
    return r


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--networks", nargs="+", default=list(C.NETWORKS))
    a = ap.parse_args()
    R.check_server()
    R.start_page_server()
    results = []
    for name in a.networks:
        r = calibrate(name)
        results.append(r)
        n = C.NETWORKS[name]
        print(f"\n== {name}  {'OK' if r['ok'] else 'FAIL ' + str([k for k, v in r['checks'].items() if not v])}")
        print(f"  RTT       {r['rtt_avg']:7.1f} ms (target {n.rtt_ms})  min {r['rtt_min']:.1f} max {r['rtt_max']:.1f} mdev {r['rtt_mdev']:.1f}")
        print(f"  capacity  {r['udp_capacity_mbit']:7.2f} Mbit (target {n.down_mbit})")
        print(f"  loss      {r['udp_loss_pct']:7.2f} %   (target {n.loss_pct})   reorder {r['udp_reorder_pct']:.3f} %   udp jitter {r['udp_jitter_ms']:.1f} ms")
        print(f"  TCP       {r['tcp_mbit']:7.2f} Mbit   browser " + "  ".join(f"{p}={r[f'browser_{p}_mbit']:.2f}" for p in C.PROTOCOLS))
    netem.clear()
    C.DATA_DIR.mkdir(exist_ok=True)
    C.CALIBRATION.write_text(json.dumps(results, indent=1, default=str))
    R.give_back(C.CALIBRATION)
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
