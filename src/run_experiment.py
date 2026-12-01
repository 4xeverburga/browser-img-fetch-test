"""Run the protocol × network grid inside the runner container.

    python -m src.run_experiment                       # full grid, config.REPETITIONS
    python -m src.run_experiment --reps 2              # smoke test
    python -m src.run_experiment --protocols h3 --networks slow --reps 1

Every run gets a fresh browser process (cold DNS, connections, TLS/QUIC state).
Raw results: out/runs/<timestamp>/runs.jsonl, one line per run.
"""
import argparse
import dataclasses
import functools
import http.server
import json
import os
import random
import socketserver
import ssl
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

import config as C
from src import netem

PAGE_DIR = Path(__file__).parent / "runner" / "page"


def start_page_server() -> None:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    handler = functools.partial(Quiet, directory=str(PAGE_DIR))
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", C.PAGE_PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def give_back(path: Path) -> None:
    """The runner is root (tc needs it); hand files under out/ back to the repo owner."""
    st = C.ROOT.stat()
    for f in [path, *path.rglob("*")] if path.is_dir() else [path]:
        os.chown(f, st.st_uid, st.st_gid)


def check_server() -> None:
    """Abort if the running cdn container isn't the server config.SERVER names."""
    ctx = ssl.create_default_context(cafile=str(C.CERTS_DIR / "ca.crt"))
    with urllib.request.urlopen(f"https://{C.CDN_HOST}:{C.PROTOCOL_PORTS['h2']}/manifest.json", context=ctx) as r:
        server = (r.headers.get("Server") or "").lower()
    if C.SERVER not in server:
        raise SystemExit(f"cdn reports Server: {server!r} but config.SERVER = {C.SERVER!r}; "
                         f"restart with: SERVER={C.SERVER} docker compose up -d --build")


def chrome_args() -> list[str]:
    spki = (C.CERTS_DIR / "spki.txt").read_text().strip()
    return [
        f"--ignore-certificate-errors-spki-list={spki}",
        "--enable-quic",
        f"--origin-to-force-quic-on={C.CDN_HOST}:{C.PROTOCOL_PORTS['h3']}",
        "--disable-background-networking",
        "--no-first-run",
    ]


def base_url(proto: str) -> str:
    return f"https://{C.CDN_HOST}:{C.PROTOCOL_PORTS[proto]}"


def run_once(pw, proto: str, urls: list[str], timeout_s: float = C.RUN_TIMEOUT_S, render: str = C.RENDER_MODE) -> dict:
    browser = pw.chromium.launch(args=chrome_args())
    try:
        page = browser.new_page()
        if C.CPU_THROTTLE != 1:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": C.CPU_THROTTLE})
        page.goto(f"http://localhost:{C.PAGE_PORT}/index.html")
        res = page.evaluate(
            "opts => runImages(opts)",
            {"urls": urls, "render": render == "decode", "timeoutMs": timeout_s * 1000},
        )
        res["browserVersion"] = browser.version
        return res
    finally:
        browser.close()


def validate(res: dict, proto: str, n_urls: int) -> list[str]:
    problems = []
    if res["timedOut"]:
        problems.append("timeout")
    failed = [p for p in res["per"] if not p["ok"]]
    if failed:
        problems.append(f"{len(failed)} images failed: {failed[0].get('error') or failed[0].get('status')}")
    if len(res["timings"]) < n_urls:
        problems.append(f"only {len(res['timings'])}/{n_urls} resource timing entries")
    protos = {t["proto"] for t in res["timings"]}
    if protos != {C.EXPECTED_NEXT_HOP[proto]}:
        problems.append(f"protocol mismatch: expected {C.EXPECTED_NEXT_HOP[proto]}, got {sorted(protos)}")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=C.REPETITIONS)
    ap.add_argument("--protocols", nargs="+", default=C.PROTOCOLS)
    ap.add_argument("--networks", nargs="+", default=list(C.NETWORKS))
    ap.add_argument("--name", default=datetime.now().strftime("%Y%m%d-%H%M%S"))
    a = ap.parse_args()

    manifest = json.loads(C.MANIFEST.read_text())
    out = C.RUNS_DIR / a.name
    out.mkdir(parents=True, exist_ok=True)
    snapshot = {k: (dataclasses.asdict(v) if dataclasses.is_dataclass(v) else v)
                for k, v in vars(C).items() if k.isupper() and not isinstance(v, Path)}
    snapshot["NETWORKS"] = {k: dataclasses.asdict(v) for k, v in C.NETWORKS.items()}
    (out / "config.json").write_text(json.dumps(snapshot, indent=1, default=str))
    (out / "manifest.json").write_text(json.dumps(manifest))

    cells = [(p, n, r) for p in a.protocols for n in a.networks for r in range(a.reps)]
    random.Random(C.SEED).shuffle(cells)

    check_server()
    start_page_server()
    print(f"{len(cells)} runs -> {out}", flush=True)
    with sync_playwright() as pw, open(out / "runs.jsonl", "a") as f:
        for i, (proto, net, rep) in enumerate(cells, 1):
            urls = [base_url(proto) + img["path"] for img in manifest["images"]]
            netem.apply(net)
            time.sleep(0.3)
            t = time.time()
            try:
                res = run_once(pw, proto, urls)
                problems = validate(res, proto, len(urls))
            except Exception as e:  # keep the experiment going; record the failure
                res, problems = {"per": [], "timings": [], "totalMs": None}, [f"exception: {e}"]
            row = {"i": i, "protocol": proto, "network": net, "rep": rep, "valid": not problems,
                   "problems": problems, "wall_s": round(time.time() - t, 2), **res}
            f.write(json.dumps(row) + "\n")
            f.flush()
            total = f"{res['totalMs'] / 1000:6.2f}s" if res.get("totalMs") else "   n/a "
            give_back(out)
            print(f"[{i:3}/{len(cells)}] {proto} {net:6} rep {rep:2}  total {total}  {'OK' if not problems else problems}", flush=True)
    netem.clear()


if __name__ == "__main__":
    main()
