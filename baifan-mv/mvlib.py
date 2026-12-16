
"""Small drawing toolkit for the 白饭 MV (Pillow + numpy; no heavy dependencies)."""
import math, pathlib, sys
from functools import lru_cache
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = pathlib.Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
W, H = 1920, 1080

CREAM = (255, 244, 220)
PAPER = (246, 236, 216)
PAPER_INK = (26, 48, 74)
CYAN = (110, 225, 255)
BLUE = (76, 142, 255)
PINK = (255, 146, 190)
PINK_D = (255, 94, 140)
YELLOW = (255, 222, 128)
GREEN = (118, 240, 190)
RED = (255, 84, 110)
MUTED = (136, 162, 190)
WHITE = (255, 255, 255)

FONT_PATHS = {
    "sans": r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
    "serif": r"C:\Windows\Fonts\NotoSerifSC-VF.ttf",
    "kai": r"C:\Windows\Fonts\simkai.ttf",
    "mono": r"C:\Windows\Fonts\consola.ttf",
    "monob": r"C:\Windows\Fonts\consolab.ttf",
}

@lru_cache(maxsize=600)
def get_font(family, size, weight="Regular"):
    path = FONT_PATHS.get(family, FONT_PATHS["sans"])
    if family == "mono" and weight in ("Bold", "Black"):
        path = FONT_PATHS["monob"]
    f = ImageFont.truetype(path, int(size))
    if family in ("sans", "serif"):
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
    return f

PUNCT = set("，。！？：；、）》」』】」』,.!?:;…—～")

@lru_cache(maxsize=1024)
def wrap_text(text, family, size, weight, max_width):
    font = get_font(family, size, weight)
    lines = []
    for para in text.split("\n"):
        if not para:
            lines.append("")
            continue
        cur = ""
        for ch in para:
            trial = cur + ch
            if not cur or font.getlength(trial) <= max_width:
                cur = trial
            else:
                if ch in PUNCT:
                    cur += ch
                else:
                    lines.append(cur)
                    cur = ch
        if cur:
            lines.append(cur)
    return tuple(lines)

@lru_cache(maxsize=260)
def text_image(text, size, fill, family="sans", weight="Bold", max_width=None,
               line_spacing=1.18, stroke_width=0, stroke_fill=None, align="left"):
    font = get_font(family, size, weight)
    lines = wrap_text(text, family, size, weight, max_width) if max_width else tuple(text.split("\n"))
    ascent, descent = font.getmetrics()
    line_h = int(round((ascent + descent) * line_spacing))
    widths = [font.getlength(l) for l in lines] or [0]
    pad = int(stroke_width) + 3
    maxw = int(math.ceil(max(widths))) if widths else 0
    iw = maxw + pad * 2
    ih = line_h * len(lines) + pad * 2
    im = Image.new("RGBA", (max(1, iw), max(1, ih)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for i, line in enumerate(lines):
        lw = font.getlength(line)
        if align == "center":
            x = (iw - lw) / 2
        elif align == "right":
            x = iw - pad - lw
        else:
            x = pad
        y = pad + i * line_h
        st = stroke_width
        sf = stroke_fill or (0, 0, 0, 255)
        if st:
            d.text((x, y), line, font=font, fill=fill, stroke_width=st, stroke_fill=sf)
        else:
            d.text((x, y), line, font=font, fill=fill)
    return im

def alpha_scale(src, alpha):
    if alpha >= 0.999:
        return src
    a = src.getchannel("A").point(lambda v: max(0, min(255, int(v * alpha))))
    out = src.copy()
    out.putalpha(a)
    return out

def paste_rgba(dst, src, x, y, alpha=1.0, anchor="lt"):
    if alpha <= 0.003:
        return
    w, h = src.size
    if anchor[0] == "m":
        x -= w / 2
    elif anchor[0] == "r":
        x -= w
    if anchor[1] == "m":
        y -= h / 2
    elif anchor[1] == "b":
        y -= h
    x, y = int(round(x)), int(round(y))
    if src.mode != "RGBA":
        src = src.convert("RGBA")
    if alpha < 0.999:
        src = alpha_scale(src, alpha)
    mask = src.getchannel("A")
    dst.paste(src, (x, y), mask)

def put_text(dst, text, x, y, size, fill, family="sans", weight="Bold", alpha=1.0,
             anchor="lt", max_width=None, line_spacing=1.18, stroke_width=0,
             stroke_fill=None, align="left"):
    im = text_image(text, size, fill, family, weight, max_width, line_spacing,
                    stroke_width, stroke_fill, align)
    paste_rgba(dst, im, x, y, alpha, anchor)
    return im.size

def rot_text(text, size, fill, angle, family="sans", weight="Black", stroke_width=0,
             stroke_fill=None, alpha=1.0):
    im = text_image(text, size, fill, family, weight, None, 1.12, stroke_width, stroke_fill, "left")
    r = im.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    return alpha_scale(r, alpha)

def panel(img, box, fill, radius=24, outline=None, width=2, shadow=None, shadow_offset=(0, 10),
          shadow_radius=None):
    d = ImageDraw.Draw(img, "RGBA")
    x0, y0, x1, y1 = box
    if shadow:
        sr = shadow_radius or radius
        for k, a in ((1.0, 0.34), (0.55, 0.22)):
            off = shadow_offset[1] * k
            d.rounded_rectangle((x0 - 4, y0 - 2 + off, x1 + 4, y1 + 4 + off), radius=sr,
                                fill=(0, 0, 0, int(shadow * a)))
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)

def ease_out(t):
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3

def ease_in_out(t):
    t = max(0.0, min(1.0, t))
    return 3 * t * t - 2 * t * t * t

def prog(t, start, dur):
    if dur <= 0:
        return 1.0 if t >= start else 0.0
    return max(0.0, min(1.0, (t - start) / dur))

def fade_visible(t, start, in_d=0.25, out_start=None, out_d=0.25):
    a = prog(t, start, in_d)
    a = ease_out(a)
    if out_start is not None:
        a *= 1.0 - ease_in_out(prog(t, out_start, out_d))
    return a

# ------------------------------------------------------------------ icons
def _rgba(c, a=255):
    return (c[0], c[1], c[2], a) if len(c) == 3 else c

def draw_icon(img, kind, cx, cy, size, color, width=4, fill=None):
    d = ImageDraw.Draw(img, "RGBA")
    col = _rgba(color)
    fcol = _rgba(fill) if fill is not None else None
    s = size
    if kind == "chat":
        d.rounded_rectangle((cx - s/2, cy - s*0.36, cx + s/2, cy + s*0.28), radius=s*0.18,
                            outline=col, width=width, fill=fcol)
        d.polygon([(cx - s*0.22, cy + s*0.26), (cx - s*0.34, cy + s*0.48), (cx - s*0.02, cy + s*0.26)], fill=fcol if fill is not None else None, outline=col)
        for dx in (-0.22, 0, 0.22):
            d.ellipse((cx + dx*s - 3, cy - 3, cx + dx*s + 3, cy + 3), fill=col)
    elif kind == "eye":
        d.arc((cx - s/2, cy - s/2, cx + s/2, cy + s*0.35), 180, 360, fill=col, width=width)
        d.arc((cx - s/2, cy - s*0.35, cx + s/2, cy + s/2), 0, 180, fill=col, width=width)
        d.ellipse((cx - s*0.16, cy - s*0.16, cx + s*0.16, cy + s*0.16), outline=col, width=width)
        d.ellipse((cx - s*0.05, cy - s*0.05, cx + s*0.05, cy + s*0.05), fill=col)
    elif kind == "note":
        d.rounded_rectangle((cx - s*0.38, cy - s*0.48, cx + s*0.38, cy + s*0.48), radius=s*0.08, outline=col, width=width, fill=fcol)
        for i in range(3):
            y = cy - s*0.25 + i*s*0.22
            d.line((cx - s*0.24, y, cx + s*0.24, y), fill=col, width=max(2, width-1))
    elif kind == "book":
        d.line((cx, cy - s*0.33, cx, cy + s*0.38), fill=col, width=width)
        d.rounded_rectangle((cx - s*0.46, cy - s*0.36, cx - s*0.02, cy + s*0.36), radius=s*0.05, outline=col, width=width, fill=fcol)
        d.rounded_rectangle((cx + s*0.02, cy - s*0.36, cx + s*0.46, cy + s*0.36), radius=s*0.05, outline=col, width=width, fill=fcol)
        for i in range(3):
            y = cy - s*0.15 + i*s*0.17
            d.line((cx - s*0.34, y, cx - s*0.14, y), fill=col, width=2)
            d.line((cx + s*0.14, y, cx + s*0.34, y), fill=col, width=2)
    elif kind == "cube":
        top = [(cx, cy - s*0.48), (cx + s*0.44, cy - s*0.24), (cx, cy), (cx - s*0.44, cy - s*0.24)]
        left = [(cx - s*0.44, cy - s*0.24), (cx, cy), (cx, cy + s*0.48), (cx - s*0.44, cy + s*0.24)]
        right = [(cx + s*0.44, cy - s*0.24), (cx, cy), (cx, cy + s*0.48), (cx + s*0.44, cy + s*0.24)]
        d.polygon(top, outline=col, fill=fcol)
        d.polygon(left, outline=col, fill=fcol)
        d.polygon(right, outline=col, fill=fcol)
        d.line(top, fill=col, width=width); d.line(left, fill=col, width=width); d.line(right, fill=col, width=width)
    elif kind == "clock":
        d.ellipse((cx - s/2, cy - s/2, cx + s/2, cy + s/2), outline=col, width=width, fill=fcol)
        d.line((cx, cy, cx, cy - s*0.33), fill=col, width=width)
        d.line((cx, cy, cx + s*0.26, cy + s*0.12), fill=col, width=width)
        d.ellipse((cx-4, cy-4, cx+4, cy+4), fill=col)
    elif kind == "heart":
        pts = []
        for i in range(90):
            t = i / 90 * 2 * math.pi
            x = 16 * math.sin(t) ** 3
            y = 13 * math.cos(t) - 5 * math.cos(2*t) - 2 * math.cos(3*t) - math.cos(4*t)
            pts.append((cx + x * s / 36, cy - y * s / 36))
        if fill is not None:
            d.polygon(pts, fill=fcol, outline=col)
        else:
            d.line(pts + [pts[0]], fill=col, width=width, joint="curve")
    elif kind == "music":
        d.ellipse((cx - s*0.44, cy + s*0.18, cx - s*0.16, cy + s*0.42), outline=col, width=width, fill=fcol)
        d.ellipse((cx + s*0.02, cy + s*0.06, cx + s*0.3, cy + s*0.3), outline=col, width=width, fill=fcol)
        d.line((cx - s*0.2, cy + s*0.3, cx - s*0.2, cy - s*0.38), fill=col, width=width)
        d.line((cx + s*0.26, cy + s*0.18, cx + s*0.26, cy - s*0.46), fill=col, width=width)
        d.line((cx - s*0.2, cy - s*0.38, cx + s*0.26, cy - s*0.46), fill=col, width=width)
    elif kind == "lock":
        d.rounded_rectangle((cx - s*0.34, cy - s*0.05, cx + s*0.34, cy + s*0.46), radius=s*0.08, outline=col, width=width, fill=fcol)
        d.arc((cx - s*0.24, cy - s*0.5, cx + s*0.24, cy + s*0.05), 180, 360, fill=col, width=width)
        d.ellipse((cx-4, cy + s*0.14, cx+4, cy + s*0.14+8), fill=col)
    elif kind == "trash":
        d.rounded_rectangle((cx - s*0.3, cy - s*0.26, cx + s*0.3, cy + s*0.46), radius=s*0.06, outline=col, width=width, fill=fcol)
        d.line((cx - s*0.4, cy - s*0.32, cx + s*0.4, cy - s*0.32), fill=col, width=width)
        d.line((cx - s*0.15, cy - s*0.42, cx + s*0.15, cy - s*0.42), fill=col, width=width)
        for dx in (-0.14, 0, 0.14):
            d.line((cx + dx*s, cy - s*0.14, cx + dx*s, cy + s*0.32), fill=col, width=2)
    elif kind == "star":
        pts = []
        for i in range(10):
            ang = -math.pi/2 + i*math.pi/5
            rad = s*0.5 if i % 2 == 0 else s*0.22
            pts.append((cx + rad*math.cos(ang), cy + rad*math.sin(ang)))
        d.polygon(pts, outline=col, fill=fcol)
    elif kind == "spark":
        for ang in (0, 90):
            pass
        d.line((cx - s*0.5, cy, cx + s*0.5, cy), fill=col, width=width)
        d.line((cx, cy - s*0.5, cx, cy + s*0.5), fill=col, width=width)
        d.line((cx - s*0.3, cy - s*0.3, cx + s*0.3, cy + s*0.3), fill=col, width=max(1,width-2))
        d.line((cx - s*0.3, cy + s*0.3, cx + s*0.3, cy - s*0.3), fill=col, width=max(1,width-2))
    elif kind == "calendar":
        d.rounded_rectangle((cx - s*0.44, cy - s*0.38, cx + s*0.44, cy + s*0.44), radius=s*0.08, outline=col, width=width, fill=fcol)
        d.line((cx - s*0.44, cy - s*0.14, cx + s*0.44, cy - s*0.14), fill=col, width=width)
        for dx in (-0.24, 0.24):
            d.line((cx + dx*s, cy - s*0.5, cx + dx*s, cy - s*0.28), fill=col, width=width)
        for i in range(3):
            for j in range(3):
                d.ellipse((cx - s*0.24 + j*s*0.22 - 2, cy + s*0.02 + i*s*0.13 - 2,
                           cx - s*0.24 + j*s*0.22 + 2, cy + s*0.02 + i*s*0.13 + 2), fill=col)
    elif kind == "wave":
        for i in range(-3, 4):
            h = (0.25 + 0.16 * (i % 3)) * s
            d.rounded_rectangle((cx + i*s*0.13 - 3, cy - h/2, cx + i*s*0.13 + 3, cy + h/2), radius=3, fill=col)
    elif kind == "arrow":
        d.line((cx - s/2, cy, cx + s/2, cy), fill=col, width=width)
        d.line((cx + s*0.16, cy - s*0.24, cx + s/2, cy), fill=col, width=width)
        d.line((cx + s*0.16, cy + s*0.24, cx + s/2, cy), fill=col, width=width)
    elif kind == "tear":
        d.ellipse((cx - s*0.26, cy - s*0.08, cx + s*0.26, cy + s*0.44), outline=col, width=width, fill=fcol)
        d.polygon([(cx, cy - s*0.52), (cx - s*0.25, cy + s*0.14), (cx + s*0.25, cy + s*0.14)], fill=fcol, outline=col)

# ------------------------------------------------------------------ particles
_rng = np.random.default_rng(20261216)
PARTICLES = []
for i in range(36):
    PARTICLES.append(dict(
        x=float(_rng.uniform(0, W)), y=float(_rng.uniform(0, H)),
        r=float(_rng.uniform(1.2, 4.0)), sp=float(_rng.uniform(4, 18)),
        amp=float(_rng.uniform(8, 30)), ph=float(_rng.uniform(0, 6.28)),
        a=int(_rng.integers(24, 76)),
    ))

def draw_particles(img, t, kind="bubble"):
    d = ImageDraw.Draw(img, "RGBA")
    for i, p in enumerate(PARTICLES):
        if kind == "bubble":
            x = p["x"] + math.sin(t * 0.35 + p["ph"]) * p["amp"]
            y = (p["y"] - t * p["sp"]) % (H + 80) - 40
            r = p["r"] * 1.6
            d.ellipse((x - r, y - r, x + r, y + r), outline=(130, 215, 255, p["a"]), width=2)
        elif kind == "ink":
            x = p["x"] + math.sin(t * 0.25 + p["ph"]) * p["amp"]
            y = (p["y"] - t * p["sp"] * 0.35) % H
            r = p["r"] * 0.7
            d.ellipse((x - r, y - r, x + r, y + r), fill=(54, 104, 150, p["a"] // 2))
        elif kind == "star":
            x = p["x"]; y = p["y"]
            tw = 0.5 + 0.5 * math.sin(t * 1.3 + p["ph"] * 2)
            r = p["r"] * (0.6 + 0.8 * tw)
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 244, 215, int(p["a"] * (0.4 + 0.6 * tw))))
        elif kind == "heart":
            x = p["x"] + math.sin(t * 0.4 + p["ph"]) * p["amp"]
            y = (p["y"] - t * p["sp"] * 1.4) % (H + 80) - 40
            s = p["r"] * 5
            d.ellipse((x - s/2, y - s/3, x + s/2, y + s/2), outline=(255, 146, 190, p["a"]), width=2)
            d.polygon([(x - s*0.46, y + s*0.16), (x, y + s*0.62), (x + s*0.46, y + s*0.16)],
                      outline=(255, 146, 190, p["a"]), fill=None)
