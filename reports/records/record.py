"""Record one load per protocol × network as animations, into out/records/.

    python -m reports.records.record                     # all networks
    python -m reports.records.record --networks medium

Frames come from Chrome's screencast (CDP Page.startScreencast: a timestamped
frame each time the page changes). They're resampled and overlaid with the real
elapsed time and an images-loaded counter taken from the run's own timings.

Outputs (animated WebP), partitioned by network profile:
    out/records/<network>/<protocol>.webp        real time
    out/records/<network>/<protocol>_5s.webp     time-scaled to last 5 s
    out/records/<network>/compare.webp           the three protocols stacked, shared clock
    out/records/<network>/compare_5s.webp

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

OUT = C.OUT_DIR / "records"
FPS = 10                          # real-time version
SCALED_S = 5                      # length of the time-scaled version
SCALED_FPS = 20
WIDTH = 640                       # frame width in the output
VIEW = {"width": 1280, "height": 330}
HEADER_H = 30
TAIL_MS = 300                     # recorded after the last image
HOLD_END_MS = 2000                # keep the last frame on screen
LABELS = {"h1": "HTTP/1.1", "h2": "HTTP/2", "h3": "HTTP/3"}
COLORS = {"h1": "#257de0", "h2": "#f47230", "h3": "#00b894"}
FONT = ImageFont.load_default(size=16)
SMALL = ImageFont.load_default(size=13)


def capture(pw, proto: str, urls: list[str]) -> dict:
    """Load the page once, collecting screencast frames as (ms since t0, image)."""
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
        page.wait_for_timeout(TAIL_MS)
        cdp.send("Page.stopScreencast")
        t0 = res["t0Epoch"]
        return {"frames": [(t - t0, Image.open(io.BytesIO(b)).convert("RGB")) for t, b in frames],
                "total": res["totalMs"], "n": len(urls),
                "done": sorted(p["done"] for p in res["per"] if p.get("done") is not None)}
    finally:
        browser.close()


def frame_at(rec: dict, t_ms: float) -> Image.Image:
    """The latest screencast frame at or before t_ms."""
    cur = None
    for t, img in rec["frames"]:
        if t > t_ms:
            break
        cur = img
    if cur is None:
        cur = rec["frames"][0][1] if rec["frames"] else Image.new("RGB", (WIDTH, WIDTH * VIEW["height"] // VIEW["width"]), "white")
    return cur


def panel(rec: dict, proto: str, network: str, t_ms: float, speed: float | None) -> Image.Image:
    shot = frame_at(rec, t_ms)
    w, h = shot.size
    img = Image.new("RGB", (w, h + HEADER_H), "white")
    img.paste(shot, (0, HEADER_H))
    d = ImageDraw.Draw(img)
    loaded = sum(1 for x in rec["done"] if x <= t_ms)
    finished = t_ms >= rec["total"]
    d.rectangle([0, 0, 5, HEADER_H], fill=COLORS[proto])
    d.text((12, 6), LABELS[proto], fill="#191919", font=FONT)
    tag = network if speed is None else f"{network}  -  {speed:.1f}x speed" if speed >= 1 else f"{network}  -  {1 / speed:.1f}x slow motion"
    d.text((110, 8), tag, fill="#666666", font=SMALL)
    status = f"done {rec['total'] / 1000:.2f} s" if finished else f"{t_ms / 1000:5.2f} s"
    d.text((w - 250, 8), f"{loaded:2d}/{rec['n']} images   {status}", fill="#191919" if finished else "#666666", font=SMALL)
    d.rectangle([0, HEADER_H - 3, int(w * loaded / rec["n"]), HEADER_H - 1], fill=COLORS[proto])
    return img


def stack(panels: list[Image.Image]) -> Image.Image:
    out = Image.new("RGB", (panels[0].width, sum(p.height for p in panels) + 4 * (len(panels) - 1)), "#e6e6e6")
    y = 0
    for p in panels:
        out.paste(p, (0, y))
        y += p.height + 4
    return out


def timeline(duration_ms: float, scaled: bool) -> tuple[list[float], int, float | None]:
    """Real times to sample, the ms each output frame is shown, and the playback speed (scaled only)."""
    if scaled:
        n = SCALED_S * SCALED_FPS
        return [k * duration_ms / (n - 1) for k in range(n)], 1000 // SCALED_FPS, duration_ms / (SCALED_S * 1000)
    n = int(duration_ms / 1000 * FPS) + 1
    return [k * 1000 / FPS for k in range(n)], 1000 // FPS, None


def save(frames: list[Image.Image], frame_ms: int, path) -> None:
    durations = [frame_ms] * len(frames)
    durations[-1] = HOLD_END_MS
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0, quality=70, method=4)


def render(recs: dict, network: str, out_dir) -> None:
    for scaled in (False, True):
        suffix = f"_{SCALED_S}s" if scaled else ""
        for proto, rec in recs.items():  # each combination on its own clock
            times, frame_ms, speed = timeline(rec["total"] + TAIL_MS, scaled)
            save([panel(rec, proto, network, t, speed) for t in times], frame_ms, out_dir / f"{proto}{suffix}.webp")
        times, frame_ms, speed = timeline(max(r["total"] for r in recs.values()) + TAIL_MS, scaled)
        save([stack([panel(rec, p, network, t, speed) for p, rec in recs.items()]) for t in times],
             frame_ms, out_dir / f"compare{suffix}.webp")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--networks", nargs="+", default=list(C.NETWORKS))
    ap.add_argument("--protocols", nargs="+", default=C.PROTOCOLS)
    a = ap.parse_args()
    manifest = json.loads(C.MANIFEST.read_text())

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
            out_dir = OUT / net
            out_dir.mkdir(parents=True, exist_ok=True)
            render(recs, net, out_dir)
            print(f"  -> {out_dir}/", flush=True)
    R.give_back(OUT)


if __name__ == "__main__":
    main()
