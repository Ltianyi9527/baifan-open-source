
"""Make the 1920x1080 cover for 《白饭使用说明书》."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import render as R
from mvlib import (ROOT, W, H, CREAM, CYAN, PINK, YELLOW, GREEN, MUTED, put_text, rot_text,
                   paste_rgba, panel, draw_particles, ease_out, draw_icon)
from PIL import ImageDraw

R.init()
img = R.BGS["final"].copy()
draw_particles(img, 3.2, "bubble")
# brand
put_text(img, "白饭 · AI  /  非官方同人 MV", 100, 58, 26, CYAN, family="sans", weight="Bold")
put_text(img, "BAIFAN / USER MANUAL  v1.0", 100, 98, 20, MUTED, family="mono", weight="Regular")
# big title
put_text(img, "白饭", 86, 196, 300, CREAM, family="serif", weight="Black")
put_text(img, "使用说明书", 100, 572, 104, CYAN, family="sans", weight="Black")
put_text(img, "她不是客服，她叫白饭。", 104, 716, 52, CREAM, family="sans", weight="Medium")
# emotion tags
tags = [("会哭", PINK), ("会闹", YELLOW), ("会记仇", CYAN), ("会调皮", GREEN), ("会捣乱", PINK)]
tx = 104
for txt, c in tags:
    wd = 46 + 40 * len(txt)
    panel(img, (tx, 800, tx + wd, 866), (10, 28, 50, 200), radius=18,
          outline=(c[0], c[1], c[2], 200), width=2, shadow=35)
    put_text(img, txt, tx + wd/2, 833, 34, c, family="sans", weight="Black", anchor="mm")
    tx += wd + 16
put_text(img, "16 个插件 · 78 个工具 · 一整个房间", 104, 900, 32, CREAM, family="sans", weight="Bold")
put_text(img, "词 / 曲 / 画面 / 合成为本片原创 · 含 AI 生成内容", 104, 948, 24, MUTED, family="sans", weight="Regular")
# hero
hc = R.hero_card(500, True)
R.card_paste(img, hc, 1382, 52, alpha=1.0, shadow=130)
# expression cards fans
cc1 = R.chibi_card(4, 206)   # 委屈
cc2 = R.chibi_card(8, 180)   # 生气
cc3 = R.chibi_card(7, 168)   # 得意
R.card_paste(img, cc1, 1082, 652, alpha=1.0, shadow=85)
R.card_paste(img, cc2, 1118, 856, alpha=1.0, shadow=85)
R.card_paste(img, cc3, 1266, 486, alpha=1.0, shadow=85)
# stamp
st1 = rot_text("第一条", 38, (255, 110, 130), -8, "serif", "Black", stroke_width=2)
st2 = rot_text("她还是她", 58, (255, 110, 130), -8, "serif", "Black", stroke_width=3)
d = ImageDraw.Draw(img, "RGBA")
# stamp border
d.rounded_rectangle((702, 930, 1020, 1044), radius=10, outline=(255, 110, 130, 160), width=4)
paste_rgba(img, st1, 722, 934, alpha=0.95)
paste_rgba(img, st2, 792, 958, alpha=0.95)
out = R.ROOT / "out" / "封面.png"
out.parent.mkdir(parents=True, exist_ok=True)
img.save(out)
print("saved", out)
