
"""Original score + vocal mix for 《白饭使用说明书》.
Everything is synthesized with numpy; no samples, no new models.
"""
import json, math, os, pathlib, subprocess, sys, time, wave
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
# 默认是干净版（干声、无回声、无叠层）；加 --spatial 才重做旧的空间感版。
SPATIAL = "--spatial" in sys.argv
SUFFIX = "_spatial" if SPATIAL else ""
ROOT = pathlib.Path(__file__).resolve().parent
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
SR = 48000
TIMELINE = json.loads((ROOT / "timeline.json").read_text(encoding="utf-8"))
TOTAL = float(TIMELINE["total"])
SEC = {s["id"]: s for s in TIMELINE["sections"]}
LINES = TIMELINE["lines"]
BPM = float(TIMELINE["bpm"])
BEAT = 60.0 / BPM
BAR = 4.0 * BEAT
STEP = BEAT / 4.0
N = int(round(TOTAL * SR))
rng = np.random.default_rng(1216)

def log(*a):
    print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)

def midi_hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)

# ---------------------------------------------------------------- DSP helpers
def fade_edges(x, ms=6):
    n = int(SR * ms / 1000)
    if n * 2 < len(x):
        x[:n] *= np.linspace(0, 1, n)
        x[-n:] *= np.linspace(1, 0, n)
    return x

def add(buf, x, t, gain=1.0, pan=0.0):
    if t < 0:
        x = x[int(-t * SR):]
        t = 0.0
    i = int(round(t * SR))
    if i >= len(buf):
        return
    j = min(len(buf), i + len(x))
    seg = x[: j - i] * gain
    p = max(-1.0, min(1.0, pan))
    gl = math.cos((p + 1) * math.pi / 4)
    gr = math.sin((p + 1) * math.pi / 4)
    buf[i:j, 0] += (seg * gl).astype(np.float32)
    buf[i:j, 1] += (seg * gr).astype(np.float32)

def add_center(buf, x, t, gain=1.0):
    add(buf, x, t, gain, 0.0)

def hp_noise(n, strength=1.0):
    x = rng.standard_normal(n + 2).astype(np.float32)
    y = x[2:] - 2 * x[1:-1] + x[:-2]
    return y * strength

def env_ar(n, attack, release):
    a = max(1, int(attack * SR)); r = max(1, int(release * SR))
    e = np.ones(n, dtype=np.float32)
    a = min(a, n); r = min(r, n)
    e[:a] = np.linspace(0, 1, a) ** 0.8
    e[-r:] *= np.linspace(1, 0, r) ** 1.4
    return e

# ---------------------------------------------------------------- instruments
def kick(f0=150.0, f1=48.0, decay=0.28, dur=0.42, click=0.35):
    n = int(dur * SR); t = np.arange(n) / SR
    f = f1 + (f0 - f1) * np.exp(-t / 0.035)
    ph = 2 * math.pi * np.cumsum(f) / SR
    body = np.sin(ph) * np.exp(-t / decay)
    ck = rng.standard_normal(n) * np.exp(-t / 0.0035) * click
    y = (body + ck).astype(np.float32)
    y = fade_edges(y, 4)
    return y

def snare(dur=0.28):
    n = int(dur * SR); t = np.arange(n) / SR
    nz = hp_noise(n, 0.45)
    # band shape: body around 1-6k using extra smoothing
    for _ in range(2):
        nz = (nz + np.roll(nz, 1)) * 0.5
    env = np.exp(-t / 0.075)
    tone = np.sin(2 * math.pi * 185 * t) * np.exp(-t / 0.045) * 0.35
    y = (nz * env * 0.62 + tone).astype(np.float32)
    return fade_edges(y, 5)

def clap(dur=0.3):
    n = int(dur * SR)
    y = np.zeros(n, dtype=np.float32)
    for off, g in ((0.0, 0.9), (0.012, 0.7), (0.026, 0.55), (0.040, 0.4)):
        L = int(0.09 * SR)
        t = np.arange(L) / SR
        b = hp_noise(L, 0.35) * np.exp(-t / 0.022) * g
        i = int(off * SR)
        y[i:i + min(L, n - i)] += b[: min(L, n - i)]
    return fade_edges(y, 4)

def hat(open_=False):
    dur = 0.22 if open_ else 0.06
    n = int(dur * SR); t = np.arange(n) / SR
    y = hp_noise(n, 0.22) * np.exp(-t / (0.075 if open_ else 0.018))
    return fade_edges(y.astype(np.float32), 2)

def crash(dur=2.2):
    n = int(dur * SR); t = np.arange(n) / SR
    y = hp_noise(n, 0.2) * np.exp(-t / 0.55)
    return fade_edges(y.astype(np.float32), 10)

def riser(dur=2.2):
    n = int(dur * SR); t = np.arange(n) / SR
    nz = hp_noise(n, 0.2)
    # crude upward spectral feel: amplitude ramp + lowpass-ish moving smoothing increasing
    ramp = (t / dur) ** 2.2
    # combine noise with rising sines
    f = 40 + 130 * (t / dur) ** 2
    ph = 2 * math.pi * np.cumsum(f) / SR
    y = nz * ramp * 0.55 + np.sin(ph) * ramp * 0.28
    return fade_edges(y.astype(np.float32), 10)

def boom(dur=2.0):
    n = int(dur * SR); t = np.arange(n) / SR
    f = 36 + 55 * np.exp(-t / 0.09)
    ph = 2 * math.pi * np.cumsum(f) / SR
    y = np.sin(ph) * np.exp(-t / 0.5)
    return fade_edges(y.astype(np.float32), 10)

def bell(midi, dur=1.5, bright=1.0):
    f = midi_hz(midi); n = int(dur * SR); t = np.arange(n) / SR
    out = np.zeros(n, dtype=np.float32)
    for ratio, amp, dec in ((1.0, 1.0, 1.0), (2.005, 0.38, 0.62), (3.01, 0.18, 0.45),
                            (4.18, 0.09, 0.3), (5.45, 0.045, 0.2)):
        ff = f * ratio
        if ff > SR * 0.45:
            continue
        out += amp * np.exp(-t / (dur * dec * 0.45)) * np.sin(2 * math.pi * ff * t + rng.uniform(0, 6.28))
    out *= bright
    return fade_edges(out, 5)

def pluck(midi, dur=0.28, bright=1.0):
    f = midi_hz(midi); n = int(dur * SR); t = np.arange(n) / SR
    env = np.exp(-t / (dur * 0.34))
    out = (np.sin(2 * math.pi * f * t) + 0.35 * np.sin(4 * math.pi * f * t) +
           0.16 * np.sin(6 * math.pi * f * t) * bright) * env
    return fade_edges(out.astype(np.float32), 3)

def bass_note(midi, dur):
    f = midi_hz(midi); n = max(1, int(dur * SR)); t = np.arange(n) / SR
    env = np.ones(n, dtype=np.float32)
    a = min(n, int(0.012 * SR)); r = min(n, int(0.06 * SR))
    env[:a] = np.linspace(0, 1, a)
    env[-r:] *= np.linspace(1, 0, r)
    w = 2 * math.pi * f * t
    y = (np.sin(w) + 0.42 * np.sin(2 * w) + 0.22 * np.sin(3 * w) +
         0.10 * np.sin(4 * w) + 0.35 * np.sin(0.5 * w)) * env
    y = np.tanh(y * 1.2) / 1.2
    return fade_edges(y.astype(np.float32), 5)

def pad_chord(notes, dur, attack=0.5, release=0.8, bright=0.6):
    n = int(dur * SR); t = np.arange(n) / SR
    out = np.zeros(n, dtype=np.float32)
    for m in notes:
        f = midi_hz(m)
        for det in (-0.0028, 0.0, 0.0031):
            ph = rng.uniform(0, 6.28)
            w = 2 * math.pi * f * (1 + det) * t + ph
            out += (np.sin(w) + bright * 0.28 * np.sin(2 * w) + bright * 0.12 * np.sin(3 * w))
    out /= max(len(notes) * 3, 1)
    out *= env_ar(n, attack, release)
    return out.astype(np.float32)

# ---------------------------------------------------------------- harmony
CHORDS = {
    "Fmaj9":  {"pad": [53, 57, 60, 64, 67], "bass": 41, "arp": [65, 69, 72, 76, 79]},
    "Dm7":    {"pad": [50, 53, 57, 60, 64], "bass": 38, "arp": [62, 65, 69, 72, 76]},
    "Bbmaj7": {"pad": [46, 50, 53, 57, 60], "bass": 34, "arp": [58, 62, 65, 69, 72]},
    "C7":     {"pad": [48, 52, 55, 58, 60], "bass": 36, "arp": [60, 64, 67, 70, 72]},
    "C6":     {"pad": [48, 52, 55, 57, 60], "bass": 36, "arp": [60, 64, 67, 72, 76]},
    "Am7":    {"pad": [45, 48, 52, 55, 60], "bass": 33, "arp": [57, 60, 64, 67, 72]},
}
PROG = {
    "intro":   ["Fmaj9", "Fmaj9", "Bbmaj7", "C6"],
    "verse1":  ["Fmaj9", "Dm7", "Bbmaj7", "C7"],
    "chorus1": ["Dm7", "Bbmaj7", "Fmaj9", "C6"],
    "verse2":  ["Fmaj9", "Dm7", "Bbmaj7", "C7"],
    "chorus2": ["Dm7", "Bbmaj7", "Fmaj9", "C6"],
    "bridge":  ["Bbmaj7", "C6", "Dm7", "Am7"],
    "final":   ["Fmaj9", "C6", "Dm7", "Bbmaj7"],
    "outro":   ["Fmaj9", "Dm7", "Bbmaj7", "Fmaj9"],
    "credits": ["Bbmaj7", "C6", "Fmaj9", "Fmaj9"],
}
PROFILE = {
    "intro":   dict(kick="none", snare="none", hats="light", bass="long", pad=0.8, arp="sparse", bell="sparse", clap=0.0),
    "verse1":  dict(kick="verse", snare="verse", hats="16", bass="verse", pad=1.0, arp="eighth", bell="quarter", clap=0.0),
    "chorus1": dict(kick="four", snare="chorus", hats="16", bass="chorus", pad=1.0, arp="sixteenth", bell="eighth", clap=0.8),
    "verse2":  dict(kick="verse2", snare="verse", hats="16", bass="verse2", pad=1.0, arp="eighth", bell="quarter", clap=0.0),
    "chorus2": dict(kick="four", snare="chorus", hats="16", bass="chorus", pad=1.0, arp="sixteenth", bell="eighth", clap=0.8),
    "bridge":  dict(kick="heart", snare="none", hats="tick", bass="long", pad=1.1, arp="sparse", bell="soft", clap=0.0),
    "final":   dict(kick="four", snare="chorus", hats="16", bass="final", pad=1.0, arp="sixteenth", bell="eighth", clap=0.9),
    "outro":   dict(kick="none", snare="none", hats="none", bass="long", pad=0.9, arp="sparse", bell="soft", clap=0.0),
    "credits": dict(kick="none", snare="none", hats="none", bass="long", pad=0.8, arp="sparse", bell="soft", clap=0.0),
}

# Precompute one-shots
KICK = kick(); KICK_SOFT = kick(f0=110, f1=42, decay=0.24, click=0.15)
SNARE = snare(); CLAP = clap(); CRASH = crash(); BOOM = boom()
HAT_CLOSED = hat(False); HAT_OPEN = hat(True)
BELL_CACHE = {}
def get_bell(midi, dur=1.5):
    key = (midi, round(dur, 2))
    if key not in BELL_CACHE:
        BELL_CACHE[key] = bell(midi, dur)
    return BELL_CACHE[key]
PLUCK_CACHE = {}
def get_pluck(midi, dur=0.28):
    key = (midi, round(dur, 2))
    if key not in PLUCK_CACHE:
        PLUCK_CACHE[key] = pluck(midi, dur)
    return PLUCK_CACHE[key]

MUSIC = np.zeros((N, 2), dtype=np.float32)

def section_bars(sec_id):
    s = SEC.get(sec_id)
    if not s:
        return []
    start, end = float(s["start"]), float(s["end"])
    bars = []
    j = 0
    t = start
    while t < end - 0.04:
        bars.append((j, t))
        j += 1
        t = start + j * BAR
    return bars

# ---------------------------------------------------------------- write music
log("synthesizing score ...")
section_ids = [s["id"] for s in TIMELINE["sections"]]
for sec_id in section_ids:
    sec = SEC[sec_id]
    prof = PROFILE.get(sec_id, PROFILE["outro"])
    prog = PROG.get(sec_id, PROG["outro"])
    start, end = float(sec["start"]), float(sec["end"])
    bars = section_bars(sec_id)
    nb = len(bars)
    for bi, bt in bars:
        ch = CHORDS[prog[bi % len(prog)]]
        # pad chord (let it overlap the bar slightly)
        pad = pad_chord(ch["pad"], BAR + 0.18, attack=min(0.55, BAR * 0.22), release=0.55,
                        bright=0.45 + 0.2 * (prof["pad"] > 0.9))
        add(MUSIC, pad, bt, gain=0.11 * prof["pad"], pan=-0.16)
        # a light high pad in choruses/final
        if sec_id in ("chorus1", "chorus2", "final"):
            hi = pad_chord([m + 12 for m in ch["pad"][:3]], BAR + 0.12, attack=0.4, release=0.4, bright=0.25)
            add(MUSIC, hi, bt, gain=0.035, pan=0.25)
        # bass
        if prof["bass"] == "long":
            add(MUSIC, bass_note(ch["bass"], BAR * 0.93), bt, gain=0.24, pan=0.0)
            if sec_id == "bridge":
                add(MUSIC, bass_note(ch["bass"] + 12, BAR * 0.5), bt + BAR * 0.5, gain=0.10)
        elif prof["bass"] in ("verse", "verse2"):
            pattern = [(0, ch["bass"], 3), (6, ch["bass"], 2), (8, ch["bass"], 3), (14, ch["bass"] + (12 if bi % 2 else 7), 2)]
            if prof["bass"] == "verse2":
                pattern = [(0, ch["bass"], 3), (3, ch["bass"], 2), (6, ch["bass"], 2), (8, ch["bass"], 3), (11, ch["bass"] + 12, 2), (14, ch["bass"], 2)]
            for step, note, ln in pattern:
                add(MUSIC, bass_note(note, ln * STEP), bt + step * STEP, gain=0.25)
        elif prof["bass"] in ("chorus", "final"):
            pattern = [(0, ch["bass"], 2), (2, ch["bass"], 2), (4, ch["bass"] + 12, 2), (6, ch["bass"], 2),
                       (8, ch["bass"], 2), (10, ch["bass"], 2), (12, ch["bass"] + 12, 2), (14, ch["bass"], 2)]
            for step, note, ln in pattern:
                add(MUSIC, bass_note(note, ln * STEP), bt + step * STEP, gain=0.24)
        # drums
        if prof["kick"] == "verse":
            for step, v in ((0, 0.50), (6, 0.36), (8, 0.46), (14, 0.32)):
                add(MUSIC, KICK, bt + step * STEP, gain=v)
        elif prof["kick"] == "verse2":
            for step, v in ((0, 0.48), (3, 0.28), (8, 0.44), (11, 0.28), (14, 0.32)):
                add(MUSIC, KICK, bt + step * STEP, gain=v)
        elif prof["kick"] == "four":
            for step in (0, 4, 8, 12):
                add(MUSIC, KICK, bt + step * STEP, gain=0.48)
            if prof["bass"] == "final":
                add(MUSIC, KICK, bt + 14 * STEP, gain=0.26)
        elif prof["kick"] == "heart":
            for step, v in ((0, 0.22), (10, 0.11)):
                add(MUSIC, KICK_SOFT, bt + step * STEP, gain=v)
        if prof["snare"] == "verse":
            for step in (4, 12):
                add(MUSIC, SNARE, bt + step * STEP, gain=0.28)
        elif prof["snare"] == "chorus":
            for step in (4, 12):
                add(MUSIC, SNARE, bt + step * STEP, gain=0.30)
                if prof["clap"]:
                    add(MUSIC, CLAP, bt + step * STEP, gain=0.22 * prof["clap"], pan=0.12)
        # hats
        if prof["hats"] == "16":
            for step in range(16):
                v = 0.105 if step % 4 == 0 else (0.075 if step % 2 == 0 else 0.042)
                if step in (2, 10) and bi % 2 == 1:
                    add(MUSIC, HAT_OPEN, bt + step * STEP, gain=0.085, pan=0.18)
                else:
                    add(MUSIC, HAT_CLOSED, bt + step * STEP, gain=v, pan=-0.22 if step % 2 else 0.22)
        elif prof["hats"] == "light":
            for step in (2, 6, 10, 14):
                add(MUSIC, HAT_CLOSED, bt + step * STEP, gain=0.07, pan=0.2)
        elif prof["hats"] == "tick":
            for step in (2, 6, 10, 14):
                add(MUSIC, HAT_CLOSED, bt + step * STEP, gain=0.035, pan=-0.16)
        # arpeggio
        arp_notes = ch["arp"]
        if prof["arp"] == "sixteenth":
            for step in range(16):
                note = arp_notes[(step * 2 + bi) % len(arp_notes)]
                add(MUSIC, get_pluck(note + 12, 0.22), bt + step * STEP,
                    gain=0.045 + 0.015 * (step % 4 == 0), pan=-0.36 if step % 2 else 0.36)
        elif prof["arp"] == "eighth":
            for step in range(0, 16, 2):
                note = arp_notes[(step // 2 + bi) % len(arp_notes)]
                add(MUSIC, get_pluck(note, 0.30), bt + step * STEP, gain=0.055, pan=0.3 if step // 2 % 2 else -0.3)
        elif prof["arp"] == "sparse":
            for step, note in ((0, arp_notes[0]), (6, arp_notes[2]), (10, arp_notes[1])):
                add(MUSIC, get_pluck(note + 12, 0.5), bt + step * STEP, gain=0.045, pan=-0.2)
        # bell motif
        if prof["bell"] in ("quarter", "eighth", "soft", "sparse"):
            motif = [
                (77, 81, 84, 81, 77, 84, 86, 84),
                (81, 84, 77, 79, 81, 84, 81, 77),
                (86, 84, 81, 77, 79, 81, 84, 81),
                (77, 79, 81, 84, 81, 79, 77, 72),
            ][bi % 4]
            if prof["bell"] == "quarter":
                steps = (0, 4, 8, 12)
            elif prof["bell"] == "eighth":
                steps = (0, 2, 4, 6, 8, 10, 12, 14)
            elif prof["bell"] == "soft":
                steps = (0, 4, 8, 12)
            else:
                steps = (0, 8)
            for k, step in enumerate(steps):
                note = motif[k % len(motif)] if k < len(motif) else motif[0]
                if prof["bell"] == "soft":
                    note -= 12
                add(MUSIC, get_bell(note, 2.2), bt + step * STEP,
                    gain=0.060 if prof["bell"] == "eighth" else 0.050, pan=0.12)
        # simple piano-ish stabs in bridge
        if sec_id == "bridge":
            for step in (0, 4, 8, 12):
                add(MUSIC, get_pluck(ch["arp"][step // 4] + 12, 0.45), bt + step * STEP, gain=0.05, pan=-0.15)
        # end-of-section fill
        if bi == nb - 1 and sec_id in ("verse1", "verse2", "chorus1", "chorus2", "bridge", "final"):
            if sec_id in ("bridge", "verse1", "verse2"):
                for k in range(4):
                    add(MUSIC, SNARE, bt + (12 + k) * STEP, gain=0.10 + 0.035 * k)
            else:
                add(MUSIC, CRASH, bt + 12 * STEP, gain=0.16, pan=0.1)

# transitions: risers and impacts
for sec_id, ris_len, ris_gain in (("verse1", 2.4, 0.18), ("chorus1", 2.2, 0.26), ("verse2", 1.8, 0.16),
                                  ("chorus2", 2.2, 0.24), ("bridge", 2.0, 0.10), ("final", 2.8, 0.30)):
    if sec_id not in SEC:
        continue
    st = float(SEC[sec_id]["start"])
    r = riser(ris_len)
    add(MUSIC, r, st - ris_len, ris_gain, pan=0.0)
    add(MUSIC, BOOM, st, 0.32 if sec_id in ("chorus1", "chorus2", "final") else 0.16)
    if sec_id in ("chorus1", "chorus2", "final"):
        add(MUSIC, CRASH, st, 0.26, pan=-0.1)
        add(MUSIC, CRASH, st + 0.02, 0.18, pan=0.25)

# opening UI chime and boot ticks
for t0, note, g in ((0.45, 81, 0.10), (0.70, 84, 0.09), (0.95, 88, 0.09), (1.35, 91, 0.07)):
    add(MUSIC, get_bell(note, 2.8), t0, g, pan=-0.18)
for t0 in (2.2, 2.55, 2.9, 3.25, 3.6):
    add(MUSIC, get_pluck(96, 0.12), t0, 0.03, pan=0.3)
# final chord ring after the last section
end_sec = TIMELINE["sections"][-1]
end_t = float(end_sec["end"])
for note, g in ((77, 0.08), (81, 0.06), (84, 0.06), (89, 0.04)):
    add(MUSIC, get_bell(note, 4.8), max(0.0, end_t - 1.8), g, pan=0.15)

# global fade-in/out for the music
tvec = np.arange(N, dtype=np.float32) / SR
m_env = np.interp(tvec, [0, 0.8, max(1.0, TOTAL - 2.2), TOTAL], [0.0, 1.0, 0.95, 0.0]).astype(np.float32)
MUSIC *= m_env[:, None]

# ---------------------------------------------------------------- voices
log("mixing vocals ...")
VOICE = np.zeros(N, dtype=np.float32)
EXTRA = np.zeros((N, 2), dtype=np.float32)

def read_wav_mono(path):
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1, path
        assert w.getframerate() == SR, (path, w.getframerate())
        raw = w.readframes(w.getnframes())
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return x

def norm_voice(x, target_rms=0.16):
    if len(x) == 0:
        return x
    r = float(np.sqrt(np.mean(x * x)))
    if r > 1e-5:
        x = x * (target_rms / r)
    peak = float(np.max(np.abs(x))) or 1.0
    if peak > 0.90:
        x = x * (0.90 / peak)
    return x.astype(np.float32)

def make_ir(decay=1.2, seed=7):
    r2 = np.random.default_rng(seed)
    n = int(decay * 1.1 * SR); t = np.arange(n) / SR
    ir = r2.standard_normal(n) * np.exp(-t / (decay / 3.4))
    # simple highpass-ish and window
    for _ in range(2):
        ir = (ir + np.roll(ir, 1)) * 0.5
    ir[:int(0.012 * SR)] = 0
    ir = fade_edges(ir.astype(np.float32), 10)
    # normalise by energy (not peak) so convolution with wet=0.16 stays a subtle room
    return ir / (float(np.sqrt(np.sum(ir * ir))) or 1.0)

IR = make_ir(1.1, 7)
def reverb_mono(x, wet=0.14):
    L = len(x) + len(IR) - 1
    nfft = 1 << (L - 1).bit_length()
    y = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(IR, nfft), nfft)[:len(x)].astype(np.float32)
    return x + y * wet

line_audio = {}
for ln in LINES:
    p = ROOT / "audio" / "voice" / f"{ln['id']}.wav"
    x = read_wav_mono(p)
    x = norm_voice(x)
    x = reverb_mono(x) if SPATIAL else x
    line_audio[ln["id"]] = x
    i = int(round(float(ln["start"]) * SR))
    j = min(N, i + len(x))
    if i < N:
        VOICE[i:j] += x[: j - i]
    log(f"  {ln['id']:>3} {float(ln['start']):7.2f} -> {float(ln['end']):7.2f}  {len(x)/SR:5.2f}s")

# optional extra hook layers (e.g. "不是客服！") read from extra_mix.json
extra_plan_path = ROOT / "extra_mix.json"
extra_plan = json.loads(extra_plan_path.read_text(encoding="utf-8")) if (SPATIAL and extra_plan_path.exists()) else []
for ex in extra_plan:
    p = ROOT / "audio" / "voice" / f"{ex['id']}.wav"
    if not p.exists():
        continue
    x = norm_voice(read_wav_mono(p), target_rms=0.11)
    # stereo echo for the hook layers
    add(EXTRA, x, float(ex["start"]), float(ex.get("gain", 1.0)), float(ex.get("pan", 0.0)))
    if ex.get("echo", True):
        add(EXTRA, x * 0.30, float(ex["start"]) + 0.25, float(ex.get("gain", 1.0)), -float(ex.get("pan", 0.0)))
        add(EXTRA, x * 0.16, float(ex["start"]) + 0.5, float(ex.get("gain", 1.0)), float(ex.get("pan", 0.0)))
# active vocal rms
vr = []
for ln in LINES:
    x = line_audio[ln["id"]]
    vr.append(float(np.sqrt(np.mean(x * x))))
v_rms = float(np.sqrt(np.mean(np.square(vr)))) if vr else 0.16
m_sel = MUSIC[int(8 * SR): int(max(9, TOTAL - 3) * SR)]
m_rms = float(np.sqrt(np.mean(m_sel.astype(np.float64) ** 2))) if len(m_sel) else 0.2
log(f"vocal rms={v_rms:.4f}  music rms={m_rms:.4f}")
music_gain = 0.64 * v_rms / max(m_rms, 1e-5)
# keep music from being too loud/too quiet
music_gain = float(np.clip(music_gain, 0.35, 1.2))
log(f"music gain={music_gain:.3f}")

# duck the music while voices are active
duck = np.ones(N, dtype=np.float32)
for ln in LINES:
    a = max(0, int((float(ln["start"]) - 0.06) * SR))
    b = min(N, int((float(ln["end"]) + 0.08) * SR))
    if b > a:
        duck[a:b] = 0.70
# smooth envelope ~80ms moving average
win = max(1, int(0.09 * SR))
c = np.cumsum(np.r_[0.0, duck.astype(np.float64)])
sm = (c[win:] - c[:-win]) / win
duck = np.r_[np.ones(win // 2, dtype=np.float32), sm.astype(np.float32), np.ones(N - len(sm) - win // 2, dtype=np.float32)][:N]
MUSIC_D = MUSIC * (duck * music_gain)[:, None]

# stereo voice: center; clean mode keeps the dry TTS, spatial mode adds room
mix = np.zeros((N, 2), dtype=np.float32)
mix[:, 0] = VOICE + EXTRA[:, 0] + MUSIC_D[:, 0]
mix[:, 1] = VOICE + EXTRA[:, 1] + MUSIC_D[:, 1]
# gentle high-pass (DC blocker) and fade out
mix -= mix.mean(axis=0, keepdims=True)
# headroom before the 16-bit raw render
_peak = float(np.max(np.abs(mix))) or 1.0
if _peak > 0.98:
    mix *= 0.98 / _peak
fo = int(1.8 * SR)
mix[-fo:] *= np.linspace(1, 0, fo, dtype=np.float32)[:, None] ** 1.5

# save raw stems
def write_wav(path, st, sr=SR):
    st = np.clip(st, -1.0, 1.0)
    pcm = (st * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(pcm.tobytes())

stereo_voice = np.stack([VOICE + EXTRA[:, 0], VOICE + EXTRA[:, 1]], axis=1)
def peak_norm(st, peak=0.95):
    m = float(np.max(np.abs(st))) or 1.0
    return st * (peak / m) if m > peak else st
write_wav(ROOT / "audio" / f"voice_stem{SUFFIX}.wav", peak_norm(stereo_voice))
write_wav(ROOT / "audio" / f"music_stem{SUFFIX}.wav", peak_norm(MUSIC_D))
write_wav(ROOT / "audio" / f"mix_raw{SUFFIX}.wav", mix)
# loudness normalize
subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(ROOT / "audio" / f"mix_raw{SUFFIX}.wav"),
                "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", str(SR),
                str(ROOT / "audio" / f"mix{SUFFIX}.wav")], check=True)
log("audio done:", (ROOT / "audio" / f"mix{SUFFIX}.wav").stat().st_size // 1024 // 1024, "MB", f"duration~{N/SR:.1f}s", "mode=" + ("spatial" if SPATIAL else "clean"))
