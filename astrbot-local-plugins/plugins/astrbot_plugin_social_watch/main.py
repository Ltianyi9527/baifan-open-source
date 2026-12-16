import json
import os
import re
import time
from pathlib import Path

import httpx

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

DATA_DIR = Path(__file__).resolve().parents[2]
ADMIN_UIN = ""
BOT_UIN = ""
FORWARD_DMS = False
BOT_NAME = "机器人"
FORWARD_MODEL = "deepseek-flash"
STATE_DIR = DATA_DIR / "plugin_data" / "social_watch"
PENDING_PATH = STATE_DIR / "pending.json"


def _as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _load_pending():
    try:
        with open(PENDING_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_pending(items):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(PENDING_PATH, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def _api_key():
    """找 AstrBot 配置里的 DeepSeek API Key（也可用环境变量 DEEPSEEK_API_KEY）。"""
    env_key = os.environ.get("DEEPSEEK_API_KEY")
    if env_key:
        return env_key.strip()
    path = DATA_DIR / "cmd_config.json"
    try:
        with open(path, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        for source in cfg.get("provider_sources", []):
            if source.get("provider") == "deepseek" and source.get("key"):
                key = source["key"]
                return key[0] if isinstance(key, list) else str(key)
    except Exception:
        pass
    return None


@register("social_watch", "Seuur", "好友与私聊提醒", "1.0.0", "好友申请与私聊转发")
class SocialWatch(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        global ADMIN_UIN, BOT_UIN, FORWARD_DMS, BOT_NAME, FORWARD_MODEL
        cfg = config or {}
        ADMIN_UIN = str(cfg.get("admin_uin") or os.environ.get("SOCIAL_WATCH_ADMIN_UIN", "") or "").strip()
        BOT_UIN = str(cfg.get("bot_uin") or os.environ.get("SOCIAL_WATCH_BOT_UIN", "") or "").strip()
        FORWARD_DMS = _as_bool(cfg.get("forward_dms", os.environ.get("SOCIAL_WATCH_FORWARD_DMS", False)))
        BOT_NAME = str(cfg.get("bot_name") or os.environ.get("SOCIAL_WATCH_BOT_NAME", "机器人") or "机器人")
        FORWARD_MODEL = str(cfg.get("forward_model") or "deepseek-flash")
        if not ADMIN_UIN:
            logger.warning("[social_watch] 未配置 admin_uin，好友申请/私聊转发不会工作。")

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def watch(self, event: AstrMessageEvent):
        if not ADMIN_UIN:
            return
        raw = getattr(event.message_obj, "raw_message", None)
        if raw is None:
            return
        try:
            post_type = raw.get("post_type")
        except Exception:
            return

        # 好友申请：通知主人，等主人回复同意/拒绝
        if post_type == "request" and raw.get("request_type") == "friend":
            await self._handle_friend_request(event, raw)
            event.stop_event()
            return

        # 主人管理命令：退群 / 删好友
        if post_type == "message":
            sender = str(event.get_sender_id())
            text = (event.message_str or "").strip()
            if sender == ADMIN_UIN and re.match(r"^/?退群(?:\s+(\d+))?$", text):
                await self._handle_leave_group(event, text)
                event.stop_event()
                return
            if sender == ADMIN_UIN and re.match(r"^/?删好友\s+(\d+)$", text):
                await self._handle_delete_friend(event, text)
                event.stop_event()
                return

        # 主人回复同意/拒绝
        if post_type == "message" and raw.get("message_type") == "private":
            sender = str(raw.get("user_id", ""))
            text = (event.message_str or "").strip()
            if sender == ADMIN_UIN and re.match(r"^(同意|拒绝)", text):
                await self._handle_admin_decision(event, text)
                event.stop_event()
                return

            if sender in {ADMIN_UIN, BOT_UIN} or not text:
                return
            if not FORWARD_DMS:
                return
            await self._maybe_forward_dm(event, sender, text)

    async def _handle_leave_group(self, event, text):
        m = re.match(r"^/?退群(?:\s+(\d+))?$", text)
        gid = m.group(1) if m else None
        if not gid:
            gid = event.get_group_id()
        if not gid:
            await self._notify(event, "用法：退群 群号（在群里直接发「退群」也可以）")
            return
        try:
            await event.bot.call_action("set_group_leave", group_id=int(gid))
            await self._notify(event, f"✅ 已退出群 {gid}")
        except Exception as exc:
            await self._notify(event, f"退群失败：{exc}")

    async def _handle_delete_friend(self, event, text):
        m = re.match(r"^/?删好友\s+(\d+)$", text)
        if not m:
            await self._notify(event, "用法：删好友 QQ号")
            return
        uid = m.group(1)
        try:
            await event.bot.call_action("delete_friend", user_id=int(uid))
            await self._notify(event, f"✅ 已删除好友 {uid}")
        except Exception as exc:
            await self._notify(event, f"删好友失败：{exc}")

    async def _handle_friend_request(self, event, raw):
        uid = str(raw.get("user_id", ""))
        comment = str(raw.get("comment", "") or "").strip() or "（无验证消息）"
        flag = str(raw.get("flag", ""))
        pending = _load_pending()
        pending = [p for p in pending if str(p.get("user_id")) != uid]
        pending.append({
            "user_id": uid,
            "comment": comment,
            "flag": flag,
            "time": int(time.time()),
        })
        _save_pending(pending)

        msg = (
            f"🔔 有人想加“{BOT_NAME}”为好友\n"
            f"QQ：{uid}\n"
            f"验证消息：{comment}\n"
            f"回复「同意 {uid}」或「拒绝 {uid}」"
        )
        try:
            await event.bot.call_action(
                "send_private_msg", user_id=int(ADMIN_UIN), message=msg
            )
        except Exception:
            pass

    async def _handle_admin_decision(self, event, text):
        m = re.match(r"^(同意|拒绝)\s*(\d+)?$", text)
        if not m:
            return
        action, uid = m.group(1), m.group(2)
        pending = _load_pending()
        if not pending:
            await self._notify(event, "当前没有待处理的好友申请。")
            return
        if not uid:
            if len(pending) == 1:
                item = pending[0]
            else:
                lines = ["有好几条待处理申请，请指定 QQ："]
                for p in pending:
                    lines.append(f"{p['user_id']}：{p.get('comment', '')}")
                await self._notify(event, "\n".join(lines))
                return
        else:
            item = next((p for p in pending if str(p.get("user_id")) == uid), None)
            if item is None:
                await self._notify(event, f"没有找到 QQ {uid} 的待处理申请。")
                return

        approve = action == "同意"
        try:
            await event.bot.call_action(
                "set_friend_add_request",
                flag=item.get("flag", ""),
                approve=approve,
            )
            pending = [p for p in pending if str(p.get("user_id")) != str(item["user_id"])]
            _save_pending(pending)
            await self._notify(
                event,
                f"{'✅ 已同意' if approve else '❌ 已拒绝'} {item['user_id']} 的好友申请。",
            )
        except Exception as exc:
            await self._notify(event, f"处理失败：{exc}")

    async def _notify(self, event, text):
        if not ADMIN_UIN:
            return
        try:
            await event.bot.call_action(
                "send_private_msg", user_id=int(ADMIN_UIN), message=text
            )
        except Exception:
            pass

    async def _maybe_forward_dm(self, event, sender, text):
        if len(text) < 2:
            return
        interesting = await self._is_interesting(text)
        if not interesting:
            return
        msg = (
            f"📨 {BOT_NAME}收到一条私聊\n"
            f"来自：QQ {sender}\n"
            f"内容：{text[:800]}"
        )
        try:
            await event.bot.call_action(
                "send_private_msg", user_id=int(ADMIN_UIN), message=msg
            )
        except Exception:
            pass

    async def _is_interesting(self, text):
        key = _api_key()
        if not key:
            return False
        prompt = (
            "判断下面这条发给 QQ 机器人的私聊，是否值得转发给机器人主人。"
            "只输出 YES 或 NO，不要解释。\n"
            "私聊内容：\n" + text[:1200]
        )
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.post(
                    "https://api.deepseek.com/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": FORWARD_MODEL,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0,
                        "max_tokens": 4,
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                return "YES" in str(content).upper()
        except Exception:
            return False
