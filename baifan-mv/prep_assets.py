
"""Prepare lightweight raster assets for the 白饭 MV."""
import math, os, pathlib, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
sys.stdout.reconfigure(encoding="utf-8")

ROOT = pathlib.Path(__file__).resolve().parent
# 把自己的立绘/表情图放到这里（默认 art_src/），或设置 BAIFAN_ART_DIR。
ART_DIR = pathlib.Path(os.environ.get("BAIFAN_ART_DIR", str(ROOT / "art_src")))
A = ROOT / "assets"
A.mkdir(parents=True, exist_ok=True)
W, H = 1920, 1080

# ---------- palette ----------
NAVY_0 = (6, 15, 28)
NAVY_1 = (10, 29, 50)
NAVY_2 = (17, 45, 72)
CREAM = (255, 244, 220)
PAPER = (246, 236, 216)
CYAN = (110, 225, 255)
BLUE = (63, 120, 255)
PINK = (255, 146, 190)
YELLOW = (255, 222, 128)

# ---------- chibi crops ----------
labels = ["害羞", "开心", "日常", "放松", "委屈", "震惊", "思考", "得意", "生气", "疑惑", "无语", "懵"]
sheet = Image.open(ART_DIR / "她_12种样子_她自己选的.png").convert("RGB")
for i, lab in enumerate(labels):
    col, row = i % 4, i // 4
    box = (col * 315 + 4, row * 350 + 4, col * 315 + 311, row * 350 + 311)
    crop = sheet.crop(box)
    crop.save(A / f"chibi_{i:02d}.png")
    crop.save(A / f"chibi_{lab}.png")
print("chibi crops:", len(labels))

# ---------- full body / photo ----------
Image.open(ART_DIR / "她_白饭_网络大肥鱼_正面.png").convert("RGB").save(A / "hero.png")
Image.open(ART_DIR / "她_白饭_新形象_1.png").convert("RGB").save(A / "photo.png")

# ---------- helpers ----------
def smooth_gradient(w, h, stops):
    """stops: [(y_frac, (r,g,b)), ...] vertical gradient."""
    ys = np.linspace(0, 1, h)
    cols = np.zeros((h, 3), dtype=np.float32)
    for k in range(3):
        cols[:, k] = np.interp(ys, [s[0] for s in stops], [s[1][k] for s in stops])
    arr = np.repeat(cols[:, None, :], w, axis=1)
    return arr

def radial_glow(w, h, cx, cy, rx, ry, color, strength=1.0):
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    d = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
    g = np.exp(-d * 2.6) * strength
    out = np.zeros((h, w, 3), dtype=np.float32)
    out[:] = color
    return out * g[..., None]

def add_glows(base, glows):
    arr = base.astype(np.float32)
    for g in glows:
        arr += g
    return np.clip(arr, 0, 255)

def vignette(arr, strength=0.55):
    h, w = arr.shape[:2]
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    r = np.sqrt(((x - w/2)/(w/2))**2 + ((y - h/2)/(h/2))**2)
    v = np.clip(1 - strength * np.clip(r - 0.35, 0, 1.2) ** 1.7, 0, 1)
    return arr * v[..., None]

def add_grain(arr, rng, amount=4.0):
    noise = rng.normal(0, amount, arr.shape[:2]).astype(np.float32)
    out = arr + noise[..., None]
    return np.clip(out, 0, 255)

def save(arr, name):
    Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB").save(A / name, optimize=True)
    print("saved", name)

# ---------- dark tech background ----------
rng = np.random.default_rng(1216)
base = smooth_gradient(W, H, [(0, NAVY_0), (0.55, NAVY_1), (1, (7, 18, 34))])
glows = [
    radial_glow(W, H, 1530, 250, 620, 470, CYAN, 0.20),
    radial_glow(W, H, 260, 900, 560, 430, PINK, 0.10),
    radial_glow(W, H, 850, 560, 900, 500, (40, 100, 180), 0.10),
]
dark = vignette(add_glows(base, glows), 0.5)
dark = add_grain(dark, rng, 2.5)
img = Image.fromarray(np.clip(dark, 0, 255).astype(np.uint8), "RGB")
d = ImageDraw.Draw(img, "RGBA")
# dot grid
for x in range(48, W, 48):
    for y in range(48, H, 48):
        d.ellipse((x-1, y-1, x+1, y+1), fill=(120, 190, 230, 28))
# wave lines (whale motif)
for k, amp in enumerate((26, 44, 70)):
    pts = []
    for x in range(0, W + 20, 20):
        y = H - 150 - k * 55 + math.sin(x / 190 + k * 0.9) * amp * (0.4 + x / W)
        pts.append((x, y))
    d.line(pts, fill=(80, 160, 220, 22 + 8 * k), width=3)
img.save(A / "bg_dark.png", optimize=True)
print("saved bg_dark.png")

# ---------- paper background ----------
base = np.zeros((H, W, 3), dtype=np.float32)
base[:] = PAPER
# subtle warm gradient
base += radial_glow(W, H, 1600, 160, 900, 700, (255, 250, 235), 0.30)
base += radial_glow(W, H, 150, 1000, 700, 500, (205, 224, 235), 0.20)
# fibre noise
fib = rng.normal(0, 2.0, (H, W)).astype(np.float32)
paper = add_grain(base, rng, 3.0)
img = Image.fromarray(np.clip(paper, 0, 255).astype(np.uint8), "RGB")
d = ImageDraw.Draw(img, "RGBA")
# ruled lines
for y in range(96, H, 54):
    d.line([(0, y), (W, y)], fill=(64, 110, 150, 24), width=1)
# blue margin
d.line([(86, 0), (86, H)], fill=(210, 90, 110, 34), width=2)
# faint dot grid
for x in range(140, W, 60):
    for y in range(70, H, 60):
        d.ellipse((x-1, y-1, x+1, y+1), fill=(40, 100, 150, 26))
# corner registration marks
for (x, y) in ((34, 34), (W-34, 34), (34, H-34), (W-34, H-34)):
    d.line([(x-12, y), (x+12, y)], fill=(30, 80, 120, 70), width=2)
    d.line([(x, y-12), (x, y+12)], fill=(30, 80, 120, 70), width=2)
img.save(A / "bg_paper.png", optimize=True)
print("saved bg_paper.png")

# ---------- night background (bridge) ----------
base = smooth_gradient(W, H, [(0, (7, 12, 26)), (0.45, (15, 26, 48)), (1, (20, 22, 36))])
night = add_glows(base, [
    radial_glow(W, H, 1480, 380, 420, 420, (255, 225, 170), 0.40),
    radial_glow(W, H, 1480, 380, 900, 700, (120, 160, 230), 0.12),
    radial_glow(W, H, 300, 900, 700, 450, (90, 130, 210), 0.10),
])
night = vignette(night, 0.6)
img = Image.fromarray(np.clip(night, 0, 255).astype(np.uint8), "RGB")
d = ImageDraw.Draw(img, "RGBA")
# stars
for _ in range(420):
    x = int(rng.integers(0, W)); y = int(rng.integers(0, H))
    r = int(rng.integers(1, 3)) if rng.random() < 0.9 else 3
    a = int(rng.integers(30, 130))
    d.ellipse((x-r, y-r, x+r, y+r), fill=(255, 245, 220, a))
# moon halo
d.ellipse((1390, 290, 1570, 470), fill=(255, 240, 205, 26))
d.ellipse((1420, 320, 1540, 440), fill=(255, 243, 210, 48))
img.save(A / "bg_night.png", optimize=True)
print("saved bg_night.png")

# ---------- mood (chorus 2) background ----------
base = smooth_gradient(W, H, [(0, (8, 15, 32)), (0.5, (18, 25, 52)), (1, (12, 17, 36))])
mood = add_glows(base, [
    radial_glow(W, H, 240, 220, 700, 520, PINK, 0.17),
    radial_glow(W, H, 1700, 820, 700, 500, CYAN, 0.16),
    radial_glow(W, H, 960, 540, 900, 480, (120, 80, 220), 0.08),
])
mood = vignette(mood, 0.45)
img = Image.fromarray(np.clip(mood, 0, 255).astype(np.uint8), "RGB")
d = ImageDraw.Draw(img, "RGBA")
# diagonal halftone stripes over right side
for y in range(-H, H + W, 26):
    d.line([(0, y), (W, y + W)], fill=(255, 255, 255, 7), width=1)
img.save(A / "bg_mood.png", optimize=True)
print("saved bg_mood.png")

# ---------- final hero backdrop (for cover / end) ----------
base = smooth_gradient(W, H, [(0, (5, 13, 28)), (0.6, (10, 30, 55)), (1, (6, 16, 32))])
fin = add_glows(base, [
    radial_glow(W, H, 500, 300, 800, 600, (70, 150, 255), 0.20),
    radial_glow(W, H, 1600, 780, 700, 520, PINK, 0.10),
])
fin = vignette(fin, 0.5)
fin = add_grain(fin, rng, 2.2)
save(fin, "bg_final.png")
