"""Generate a seeded synthetic image set and manifest from config.py.

Raster files are real, decodable images. Their pixels are smooth colour fields
plus noise, so bytes per pixel are photo-like. Each file is padded to its exact
target size with format-legal filler (JPEG COM segments, a PNG ancillary
chunk, an SVG comment).
"""
import io
import json
import math
import random
import shutil
import struct
import sys
import zlib

from PIL import Image

import config as C


def target_sizes(rng: random.Random) -> list[tuple[int, bool]]:
    n_out = round(C.IMAGE_COUNT * C.OUTLIER_FRACTION)
    sizes = []
    for _ in range(C.IMAGE_COUNT - n_out):
        kb = max(C.SIZE_MIN_KB, rng.lognormvariate(math.log(C.SIZE_MEDIAN_KB), C.SIZE_SIGMA))
        kb = min(kb, C.OUTLIER_SIZE_KB[0] * 0.5)  # keep the body clearly below outliers
        sizes.append((int(kb * 1024), False))
    for _ in range(n_out):
        sizes.append((int(rng.uniform(*C.OUTLIER_SIZE_KB) * 1024), True))
    return sizes


def assign_types(n: int, rng: random.Random) -> list[str]:
    mix = {k: v for k, v in C.TYPE_MIX.items() if v > 0}
    total = sum(mix.values())
    exact = {k: n * v / total for k, v in mix.items()}
    counts = {k: int(x) for k, x in exact.items()}
    for k in sorted(exact, key=lambda k: exact[k] - counts[k], reverse=True)[: n - sum(counts.values())]:
        counts[k] += 1
    types = [t for t, c in counts.items() for _ in range(c)]
    rng.shuffle(types)
    return types


def pixels(w: int, h: int, rng: random.Random) -> Image.Image:
    base = Image.new("RGB", (4, 3))
    base.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(12)])
    base = base.resize((w, h), Image.BICUBIC)
    noise = Image.merge("RGB", [Image.effect_noise((w, h), 40) for _ in range(3)])
    return Image.blend(base, noise, 0.35)


def encode(img: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "jpeg":
        img.save(buf, "JPEG", quality=85)
    elif fmt == "png":
        img.save(buf, "PNG", optimize=False)
    elif fmt == "webp":
        img.save(buf, "WEBP", quality=80)
    return buf.getvalue()


def fit_raster(fmt: str, target: int, rng: random.Random) -> bytes:
    """Largest image (4:3) whose encoding is <= target, found by binary search on width."""
    lo, hi, best = 8, 8, None
    while True:  # grow until too big
        data = encode(pixels(hi, max(6, hi * 3 // 4), rng), fmt)
        if len(data) > target or hi > 8000:
            break
        best, lo, hi = data, hi, hi * 2
    while hi - lo > 2:
        mid = (lo + hi) // 2
        data = encode(pixels(mid, max(6, mid * 3 // 4), rng), fmt)
        if len(data) <= target:
            best, lo = data, mid
        else:
            hi = mid
    return best if best is not None else encode(pixels(8, 6, rng), fmt)


def pad_jpeg(data: bytes, target: int) -> bytes:
    gap = target - len(data)
    segs = b""
    while gap >= 4:
        n = min(gap - 4, 65533)
        segs += b"\xff\xfe" + struct.pack(">H", n + 2) + b"\x00" * n
        gap -= n + 4
    return data[:2] + segs + data[2:]  # COM segments right after SOI


def pad_png(data: bytes, target: int) -> bytes:
    gap = target - len(data) - 12
    if gap < 0:
        return data
    chunk = b"paDd" + b"\x00" * gap  # private, ancillary, safe-to-copy
    blob = struct.pack(">I", gap) + chunk + struct.pack(">I", zlib.crc32(chunk))
    return data[:-12] + blob + data[-12:]  # before IEND


def make_svg(target: int, rng: random.Random) -> bytes:
    shapes = "".join(
        f'<circle cx="{rng.randrange(64)}" cy="{rng.randrange(64)}" r="{rng.randrange(2, 20)}" '
        f'fill="#{rng.randrange(0xFFFFFF):06x}"/>'
        for _ in range(4)
    )
    head = f'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">{shapes}'
    tail = "</svg>"
    filler = target - len(head) - len(tail) - 7
    pad = "<!--" + "".join(rng.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(max(0, filler))) + "-->"
    return (head + pad + tail).encode()


def make_ico(rng: random.Random) -> bytes:
    buf = io.BytesIO()
    pixels(32, 32, rng).save(buf, "ICO", sizes=[(32, 32)])
    return buf.getvalue()


def make(fmt: str, target: int, rng: random.Random) -> bytes:
    if fmt == "svg":
        return make_svg(target, rng)
    if fmt == "ico":
        return make_ico(rng)
    data = fit_raster(fmt, target, rng)
    if fmt == "jpeg":
        return pad_jpeg(data, target)
    if fmt == "png":
        return pad_png(data, target)
    return data  # webp: approximate size


EXT = {"svg": "svg", "jpeg": "jpg", "png": "png", "webp": "webp", "ico": "ico"}


def main() -> None:
    rng = random.Random(C.SEED)
    sizes = target_sizes(rng)
    body_types = assign_types(sum(1 for _, o in sizes if not o), rng)
    # empty the folder in place: the cdn container bind-mounts it, and
    # deleting the folder itself would leave the server serving a stale mount
    C.ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    for child in C.ASSETS_DIR.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    (C.ASSETS_DIR / "img").mkdir()

    items, bi = [], 0
    for target, outlier in sizes:
        fmt = C.OUTLIER_TYPE if outlier else body_types[bi]
        bi += 0 if outlier else 1
        data = make(fmt, target, rng)
        name = f"img/{len(items):03d}.{EXT[fmt]}"
        (C.ASSETS_DIR / name).write_bytes(data)
        items.append({"path": "/" + name, "type": fmt, "bytes": len(data), "target": target, "outlier": outlier})

    if C.SHUFFLE_ORDER:
        rng.shuffle(items)
    else:
        items.sort(key=lambda x: x["outlier"])

    # files for calibrating throughput (calibrate.py picks one that takes ~5 s per profile)
    for mb in (1, 10):
        (C.ASSETS_DIR / f"calib_{mb}m.bin").write_bytes(random.Random(mb).randbytes(mb * 1024 * 1024))

    total = sum(i["bytes"] for i in items)
    C.MANIFEST.write_text(json.dumps({"seed": C.SEED, "total_bytes": total, "images": items}, indent=1))

    kb = sorted(i["bytes"] / 1024 for i in items)
    print(f"{len(items)} images, {total / 1024 / 1024:.2f} MB total")
    print(f"median {kb[len(kb) // 2]:.1f} KB, mean {sum(kb) / len(kb):.1f} KB, p90 {kb[int(.9 * len(kb))]:.1f} KB, max {kb[-1]:.0f} KB")
    print("outliers:", [round(i["bytes"] / 1024) for i in items if i["outlier"]], "KB")
    types: dict[str, int] = {}
    for i in items:
        types[i["type"]] = types.get(i["type"], 0) + 1
    print("types:", types)
    off = [abs(i["bytes"] - i["target"]) / i["target"] for i in items if i["type"] in ("jpeg", "png", "svg")]
    print(f"max size error vs target (jpeg/png/svg): {max(off) * 100:.1f}%")


if __name__ == "__main__":
    sys.exit(main())
