
import json, pathlib, sys
sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent
tl = json.loads((ROOT / "timeline.json").read_text(encoding="utf-8"))
L = tl["lines"]
SEC = tl["sections"]

def srt_time(t):
    t = max(0.0, t)
    h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60); ms = int(round((t - int(t)) * 1000))
    if ms >= 1000:
        s += 1; ms -= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def mmss(t):
    return f"{int(t//60):02d}:{int(t%60):02d}"

srt = []
for i, ln in enumerate(L, 1):
    srt.append(f"{i}\n{srt_time(ln['start'])} --> {srt_time(ln['end'])}\n{ln['text']}\n")
(ROOT / "字幕_白饭使用说明书.srt").write_text("\n".join(srt), encoding="utf-8")

lines = ["# 《白饭使用说明书》歌词", "", "> 时间取自 timeline.json（成片口播时间）。", ""]
for sec in SEC:
    lines.append(f"## {sec['label']}  ·  {mmss(sec['start'])} – {mmss(sec['end'])}")
    lines.append("")
    for ln in L:
        if ln["section"] == sec["id"]:
            lines.append(f"- {mmss(ln['start'])}  {ln['text']}")
    if not any(ln["section"] == sec["id"] for ln in L):
        lines.append("（纯配乐）")
    lines.append("")
(ROOT / "歌词_白饭使用说明书.md").write_text("\n".join(lines), encoding="utf-8")
print("srt lines", len(L))
print("duration", tl["total"])
