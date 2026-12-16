import asyncio
import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

import httpx
from quart import jsonify, request

from astrbot.api import llm_tool, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

PLUGIN_NAME = "memory_diary"
DATA_DIR = Path(__file__).resolve().parents[2]
PLUGIN_DIR = DATA_DIR / "plugin_data" / "memory_diary"
DB_PATH = PLUGIN_DIR / "memory.db"
MAX_CONTENT = 1200
MAX_BUFFER_PER_SESSION = 1000
MAX_DIARY_INPUT = 12000


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return date.today().strftime("%Y-%m-%d")


def _db():
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _kind(umo: str) -> str:
    if "GroupMessage" in umo:
        return "群聊"
    if "FriendMessage" in umo:
        return "私聊"
    return "其他"


def _api_key():
    """找 DeepSeek 的 API Key。

    坑：provider_sources 里的条目**没有 provider 字段**
    （只有 id / type / api_base / key），所以原来判断
    `source.get("provider") == "deepseek"` 永远为假。

    这里按 id / type / api_base 综合判断，再回退到
    AstrBot/api_key.txt（用户手动放 Key 的地方）。
    """
    try:
        with open(DATA_DIR / "cmd_config.json", encoding="utf-8-sig") as f:
            cfg = json.load(f)
        fallback = None
        for source in cfg.get("provider_sources", []):
            keys = source.get("key") or []
            if isinstance(keys, str):
                keys = [keys]
            keys = [k for k in keys if k and str(k).strip()]
            if not keys:
                continue
            ident = str(source.get("id") or "").lower()
            api_base = str(source.get("api_base") or "").lower()
            ptype = str(source.get("type") or "").lower()
            looks_deepseek = (
                "deepseek" in ident
                or "deepseek" in api_base
            )
            if looks_deepseek:
                return str(keys[0]).strip()
            if fallback is None and "openai_chat_completion" in ptype:
                fallback = str(keys[0]).strip()
        if fallback:
            return fallback
    except Exception:
        pass

    # 回退：AstrBot 根目录的 api_key.txt（用户手工放 DeepSeek Key 的习惯位置）
    for cand in (DATA_DIR.parent / "api_key.txt", DATA_DIR / "api_key.txt"):
        try:
            if cand.is_file():
                txt = cand.read_text(encoding="utf-8", errors="ignore").strip()
                if txt:
                    return txt.splitlines()[0].strip()
        except Exception:
            pass
    return None


@register("memory_diary", "Seuur", "记忆日记", "2.3.0", "每天自动写日记")
class MemoryDiary(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self._task = None
        self._locks = {}
        self._init_db()
        self._register_web_apis()
        try:
            self._task = asyncio.create_task(self._daily_loop())
        except RuntimeError:
            pass

    def _init_db(self):
        con = _db()
        try:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    umo TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS buffer (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    umo TEXT NOT NULL,
                    day TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    role TEXT NOT NULL,
                    sender_name TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_buffer_umo_day
                    ON buffer (umo, day, id);
                CREATE TABLE IF NOT EXISTS diaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    umo TEXT NOT NULL,
                    day TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    content TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    persona_id TEXT NOT NULL DEFAULT '',
                    UNIQUE (umo, day)
                );
                CREATE INDEX IF NOT EXISTS idx_diaries_umo_day
                    ON diaries (umo, day DESC);
                CREATE TABLE IF NOT EXISTS diary_sources (
                    umo TEXT NOT NULL,
                    source_umo TEXT NOT NULL,
                    PRIMARY KEY (umo, source_umo)
                );
                CREATE TABLE IF NOT EXISTS diary_settings (
                    umo TEXT PRIMARY KEY,
                    read_limit INTEGER NOT NULL DEFAULT 5
                );
                """
            )
            cols = [row[1] for row in con.execute("PRAGMA table_info(diaries)")]
            if "persona_id" not in cols:
                con.execute(
                    "ALTER TABLE diaries ADD COLUMN persona_id TEXT NOT NULL DEFAULT ''"
                )
            con.commit()
        finally:
            con.close()

    def _register_web_apis(self):
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/sessions",
            self._api_sessions,
            ["GET"],
            "获取所有会话及日记开关状态",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/settings",
            self._api_settings,
            ["POST"],
            "设置某个会话是否自动写日记",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/entries",
            self._api_entries,
            ["GET"],
            "读取某个会话的日记",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/search",
            self._api_search,
            ["POST"],
            "搜索某个会话的日记",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/clear",
            self._api_clear,
            ["POST"],
            "清空某个会话的日记和素材",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/sources",
            self._api_sources,
            ["GET"],
            "读取某个会话的跨会话日记来源",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/sources/save",
            self._api_sources_save,
            ["POST"],
            "保存某个会话的跨会话日记来源",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/read-limit",
            self._api_read_limit,
            ["GET"],
            "读取某个会话的日记读取篇数",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/read-limit/save",
            self._api_read_limit_save,
            ["POST"],
            "保存某个会话的日记读取篇数",
        )

    # ---------- 数据层 ----------

    def _touch_session(self, umo: str, display_name: str = ""):
        now = _now()
        con = _db()
        try:
            con.execute(
                "INSERT INTO sessions (umo, display_name, enabled, created_at, updated_at) "
                "VALUES (?, ?, 0, ?, ?) "
                "ON CONFLICT(umo) DO UPDATE SET "
                "display_name=CASE WHEN excluded.display_name<>'' THEN excluded.display_name ELSE sessions.display_name END, "
                "updated_at=excluded.updated_at",
                (umo, display_name or "", now, now),
            )
            con.commit()
        finally:
            con.close()

    def _enabled(self, umo: str) -> bool:
        con = _db()
        try:
            row = con.execute(
                "SELECT enabled FROM sessions WHERE umo=?", (umo,)
            ).fetchone()
            return bool(row and row["enabled"])
        finally:
            con.close()

    def _buffer_add(self, umo: str, role: str, content: str, sender_name=""):
        if not content or not content.strip() or not self._enabled(umo):
            return
        content = content.strip()[:MAX_CONTENT]
        con = _db()
        try:
            con.execute(
                "INSERT INTO buffer (umo, day, ts, role, sender_name, content) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (umo, _today(), _now(), role, str(sender_name or ""), content),
            )
            con.execute(
                "DELETE FROM buffer WHERE umo=? AND id NOT IN "
                "(SELECT id FROM buffer WHERE umo=? ORDER BY id DESC LIMIT ?)",
                (umo, umo, MAX_BUFFER_PER_SESSION),
            )
            con.commit()
        finally:
            con.close()

    def _recent_diaries(self, umo: str, limit: int):
        con = _db()
        try:
            rows = con.execute(
                "SELECT id, umo, day, created_at, content, message_count, persona_id "
                "FROM diaries WHERE umo=? ORDER BY day DESC, id DESC LIMIT ?",
                (umo, max(1, min(int(limit), 500))),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def _search_diaries(self, umo: str, query: str, limit: int):
        limit = max(1, min(int(limit or 5), 30))
        q = (query or "").strip()
        rows = self._recent_diaries(umo, 500)
        if not rows or not q:
            return rows[:limit]
        terms = [t for t in re.split(r"[\s,，。！？!?;；:：/、]+", q) if len(t) >= 2]
        scored = []
        for row in rows:
            content = row["content"]
            score = 0
            if q in content:
                score += 10
            for term in terms:
                score += content.count(term) * 2
            if score:
                scored.append((score, row))
        if not scored:
            return rows[:limit]
        scored.sort(key=lambda item: (item[0], item[1]["day"]), reverse=True)
        return [row for _, row in scored[:limit]]

    def _source_umos(self, umo: str):
        sources = [umo]
        try:
            con = _db()
            rows = con.execute(
                "SELECT source_umo FROM diary_sources WHERE umo=? ORDER BY source_umo",
                (umo,),
            ).fetchall()
            con.close()
            for row in rows:
                source = str(row["source_umo"])
                if source and source not in sources:
                    sources.append(source)
        except Exception:
            pass
        return sources

    def _read_limit(self, umo: str):
        try:
            con = _db()
            row = con.execute(
                "SELECT read_limit FROM diary_settings WHERE umo=?", (umo,)
            ).fetchone()
            con.close()
            if row and row["read_limit"]:
                return max(1, min(int(row["read_limit"]), 20))
        except Exception:
            pass
        return 5

    def _recent_diaries_multi(self, umos, limit: int):
        rows = []
        for source in umos:
            rows.extend(self._recent_diaries(source, 500))
        rows.sort(key=lambda row: (row["day"], row["id"]), reverse=True)
        return rows[: max(1, min(int(limit), 500))]

    def _search_diaries_multi(self, umos, query: str, limit: int):
        limit = max(1, min(int(limit or 5), 30))
        q = (query or "").strip()
        rows = []
        for source in umos:
            rows.extend(self._recent_diaries(source, 500))
        if not rows or not q:
            rows.sort(key=lambda row: (row["day"], row["id"]), reverse=True)
            return rows[:limit]
        terms = [t for t in re.split(r"[\s,，。！？!?;；:：/、]+", q) if len(t) >= 2]
        scored = []
        for row in rows:
            content = row["content"]
            score = 0
            if q in content:
                score += 10
            for term in terms:
                score += content.count(term) * 2
            if score:
                scored.append((score, row))
        if not scored:
            rows.sort(key=lambda row: (row["day"], row["id"]), reverse=True)
            return rows[:limit]
        scored.sort(key=lambda item: (item[0], item[1]["day"]), reverse=True)
        return [row for _, row in scored[:limit]]

    def _display_name(self, umo: str):
        names = self._alias_names()
        if names.get(umo):
            return names[umo]
        try:
            con = _db()
            row = con.execute(
                "SELECT display_name FROM sessions WHERE umo=?", (umo,)
            ).fetchone()
            con.close()
            if row and row["display_name"]:
                return str(row["display_name"])
        except Exception:
            pass
        return umo

    @staticmethod
    def _public_diary(row):
        return {
            "time": f"{row['day']} 00:00:00",
            "role": "diary",
            "speaker": "助手",
            "content": row["content"],
            "message_count": row.get("message_count", 0),
            "persona_id": row.get("persona_id") or "未记录",
        }

    # ---------- 自动收集素材 ----------

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def capture_user(self, event: AstrMessageEvent):
        raw = getattr(event.message_obj, "raw_message", None)
        if raw is not None:
            try:
                if raw.get("post_type") != "message":
                    return
            except Exception:
                return
        text = (event.message_str or "").strip()
        if not text or text.startswith(("/", "／")):
            return
        # AstrBot 自带指令（唤醒前缀会被框架剥掉，所以 reset 等要单独过滤）
        if re.match(
            r"^(help|sid|name|reset|stop|new|stats|provider|dashboard_update|set|unset)(?:\s|$)",
            text,
            re.IGNORECASE,
        ):
            return
        # 插件管理指令不写入日记素材
        if re.match(r"^(同意|拒绝)(?:\s+\d+)?$", text):
            return
        if re.match(r"^/?退群(?:\s+\d+)?$", text):
            return
        if re.match(r"^/?删好友\s+\d+$", text):
            return
        if text in {"统计", "/统计", "助手统计", "/助手统计"}:
            return
        sender_id = str(event.get_sender_id())
        if sender_id == str(event.get_self_id()):
            return
        umo = event.unified_msg_origin
        name = ""
        try:
            name = event.get_sender_name() or ""
        except Exception:
            pass
        if not name:
            name = str(getattr(event.message_obj.sender, "nickname", "") or "")
        self._touch_session(umo, name)
        self._buffer_add(umo, "user", text, name)

    @filter.on_llm_response(priority=99999)
    async def capture_assistant(self, event: AstrMessageEvent, response):
        if event.get_extra("memory_diary_saved_response"):
            return
        text = (getattr(response, "completion_text", "") or "").strip()
        if not text:
            return
        event.set_extra("memory_diary_saved_response", True)
        umo = event.unified_msg_origin
        self._touch_session(umo, "")
        self._buffer_add(umo, "assistant", text, "助手")

    # ---------- 每天写日记 ----------

    async def _daily_loop(self):
        await asyncio.sleep(10)
        while True:
            try:
                await self._generate_due_diaries()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[memory_diary] 自动生成日记失败")
            await asyncio.sleep(300)

    async def _generate_due_diaries(self):
        today = _today()
        con = _db()
        try:
            pairs = con.execute(
                "SELECT DISTINCT umo, day FROM buffer WHERE day < ? "
                "AND umo IN (SELECT umo FROM sessions WHERE enabled=1) "
                "ORDER BY day ASC, umo ASC",
                (today,),
            ).fetchall()
        finally:
            con.close()
        for row in pairs:
            await self._generate_one(row["umo"], row["day"])

    def _lock_for(self, umo: str):
        lock = self._locks.get(umo)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[umo] = lock
        return lock

    def _persona_id_for_umo(self, umo: str):
        persona_id = ""
        try:
            con = sqlite3.connect(f"file:{DATA_DIR / 'data_v4.db'}?mode=ro", uri=True)
            row = con.execute(
                "SELECT value FROM preferences WHERE scope='umo' AND scope_id=? "
                "AND key='session_service_config'",
                (umo,),
            ).fetchone()
            if row and row[0]:
                data = json.loads(row[0]).get("val", {})
                persona_id = str(data.get("persona_id") or "")
            con.close()
        except Exception:
            pass
        if persona_id:
            return persona_id
        try:
            with open(DATA_DIR / "cmd_config.json", encoding="utf-8-sig") as f:
                cfg = json.load(f)
            return str(
                cfg.get("agent_runner", {})
                .get("config", {})
                .get("persona", {})
                .get("persona_id")
                or "default"
            )
        except Exception:
            return "default"

    def _persona_for_umo(self, umo: str):
        persona_id = self._persona_id_for_umo(umo)
        prompt = ""
        if persona_id and persona_id != "default":
            try:
                con = sqlite3.connect(f"file:{DATA_DIR / 'data_v4.db'}?mode=ro", uri=True)
                row = con.execute(
                    "SELECT system_prompt FROM personas WHERE persona_id=?",
                    (persona_id,),
                ).fetchone()
                if row and row[0]:
                    prompt = str(row[0]).strip()
                con.close()
            except Exception:
                pass
        return persona_id, prompt

    async def _generate_one(self, umo: str, day: str):
        lock = self._lock_for(umo)
        if lock.locked():
            return
        async with lock:
            con = _db()
            try:
                rows = con.execute(
                    "SELECT role, sender_name, content FROM buffer "
                    "WHERE umo=? AND day=? ORDER BY id ASC",
                    (umo, day),
                ).fetchall()
                exists = con.execute(
                    "SELECT 1 FROM diaries WHERE umo=? AND day=?", (umo, day)
                ).fetchone()
            finally:
                con.close()
            if not rows or exists:
                if exists:
                    self._delete_buffer(umo, day)
                return

            lines = []
            for row in rows:
                speaker = row["sender_name"] or ("助手" if row["role"] == "assistant" else "群友")
                lines.append(f"{speaker}：{row['content']}")
            transcript = "\n".join(lines)[-MAX_DIARY_INPUT:]

            persona_id, persona_prompt = self._persona_for_umo(umo)
            persona_block = ""
            if persona_prompt:
                persona_block = (
                    "你在当前会话里的人格设定如下，请严格用这个人格的口吻、习惯和称呼来写：\n"
                    f"{persona_prompt[:1800]}\n\n"
                )
            prompt = (
                f"你是助手，但下面这个会话里你正在扮演「{persona_id or '助手'}」。\n"
                f"{persona_block}"
                "请根据这一天的群聊片段，用第一人称写一篇你自己的日记。\n"
                "要求：100到200字，口语化，像晚上自己回想；写发生了什么、你的心情和印象最深的事；"
                "不要逐条复述聊天记录，不要列点，不要写总结报告，不要提到“以下是聊天记录”。"
                "只输出日记正文。\n\n"
                f"日期：{day}\n聊天片段：\n{transcript}"
            )
            content = await self._ask_deepseek(prompt)
            if not content:
                return

            con = _db()
            try:
                con.execute(
                    "INSERT OR REPLACE INTO diaries "
                    "(umo, day, created_at, content, message_count, persona_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (umo, day, _now(), content[:4000], len(rows), persona_id or ""),
                )
                con.execute(
                    "DELETE FROM buffer WHERE umo=? AND day=?", (umo, day)
                )
                con.commit()
            finally:
                con.close()
            logger.info(f"[memory_diary] 已生成日记 {umo} {day} ({len(rows)} 条素材)")

    def _delete_buffer(self, umo: str, day: str):
        con = _db()
        try:
            con.execute("DELETE FROM buffer WHERE umo=? AND day=?", (umo, day))
            con.commit()
        finally:
            con.close()

    async def _ask_deepseek(self, prompt: str):
        key = _api_key()
        if not key:
            logger.error("[memory_diary] 没有找到 DeepSeek Key，无法生成日记")
            return ""
        timeout = httpx.Timeout(90.0, connect=10.0, read=75.0, write=30.0, pool=10.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    "https://api.deepseek.com/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": "deepseek-chat",
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.8,
                        "max_tokens": 500,
                    },
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"].strip()
        except Exception:
            logger.exception("[memory_diary] 生成日记时调用模型失败")
            return ""

    async def terminate(self):
        if self._task:
            self._task.cancel()
            self._task = None

    # ---------- 给模型读取日记 ----------

    @llm_tool(name="read_diary")
    async def read_diary(self, event: AstrMessageEvent, query: str = "", limit: int = 0) -> str:
        """Read your own diary entries for the current conversation.

        Use this when the user asks what happened before, refers to an old event,
        or when you want to recall your own past feelings and experiences. It can
        read this session's diary plus any other sessions explicitly shared with
        it by the owner.

        Args:
            query(string): Optional keywords, such as a person, place or event.
            limit(number): Optional requested count; 0 uses the session setting.

        Returns:
            JSON with dated diary entries written in first person, including the
            source session for each entry.
        """
        umo = event.unified_msg_origin
        sources = self._source_umos(umo)
        if not self._enabled(umo) and len(sources) <= 1:
            return json.dumps(
                {"ok": False, "reason": "Diary is not enabled for this session."},
                ensure_ascii=False,
            )
        configured = self._read_limit(umo)
        try:
            requested = int(limit)
            if requested <= 0:
                requested = configured
        except Exception:
            requested = configured
        limit = max(1, min(requested, configured))
        rows = self._search_diaries_multi(sources, query, limit)
        return json.dumps(
            {
                "ok": True,
                "query": query,
                "entries": [
                    {
                        "date": row["day"],
                        "source": self._display_name(row["umo"]),
                        "diary": row["content"],
                    }
                    for row in rows
                ],
            },
            ensure_ascii=False,
        )

    # ---------- WebUI API ----------

    def _alias_names(self):
        names = {}
        try:
            con = sqlite3.connect(f"file:{DATA_DIR / 'data_v4.db'}?mode=ro", uri=True)
            cols = {row[1] for row in con.execute("PRAGMA table_info(umo_aliases)")}
            if "display_name" in cols:
                expr = "display_name"
            elif "user_alias" in cols and "auto_name" in cols:
                expr = "COALESCE(NULLIF(user_alias, ''), NULLIF(auto_name, ''), umo)"
            elif "auto_name" in cols:
                expr = "COALESCE(NULLIF(auto_name, ''), umo)"
            else:
                expr = "umo"
            for umo, name in con.execute(f"SELECT umo, {expr} FROM umo_aliases"):
                if umo:
                    names[str(umo)] = str(name or "")
            con.close()
        except Exception:
            pass
        return names

    async def _api_sessions(self):
        aliases = self._alias_names()
        con = _db()
        try:
            own = {str(r["umo"]): dict(r) for r in con.execute("SELECT * FROM sessions")}
            counts = {
                str(r["umo"]): int(r["c"])
                for r in con.execute("SELECT umo, COUNT(*) AS c FROM diaries GROUP BY umo")
            }
            last = {
                str(r["umo"]): str(r["last_day"] or "")
                for r in con.execute("SELECT umo, MAX(day) AS last_day FROM diaries GROUP BY umo")
            }
            pending = {
                str(r["umo"]): int(r["c"])
                for r in con.execute("SELECT umo, COUNT(*) AS c FROM buffer GROUP BY umo")
            }
        finally:
            con.close()

        result = []
        for umo, name in aliases.items():
            if "GroupMessage" not in umo and "FriendMessage" not in umo:
                continue
            row = own.get(umo, {})
            result.append(
                {
                    "umo": umo,
                    "display_name": row.get("display_name") or name or umo,
                    "kind": _kind(umo),
                    "enabled": bool(row.get("enabled", 0)),
                    "count": counts.get(umo, 0),
                    "pending": pending.get(umo, 0),
                    "last_time": last.get(umo, ""),
                    "persona_id": self._persona_id_for_umo(umo),
                }
            )
        for umo, row in own.items():
            if umo in aliases:
                continue
            result.append(
                {
                    "umo": umo,
                    "display_name": row.get("display_name") or umo,
                    "kind": _kind(umo),
                    "enabled": bool(row.get("enabled", 0)),
                    "count": counts.get(umo, 0),
                    "pending": pending.get(umo, 0),
                    "last_time": last.get(umo, ""),
                    "persona_id": self._persona_id_for_umo(umo),
                }
            )
        result.sort(
            key=lambda x: (x["enabled"], x["last_time"], x["display_name"]),
            reverse=True,
        )
        return jsonify({"sessions": result})

    async def _api_settings(self):
        data = await request.get_json(silent=True) or {}
        umo = str(data.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        enabled = 1 if data.get("enabled") else 0
        display_name = str(data.get("display_name", "") or "").strip()
        self._touch_session(umo, display_name)
        con = _db()
        try:
            con.execute(
                "UPDATE sessions SET enabled=?, updated_at=? WHERE umo=?",
                (enabled, _now(), umo),
            )
            if not enabled:
                con.execute("DELETE FROM buffer WHERE umo=?", (umo,))
            con.commit()
        finally:
            con.close()
        return jsonify({"ok": True, "umo": umo, "enabled": bool(enabled)})

    async def _api_sources(self):
        umo = str(request.args.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        selected = [s for s in self._source_umos(umo) if s != umo]
        aliases = self._alias_names()
        con = _db()
        try:
            own = {
                str(r["umo"]): str(r["display_name"] or "")
                for r in con.execute("SELECT umo, display_name FROM sessions")
            }
        finally:
            con.close()
        sessions = []
        for source in list(aliases) + [u for u in own if u not in aliases]:
            if source == umo or ("GroupMessage" not in source and "FriendMessage" not in source):
                continue
            sessions.append(
                {
                    "umo": source,
                    "display_name": own.get(source) or aliases.get(source) or source,
                    "kind": _kind(source),
                    "selected": source in selected,
                }
            )
        sessions.sort(key=lambda x: (not x["selected"], x["display_name"], x["umo"]))
        return jsonify({"umo": umo, "selected": selected, "sessions": sessions})

    async def _api_sources_save(self):
        data = await request.get_json(silent=True) or {}
        umo = str(data.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        raw = data.get("sources") or []
        if isinstance(raw, str):
            raw = [raw]
        sources = []
        for item in raw:
            value = str(item or "").strip()
            if value and value != umo and value not in sources:
                sources.append(value)
        con = _db()
        try:
            con.execute("DELETE FROM diary_sources WHERE umo=?", (umo,))
            for source in sources:
                con.execute(
                    "INSERT OR IGNORE INTO diary_sources (umo, source_umo) VALUES (?, ?)",
                    (umo, source),
                )
            con.commit()
        finally:
            con.close()
        return jsonify({"ok": True, "umo": umo, "sources": sources})

    async def _api_read_limit(self):
        umo = str(request.args.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        return jsonify({"ok": True, "umo": umo, "limit": self._read_limit(umo)})

    async def _api_read_limit_save(self):
        data = await request.get_json(silent=True) or {}
        umo = str(data.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        try:
            limit = max(1, min(int(data.get("limit", 5)), 20))
        except Exception:
            limit = 5
        con = _db()
        try:
            con.execute(
                "INSERT INTO diary_settings (umo, read_limit) VALUES (?, ?) "
                "ON CONFLICT(umo) DO UPDATE SET read_limit=excluded.read_limit",
                (umo, limit),
            )
            con.commit()
        finally:
            con.close()
        return jsonify({"ok": True, "umo": umo, "limit": limit})

    async def _api_entries(self):
        umo = str(request.args.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        try:
            limit = int(request.args.get("limit", 200))
        except Exception:
            limit = 200
        return jsonify(
            {
                "ok": True,
                "umo": umo,
                "entries": [self._public_diary(row) for row in self._recent_diaries(umo, limit)],
            }
        )

    async def _api_search(self):
        data = await request.get_json(silent=True) or {}
        umo = str(data.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        try:
            limit = int(data.get("limit", 50))
        except Exception:
            limit = 50
        return jsonify(
            {
                "ok": True,
                "umo": umo,
                "entries": [
                    self._public_diary(row)
                    for row in self._search_diaries(umo, str(data.get("query", "")), limit)
                ],
            }
        )

    async def _api_clear(self):
        data = await request.get_json(silent=True) or {}
        umo = str(data.get("umo", "")).strip()
        if not umo:
            return jsonify({"ok": False, "error": "umo is required"}), 400
        con = _db()
        try:
            deleted = con.execute("DELETE FROM diaries WHERE umo=?", (umo,)).rowcount
            con.execute("DELETE FROM buffer WHERE umo=?", (umo,))
            con.commit()
        finally:
            con.close()
        return jsonify({"ok": True, "deleted": deleted})
