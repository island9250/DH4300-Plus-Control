#!/usr/bin/env python3
"""Build app icons from nas.png and keep the official product cutout.

The product cutout used to be generated from dh4300.jpg with a border-connected
flood fill. It is now UGREEN's official high-resolution transparent PNG, whose
exact dimensions are referenced by the SVG LED overlay in deviceHtml().
"""
from collections import deque
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "App.Native.DH4300Plus"
WWW_IMAGES = APP / "app" / "www" / "images"
WWW_IMAGES.mkdir(parents=True, exist_ok=True)
(ROOT / "preview").mkdir(exist_ok=True)

# ---------------------------------------------------------------- icons
icon_src = Image.open(ROOT / "nas.png").convert("RGBA")
print("icon source:", icon_src.size, icon_src.mode, "corner=", icon_src.getpixel((0, 0)))
for size, rel in [
    (64, APP / "app/ui/images/icon-64.png"),
    (256, APP / "app/ui/images/icon-256.png"),
    (128, APP / "ICON.PNG"),
    (256, APP / "ICON_256.PNG"),
]:
    icon_src.resize((size, size), Image.LANCZOS).save(rel, "PNG", optimize=True)
    print("icon:", rel.relative_to(ROOT), size)

# ---------------------------------------------------------------- cutout
# Keep the shipped official cutout: the SVG LED overlay in deviceHtml() uses
# viewBox "0 0 754 914", so replacing it with the old 460px cutout would
# misalign all six LED dots. Regenerate only the visual check image.
device_png = WWW_IMAGES / "dh4300-plus.png"
if device_png.exists() and Image.open(device_png).width >= 700:
    kept = Image.open(device_png).convert("RGBA")
    check = Image.new("RGB", (kept.width + 40, kept.height + 40), (216, 220, 228))
    check.paste(kept, (20, 20), kept)
    check.save(ROOT / "preview" / "device-cutout-check.png")
    print("official cutout kept:", kept.size, "bytes:", device_png.stat().st_size)
    print("preview assets written")
    raise SystemExit(0)

src = Image.open(ROOT / "dh4300.jpg").convert("RGB")
w, h = src.size
pixels = src.load()

# A pixel is "white-ish" when it is bright and nearly neutral.
white = bytearray(w * h)
for y in range(h):
    base = y * w
    for x in range(w):
        r, g, b = pixels[x, y]
        mn, mx = min(r, g, b), max(r, g, b)
        if mn >= 232 and mx - mn <= 25:
            white[base + x] = 1

# Only white regions connected to the image border are background.
visited = bytearray(w * h)
queue = deque()
for x in range(w):
    for y in (0, h - 1):
        i = y * w + x
        if white[i] and not visited[i]:
            visited[i] = 1
            queue.append(i)
for y in range(h):
    for x in (0, w - 1):
        i = y * w + x
        if white[i] and not visited[i]:
            visited[i] = 1
            queue.append(i)
while queue:
    i = queue.popleft()
    x, y = i % w, i // w
    neighbours = []
    if x > 0:
        neighbours.append(i - 1)
    if x < w - 1:
        neighbours.append(i + 1)
    if y > 0:
        neighbours.append(i - w)
    if y < h - 1:
        neighbours.append(i + w)
    for j in neighbours:
        if white[j] and not visited[j]:
            visited[j] = 1
            queue.append(j)

# Soft alpha ramp: pure white -> transparent, slightly grey -> opaque.
alpha = bytearray(w * h)
for y in range(h):
    base = y * w
    for x in range(w):
        i = base + x
        if not visited[i]:
            alpha[i] = 255
            continue
        r, g, b = pixels[x, y]
        d = 255 - min(r, g, b)
        if d <= 6:
            alpha[i] = 0
        elif d >= 20:
            alpha[i] = 255
        else:
            alpha[i] = int(255 * (d - 6) / 14)

out = src.convert("RGBA")
mask = Image.frombytes("L", (w, h), bytes(alpha)).filter(ImageFilter.GaussianBlur(0.6))
out.putalpha(mask)

box = mask.point(lambda v: 255 if v > 8 else 0).getbbox()
pad = 12
box = (max(0, box[0] - pad), max(0, box[1] - pad), min(w, box[2] + pad), min(h, box[3] + pad))
out = out.crop(box)
# Cap the display size so the FPK stays small and the page loads fast.
max_side = 460
if max(out.size) > max_side:
    scale = max_side / max(out.size)
    out = out.resize((round(out.width * scale), round(out.height * scale)), Image.LANCZOS)

device_png = WWW_IMAGES / "dh4300-plus.png"
out.save(device_png, "PNG", optimize=True)
transparent = sum(1 for a in out.getchannel("A").getdata() if a < 8)
print("cutout bbox:", box, "output:", out.size,
      "transparent: %.1f%%" % (100.0 * transparent / (out.width * out.height)),
      "bytes:", device_png.stat().st_size)

# Visual check: composite over a mid-grey background so transparency is visible.
check = Image.new("RGB", (out.width + 40, out.height + 40), (216, 220, 228))
check.paste(out, (20, 20), out)
check.save(ROOT / "preview" / "device-cutout-check.png")
print("preview assets written")
