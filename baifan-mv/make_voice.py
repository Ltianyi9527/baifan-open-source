
"""Generate 白饭 MV voice lines with the existing warm TTS service and build the timeline.

Uses the already-running 127.0.0.1:9881/speak service (style yousu).
No models are loaded here; no new GPU memory is allocated by this script.
"""
import json, math, os, pathlib, subprocess, sys, time, urllib.request, wave

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
API = os.environ.get("TTS_URL", "http://127.0.0.1:9881/speak")
RAW = ROOT / "audio" / "raw"
PROC = ROOT / "audio" / "voice"
RAW.mkdir(parents=True, exist_ok=True)
PROC.mkdir(parents=True, exist_ok=True)

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

def speak(text, style, instruct):
    body = {"text": text, "style": style}
    if instruct:
        body["instruct"] = instruct
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(API, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()

def duration(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())

def process(raw_path, proc_path, tempo):
    af = f"atempo={tempo},highpass=f=70"
    subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(raw_path), "-af", af,
                    "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(proc_path)], check=True)

def get_line(line, style, force=False):
    raw = RAW / f"{line['id']}.wav"
    proc = PROC / f"{line['id']}.wav"
    tempo = float(line.get("tempo", 1.0))
    if force or not raw.exists() or raw.stat().st_size < 4000 or not proc.exists():
        for attempt in range(1, 5):
            try:
                t0 = time.time()
                data = speak(line["text"], style, line.get("instruct", ""))
                if len(data) < 4000:
                    raise RuntimeError(f"audio too short ({len(data)}B)")
                raw.write_bytes(data)
                process(raw, proc, tempo)
                log(f"{line['id']}: {duration(proc):.2f}s ({time.time()-t0:.1f}s) {line['text'][:28]}")
                break
            except Exception as exc:
                log(f"{line['id']} attempt {attempt} failed: {type(exc).__name__}: {exc}")
                time.sleep(5)
        else:
            raise SystemExit(f"FAILED {line['id']}")
    else:
        process(raw, proc, tempo)
    return duration(proc)

def main():
    force = "--force" in sys.argv
    script = json.loads((ROOT / "script.json").read_text(encoding="utf-8"))
    style = script["meta"]["style"]
    all_lines = []
    for sec in script["sections"]:
        for line in sec["lines"]:
            all_lines.append(line)
    extras = script.get("hook_extras", [])
    for line in all_lines + extras:
        line["_dur"] = get_line(line, style, force=force)

    bpm = float(script["meta"]["bpm"])
    beat = 60.0 / bpm
    bar = 4.0 * beat
    grid = beat / 4.0
    def snap_up(t):
        return math.ceil(round(t / grid, 6)) * grid

    timeline = {"meta": script["meta"], "bpm": bpm, "beat": beat, "bar": bar,
                "sections": [], "lines": [], "extra_audio": []}
    cursor = 0.0
    for sec in script["sections"]:
        sec_start = cursor
        t = cursor + float(sec.get("lead", 0.0))
        for line in sec["lines"]:
            t = snap_up(t)
            start = t
            end = start + line["_dur"]
            timeline["lines"].append({
                "id": line["id"], "text": line["text"], "section": sec["id"],
                "start": round(start, 4), "end": round(end, 4),
                "dur": round(line["_dur"], 4),
                "instruct": line.get("instruct", ""),
                "visual": line.get("visual", "")
            })
            t = end + float(line.get("gap_after", 0.4))
        cursor = t + float(sec.get("tail", 1.0))
        if sec.get("bar_align"):
            cursor = math.ceil(round(cursor / bar, 6)) * bar
        timeline["sections"].append({
            "id": sec["id"], "label": sec["label"],
            "start": round(sec_start, 4), "end": round(cursor, 4)
        })
    for x in extras:
        timeline["extra_audio"].append({"id": x["id"], "text": x["text"], "dur": round(x["_dur"], 4)})
    timeline["total"] = round(cursor, 4)
    (ROOT / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"timeline total = {cursor:.2f}s = {int(cursor//60)}:{cursor%60:05.2f}")
    for s in timeline["sections"]:
        log(f"  {s['id']:8s} {s['start']:7.2f} -> {s['end']:7.2f} ({s['end']-s['start']:.1f}s) {s['label']}")

if __name__ == "__main__":
    main()
