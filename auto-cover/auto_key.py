#!/usr/bin/env python3
"""Choose a singable key for a separated lead vocal.

Adapted from dsh-singinglab (MIT, Copyright (c) 2026 luckui), which uses the
same idea: score candidate transpositions against a per-voice hoarseness table
and pick the transposition with the least expected strain.  The table below is
the reference voice's table; recalibrate it for the current RVC voice if needed.

Used by auto_cover.py through the Feiyu preprocess environment.  Prints one
JSON object to stdout.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import librosa
import numpy as np

# From dsh-singinglab: her default RVC voice, roughly A#3-E5 clean.
HOARSE_FROM = 42
HOARSE = (.68, .73, .68, .74, .57, .56, .39, .34, .24, .19, .24, .14, .16, .14, .14, .17, .10, .08, .07, .08, .05, .05,
          .05, .05, .04, .04, .04, .05, .03, .03, .04, .03, .04, .07, .06, .28, .56, .83, .97, .98, 1.0, .99, 1.0, 1.0)
EDGE = 5
NEAR = 0.01
KEYS = range(-12, 20)
TARGET_HZ = 351.0


def extract_f0(y: np.ndarray, sr: int = 16000) -> np.ndarray:
    f0, voiced, _ = librosa.pyin(y, fmin=70, fmax=1100, sr=sr,
                                 frame_length=1024, hop_length=320, fill_na=0.0)
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=320)[0][:len(f0)]
    if not len(f0):
        return np.zeros(0, dtype=np.float32)
    gate = max(float(np.percentile(rms, 95)) * 0.1, 1e-4)
    return f0[voiced & (rms > gate)]


def choose_key(f0: np.ndarray) -> tuple[int, float, dict, dict]:
    sung = f0[f0 > 0]
    if not len(sung):
        return 0, TARGET_HZ, {}, {}
    notes = 12 * np.log2(sung / 440) + 69
    lo, hi = np.percentile(notes, [EDGE, 100 - EDGE])
    notes = np.round(notes[(notes >= lo) & (notes <= hi)]).astype(int)
    table = np.array(HOARSE)
    scores = {int(k): float(table[np.clip(notes + k - HOARSE_FROM, 0, len(table) - 1)].mean()) for k in KEYS}
    best = min(scores.values())
    key = min((k for k in KEYS if scores[k] <= best + NEAR), key=abs)
    info = {
        "median_hz": round(float(np.median(sung)), 2),
        "note_p5": int(round(lo)),
        "note_p95": int(round(hi)),
        "target_midi_p5": int(round(lo + key)),
        "target_midi_p95": int(round(hi + key)),
        "voiced_frames": int(len(sung)),
    }
    return int(key), float(np.median(sung)), {str(k): round(v, 3) for k, v in scores.items()}, info


def sample_segments(y: np.ndarray, sr: int, max_seconds: float = 90.0) -> list[np.ndarray]:
    """Keep key analysis fast on full songs: use up to three even segments."""
    total = len(y) / sr
    if total <= max_seconds + 5:
        return [y]
    seg = max_seconds / 3.0
    starts = np.linspace(0, max(0.0, total - seg), 3)
    return [y[int(s * sr):int((s + seg) * sr)] for s in starts if int((s + seg) * sr) > int(s * sr)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vocal", required=True, help="separated lead-vocal wav")
    ap.add_argument("--max-seconds", type=float, default=90.0)
    a = ap.parse_args()
    try:
        y, sr = librosa.load(a.vocal, sr=16000, mono=True)
        chunks = sample_segments(y, sr, a.max_seconds)
        f0 = np.concatenate([extract_f0(c, sr) for c in chunks]) if chunks else np.zeros(0, dtype=np.float32)
        key, median_hz, scores, info = choose_key(f0)
        backing_shift = (key + 6) % 12 - 6
        out = {
            "key": key,
            "backing_shift": backing_shift,
            "median_hz": round(median_hz, 2),
            "info": info,
            "scores": scores,
            "source": str(Path(a.vocal)),
        }
        print(json.dumps(out, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
