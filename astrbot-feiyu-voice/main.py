import asyncio
import json
import os
import shutil
import subprocess
import wave
from pathlib import Path

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core.star.filter.command import GreedyStr

from .client import VoiceClient


# 本文件夹是白饭本地语音插件的整理快照；路径与主人号从环境变量读取。
_ASTRBOT_DATA = Path(os.environ.get("ASTRBOT_DATA_DIR") or (Path.home() / "AstrBot" / "data")).expanduser()
_WORKSPACE_WSL = os.environ.get("FEIYU_WORKSPACE_WSL", "/mnt/c/Users/YOUR_NAME/workspace")
_ENSURE_TTS_SH = os.environ.get("FEIYU_WSL_ENSURE_TTS_SH", _WORKSPACE_WSL + "/wsl_ensure_tts.sh")


@register("feiyu_voice", "kaiyuey03", "肥鱼说话、换声与按谱唱歌统一接口", "0.1.0")
class FeiyuVoice(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.client = VoiceClient(
            config.get("base_url", "http://127.0.0.1:9880"), config.get("api_key", "")
        )
        self.directory = StarTools.get_data_dir("feiyu_voice")
        self.state_path = self.directory / "jobs.json"
        self.jobs = (
            json.loads(self.state_path.read_text(encoding="utf-8"))
            if self.state_path.exists()
            else {}
        )
        self.tasks = set()

    async def initialize(self):
        import time as _t
        self._boot_ts = _t.time()
        self._cover_lock = asyncio.Lock()     # 翻唱排队：一次只跑一个
        for job_id, row in self.jobs.items():
            if row.get("pending"):
                self.watch(job_id, row["origin"])
        self._watchdog = asyncio.create_task(self._watchdog_loop())
        logger.info("[feiyu] 声音服务守护已启动（每 3 分钟检查 9880/9881）")
        resume = asyncio.create_task(self._resume_cover())
        self.tasks.add(resume)
        resume.add_done_callback(self.tasks.discard)

    # ---------- 服务守护 ----------
    #
    # 人声分离很吃内存（WSL 只有 10 GB），常驻 TTS 会被内核 OOM 杀掉。
    # 计划任务需要管理员权限，所以在插件里自己做：挂了自己拉起来。

    _WATCHDOG_SH = os.environ.get("FEIYU_WSL_WATCHDOG_SH",
                                    _WORKSPACE_WSL + "/wsl_watchdog.sh")

    async def _probe(self, url: str) -> bool:
        try:
            import httpx

            async with httpx.AsyncClient(timeout=6) as client:
                r = await client.get(url)
                return r.status_code < 500
        except Exception:
            return False

    # ---------- 游戏模式 ----------
    #
    # 爸打游戏时 WSL 被让出去了。这里有三条路会自己把 WSL 拉回来
    # （看护循环、快路 TTS、翻唱任务），全部受这一个标记管。

    GAME_FLAG = _ASTRBOT_DATA / "logs" / "game_mode.flag"
    SLEEP_STATE = _ASTRBOT_DATA / "plugin_data" / "feiyu_agency" / "state.json"

    def _she_sleeping(self) -> bool:
        """2026-12-14 爸：关机后语音条还在发。语音侧也读一次她的睡眠状态。"""
        try:
            return bool(json.loads(self.SLEEP_STATE.read_text(encoding="utf-8")).get("sleeping"))
        except Exception:
            return False

    def _game_on(self) -> bool:
        """现在是游戏模式吗。标记不在就当真（和 feiyu_off.flag 一个路数）。"""
        try:
            return self.GAME_FLAG.is_file()
        except Exception:
            return False

    def _game_since(self) -> str:
        """游戏模式什么时候开始的（HH:MM），读不到就给空。"""
        try:
            import json as _j
            d = _j.loads(self.GAME_FLAG.read_text(encoding="utf-8-sig"))
            s = str(d.get("since") or "").strip()
            return s.split(" ")[-1][:5] if " " in s else s[-5:]
        except Exception:
            return ""

    def _game_is_auto(self) -> bool:
        """标记是"系统看她进了世界"自动切的，还是爸手动开的（2026-11-18）。"""
        try:
            import json as _j
            d = _j.loads(self.GAME_FLAG.read_text(encoding="utf-8-sig"))
            return bool(d.get("auto"))
        except Exception:
            return False

    def _game_note(self) -> str:
        """给她的状态，不是给用户的话——她会用自己的嘴说出去。"""
        since = self._game_since()
        when = f"（从 {since} 开始）" if since else ""
        # 2026-11-18 她自己定的说法：不替爸编事，也不说"声音服务停着"（那看着像坏了）
        if self._game_is_auto():
            return (f"（系统状态：你自己在 Minecraft 里{when} —— 这一阵不翻唱、不换声，"
                    "显卡留给游戏。声音服务是好的，只是这会儿不做这些，"
                    "文字聊天不受影响。要跟问的人说明白：你现在在游戏里，这一阵不唱；"
                    "别说是我爸占着声音。别答应、别让他等，也别装自己在唱。）")
        return (f"（系统状态：爸在打游戏{when}，显卡和内存让给他了，"
                "你的声音服务停着 —— 唱歌、出声、换声这会儿都做不了，"
                "文字聊天不受影响。要跟问的人说明白为什么：爸在打游戏，暂时不能唱歌。"
                "别答应、别让他等，也别装自己在唱。）")

    async def _watchdog_loop(self):
        await asyncio.sleep(60)
        down_streak = 0
        while True:
            try:
                if self._game_on():
                    # 游戏模式：不是挂了，是我们主动让出去的。别去拉回来。
                    if not getattr(self, "_gm_logged", False):
                        logger.info("[feiyu] 游戏模式：声音服务让出去了，看护暂停")
                        self._gm_logged = True
                    await asyncio.sleep(300)
                    continue
                self._gm_logged = False
                ok80 = await self._probe("http://127.0.0.1:9880/v1/capabilities")
                ok81 = await self._probe("http://127.0.0.1:9881/health")
                if ok80 and ok81:
                    down_streak = 0
                else:
                    down_streak += 1
                    logger.warning(
                        f"[feiyu] 服务异常 9880={ok80} 9881={ok81}"
                        f"（连续 {down_streak} 次）"
                    )
                    if down_streak >= 1:
                        proc = await asyncio.create_subprocess_exec(
                            "wsl", "-d", "Ubuntu-24.04", "-u", "root", "--",
                            "bash", self._WATCHDOG_SH,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.STDOUT,
                        )
                        out, _ = await proc.communicate()
                        logger.info(
                            f"[feiyu] 已调用守护脚本: "
                            f"{out.decode('utf-8', 'replace').strip()[:120]}"
                        )
                        down_streak = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu] 守护循环出错: {exc}")
            await asyncio.sleep(180)

    def persist(self):
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.jobs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(self.state_path)

    # QQ 语音条走 SILK，只支持 8/12/16/24 kHz。
    # 唱歌产物是 40000 Hz（RVC 声库采样率），直接发过去 QQ 侧会解不了，
    # 表现是"只看到文字、没有语音条"。所以统一转成 24 kHz 单声道 16bit
    # —— 和 TTS 语音一致，那条是确定能收到的。

    _FFMPEG = os.environ.get("FEIYU_FFMPEG", "ffmpeg")

    @staticmethod
    def _wav_ok(path) -> bool:
        try:
            with wave.open(str(path), "rb") as w:
                return (
                    w.getframerate() == 24000
                    and w.getnchannels() == 1
                    and w.getsampwidth() == 2
                )
        except Exception:
            return False

    def to_qq_wav(self, path):
        path = Path(path)
        if self._wav_ok(path):
            return path
        out = path.with_name(path.stem + "_qq.wav")
        try:
            subprocess.run(
                [self._FFMPEG, "-y", "-v", "error", "-i", str(path),
                 "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(out)],
                check=True, capture_output=True, timeout=120,
            )
            if out.is_file() and out.stat().st_size > 1000:
                logger.info(f"Feiyu audio resampled to 24k: {out.name}")
                return out
        except Exception as exc:
            logger.warning(f"Feiyu audio resample failed: {exc}")
        return path

    def watch(self, job_id, origin):
        task = asyncio.create_task(self.deliver(job_id, origin))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def deliver(self, job_id, origin):
        try:
            await self.client.wait(job_id)
            audio = await self.client.download(job_id, self.directory)
            song_name = self.jobs.get(job_id, {}).get("song")
            if song_name:
                try:
                    target = self.song_cache / (song_name + ".wav")
                    shutil.copy2(audio, target)
                    self._mark_cover_done()
                    logger.info(f"Feiyu song cached: {target.name}")
                except Exception as exc:
                    logger.warning(f"Feiyu song cache write failed: {exc}")
            audio = await asyncio.to_thread(self.to_qq_wav, audio)
            chain = MessageChain(
                [Comp.Plain("肥鱼音频已生成。"), Comp.Record.fromFileSystem(str(audio))]
            )
            sent = await self.context.send_message(origin, chain)
            if not sent:
                raise RuntimeError(
                    "The platform could not deliver the audio; retrieve it using the job command"
                )
            self.jobs[job_id]["pending"] = False
            self.jobs[job_id]["delivered"] = True
            self.persist()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"Feiyu voice delivery failed: {exc}")
            self.jobs[job_id]["pending"] = False
            self.persist()
            try:
                await self.context.send_message(
                    origin,
                    MessageChain([Comp.Plain(f"肥鱼任务 {job_id} 未完成：{exc}")]),
                )
            except Exception:
                logger.exception("Feiyu failure notification could not be delivered")

    async def enqueue(self, event, kind, payload):
        if self._game_on():
            return self._game_note()
        if not self.config.get("api_key"):
            raise ValueError("请先在插件配置中填写声音服务 API Key。")
        payload["voice"] = self.config.get("voice", "feiyu")
        row = await self.client.submit(kind, payload)
        origin = event.unified_msg_origin
        self.jobs[row["id"]] = dict(origin=origin, pending=True)
        self.persist()
        self.watch(row["id"], origin)
        return f"已提交肥鱼任务 {row['id']}，生成后会在本会话发送音频。"

    async def attached_asset(self, event, suffixes):
        components = list(event.get_messages())
        for component in list(components):
            if isinstance(component, Comp.Reply) and isinstance(
                getattr(component, "chain", None), list
            ):
                components.extend(component.chain)
        for component in components:
            if isinstance(component, Comp.Record) and ".wav" in suffixes:
                path = await component.convert_to_file_path()
                return await self.client.upload(path, "vocal.wav")
            if isinstance(component, Comp.File):
                name = component.name or ""
                if Path(name).suffix.lower() in suffixes:
                    path = await component.get_file()
                    return await self.client.upload(path, name)
        raise ValueError("请在本条消息中附上所需音频或 MIDI／ABC 文件。")

    # ---------- 曲库 ----------
    #
    # 曲库放在 data/plugin_data/feiyu_voice/songs/：
    #   名字.mid  或  名字.abc   —— 谱子
    #   名字.txt                 —— 歌词（可选；`_` 表示一字多音）
    #   index.json               —— 别名/说明（可选）
    # 往这个目录丢一个「雨爱.mid」+「雨爱.txt」，她立刻就会唱《雨爱》。

    @property
    def song_dir(self) -> Path:
        return self.directory / "songs"

    @property
    def song_cache(self) -> Path:
        """曲库的成品缓存。

        唱歌要 40~60 秒（SVS + RVC 每次冷加载模型）。但曲库里的歌输入是固定的
        （同一份谱、同一份歌词、prompt 固定、seed 固定），结果每次都一样，
        所以合成一次存下来，之后直接发文件，秒回。
        """
        path = self.directory / "cache"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def cached_song(self, song):
        path = self.song_cache / (str(song.get("name") or "song") + ".wav")
        return path if path.is_file() and path.stat().st_size > 1000 else None

    def song_library(self) -> list:
        songs = []
        try:
            data = json.loads((self.song_dir / "index.json").read_text(encoding="utf-8"))
            songs = [s for s in (data.get("songs") or []) if s.get("file")]
        except Exception:
            songs = []
        known = {s.get("file") for s in songs}
        try:
            for p in sorted(self.song_dir.glob("*")):
                if p.suffix.lower() in (".mid", ".midi", ".abc") and p.name not in known:
                    songs.append(
                        dict(
                            name=p.stem,
                            aliases=[],
                            file=p.name,
                            lyrics_file=p.with_suffix(".txt").name,
                        )
                    )
        except Exception:
            pass
        return songs

    def cover_library(self) -> list:
        """翻唱缓存也算歌：每个 cover_<名字>.wav 就是一首"会唱的歌"。

        这些没有谱面（不是 MIDI），只有成品音频，所以只能走缓存秒发。
        """
        out = []
        try:
            for p in sorted(self.song_cache.glob("cover_*.wav")):
                if p.stat().st_size < 5000:
                    continue
                name = p.stem[len("cover_"):]
                if name:
                    out.append(dict(name=name, aliases=[], file=None, cached=True))
        except Exception:
            pass
        return out

    def all_songs(self) -> list:
        """清唱曲库（有谱面）+ 翻唱缓存（只有成品）。"""
        seen = {str(s.get("name")) for s in self.song_library()}
        songs = list(self.song_library())
        for s in self.cover_library():
            if s["name"] not in seen:
                songs.append(s)
        return songs

    def random_library(self) -> list:
        """匿名随机曲库：songs/random/ 下的 *.mid（名字是编号，不参与点歌匹配）。"""
        base = self.song_dir / "random"
        out = []
        try:
            for p in sorted(base.glob("*")):
                if p.suffix.lower() in (".mid", ".midi", ".abc"):
                    out.append(
                        dict(
                            name=p.stem,
                            aliases=[],
                            file=f"random/{p.name}",
                            lyrics_file=f"random/{p.stem}.txt",
                        )
                    )
        except Exception:
            pass
        return out

    def hot_songs(self) -> list:
        """热门歌单：随便唱一首时从中随机挑。文件可编辑，改完不用重启（每次都重读）。"""
        path = self.directory / "hot_songs.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            songs = [str(s).strip() for s in data.get("songs") or [] if str(s).strip()]
            if songs:
                return songs
        except Exception:
            pass
        # 文件没了就退回到内置的最小列表
        return ["晴天 周杰伦", "十年 陈奕迅", "小幸运 田馥甄", "演员 薛之谦", "成都 赵雷"]

    def pick_random_hot(self) -> str:
        import random

        return random.choice(self.hot_songs())

    def pick_random_song(self):
        """随机挑一首。

        优先挑**已经有成品缓存**的 —— 随机点歌本来就是随口听听，
        不该让人等几十秒去现场合成。只有全都没缓存时才退而求其次。
        """
        import random

        pool = self.random_library() + [
            s for s in self.all_songs() if s.get("file") or s.get("cached")
        ]
        if not pool:
            return None

        def has_audio(song):
            if self.cached_song(song):
                return True
            name = str(song.get("name") or "")
            if not name:
                return False
            return (self.song_cache / ("cover_" + self._safe_name(name) + ".wav")).is_file()

        cached = [s for s in pool if has_audio(s)]
        return random.choice(cached or pool)

    @filter.command("肥鱼随机唱", alias={"feiyu_rand"})
    async def random_sing(self, event: AstrMessageEvent):
        _ok, _wait = self._song_cd_block(event)
        if not _ok:
            yield event.plain_result(
                "点得太勤啦，%d 分钟后还能再点一首。" % (_wait // 60 + 1))
            return
        try:
            yield event.plain_result(await self.start_cover(event, self.pick_random_hot()))
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.command("肥鱼热门", alias={"feiyu_hot"})
    async def hot_list(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        names = self.hot_songs()
        yield event.plain_result(
            "随便唱的时候我从这些里挑：" + "、".join(s.split()[0] for s in names[:20])
            + f"…（共 {len(names)} 首）"
        )

    def find_song(self, query: str):
        q = str(query or "").strip().lower()
        if not q:
            return None
        songs = [s for s in self.all_songs()
                 if not str(s.get("file", "")).startswith("random/")]

        def keys(song):
            return [str(x).lower() for x in [song.get("name")] + list(song.get("aliases") or []) if x]

        for song in songs:  # 完全相同
            if q in keys(song):
                return song
        for song in songs:  # 包含
            for k in keys(song):
                if k and (q in k or k in q):
                    return song
        return None

    def song_lyrics(self, song):
        name = song.get("lyrics_file")
        if not name:
            return None
        path = self.song_dir / name
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except Exception:
            return None

    def song_names_text(self) -> str:
        clear = [str(s.get("name")) for s in self.song_library() if s.get("name")]
        covers = [str(s.get("name")) for s in self.cover_library() if s.get("name")]
        parts = []
        if clear:
            parts.append("清唱：" + "、".join(clear))
        if covers:
            parts.append("翻唱：" + "、".join(covers))
        return "；".join(parts) if parts else "（曲库是空的）"

    async def enqueue_song(self, event, song):
        name = str(song.get("name") or "")
        # 翻唱版优先：同一首歌既有清唱缓存又有翻唱时，发翻唱（有伴奏、更长）
        cover = self.cover_cache_path(name) if name else None
        if cover and cover.is_file() and cover.stat().st_size > 5000:
            ok = await self._send_audio(event.unified_msg_origin, cover, f"《{name}》给你。")
            if ok:
                return f"直接放现成的翻唱《{name}》。"
            return f"《{name}》发送失败了。"

        cached = self.cached_song(song)
        if not cached and song.get("cached"):
            cached = cover if (cover and cover.is_file()) else None
        if cached:
            chain = MessageChain(
                [Comp.Record.fromFileSystem(str(self.to_qq_wav(cached)))]
            )
            await self.context.send_message(event.unified_msg_origin, chain)
            return f"直接放现成的《{song.get('name')}》。"

        path = self.song_dir / song["file"]
        if not path.is_file():
            raise ValueError(f"曲谱文件不见了：{song['file']}")
        score_id = await self.client.upload(str(path), song["file"])
        note = await self.enqueue(
            event, "singing", dict(score_id=score_id, lyrics=self.song_lyrics(song))
        )
        # 记下这首歌的名字，deliver 完把成品写进缓存
        for job_id, row in self.jobs.items():
            if row.get("pending") and row.get("origin") == event.unified_msg_origin:
                row["song"] = str(song.get("name") or "")
        self.persist()
        return note

    # ---------- 翻唱（搜歌 → 分离 → 换声 → 混音）----------
    #
    # 走 WSL 里的 auto_cover.py：拿不到原版就用翻唱版，会明确告诉用户。
    # 一首约 2~3 分钟，所以后台跑，完成后主动发语音条。

    _COVER_PY = os.environ.get("FEIYU_PREPROCESS_PY",
                                  "/root/.local/share/feiyu-voice/cuda/preprocess/bin/python")
    _COVER_SCRIPT = os.environ.get("FEIYU_AUTO_COVER_PY",
                                   _WORKSPACE_WSL + "/auto_cover.py")

    @staticmethod
    def _safe_name(text: str) -> str:
        keep = [c for c in str(text) if c.isalnum() or c in "_-"]
        return "".join(keep)[:40] or "cover"

    _VERSION_HINTS = ("DJ版", "DJ", "Live", "现场", "变速版", "加速版",
                      "降调版", "升调版", "伴奏", "纯音乐", "Remix", "Acapella")

    def _cover_name(self, query: str) -> str:
        """2026-12-15：歌名+版本一起进缓存名，别让 DJ版 覆盖普通版。"""
        q = str(query or "").strip()
        parts = q.split()
        if not parts:
            return "cover"
        extras = []
        low = q.lower()
        for w in sorted(self._VERSION_HINTS, key=len, reverse=True):
            wl = w.lower()
            if wl in low and not any(wl in e.lower() or e.lower() in wl for e in extras):
                extras.append(w)
        base = parts[0] + ("_" + "_".join(extras) if extras else "")
        return self._safe_name(base)

    def cover_cache_path(self, name: str, full: bool = False) -> Path:
        tag = "_full" if full else ""
        return self.song_cache / f"cover_{self._safe_name(name)}{tag}.wav"

    async def _send_audio(self, origin, path: Path, caption: str = "唱好了，你听。") -> bool:
        """发语音条。照抄 deliver() 的写法：必须带一个 Plain，且失败要说出来。"""
        if self._she_sleeping():
            logger.info("[feiyu] 她关机了，这条语音不发")
            return False
        try:
            audio = await asyncio.to_thread(self.to_qq_wav, path)
            logger.info(f"[feiyu] 准备发送翻唱: {audio.name} ({audio.stat().st_size/1024:.0f} KB)")
            chain = MessageChain([
                Comp.Plain(caption),
                Comp.Record.fromFileSystem(str(audio)),
            ])
            sent = await self.context.send_message(origin, chain)
            if not sent:
                raise RuntimeError("平台拒绝了这条语音（send_message 返回 False）")
            logger.info(f"[feiyu] 翻唱已发送: {audio.name} → {origin}")
            return True
        except Exception as exc:
            logger.error(f"[feiyu] 发送翻唱失败: {type(exc).__name__}: {exc}")
            try:
                await self.context.send_message(
                    origin, MessageChain([Comp.Plain(f"唱好了，但发不出来：{exc}")])
                )
            except Exception:
                logger.exception("[feiyu] 连失败提示都发不出去")
            return False

    _FULL_WORDS = ("整首", "完整版", "完整", "全曲", "从头唱到尾",
                   "唱完整", "唱全", "全部唱完", "整个唱完", "别只唱一段")

    def _is_full_request(self, query: str) -> bool:
        """她说要整首才整首（默认还是 45 秒，快）。"""
        q = str(query or "")
        return any(w in q for w in self._FULL_WORDS)
    async def _cover_job(self, origin: str, query: str, name: str,
                         full: bool = False, force: bool = False):
        if self._she_sleeping():
            logger.info(f"[feiyu] 她关机了，《{query}》这次不做")
            return
        if self._game_on():
            logger.info(f"[feiyu] 游戏模式，《{query}》这次不做")
            return
        lock = getattr(self, "_cover_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._cover_lock = lock
        if lock.locked():
            logger.info(f"[feiyu] 前面还有翻唱在跑，《{query}》排队等")
            try:
                await self.context.send_message(
                    origin,
                    MessageChain([Comp.Plain(f"《{query}》排上了，等前面那首弄完就做。")]),
                )
            except Exception:
                pass
        async with lock:
            await self._cover_job_inner(origin, query, name, full, force)

    async def _cover_job_inner(self, origin: str, query: str, name: str,
                               full: bool = False, force: bool = False):
        flag = _ASTRBOT_DATA / "logs" / "cover_running.flag"
        try:
            flag.write_text(query, encoding="utf-8")
        except Exception:
            pass
        try:
            # 已经有成品就别重跑；但用户明确要重做（force）就必须真做
            ready = self.cover_cache_path(name, full)
            if not force and ready.is_file() and ready.stat().st_size > 5000:
                if full:
                    parts = sorted(self.song_cache.glob(f"cover_{name}_p*.wav"))
                    parts = [p for p in parts if p.stat().st_size > 20000]
                    if parts:
                        await self.context.send_message(
                            origin,
                            MessageChain([Comp.Plain(
                                f"《{query}》整首在这儿，分 {len(parts)} 段。")]),
                        )
                        for p in parts:
                            await self._send_audio(origin, p)
                            await asyncio.sleep(2)
                        self._mark_cover_done()
                        self._record_voice_event(query, len(parts), True, origin)
                        logger.info(f"[feiyu] 整首已存在，直接分段发出 {len(parts)} 段")
                        return
                else:
                    ok = await self._send_audio(origin, ready)
                    self._mark_cover_done()
                    self._record_voice_event(query, 1, bool(ok), origin)
                    logger.info(f"[feiyu] 短版已存在，直接发出 {ready.name}")
                    return

            cmd = ["wsl", "-d", "Ubuntu-24.04", "-u", "root", "--",
                   self._COVER_PY, self._COVER_SCRIPT, query, name]
            if full:
                cmd.append("--full")
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await proc.communicate()
            text = out.decode("utf-8", "replace")
            logger.info(f"[feiyu] 翻唱 {query} 结束 rc={proc.returncode}")
            cached = self.cover_cache_path(name, full)
            logger.info(
                f"[feiyu] 翻唱检查: rc={proc.returncode} "
                f"cache={cached.name} exists={cached.is_file()}"
            )
            if proc.returncode != 0:
                tail_lines = text.strip().splitlines()[-8:]
                logger.warning("[feiyu] 翻唱输出: "
                               + " | ".join(tail_lines)[:700])
            if proc.returncode == 0 and cached.is_file():
                # 整首模式：脚本会打印 PARTS: [...]，按顺序一条条发
                parts = []
                for line in text.splitlines():
                    if line.startswith("PARTS:"):
                        try:
                            import json as _json
                            parts = _json.loads(line[6:].strip())
                        except Exception:
                            parts = []
                if parts:
                    total = len(parts)
                    await self.context.send_message(
                        origin,
                        MessageChain([Comp.Plain(
                            f"《{query}》整首做好了，分 {total} 段发你。")]),
                    )
                    sent_ok = 0
                    for idx, pname in enumerate(parts, 1):
                        p = self.song_cache / str(pname)
                        if not p.is_file():
                            p = self.cover_cache_path(name).with_name(str(pname))
                        if not p.is_file():
                            logger.warning(f"[feiyu] 分段缺失: {pname}")
                            continue
                        if await self._send_audio(origin, p):
                            sent_ok += 1
                        await asyncio.sleep(2)
                    logger.info(f"[feiyu] 整首分段已发 {sent_ok}/{total}")
                    self._record_voice_event(query, sent_ok, sent_ok > 0, origin)
                else:
                    ok = await self._send_audio(origin, cached)
                    if not ok:
                        logger.error("[feiyu] 翻唱音频发送失败，已在群里提示")
                    self._record_voice_event(query, 1, bool(ok), origin)
                self._mark_cover_done()
            else:
                self._mark_cover_done()
                self._record_voice_event(query, 0, False, origin)
                reason = "拿不到音频（可能要 VIP）" if proc.returncode == 2 else "翻唱失败"
                tail = "\n".join(text.strip().splitlines()[-3:])[:200]
                await self.context.send_message(
                    origin,
                    MessageChain([Comp.Plain(f"《{query}》{reason}。{tail}")]),
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[feiyu] 翻唱任务出错: {exc}")
            try:
                await self.context.send_message(
                    origin, MessageChain([Comp.Plain(f"翻唱出错：{exc}")])
                )
            except Exception:
                pass
        finally:
            try:
                flag.unlink(missing_ok=True)
            except Exception:
                pass

    # 歌名后面跟这些词 = 要求重新生成，覆盖缓存
    RELOAD_WORDS = ("重新加载", "重新生成", "重新翻", "重做", "加载", "重来")

    def _pending_cover_path(self):
        return self.directory / "pending_cover.json"

    def _mark_cover_started(self, query: str, origin: str,
                            full: bool = False) -> None:
        try:
            import json as _json
            import time as _time
            self._pending_cover_path().write_text(
                _json.dumps({"query": query, "origin": origin,
                            "started": int(_time.time()), "full": bool(full)},
                           ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _record_voice_event(self, song: str, parts: int, ok: bool,
                            origin: str = "") -> None:
        """2026-11-18 爸："她唱歌已经发出来了，她自己不知道"。

        翻唱是后台任务：她那一轮对话早就结束了，成品是任务自己发出去的，
        所以她后面会说"我唱不了/还没唱"。这里在盘上留一条，
        agency 每轮读最后一条、注入给她（_voice_event_hint）。
        """
        try:
            import json as _json
            import time as _time
            p = self.directory / "voice_events.jsonl"
            row = {"ts": _time.time(), "song": str(song or "")[:40],
                   "parts": int(parts or 0), "ok": bool(ok),
                   "to": str(origin or "")[:80]}
            with p.open("a", encoding="utf-8") as fh:
                fh.write(_json.dumps(row, ensure_ascii=False) + "\n")
            keep = p.read_text(encoding="utf-8").splitlines()[-50:]
            p.write_text("\n".join(keep) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _mark_cover_done(self) -> None:
        try:
            self._pending_cover_path().unlink(missing_ok=True)
        except Exception:
            pass

    async def _resume_cover(self) -> None:
        """启动后检查：上次翻唱是不是被重启打断了，是就补做一次。"""
        import asyncio
        import json as _json
        import time as _time
        await asyncio.sleep(150)          # 等 TTS 之类都起来
        p = self._pending_cover_path()
        if not p.is_file():
            return
        try:
            info = _json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            p.unlink(missing_ok=True)
            return
        started = float(info.get("started") or 0)
        boot = float(getattr(self, "_boot_ts", 0) or 0)
        if boot and started >= boot - 5:
            # 这是本次启动之后写的 —— 说明任务正在跑，不要重复补做
            logger.info("[feiyu] pending 是本进程写的，说明任务还在跑，跳过补做")
            return
        age = _time.time() - started
        query = str(info.get("query") or "").strip()
        origin = str(info.get("origin") or "").strip()
        if not (query and origin) or age > 6 * 3600:
            p.unlink(missing_ok=True)
            return
        logger.info(f"[feiyu] 上次《{query}》没做完（中断 {int(age)} 秒前），补做一次")
        self._mark_cover_done()
        name = self._cover_name(query)
        was_full = bool(info.get("full"))
        if was_full:
            for w in self._FULL_WORDS:
                query = query.replace(w, " ").strip()
            name = self._cover_name(query) if query else name
        task = asyncio.create_task(
            self._cover_job(origin, query, name, was_full, True))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        try:
            await self.context.send_message(
                origin, MessageChain([Comp.Plain(
                    "刚才那首被重启打断了，我重新做一遍，等我会儿。")]))
        except Exception:
            pass
    async def start_cover(self, event, query: str, force: bool = False) -> str:
        query = str(query or "").strip()
        if not query:
            return "要翻唱哪首？说个歌名。"

        # 识别"加载"这类标记 —— 长的先匹配，避免"重新加载"被"加载"抢先
        # 但只有主人说的话才算"重做"，别人说了就只当普通点歌
        owner = self._is_owner(event) if hasattr(event, "get_sender_id") else True
        for word in self.RELOAD_WORDS:
            if word in query:
                query = query.replace(word, " ").strip()
                if owner:
                    force = True
                break
        if not query:
            return "要重做哪首？说个歌名。"

        # 去掉"来首/唱个/给我来一首"这类口头前缀，否则会存成 cover_来首雨爱.wav
        for head in ("给我来一首", "给我来首", "给我唱", "来一首", "来一个",
                     "唱一首", "点一首", "来首", "唱首", "唱个", "点首"):
            if query.startswith(head):
                query = query[len(head):].strip()
                break
        if not query:
            return "要重做哪首？说个歌名。"

        name = self._cover_name(query)
        # 2026-11-16 爸："让她唱完整却只发短的"
        # 原因：模型调用工具时只传歌名（song="南下"），"整首/完整"这些字在
        # 用户原话里，不在 query 里 → 永远判成短版（45 秒）。
        # 所以再看一眼用户原话。
        _raw = ""
        try:
            _raw = str(getattr(event, "message_str", "") or "")
        except Exception:
            _raw = ""
        want_full = self._is_full_request(query) or self._is_full_request(_raw)
        if want_full:
            for w in self._FULL_WORDS:
                query = query.replace(w, " ").strip()
            name = self._cover_name(query) if query else name
        cached = self.cover_cache_path(name, want_full)
        if force:
            logger.info(f"[feiyu] 强制重做《{query}》，忽略已有缓存 {cached.name}")
        if not force and cached.is_file() and cached.stat().st_size > 5000:
            if want_full:
                parts = sorted(self.song_cache.glob(f"cover_{name}_p*.wav"))
                parts = [p for p in parts if p.stat().st_size > 20000]
                if parts:
                    await self.context.send_message(
                        event.unified_msg_origin,
                        MessageChain([Comp.Plain(
                            f"《{query}》整首在这儿，分 {len(parts)} 段。")]),
                    )
                    sent = 0
                    for p in parts:
                        if await self._send_audio(event.unified_msg_origin, p):
                            sent += 1
                        await asyncio.sleep(2)
                    logger.info(f"[feiyu] 整首缓存分段发送 {sent}/{len(parts)}")
                    return "已发出：整首分段"
            ok = await self._send_audio(event.unified_msg_origin, cached)
            return "已发出：缓存版" if ok else "发送失败"
        full = want_full
        # 缓存里有的上面已经直接发出去了；走到这儿说明要现做——现做就得起 WSL
        if self._game_on():
            return self._game_note()
        self._mark_cover_started(query, event.unified_msg_origin, full)
        task = asyncio.create_task(
            self._cover_job(event.unified_msg_origin, query, name, full, force)
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        verb = "重新翻" if force else "翻唱"
        keep = "（会覆盖原来那版）" if force else ""
        if full:
            return f"已开始：整首《{query}》（8~12 分钟，好了自动分几条发你）"
        return f"已开始：{verb}《{query}》（2~3 分钟）"

    OWNER_QQ = os.environ.get("FEIYU_OWNER_QQ", "")      # 只有这个号能让她重做；未设置时只读/点歌功能受限

    _SONG_CD = {}
    SONG_CD_SEC = 300

    def _song_cd_block(self, event):
        """非主人 5 分钟一首。返回 (能不能点, 还要等几秒)。"""
        try:
            sid = str(event.get_sender_id() or "")
        except Exception:
            sid = ""
        try:
            is_owner = self._is_owner(event)
        except Exception:
            is_owner = True
        if not sid or is_owner:
            return True, 0
        import time as _t
        now = _t.time()
        last = float(self._SONG_CD.get(sid) or 0)
        left = self.SONG_CD_SEC - (now - last)
        if left > 0:
            return False, int(left)
        self._SONG_CD[sid] = now
        if len(self._SONG_CD) > 500:
            self._SONG_CD.clear()
        return True, 0

    def _is_owner(self, event) -> bool:
        try:
            sid = str(event.get_sender_id() or "")
        except Exception:
            sid = ""
        return sid == self.OWNER_QQ
    @filter.command("加载", alias={"肥鱼重翻", "feiyu_reload"})
    async def reload_command(self, event: AstrMessageEvent, song: GreedyStr):
        """重新做一版翻唱并覆盖旧缓存。用法：/加载 雨爱"""
        try:
            if not self._is_owner(event):
                yield event.plain_result("重做这个得我爸点头，我说了不算。想听的话说「唱首 XX」就行。")
                return
            title = str(song).strip()
            if not title:
                yield event.plain_result("用法：/加载 歌名，比如 /加载 雨爱")
                return
            yield event.plain_result(await self.start_cover(event, title, force=True))
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.command("肥鱼翻唱", alias={"feiyu_cover"})
    async def cover_command(self, event: AstrMessageEvent, song: GreedyStr):
        _ok, _wait = self._song_cd_block(event)
        if not _ok:
            yield event.plain_result(
                "点得太勤啦，%d 分钟后还能再点一首。" % (_wait // 60 + 1))
            return
        try:
            yield event.plain_result(await self.start_cover(event, str(song)))
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.llm_tool(name="feiyu_cover")
    async def cover_tool(self, event: AstrMessageEvent, song: str = "") -> str:
        """把任意一首歌翻唱成肥鱼的声音（带原曲伴奏）。

        对方点了一首具体的歌（"唱首十年""来首雨爱""会唱小幸运吗"）时，用这个工具去做。
        "唱首歌""随便来一首"这种没点名，才用 feiyu_sing_song。

        唱不唱由你自己决定：觉得不合适、不想唱、或者你判断没必要再来一遍，那就不调这个工具，
        直接跟他说你的想法。他点歌是请求，不是命令。

        对方点名某个歌手时，把歌手一起写进 song（例如「晴天 周杰伦」），能提高搜到原版的概率。

        对方要 dj 版 / remix / 加速版 / live 版 / 某个歌手的版本时，把这些词**原样**写进 song
        （例如「雨爱 dj版」「十年 live」）。这个工具什么版本都能搜，不要因为"没做过这个版本"就拒绝。

        对方在歌名后面加了「加载」（例如「来首雨爱 加载」）表示**要重新做一版、覆盖原来的**，
        把「加载」也一起写进 song 就行，工具会自动识别并强制重做。

        对方要「整首 / 完整版 / 完整」时，把原词一起写进 song（例如「雨爱 完整」），
        工具会发整首（分段几条），不是 45 秒。

        Args:
            song(string): 歌名，最好带歌手名。例如 雨爱 杨丞琳。
        """
        try:
            return await self.start_cover(event, song)
        except Exception as exc:
            return str(exc)

    @filter.command("肥鱼歌单", alias={"feiyu_songs"})
    async def song_list(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        yield event.plain_result("我会唱这些：" + self.song_names_text())

    @filter.llm_tool(name="feiyu_sing_song")
    async def sing_song_tool(self, event: AstrMessageEvent, song: str = "") -> str:
        """唱清唱曲库里的歌（没有伴奏）。**只用于两种情形**：

        1. 对方没点具体歌名（"唱首歌""随便来一首""来一个"）→ song 留空，随机挑一首
        2. 对方点的正好是曲库里的这几首：小星星、两只老虎、生日快乐、老男孩、雨爱

        **对方点名了曲库以外的歌（十年、晴天、小幸运…），必须改用 feiyu_cover 翻唱**，
        不要用本工具报"没学会"——那样对方会觉得你笨。

        Args:
            song(string): 曲库里的歌名；"随便唱一首"时留空。
        """
        try:
            query = str(song or "").strip()
            if not query:
                picked = self.pick_random_hot()
                return await self.start_cover(event, picked)
            hit = self.find_song(query)
            if not hit:
                # 曲库里没有 → 自动转翻唱（对方点了具体歌名，不该扑空）
                return await self.start_cover(event, query)
            return await self.enqueue_song(event, hit)
        except Exception as exc:
            return str(exc)

    @filter.command("肥鱼状态", alias={"feiyu_status"})
    async def capabilities(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        try:
            data = (await self.client.request("GET", "/v1/capabilities")).json()
            tts = any(row["available"] for row in data["tts"])
            rvc = any(row["available"] for row in data["rvc"])
            yield event.plain_result(
                f"肥鱼服务：说话 {'可用' if tts else '未安装'}；换声 {'可用' if rvc else '未安装'}；按谱唱歌 {'可用' if data['singing']['available'] else '未安装'}。"
            )
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.command("肥鱼说话", alias={"feiyu_tts"})
    async def speech(self, event: AstrMessageEvent, text: GreedyStr):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        try:
            yield event.plain_result(
                await self.enqueue(
                    event,
                    "speech",
                    dict(text=str(text), style=self.config.get("style", "cute")),
                )
            )
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.command("肥鱼换声", alias={"feiyu_rvc"})
    async def conversion(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        try:
            audio_id = await self.attached_asset(event, {".wav", ".flac"})
            yield event.plain_result(
                await self.enqueue(event, "conversion", dict(audio_id=audio_id))
            )
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.command("肥鱼唱歌", alias={"feiyu_sing"})
    async def singing(self, event: AstrMessageEvent, lyrics: GreedyStr):
        _ok, _wait = self._song_cd_block(event)
        if not _ok:
            yield event.plain_result(
                "点得太勤啦，%d 分钟后还能再点一首。" % (_wait // 60 + 1))
            return
        raw = str(lyrics).strip()
        if not raw:
            try:
                yield event.plain_result(await self.start_cover(event, self.pick_random_hot()))
            except Exception as exc:
                yield event.plain_result(str(exc))
            return
        try:
            score_id = await self.attached_asset(event, {".mid", ".midi", ".abc"})
        except ValueError:
            # 没带附件：当成歌名去曲库里找
            hit = self.find_song(raw)
            try:
                if hit:
                    yield event.plain_result(await self.enqueue_song(event, hit))
                else:
                    # 曲库没有 → 自动翻唱
                    yield event.plain_result(await self.start_cover(event, raw))
            except Exception as exc:
                yield event.plain_result(str(exc))
            return
        except Exception as exc:
            yield event.plain_result(str(exc))
            return
        try:
            yield event.plain_result(
                await self.enqueue(
                    event,
                    "singing",
                    dict(score_id=score_id, lyrics=raw or None),
                )
            )
        except Exception as exc:
            yield event.plain_result(str(exc))

    @filter.command("肥鱼任务", alias={"feiyu_job"})
    async def job(self, event: AstrMessageEvent, job_id: str):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        try:
            if self.jobs.get(job_id, {}).get("origin") != event.unified_msg_origin:
                raise ValueError("本会话没有这个任务。")
            result = await self.client.status(job_id)
            if result["status"] == "success":
                audio = await self.client.download(job_id, self.directory)
                audio = await asyncio.to_thread(self.to_qq_wav, audio)
                yield event.chain_result([Comp.Record.fromFileSystem(str(audio))])
            else:
                yield event.plain_result("肥鱼任务状态：" + result["status"])
        except Exception as exc:
            yield event.plain_result(str(exc))

    async def _quick_say(self, text: str, style: str = "") -> str:
        """直接问常驻 TTS 要音频（2 秒），失败返回空。"""
        import httpx
        import tempfile
        if self._game_on():
            return ""
        text = (text or "").strip()
        if not text:
            return ""
        # 不指定时用配置里的统一声线（现在是 erii）
        style = style or self.config.get("style", "cute") or "cute"
        # 要发语音：先保证常驻 TTS 起来（必要时让看图让位）
        try:
            import asyncio as _aio
            proc = await _aio.create_subprocess_exec(
                "wsl", "-d", "Ubuntu-24.04", "-u", "root", "--", "bash",
                _ENSURE_TTS_SH,
                stdout=_aio.subprocess.DEVNULL, stderr=_aio.subprocess.DEVNULL)
            try:
                await _aio.wait_for(proc.wait(), timeout=75)
            except _aio.TimeoutError:
                proc.kill()
        except Exception:
            pass
        import asyncio as _asyncio

        async def wait_ready(port: int, budget: float = 180.0) -> bool:
            """模型在加载时先等，别一上来就判死。"""
            t0 = _asyncio.get_event_loop().time()
            while True:
                try:
                    async with httpx.AsyncClient(timeout=5) as hc:
                        hr = await hc.get(f"http://127.0.0.1:{port}/health")
                    if hr.status_code == 200 and 'true' in hr.text:
                        return True
                except Exception:
                    pass
                if _asyncio.get_event_loop().time() - t0 > budget:
                    return False
                await _asyncio.sleep(3)

        for port in (9881, 9880):
            # 9881 是常驻服务：等它加载完；9880 是冷启动慢路，不在这等
            if port == 9881 and not await wait_ready(port):
                logger.warning("[feiyu] 常驻 TTS 180 秒内没就绪，改走队列")
                continue
            for attempt in (1, 2):
                try:
                    # 长句 + 克隆音色可能要 50 秒以上，45 秒会假超时
                    async with httpx.AsyncClient(timeout=300) as cl:
                        r = await cl.post(f"http://127.0.0.1:{port}/speak",
                                          json={"text": text[:200], "voice": "feiyu",
                                                "style": style})
                    if r.status_code == 200 and len(r.content) > 3000:
                        out = Path(tempfile.mkdtemp(prefix="feiyu_say_")) / "say.wav"
                        out.write_bytes(r.content)
                        logger.info(f"[feiyu] 快速语音成功（{port}，{len(r.content)//1024} KB）")
                        return str(out)
                    logger.warning(f"[feiyu] 快速语音 {port} 返回 {r.status_code}"
                                   f"（第 {attempt} 次）")
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[feiyu] 快速语音 {port} 失败（第 {attempt} 次）: "
                                   f"{type(exc).__name__} {exc}")
                if attempt == 1:
                    await _asyncio.sleep(3)
        return ""

    # ---------------- 语音通话模式（2026-11-16 爸要的）----------------
    # QQ 机器人没法建立真正的双向音频流（NapCat 只能发语音条），
    # 所以"通话"做成对讲：爸发语音 → 她听懂 → **用语音回**。
    # 开关：/肥鱼通话 on|off
    CALL_FLAG = _ASTRBOT_DATA / "logs" / "voice_call.flag"

    def _call_on(self) -> bool:
        try:
            return self.CALL_FLAG.is_file()
        except Exception:
            return False

    @filter.command("肥鱼通话", alias={"feiyu_call"})
    async def call_mode(self, event: AstrMessageEvent, arg: str = ""):
        """开关语音通话模式：开了之后你用语音说话，她就用语音回。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        want = str(arg or "").strip().lower()
        if want in ("on", "开", "1", "true", "开吧"):
            self.CALL_FLAG.parent.mkdir(parents=True, exist_ok=True)
            self.CALL_FLAG.write_text("on", encoding="utf-8")
            yield event.plain_result("通话模式开了。你发语音，我就用语音回你。")
        elif want in ("off", "关", "0", "false", "关掉"):
            self.CALL_FLAG.unlink(missing_ok=True)
            yield event.plain_result("通话模式关了，还是打字吧。")
        else:
            st = "开着" if self._call_on() else "关着"
            yield event.plain_result(f"通话模式现在{st}。用 /肥鱼通话 on 或 off 切。")

    def _incoming_voice_or_asked(self, event) -> bool:
        """2026-12-15：通话模式以前每轮都回语音（文字也回），越回越慢；只在真发语音/明确要声音时回。"""
        try:
            for c in event.get_messages():
                if isinstance(c, Comp.Record):
                    return True
        except Exception:
            pass
        txt = str(getattr(event, "message_str", "") or "")
        # 和 agency 的 _VOICE_WORDS 对齐：通话模式开着时由这里接管自动语音
        return any(w in txt for w in (
            "发个语音", "发条语音", "发语音", "语音回", "用语音", "用声音",
            "语音说", "说句话", "听听你的声音", "说给我听", "念给我听",
        ))

    @filter.on_llm_response()
    async def voice_call_reply(self, event: AstrMessageEvent, resp):
        """通话模式：她这条回复额外送一条语音（文字照发，两边都有）。"""
        try:
            if self._she_sleeping():
                return
            if not self._call_on() or not self._is_owner(event):
                return
            if self._game_on():
                return
            if not self._incoming_voice_or_asked(event):
                return
            # 已经发过语音的不再自动补：主动 feiyu_speak 优先；另一条自动路径先排上也让位
            try:
                if event.get_extra("feiyu_spoke") or event.get_extra("feiyu_auto_voice"):
                    return
            except Exception:
                pass
            text = str(getattr(resp, "completion_text", "") or "").strip()
            if not text:
                return
            # 她自己标了 &&voice&& 时交给 agency 那条路，避免同一条发两遍
            if "&&voice&&" in text:
                return
            try:
                event.set_extra("feiyu_auto_voice", True)
            except Exception:
                pass
            # 文字先走；语音在后台合成补发，别把整条回复卡在 TTS 上。
            asyncio.create_task(self._call_voice_later(event.unified_msg_origin, text[:200]))
            logger.info("[feiyu] 通话模式：文字先走，语音后台补")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu] 通话模式回语音失败: {exc}")

    async def _call_voice_later(self, umo: str, text: str) -> None:
        try:
            if self._she_sleeping() or not self._call_on():
                return
            wav = await self._quick_say(text)
            if not wav:
                return
            await self.context.send_message(umo, MessageChain([Comp.Record(file=wav)]))
            logger.info("[feiyu] 通话模式：语音后台补了一条")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu] 通话模式后台语音失败: {exc}")

    @filter.llm_tool(name="feiyu_speak")
    async def speak_tool(
        self, event: AstrMessageEvent, text: str, style: str = ""
    ) -> str:
        """用肥鱼声音朗读或说话。需要演唱谱子时使用 feiyu_sing；已有音频换声使用 feiyu_convert。

        Args:
            text(string): 要说的文字，最多2000字。可以用顿号、省略号、叠词和句尾语气词表达情绪，不要写情绪标签。
            style(string): cute / gentle / xiami / erii / yousu；留空用当前配置的统一声线（现在是 erii）；除非对方明确要求别的声线，否则不要指定。
        """
        # ① 优先走快路：直接合成、当场发出
        if self._she_sleeping():
            return "（她关机了，这条语音没发。）"
        if self._game_on():
            return self._game_note()
        try:
            wav = await self._quick_say(text)
            if wav:
                chain = MessageChain([Comp.Record(file=wav)])
                sent = await self.context.send_message(event.unified_msg_origin, chain)
                if sent is False:
                    logger.warning(f"[feiyu] 语音发出去了但平台说没送到: {wav}")
                    return ("音频合成好了，但平台没接收（可能被限流）。"
                            "要我再试一次就说一声。")
                try:
                    event.set_extra("feiyu_spoke", True)
                except Exception:
                    pass
                return "已经用语音说出来了（就在上面那条）。"
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu] 快路失败，改走队列: {exc}")
        # ② 快路不行再走原来的后台队列
        try:
            result = await self.enqueue(event, "speech",
                                        dict(text=text,
                                             style=style or self.config.get("style", "cute")))
            try:
                if str(result).startswith("已提交"):
                    event.set_extra("feiyu_spoke", True)
            except Exception:
                pass
            return result
        except Exception as exc:
            return str(exc)

    @filter.llm_tool(name="feiyu_asmr")
    async def asmr_tool(self, event: AstrMessageEvent, text: str) -> str:
        """贴近耳边小声说一段（ASMR 风格）：语速慢一点、音量轻一点。只私下用。

        Args:
            text(string): 要小声说的话，200 字内
        """
        if self._she_sleeping():
            return "（她关机了，这条没发。）"
        if self._game_on():
            return self._game_note()
        text = str(text or "").strip()
        if not text:
            return "要小声说什么？"
        try:
            import tempfile
            wav = await self._quick_say(text, style="gentle")
            if not wav:
                return "声音没合成出来（TTS 没就绪），等会儿再试。"
            out = Path(tempfile.mkdtemp(prefix="feiyu_asmr_")) / "asmr.wav"
            r = subprocess.run(
                [self._FFMPEG, "-y", "-v", "error", "-i", wav,
                 "-af", "volume=0.55,atempo=0.92", str(out)],
                capture_output=True, text=True, timeout=120)
            if r.returncode != 0 or not out.is_file():
                logger.warning(f"[feiyu] ASMR 变声失败: {(r.stderr or '')[-200:]}")
                return "声音处理失败了。"
            audio = await asyncio.to_thread(self.to_qq_wav, out)
            sent = await self.context.send_message(
                event.unified_msg_origin,
                MessageChain([Comp.Record.fromFileSystem(str(audio))]))
            if sent is False:
                return "语音平台没接收（可能被限流）。"
            return "小声说完了，就在上面那条。"
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu] ASMR 失败: {exc}")
            return f"没说出来：{exc}"

    async def _whisper_say(self, event: AstrMessageEvent, text: str) -> str:
        """2026-12-15：按视频里的思路，用 instruct 声线说悄悄话。"""
        if self._she_sleeping():
            return "（她关机了，这条语音没发。）"
        if self._game_on():
            return self._game_note()
        text = str(text or "").strip()
        if not text:
            return "要悄悄说什么？"
        try:
            import tempfile
            style = str(self.config.get("whisper_style", "erii_whisper"))
            wav = await self._quick_say(text, style=style)
            if not wav:
                return "声音没合成出来（TTS 没就绪），等会儿再试。"
            out = Path(tempfile.mkdtemp(prefix="feiyu_whisper_")) / "whisper.wav"
            r = subprocess.run(
                [self._FFMPEG, "-y", "-v", "error", "-i", wav,
                 "-af", "volume=0.5,atempo=0.92,highpass=f=100,lowpass=f=7000", str(out)],
                capture_output=True, text=True, timeout=120)
            if r.returncode != 0 or not out.is_file():
                logger.warning(f"[feiyu] 耳语处理失败: {(r.stderr or '')[-200:]}")
                return "声音处理失败了。"
            audio = await asyncio.to_thread(self.to_qq_wav, out)
            sent = await self.context.send_message(
                event.unified_msg_origin,
                MessageChain([Comp.Record.fromFileSystem(str(audio))]))
            if sent is False:
                return "语音平台没接收（可能被限流）。"
            return "悄悄说完了，就在上面那条。"
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu] 耳语失败: {exc}")
            return f"没说出来：{exc}"

    @filter.llm_tool(name="feiyu_whisper")
    async def whisper_tool(self, event: AstrMessageEvent, text: str) -> str:
        """贴近耳边小声说悄悄话（耳语）。声音轻、慢，带气声，像怕旁边的人听见。
        只在她想悄悄说的时候用；普通说话不要用。

        Args:
            text(string): 要悄悄说的话，200 字内
        """
        return await self._whisper_say(event, text)

    @filter.command("耳语", alias={"悄悄话", "feiyu_whisper"})
    async def whisper_cmd(self, event: AstrMessageEvent, text: GreedyStr = ""):
        """爸爸测试用：/耳语 要说的话"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        yield event.plain_result(await self._whisper_say(event, str(text or "")))

    @filter.llm_tool(name="feiyu_convert")
    async def convert_tool(
        self, event: AstrMessageEvent, source: str = "attachment"
    ) -> str:
        """把当前消息所附的清唱或语音转换成肥鱼音色。需要已有音频；不能直接把谱子交给RVC。

        Args:
            source(string): 固定为attachment，表示使用本消息附件，不能填写文件路径或URL。
        """
        try:
            if source != "attachment":
                return "只能使用本消息附件。"
            audio_id = await self.attached_asset(event, {".wav", ".flac"})
            return await self.enqueue(event, "conversion", dict(audio_id=audio_id))
        except Exception as exc:
            return str(exc)

    @filter.llm_tool(name="feiyu_sing")
    async def sing_tool(self, event: AstrMessageEvent, lyrics: str = "") -> str:
        """根据当前消息所附的MIDI或ABC主旋律和中文歌词唱歌，服务自动使用SVS后再调用RVC。一字多音用_占位。

        Args:
            lyrics(string): 按音符顺序排列的歌词；内嵌完整歌词的MIDI可留空。
        """
        try:
            score_id = await self.attached_asset(event, {".mid", ".midi", ".abc"})
            return await self.enqueue(
                event, "singing", dict(score_id=score_id, lyrics=lyrics or None)
            )
        except Exception as exc:
            return str(exc)

    async def terminate(self):
        watch = getattr(self, "_watchdog", None)
        if watch:
            watch.cancel()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.close()
