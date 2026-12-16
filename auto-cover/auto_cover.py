#!/usr/bin/env python3
"""全自动翻唱：歌名 → 搜歌 → 下音频 → 切段 → 分离 → RVC → 混音 → 成品

只在 WSL 里跑（要用人声分离）。输出到 Windows 的样本目录。
用法: auto_cover.py "老男孩 筷子兄弟" [输出名]
"""
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120 Safari/537.36",
      "Referer": "https://music.163.com/"}
# 路径全部可由环境变量覆盖；默认值只是 Linux/WSL 常见布局。
_WS = os.environ.get("FEIYU_WORKSPACE", "/mnt/c/Users/YOUR_NAME/workspace")
_ASTRBOT_DATA = Path(os.environ.get("ASTRBOT_DATA_DIR", "/mnt/c/Users/YOUR_NAME/AstrBot/data"))
KUGOU_COOKIE = Path(os.environ.get("FEIYU_KUGOU_COOKIE", str(_ASTRBOT_DATA / "kugou_cookie.json")))
SERVER = Path(os.environ.get("FEIYU_VOICE_SERVER_DIR", "/root/work/astrbot_plugin_feiyu_voice/server"))
API_KEY_FILE = Path(os.environ.get("FEIYU_VOICE_API_KEY_FILE", str(SERVER / ".runtime/voice-service/api_key.txt")))
KEY = os.environ.get("FEIYU_VOICE_API_KEY", "").strip()
if not KEY and API_KEY_FILE.is_file():
    KEY = API_KEY_FILE.read_text(encoding="utf-8").strip()
PRE = os.environ.get("FEIYU_PREPROCESS_PY", "/root/.local/share/feiyu-voice/cuda/preprocess/bin/python")
TTS_PY = os.environ.get("FEIYU_TTS_PY", "/root/.local/share/feiyu-voice/cuda/tts/venv/bin/python")
HDEMUCS_CLEAN = os.environ.get("FEIYU_HDEMUCS_CLEAN", str(Path(_WS) / "_hdemucs_clean_acc.py"))
SRC = os.environ.get("FEIYU_SVS_SRC", "/root/.local/share/feiyu-voice/cuda/svs/source")
FF = os.environ.get("FEIYU_FFMPEG", "/usr/bin/ffmpeg")
WORK = Path(os.environ.get("FEIYU_COVER_WORK", "/root/cover_auto"))
WIN_SB = Path(os.environ.get("FEIYU_COVER_STAGING", str(Path(_WS) / "cover_work")))
WIN_OUT = Path(os.environ.get("FEIYU_COVER_OUT", str(Path(_WS) / "covers")))
self_watchdog = os.environ.get("FEIYU_WSL_WATCHDOG_SH", str(Path(_WS) / "wsl_watchdog.sh"))
WIN = lambda p: "C:\\" + str(p).replace("/mnt/c/", "").replace("/", "\\")  # noqa: E731
AUTO_KEY_PY = os.environ.get("FEIYU_AUTO_KEY_PY", str(Path(_WS) / "auto_key.py"))


def choose_sing_key(vocal: Path):
    """按音域挑调；算法/沙哑表来自 dsh-singinglab（MIT, luckui），换 RVC 模型后需重标定。"""
    if str(os.environ.get("FEIYU_AUTO_KEY", "1")).lower() in ("0", "false", "off", "no"):
        return 0, 0, {"skipped": "FEIYU_AUTO_KEY"}
    try:
        r = subprocess.run([PRE, AUTO_KEY_PY, "--vocal", str(vocal), "--max-seconds", "90"],
                           capture_output=True, text=True, timeout=240)
        lines = [l for l in (r.stdout or "").splitlines() if l.strip().startswith("{")]
        d = json.loads(lines[-1]) if lines else {}
        if r.returncode == 0 and isinstance(d.get("key"), int):
            return int(d["key"]), int(d.get("backing_shift") or 0), d
        print("  ⚠️ 自动选调失败，保持原调:", ((r.stderr or r.stdout or "no output")[-200:]))
    except Exception as exc:
        print("  ⚠️ 自动选调异常，保持原调:", exc)
    return 0, 0, {}


def shift_semitones(src: Path, dst: Path, semitones: int) -> Path:
    """用 Rubber Band 移调（不变速）；失败就返回原文件。"""
    if not semitones:
        return src
    ratio = 2.0 ** (semitones / 12.0)
    p = subprocess.run([FF, "-y", "-v", "error", "-i", str(src),
                        "-af", f"rubberband=pitch={ratio:.9f}:tempo=1",
                        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(dst)],
                       capture_output=True, text=True)
    if p.returncode != 0 or not dst.exists() or dst.stat().st_size < 1000:
        print("  ⚠️ 移调失败，保持原调:", (p.stderr or p.stdout or "")[-200:])
        return src
    return dst


def pick_vocal_start(path: Path, seconds: int = 45) -> float:
    """2026-12-15：不再固定切 28%；从全曲人声里找 vocal 最密的 45 秒。"""
    try:
        import numpy as np
        import soundfile as sf
        y, sr = sf.read(str(path), dtype="float32")
        if y.ndim > 1:
            y = y.mean(axis=1)
        n = len(y) // sr
        if n <= seconds:
            return 0.0
        vals = []
        for i in range(n):
            seg = y[i * sr:(i + 1) * sr]
            vals.append(20 * float(np.log10(np.sqrt(float(np.mean(seg * seg))) + 1e-9)))
        best, best_key = 0.0, (-1, -1e9)
        for start in range(0, n - seconds + 1):
            w = vals[start:start + seconds]
            key = (sum(1 for x in w if x > -45.0), sum(w))
            if key > best_key:
                best_key, best = key, float(start)
        print(f"  → 选 45 秒窗口：start={best:.0f}s，活动秒={best_key[0]}/{seconds}")
        return best
    except Exception as exc:
        print("  ⚠️ 选人声窗口失败，退回 28%:", exc)
        return 0.0


def kugou_base():
    """Windows 上 3100 的 KuGouMusicApi；从 WSL 走默认网关。"""
    try:
        route = subprocess.check_output(["ip", "route"], text=True)
        for line in route.splitlines():
            if line.startswith("default via "):
                gw = line.split()[2]
                return f"http://{gw}:3100"
    except Exception:
        pass
    return ""


def kugou_search(term, want_artist=""):
    """搜酷狗。返回 [(hash, 歌名, 歌手, 秒)]；失败返回 []。"""
    base = kugou_base()
    if not base:
        return []
    try:
        cookie = json.loads(KUGOU_COOKIE.read_text(encoding="utf-8")).get("cookie") or ""
    except Exception:
        return []
    if not cookie:
        return []
    u = (f"{base}/search?keywords={urllib.parse.quote(term)}"
         f"&cookie={urllib.parse.quote(cookie)}&timestamp=1")
    try:
        with urllib.request.urlopen(urllib.request.Request(u), timeout=20) as r:
            d = json.loads(r.read())
    except Exception:
        return []
    rows = (d.get("data") or {}).get("lists") or []
    out = []
    for s in rows:
        h = s.get("SQFileHash") or s.get("HQFileHash") or s.get("FileHash")
        if not h:
            continue
        nm = str(s.get("SongName") or "")
        ar = str(s.get("SingerName") or "").replace("、", ", ")
        try:
            dur = float(s.get("Duration") or 0)
        except Exception:
            dur = 0
        if dur > 10000:
            dur /= 1000.0
        out.append((h, nm, ar, dur))
    if want_artist:
        out.sort(key=lambda x: 0 if want_artist in x[2] else 1)
    return out


def kugou_url(h):
    base = kugou_base()
    try:
        cookie = json.loads(KUGOU_COOKIE.read_text(encoding="utf-8")).get("cookie") or ""
    except Exception:
        return None, 0
    if not base or not cookie:
        return None, 0
    # 会员账号：先 FLAC，再 320，最后 128
    for q in ("flac", "320", "128"):
        try:
            u = (f"{base}/song/url?hash={h}&quality={q}"
                 f"&cookie={urllib.parse.quote(cookie)}&timestamp=1")
            with urllib.request.urlopen(urllib.request.Request(u), timeout=25) as r:
                d = json.loads(r.read())
            if d.get("url"):
                # 2026-12-15：酷狗某些返回里 url 变成了 list；原样交给 urllib 会报 unknown url type: ['http
                url = d.get("url")
                if isinstance(url, list):
                    url = next((x for x in url if isinstance(x, str) and x.startswith("http")), "")
                elif isinstance(url, dict):
                    url = str(url.get("url") or "")
                if not isinstance(url, str) or not url.startswith("http"):
                    continue
                size = d.get("fileSize") or 0
                try:
                    size = int(size)
                except Exception:
                    size = 0
                if size > 0:
                    return url, size
        except Exception:
            pass
    return None, 0


def search(term, want_artist=""):
    u = ("https://music.163.com/api/search/get/web?s=" + urllib.parse.quote(term)
         + "&type=1&offset=0&total=true&limit=10")
    with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20) as r:
        d = json.loads(r.read())
    songs = (d.get("result") or {}).get("songs") or []
    out = []
    for s in songs:
        ar = ", ".join(a.get("name", "") for a in (s.get("artists") or []))
        out.append((s.get("id"), s.get("name") or "", ar,
                    (s.get("duration") or 0) / 1000))
    if want_artist:
        out.sort(key=lambda x: 0 if want_artist in x[2] else 1)
    return out


def audio_url(sid):
    # 酷狗 hash 是十六进制串；网易云 id 是纯数字
    if not str(sid).isdigit():
        return kugou_url(str(sid))
    for api in (f"https://music.163.com/api/song/enhance/player/url?ids=[{sid}]&br=320000",
                f"https://music.163.com/api/song/enhance/player/url?ids=[{sid}]&br=128000"):
        try:
            with urllib.request.urlopen(urllib.request.Request(api, headers=UA), timeout=25) as r:
                d = json.loads(r.read())
            row = (d.get("data") or [{}])[0]
            if row.get("url"):
                return row["url"], row.get("size", 0)
        except Exception:
            pass
    return None, 0


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    full = "--full" in sys.argv
    query = args[0] if args else ""
    if not query:
        print("  ✗ 没有歌名")
        return 2
    name = args[1] if len(args) > 1 else query.split()[0]
    WIN_SB.mkdir(parents=True, exist_ok=True)
    WIN_OUT.mkdir(parents=True, exist_ok=True)

    # 常见"不是歌本身"的标记 —— 除非用户明确要，否则排除
    BAD_WORDS = ("伴奏", "纯音乐", "钢琴版", "吉他版", "八音盒", "remix", "Remix",
                 "DJ版", "0.9x", "1.1x", "1.2x", "加速", "降调", "升调",
                 "instrumental", "Instrumental", "karaoke", "Karaoke")
    user_wants_bad = any(w.lower() in query.lower() for w in BAD_WORDS)
    # 2026-12-15：用户选 3 —— DJ/Remix 只做一次全曲分离，不再二次分主唱/和声，
    # 也不再用 HDEMUCS 清伴奏；层次少，清晰优先，代价是保留原混音里的和声。
    simple = any(w.lower() in query.lower() for w in ("dj", "remix", "混音", "串烧"))

    parts = query.split()
    title_hint = parts[0] if parts else ""
    artist_hint = parts[1] if len(parts) > 1 else ""
    _version_hints = ("DJ版", "DJ", "Live", "现场", "变速版", "加速版", "伴奏",
                      "纯音乐", "Remix", "Acapella")
    if artist_hint in _version_hints:
        artist_hint = ""

    print(f"=== 搜索：{query} ===")
    hits = kugou_search(query, artist_hint)
    source = "酷狗"
    if not hits:
        hits = search(query, artist_hint)
        source = "网易云"
    print(f"  （音源：{source}）")
    for i, (sid, nm, ar, dur) in enumerate(hits[:8]):
        tag = ""
        if any(w.lower() in (nm + ar).lower() for w in BAD_WORDS):
            tag = " [伴奏/变奏]"
        if artist_hint and artist_hint in ar:
            tag += " [歌手匹配]"
        print(f"  [{i}] {nm} — {ar}  {dur:.0f}s{tag}")

    def score(item):
        sid_, nm_, ar_, dur_ = item
        s = 0
        if title_hint and title_hint in nm_:
            s -= 100
        if artist_hint and artist_hint in ar_:
            s -= 60
        if any(w.lower() in (nm_ + ar_).lower() for w in BAD_WORDS):
            s += 200 if not user_wants_bad else 0
        if dur_ < 60:
            s += 50
        return s

    picked = None
    tried = 0
    for item in sorted(hits, key=score):
        sid, nm, ar, dur = item
        tried += 1
        if tried > 8:
            break
        url, size = audio_url(sid)
        if url and size > 500_000:
            picked = (sid, nm, ar, url, size, dur)
            print(f"  → 选中：{nm} — {ar}  {size/1024/1024:.1f} MB  {dur:.0f}s")
            if artist_hint and artist_hint not in ar:
                print(f"  ⚠️ 不是 {artist_hint} 原唱（原版可能 VIP 独占），用的是这个版本")
            break
    if not picked:
        print("  ✗ 所有候选都拿不到音频（可能需要 VIP 会员登录）")
        return 2
    sid, nm, ar, url, size, dur = picked
    picked_info = f"{nm} — {ar}"

    mp3 = WORK / f"{name}.mp3"
    print(f"=== 下载 {size/1024/1024:.1f} MB ===")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=300) as r, mp3.open("wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    print(f"  ✅ {mp3.stat().st_size/1024/1024:.1f} MB")

    # 歌词（做字幕/记录用，失败不影响）
    clip_win = WORK / f"{name}_clip.wav"
    if full:
        # 整首：从 0 开始，最多 4 分钟（再长就太费内存/时间）
        keep = min(dur if dur else 240, 240)
        print(f"=== 整首（0 — {keep:.0f} 秒）===")
        subprocess.run([FF, "-y", "-v", "error", "-t", f"{keep:.1f}",
                        "-i", str(mp3), "-ar", "44100", "-ac", "2",
                        "-c:a", "pcm_s16le", str(clip_win)],
                       check=False, capture_output=True)
        if not clip_win.exists():
            print("  ✗ 切片失败")
            return 1
        print(f"  ✅ 切片完成 {clip_win.stat().st_size/1024/1024:.1f} MB")
    else:
        print("=== 整首先分离，挑人声最密的 45 秒 ===")

    # 人声分离很吃内存（WSL 只有 10 GB），先把常驻 TTS 让出去，否则会被 OOM 杀掉
    print("=== 暂停常驻 TTS 让出内存 ===")
    subprocess.run(["pkill", "-f", "feiyu_warm_server"], check=False, capture_output=True)
    import time as _t
    _t.sleep(2)

    print("=== 人声分离 ===")
    anno = WORK / f"{name}_anno" if full else WORK / f"{name}_full_anno"
    env = {"NLTK_DATA": "/root/nltk_data", "HF_ENDPOINT": "https://hf-mirror.net",
           "PYTHONPATH": SRC}
    import os
    e = {**os.environ, **env}
    sep_input = clip_win if full else mp3
    p = subprocess.run([PRE, "-u", "-m", "preprocess.pipeline",
                        "--audio_path", str(sep_input),
                        "--save_dir", str(anno),
                        "--language", "Mandarin", "--device", "cuda",
                        "--vocal_sep", "True", "--max_merge_duration",
                        ("240000" if full else "60000"),
                        "--midi_transcribe", "False"],
                       cwd=SRC, env=e, capture_output=True, text=True)
    vocal = anno / "vocal.wav"
    acc = anno / "acc.wav"
    if not vocal.exists():
        print("  ✗ 分离失败:", (p.stderr or p.stdout)[-400:])
        return 1
    print(f"  ✅ 人声 {vocal.stat().st_size/1024/1024:.1f} MB / 伴奏 {acc.stat().st_size/1024/1024:.1f} MB")

    if not full:
        start = pick_vocal_start(vocal, 45)
        vcut = WORK / f"{name}_vocal45.wav"
        acut = WORK / f"{name}_acc45.wav"
        for src, dst in ((vocal, vcut), (acc, acut)):
            subprocess.run([FF, "-y", "-v", "error", "-ss", f"{start:.1f}", "-t", "45",
                            "-i", str(src), "-ar", "44100", "-ac", "2",
                            "-c:a", "pcm_s16le", str(dst)],
                           check=False, capture_output=True)
        if vcut.exists() and acut.exists():
            vocal, acc = vcut, acut
            print(f"  ✅ 切片选在 {start:.0f}s（全曲人声最密处）")
        else:
            print("  ⚠️ 人声窗口切片失败，保留全曲")

    if not simple:
        # 2026-12-15：把和声/别人唱的部分再从主唱里剥一遍；只拿 lead vocal 去 RVC。
        print("=== 主唱/和声再分离 ===")
        lead_dir = WORK / f"{name}_lead"
        p2 = subprocess.run([PRE, "-u", "-m", "preprocess.pipeline",
                             "--audio_path", str(vocal),
                             "--save_dir", str(lead_dir),
                             "--language", "Mandarin", "--device", "cuda",
                             "--vocal_sep", "True", "--max_merge_duration", "60000",
                             "--midi_transcribe", "False"],
                            cwd=SRC, env=e, capture_output=True, text=True)
        lead = lead_dir / "vocal.wav"
        if lead.exists() and lead.stat().st_size > 10000:
            vocal = lead
            print(f"  ✅ 主唱 {vocal.stat().st_size/1024/1024:.1f} MB")
        else:
            print("  ⚠️ 主唱/和声再分离失败，保留上一层人声:", (p2.stderr or p2.stdout)[-300:])

        # 2026-12-15：旧的和声分离只拿掉主唱，和声还会留在 acc 里。
        # 再用 HDEMUCS 过一遍 acc，把残留人声从伴奏里拿掉（只留 drums+bass+other）。
        print("=== 清理伴奏里的残留人声 ===")
        clean_acc = WORK / f"{name}_acc_clean.wav"
        try:
            hd = subprocess.run([TTS_PY, HDEMUCS_CLEAN, str(acc), str(clean_acc)],
                                capture_output=True, text=True, timeout=600)
            if hd.returncode == 0 and clean_acc.is_file() and clean_acc.stat().st_size > 10000:
                acc = clean_acc
                print(f"  ✅ 伴奏已清残留人声 {acc.stat().st_size/1024/1024:.1f} MB")
            else:
                print("  ⚠️ 伴奏残留清理失败，保留原伴奏:", (hd.stderr or hd.stdout)[-300:])
        except Exception as exc:
            print("  ⚠️ 伴奏残留清理异常，保留原伴奏:", exc)
    else:
        print(f"=== {name}：DJ/Remix 简化流程，只做一次分离，保留原和声 ===")

    # 八度问题保守处理：不做逐音升降（白饭也说别太机械），继续依赖主唱/和声再分离和伴奏清理；
    # 当前 RVC 服务不吃预先修正的 f0 计划，硬改容易跳八度。
    # 按音域自动选调：借鉴 dsh-singinglab 的定调思路；人声整调移，伴奏只移不到八度的部分
    key, backing_shift, key_info = choose_sing_key(vocal)
    if key or backing_shift:
        print(f"=== 自动选调：人声 {key:+d} 半音 / 伴奏 {backing_shift:+d} 半音 "
              f"(中位 {key_info.get('median_hz', '?')} Hz) ===")
        vocal = shift_semitones(vocal, WORK / f"{name}_vocal_keyed.wav", key)
        acc = shift_semitones(acc, WORK / f"{name}_acc_keyed.wav", backing_shift)
    elif key_info:
        print("=== 自动选调：保持原调 ===")

    print("=== RVC 换声 ===")
    # 先等 9880 就绪（整首人声有 30 MB，上传前服务必须在）
    import time as _t2
    ready = False
    for _ in range(40):
        p_ok = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                               "--max-time", "5",
                               "http://127.0.0.1:9880/openapi.json"],
                              capture_output=True, text=True)
        if (p_ok.stdout or "").strip() in ("200", "404", "405"):
            ready = True
            break
        print(f"  等换声服务起来… {(p_ok.stdout or '').strip()}")
        _t2.sleep(3)
    if not ready:
        print("  ✗ 换声服务没起来（9880）")
        subprocess.run(["bash", self_watchdog], check=False, capture_output=True)
        return 1

    aid = None
    for attempt in (1, 2, 3):
        up = subprocess.run(["curl", "-sS", "--max-time", "300",
                             "--retry", "2", "--retry-delay", "3",
                             "-X", "POST", "http://127.0.0.1:9880/v1/assets",
                             "-H", f"Authorization: Bearer {KEY}",
                             "-F", f"file=@{vocal}"],
                            capture_output=True, text=True)
        out = (up.stdout or "").strip()
        try:
            aid = json.loads(out).get("id")
        except Exception:
            aid = None
        if aid:
            break
        print(f"  上传第 {attempt} 次失败 rc={up.returncode} "
              f"返回={out[:120] or (up.stderr or '')[:120]}")
        _t2.sleep(5)
    if not aid:
        print("  ✗ 人声上传不上去（换声服务没接住）")
        subprocess.run(["bash", self_watchdog], check=False, capture_output=True)
        return 1
    body = json.dumps({"voice": "feiyu", "audio_id": aid})
    r = subprocess.run(["curl", "-sS", "--max-time", "60", "-X", "POST",
                        "http://127.0.0.1:9880/v1/voice-conversion",
                        "-H", f"Authorization: Bearer {KEY}",
                        "-H", "Content-Type: application/json",
                        "-d", body], capture_output=True, text=True)
    job = json.loads(r.stdout).get("id")
    import time
    status = ""
    for _ in range(150):
        time.sleep(3)
        st = subprocess.run(["curl", "-sS", "--max-time", "20",
                             "http://127.0.0.1:9880/v1/jobs/" + job,
                             "-H", f"Authorization: Bearer {KEY}"],
                            capture_output=True, text=True)
        status = json.loads(st.stdout).get("status", "")
        if status in ("success", "failed"):
            break
    if status != "success":
        print("  ✗ 换声失败:", status)
        return 1
    conv = WORK / f"{name}_conv.wav"
    subprocess.run(["curl", "-sS", "--max-time", "180",
                    "http://127.0.0.1:9880/v1/jobs/" + job + "/audio",
                    "-H", f"Authorization: Bearer {KEY}", "-o", str(conv)],
                   capture_output=True)
    print(f"  ✅ 换声 {conv.stat().st_size/1024/1024:.1f} MB")

    print("=== 混音 + 母带 ===")
    final = WIN_OUT / f"COVER_{name}.wav"
    clip_sec = float(keep if full else 45.0)
    subprocess.run([FF, "-y", "-v", "error",
                    "-i", str(acc), "-i", str(conv),
                    "-filter_complex",
                    # 2026-11-16 爸："人声不清楚"
                    # 以前的问题：① afftdn 降噪开太猛(nr=8)把人声磨糊了
                    #            ② 人声 1.7 倍直接顶到 limiter，失真
                    #            ③ 没有存在感 EQ
                    # 现在：轻降噪 + 压一点 + 3kHz 提亮 + 伴奏让位
                    "[1:a]highpass=f=95,"
                    "afftdn=nr=4:nf=-32,"
                    "acompressor=threshold=-18dB:ratio=2.5:attack=8:release=180,"
                    "equalizer=f=2800:t=q:w=1.2:g=2.5,"
                    "volume=3.2,"
                    "aresample=resampler=soxr:precision=28[v];"
                    "[0:a]volume=0.28,"
                    "equalizer=f=2500:t=q:w=1.0:g=-3,"
                    "aresample=resampler=soxr:precision=28[a];"
                    "[v][a]amix=inputs=2:duration=longest:normalize=0,"
                    "alimiter=limit=0.95:level=false,"
                    "loudnorm=I=-14:TP=-1.5:LRA=11,"
                    f"afade=t=in:st=0:d=0.18,"
                    f"afade=t=out:st={max(0.0, clip_sec - 0.18):.3f}:d=0.18[out]",
                    "-map", "[out]", "-ar", "44100", "-ac", "2",
                    "-c:a", "pcm_s16le", str(final)], check=False, capture_output=True)
    # 无论成败都把常驻 TTS 拉回来
    subprocess.run(["bash", self_watchdog], check=False, capture_output=True)

    if final.exists():
        print(f"  ✅ 成品 {final.name}  {final.stat().st_size/1024/1024:.1f} MB")
        # 写进机器人的翻唱缓存 —— 下次同名单直接秒发
        cache_dir = _ASTRBOT_DATA / "plugin_data" / "feiyu_voice" / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cached = cache_dir / ((f"cover_{name}_full.wav") if full
                             else (f"cover_{name}.wav"))
        try:
            # QQ 语音条只吃 24k 单声道；用 soxr 重采样，比默认算法通透
            subprocess.run([FF, "-y", "-v", "error", "-i", str(final),
                            "-af", "aresample=resampler=soxr:precision=28",
                            "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le",
                            str(cached)], check=True, capture_output=True)
            print(f"  ✅ 已写入缓存 {cached.name}")
        except Exception as exc:
            print(f"  ⚠️ 写缓存失败: {exc}")

        if full:
            # 整首 → 切成每段 55 秒，单独输出，方便分批发语音
            parts = []
            seg = 55
            total = keep
            i = 0
            start = 0.0
            while start < total - 2:
                i += 1
                out_p = cache_dir / f"cover_{name}_p{i}.wav"
                subprocess.run([FF, "-y", "-v", "error",
                                "-ss", f"{start:.1f}", "-t", str(seg),
                                "-i", str(cached), "-ar", "24000", "-ac", "1",
                                "-c:a", "pcm_s16le", str(out_p)],
                               check=False, capture_output=True)
                if out_p.exists() and out_p.stat().st_size > 20000:
                    parts.append(out_p.name)
                start += seg
            print("PARTS: " + json.dumps(parts, ensure_ascii=False))
        print(f"  {final}")
        return 0
    print("  ✗ 混音失败")
    return 1


sys.exit(main())
