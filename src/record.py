"""Record one load per protocol × network as animations, into reports/records/.

    python -m src.record                       # all 9 combinations + 3 side-by-side comparisons
    python -m src.record --networks medium

Frames come from Chrome's screencast (CDP Page.startScreencast: a timestamped
frame each time the page changes). They're resampled at FPS and overlaid with a
timer and an images-loaded counter taken from the run's own timings.

Outputs (animated WebP):
    reports/records/<network>_<protocol>.webp
    reports/records/<network>_compare.webp     # the three protocols stacked, same clock

For looking at, not measuring: the screencast costs the browser some CPU.
"""
import argparse
import base64
import io
import json
import time

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

import config as C
from src import netem
from src import run_experiment as R

OUT = C.ROOT / "reports" / "records"
FPS = 10
WIDTH = 640                       # frame width in the output
VIEW = {"width": 1280, "height": 330}
HEADER_H = 30
HOLD_END_MS = 2000                # keep the last frame on screen
LABELS = {"h1": "HTTP/1.1", "h2": "HTTP/2", "h3": "HTTP/3"}
COLORS = {"h1": "#257de0", "h2": "#f47230", "h3": "#00b894"}


def capture(pw, proto: str, urls: list[str]) -> dict:
    """Load the page once, collecting screencast frames as (epoch_ms, jpeg bytes)."""
    browser = pw.chromium.launch(args=R.chrome_args())
    try:
        page = browser.new_page(viewport=VIEW)
        page.goto(f"http://localhost:{C.PAGE_PORT}/index.html")
        cdp = page.context.new_cdp_session(page)
        frames: list[tuple[float, bytes]] = []

        def on_frame(ev):
            frames.append((ev["metadata"]["timestamp"] * 1000, base64.b64decode(ev["data"])))
            cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]})

        cdp.on("Page.screencastFrame", on_frame)
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 80, "maxWidth": WIDTH, "everyNthFrame": 1})
        time.sleep(0.3)  # first (empty) frame
        res = page.evaluate("opts => runImages(opts)",
                            {"urls": urls, "render": True, "timeoutMs": C.RUN_TIMEOUT_S * 1000})
        page.wait_for_timeout(300)
        cdp.send("Page.stopScreencast")
        return {"frames": frames, "t0": res["t0Epoch"], "total": res["totalMs"],
                "done": sorted(p["done"] for p in res["per"] if p.get("done") is not None),
                "n": len(urls)}
    finally:
        browser.close()


def resample(rec: dict, duration_ms: float) -> list[Image.Image]:
    """One image per output frame: the latest screencast frame at or before that time."""
    decoded = [(t - rec["t0"], Image.open(io.BytesIO(b)).convert("RGB")) for t, b in rec["frames"]]
    blank = Image.new("RGB", decoded[0][1].size if decoded else (WIDTH, WIDTH * VIEW["height"] // VIEW["width"]), "white")
    out, j, cur = [], 0, blank
    for k in range(int(duration_ms / 1000 * FPS) + 1):
        t = k * 1000 / FPS
        while j < len(decoded) and decoded[j][0] <= t:
            cur = decoded[j][1]
            j += 1
        out.append(cur)
    return out


def panel(frame: Image.Image, proto: str, network: str, t_ms: float, rec: dict, font, small) -> Image.Image:
    w, h = frame.size
    img = Image.new("RGB", (w, h + HEADER_H), "white")
    img.paste(frame, (0, HEADER_H))
    d = ImageDraw.Draw(img)
    loaded = sum(1 for x in rec["done"] if x <= t_ms)
    finished = t_ms >= rec["total"]
    d.rectangle([0, 0, 5, HEADER_H], fill=COLORS[proto])
    d.text((12, 6), f"{LABELS[proto]}", fill="#191919", font=font)
    d.text((110, 8), network, fill="#666666", font=small)
    status = f"done {rec['total'] / 1000:.2f} s" if finished else f"{t_ms / 1000:5.1f} s"
    d.text((w - 250, 8), f"{loaded:2d}/{rec['n']} images   {status}", fill="#191919" if finished else "#666666", font=small)
    # progress bar under the header
    d.rectangle([0, HEADER_H - 3, int(w * loaded / rec["n"]), HEADER_H - 1], fill=COLORS[proto])
    return img


def save(frames: list[Image.Image], path) -> None:
    durations = [1000 // FPS] * len(frames)
    durations[-1] = HOLD_END_MS
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0, quality=70, method=4)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--networks", nargs="+", default=list(C.NETWORKS))
    ap.add_argument("--protocols", nargs="+", default=C.PROTOCOLS)
    a = ap.parse_args()
    manifest = json.loads(C.MANIFEST.read_text())
    font = ImageFont.load_default(size=16)
    small = ImageFont.load_default(size=13)
    OUT.mkdir(parents=True, exist_ok=True)

    R.check_server()
    R.start_page_server()
    with sync_playwright() as pw:
        for net in a.networks:
            netem.apply(net)
            recs = {}
            for proto in a.protocols:
                urls = [R.base_url(proto) + img["path"] for img in manifest["images"]]
                recs[proto] = capture(pw, proto, urls)
                print(f"{net} {proto}: {recs[proto]['total'] / 1000:.2f}s, {len(recs[proto]['frames'])} frames", flush=True)
            netem.clear()

            # each combination on its own clock; the comparison on a shared clock
            panels = {}
            for proto, rec in recs.items():
                dur = rec["total"] + 300
                raw = resample(rec, dur)
                panels[proto] = (rec, raw)
                save([panel(f, proto, net, k * 1000 / FPS, rec, font, small) for k, f in enumerate(raw)],
                     OUT / f"{net}_{proto}.webp")
            shared = max(rec["total"] for rec in recs.values()) + 300
            stacks = []
            per_proto = {p: resample(rec, shared) for p, (rec, _) in panels.items()}
            for k in range(len(next(iter(per_proto.values())))):
                rows = [panel(per_proto[p][k], p, net, k * 1000 / FPS, recs[p], font, small) for p in recs]
                stack = Image.new("RGB", (rows[0].width, sum(r.height for r in rows) + 4 * (len(rows) - 1)), "#e6e6e6")
                y = 0
                for r in rows:
                    stack.paste(r, (0, y))
                    y += r.height + 4
                stacks.append(stack)
            save(stacks, OUT / f"{net}_compare.webp")
            print(f"  -> {OUT}/{net}_*.webp", flush=True)
    R.give_back(OUT)


if __name__ == "__main__":
    main()
