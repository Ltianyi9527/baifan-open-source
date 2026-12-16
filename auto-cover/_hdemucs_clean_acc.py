# -*- coding: utf-8 -*-
"""把分离后的伴奏再过一次 HDEMUCS，去掉残留在伴奏里的和声/原唱；输出 3 个非人声 stem 的和。"""
import sys

import numpy as np
import soundfile as sf
import torch
import torchaudio
import torchaudio.pipelines as pipelines

src, dst = sys.argv[1], sys.argv[2]
x, sr = sf.read(src, dtype="float32", always_2d=True)
t = torch.from_numpy(x.T).float()
if sr != 44100:
    t = torchaudio.functional.resample(t, sr, 44100)
    sr = 44100
if t.shape[0] == 1:
    t = torch.cat([t, t], dim=0)
bundle = pipelines.HDEMUCS_HIGH_MUSDB_PLUS
model = bundle.get_model().to("cpu").eval()
out = []
with torch.inference_mode():
    if t.shape[1] <= 90 * sr:
        # 45 秒短切片一次过，避免 30 秒分块接缝带来的咔嗒声
        objs = model(t.unsqueeze(0))[0]
        instrumental = sum(objs[i] for i in (0, 1, 2))
        out.append(instrumental)
    else:
        chunk = 30 * sr
        overlap = 1 * sr
        pos = 0
        while pos < t.shape[1]:
            end = min(t.shape[1], pos + chunk)
            a = max(0, pos - overlap)
            b = min(t.shape[1], end + overlap)
            objs = model(t[:, a:b].unsqueeze(0))[0]
            instrumental = sum(objs[i] for i in (0, 1, 2))
            seg = instrumental[:, pos - a: pos - a + (end - pos)]
            out.append(seg)
            pos = end
result = torch.cat(out, dim=1).cpu().numpy().T
sf.write(dst, result, sr)
print("cleaned", dst, "seconds", result.shape[0] / sr, "rms", float(20 * np.log10(np.sqrt(np.mean(result ** 2)) + 1e-9)))
