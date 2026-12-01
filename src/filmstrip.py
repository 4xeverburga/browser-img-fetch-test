"""Visual comparison: screenshot the test page at fixed times while it loads,
one row per protocol, under one network profile.

    python -m src.filmstrip medium            # -> out/filmstrip/medium.png
    python -m src.filmstrip fast --times 0.25 0.5 0.75 1

For looking at, not measuring: taking screenshots costs the browser a little
CPU, so the timings here aren't the experiment's numbers.
"""
import argparse
import io
import json
import time

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

import config as C
from src import netem
from src import run_experiment as R

DEFAULT_TIMES = {"fast": [0.25, 0.5, 0.75, 1.0, 1.5], "medium": [0.5, 1, 1.5, 2, 3, 4],
                 "slow": [2, 5, 10, 15, 20, 30]}
THUMB_W = 300
VIEW = {"width": 1280, "height": 330}


def capture(pw, proto: str, urls: list[str], times: list[float]) -> tuple[list, float]:
    browser = pw.chromium.launch(args=R.chrome_args())
    try:
        page = browser.new_page(viewport=VIEW)
        page.goto(f"http://localhost:{C.PAGE_PORT}/index.html")
        page.evaluate("opts => { window.__res = null; runImages(opts).then(r => { window.__res = r; }); }",
                      {"urls": urls, "render": True, "timeoutMs": C.RUN_TIMEOUT_S * 1000})
        t0 = time.perf_counter()
        shots = []
        for t in times:
            while time.perf_counter() - t0 < t:
                time.sleep(0.005)
            loaded = page.evaluate("document.querySelectorAll('#grid img').length")
            shots.append((t, loaded, Image.open(io.BytesIO(page.screenshot()))))
        page.wait_for_function("window.__res !== null", timeout=C.RUN_TIMEOUT_S * 1000)
        return shots, page.evaluate("window.__res.totalMs") / 1000
    finally:
        browser.close()


def compose(rows: dict, n_images: int, network: str) -> Image.Image:
    font = ImageFont.load_default(size=15)
    big = ImageFont.load_default(size=18)
    label_w, head_h, gap = 110, 28, 8
    thumb_h = int(VIEW["height"] * THUMB_W / VIEW["width"])
    cols = len(next(iter(rows.values()))[0])
    W = label_w + cols * (THUMB_W + gap)
    H = 40 + len(rows) * (thumb_h + head_h + gap)
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    n = C.NETWORKS[network]
    d.text((10, 10), f"{network}: {n.rtt_ms:g} ms RTT, {n.down_mbit:g} Mbit, {n.loss_pct:g}% loss, "
                     f"images loaded over time", fill="#191919", font=big)
    y = 40
    for proto, (shots, total) in rows.items():
        d.text((10, y + head_h + thumb_h // 2 - 20), {"h1": "HTTP/1.1", "h2": "HTTP/2", "h3": "HTTP/3"}[proto],
               fill="#191919", font=big)
        d.text((10, y + head_h + thumb_h // 2 + 4), f"done {total:.2f}s", fill="#666666", font=font)
        for i, (t, loaded, shot) in enumerate(shots):
            x = label_w + i * (THUMB_W + gap)
            d.text((x, y + 6), f"{t:g}s   {loaded}/{n_images}", fill="#666666", font=font)
            img.paste(shot.resize((THUMB_W, thumb_h)), (x, y + head_h))
            d.rectangle([x, y + head_h, x + THUMB_W - 1, y + head_h + thumb_h - 1], outline="#e6e6e6")
        y += thumb_h + head_h + gap
    return img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("network", choices=list(C.NETWORKS))
    ap.add_argument("--times", nargs="+", type=float)
    a = ap.parse_args()
    times = a.times or DEFAULT_TIMES[a.network]
    manifest = json.loads(C.MANIFEST.read_text())

    R.check_server()
    R.start_page_server()
    netem.apply(a.network)
    rows = {}
    with sync_playwright() as pw:
        for proto in C.PROTOCOLS:
            urls = [R.base_url(proto) + img["path"] for img in manifest["images"]]
            rows[proto] = capture(pw, proto, urls, times)
            print(f"{proto}: done in {rows[proto][1]:.2f}s", flush=True)
    netem.clear()

    out = C.OUT_DIR / "filmstrip"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{a.network}.png"
    compose(rows, len(manifest["images"]), a.network).save(path)
    R.give_back(out)
    print(f"-> {path}")


if __name__ == "__main__":
    main()
