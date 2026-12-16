import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import psutil
from PIL import Image, ImageDraw, ImageFont

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

DATA_DIR = Path(__file__).resolve().parents[2]
TZ = ZoneInfo("Asia/Shanghai")
BG = "#0b1220"
CARD = "#121d33"
CARD2 = "#172642"
TEXT = "#e8f0ff"
MUTED = "#8ea4c8"
BLUE = "#4d9fff"
GREEN = "#3ddc97"
ORANGE = "#ffb454"
PINK = "#ff7aa2"


def _font(size: int, bold: bool = False):
    name = "msyhbd.ttc" if bold else "msyh.ttc"
    path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name)
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def _money(value: float) -> str:
    return f"¥{value:,.2f}"


def _compact(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:,}"


@register("astrbot_stats", "Seuur", "AstrBot 统计", "1.1.0", "图形化统计与余额")
class AstrBotStats(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.regex(r"^/?\s*(?:统计|数据|状态)$")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def stats(self, event: AstrMessageEvent):
        data = self._collect()
        balance, currency = await self._get_balance()
        data["balance"] = balance
        data["currency"] = currency
        if balance is not None:
            data["spent_today"] = self._update_balance_state(balance, data["today_cost"])
        else:
            data["spent_today"] = data["today_cost"]

        try:
            path = self._render(data)
            yield event.image_result(path)
        except Exception:
            lines = self._text_report(data)
            yield event.plain_result("\n".join(lines))

    def _get_api_key(self):
        path = str(DATA_DIR / "cmd_config.json")
        try:
            with open(path, encoding="utf-8-sig") as f:
                cfg = json.load(f)
            for source in cfg.get("provider_sources", []):
                if source.get("provider") == "deepseek" and source.get("key"):
                    return source["key"][0]
        except Exception:
            pass
        return None

    async def _get_balance(self):
        key = self._get_api_key()
        if not key:
            return None, "CNY"
        try:
            async with httpx.AsyncClient(timeout=12) as client:
                resp = await client.get(
                    "https://api.deepseek.com/user/balance",
                    headers={"Authorization": f"Bearer {key}"},
                )
                resp.raise_for_status()
                info = resp.json()["balance_infos"][0]
                return float(info["total_balance"]), info.get("currency", "CNY")
        except Exception:
            return None, "CNY"

    def _collect(self):
        data_dir = str(DATA_DIR)
        db_path = os.path.join(data_dir, "data_v4.db")
        cfg_path = os.path.join(data_dir, "cmd_config.json")

        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            total_messages = con.execute(
                "select coalesce(sum(count), 0) from platform_stats"
            ).fetchone()[0]
            total_in_other, total_in_cached, total_out = con.execute(
                "select coalesce(sum(token_input_other),0), "
                "coalesce(sum(token_input_cached),0), "
                "coalesce(sum(token_output),0) from provider_stats"
            ).fetchone()
            models = con.execute(
                "select provider_model, "
                "sum(token_input_other + token_input_cached + token_output) as total "
                "from provider_stats group by provider_model "
                "order by total desc limit 3"
            ).fetchall()
            today_start = (
                datetime.now(TZ)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .astimezone(timezone.utc)
                .replace(tzinfo=None)
                .strftime("%Y-%m-%d %H:%M:%S")
            )
            today_rows = con.execute(
                "select created_at, token_input_other, token_input_cached, "
                "token_output, provider_model from provider_stats "
                "where created_at >= ?",
                (today_start,),
            ).fetchall()
        finally:
            con.close()

        today_cost = 0.0
        today_tokens = 0
        for created_at, in_other, in_cached, out, model in today_rows:
            today_tokens += in_other + in_cached + out
            try:
                dt = datetime.fromisoformat(str(created_at))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            except Exception:
                dt = datetime.now(timezone.utc)
            local = dt.astimezone(TZ)
            peak = local.weekday() < 5 and (
                9 <= local.hour < 12 or 14 <= local.hour < 18
            )
            cached_price, miss_price, output_price = (
                (0.15, 4.5, 13.5) if "pro" in str(model) and "flash" not in str(model)
                else (0.02, 1.0, 4.0)
            )
            if peak:
                cached_price *= 2
                miss_price *= 2
                output_price *= 2
            today_cost += (
                in_cached * cached_price
                + in_other * miss_price
                + out * output_price
            ) / 1_000_000

        platforms = 0
        try:
            with open(cfg_path, encoding="utf-8-sig") as f:
                cfg = json.load(f)
            platforms = len(cfg.get("platform", []))
        except Exception:
            pass

        plugin_dir = os.path.join(data_dir, "plugins")
        plugins = 0
        try:
            plugins = sum(
                1
                for name in os.listdir(plugin_dir)
                if os.path.isdir(os.path.join(plugin_dir, name))
                and os.path.exists(os.path.join(plugin_dir, name, "metadata.yaml"))
            )
        except Exception:
            pass

        proc = psutil.Process()
        runtime = max(0, int(time.time() - proc.create_time()))
        hours, remainder = divmod(runtime, 3600)
        minutes, _ = divmod(remainder, 60)

        return {
            "messages": int(total_messages),
            "tokens": int(total_in_other + total_in_cached + total_out),
            "in_other": int(total_in_other),
            "in_cached": int(total_in_cached),
            "out": int(total_out),
            "models": models,
            "today_tokens": int(today_tokens),
            "today_cost": today_cost,
            "platforms": platforms,
            "plugins": plugins,
            "runtime": f"{hours}小时{minutes}分",
            "memory": round(proc.memory_info().rss / 1024 / 1024, 1),
            "now": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
        }

    def _update_balance_state(self, balance: float, today_cost: float):
        state_dir = str(DATA_DIR / "plugin_data" / "astrbot_stats")
        os.makedirs(state_dir, exist_ok=True)
        path = os.path.join(state_dir, "balance_state.json")
        today = datetime.now(TZ).strftime("%Y-%m-%d")
        state = {}
        try:
            with open(path, encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            pass

        opening = state.get("opening_balance")
        if state.get("date") != today or opening is None:
            opening = round(balance + today_cost, 4)
            state = {"date": today, "opening_balance": opening}

        if balance > opening:
            opening = balance
            state["opening_balance"] = opening

        state["last_balance"] = balance
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

        return max(0.0, opening - balance)

    def _text_report(self, d):
        return [
            "📊 AstrBot 统计",
            f"运行：{d['runtime']}　内存：{d['memory']} MB",
            f"消息总数：{d['messages']:,}",
            f"Token 总量：{d['tokens']:,}（今日 {d['today_tokens']:,}）",
            "当前余额："
            + (_money(d["balance"]) if d["balance"] is not None else "获取失败"),
            f"今日余额消耗：{_money(d['spent_today'])}",
        ]

    def _render(self, d):
        width, height = 900, 1010
        img = Image.new("RGB", (width, height), BG)
        draw = ImageDraw.Draw(img)

        def text(x, y, s, size, color=TEXT, bold=False, anchor=None):
            draw.text((x, y), s, font=_font(size, bold), fill=color, anchor=anchor)

        # header
        text(44, 38, "AstrBot 数据统计", 34, TEXT, True)
        text(44, 84, d["now"] + "  ·  AstrBot", 17, MUTED)
        draw.rounded_rectangle((44, 118, 856, 300), 20, fill=CARD)

        # balance
        text(72, 146, "当前余额", 18, MUTED)
        if d["balance"] is not None:
            text(72, 174, _money(d["balance"]), 58, GREEN, True)
        else:
            text(72, 180, "获取失败", 38, ORANGE, True)
        text(72, 250, "DeepSeek API", 15, MUTED)

        text(520, 146, "今日余额消耗", 18, MUTED)
        text(520, 174, _money(d["spent_today"]), 42, ORANGE, True)

        # four stat cards
        cards = [
            ("消息总数", f"{d['messages']:,}", BLUE),
            ("Token 总量", _compact(d["tokens"]), PINK),
            ("运行时长", d["runtime"], GREEN),
            ("进程内存", f"{d['memory']} MB", ORANGE),
        ]
        for i, (label, value, color) in enumerate(cards):
            x = 44 + i * 206
            draw.rounded_rectangle((x, 324, x + 190, 442), 16, fill=CARD2)
            text(x + 18, 342, label, 16, MUTED)
            text(x + 18, 380, value, 26, color, True)

        # token bars
        draw.rounded_rectangle((44, 466, 856, 682), 18, fill=CARD)
        text(72, 488, "Token 组成", 20, TEXT, True)
        bars = [
            ("缓存输入", d["in_cached"], BLUE),
            ("未缓存输入", d["in_other"], PINK),
            ("输出", d["out"], GREEN),
        ]
        max_value = max((v for _, v, _ in bars), default=0) or 1
        for i, (label, value, color) in enumerate(bars):
            y = 534 + i * 47
            text(72, y, label, 16, MUTED)
            text(250, y, f"{value:,}", 16, TEXT)
            draw.rounded_rectangle((390, y + 2, 810, y + 18), 8, fill="#223454")
            bar_width = max(4, int(420 * value / max_value))
            draw.rounded_rectangle((390, y + 2, 390 + bar_width, y + 18), 8, fill=color)

        # models
        draw.rounded_rectangle((44, 706, 856, 892), 18, fill=CARD)
        text(72, 728, "模型用量前三", 20, TEXT, True)
        if d["models"]:
            for i, (name, tokens) in enumerate(d["models"]):
                y = 766 + i * 37
                label = str(name or "未知")
                if len(label) > 36:
                    label = label[:35] + "…"
                text(72, y, f"{i + 1}. {label}", 17, TEXT)
                text(810, y, f"{int(tokens):,}", 17, BLUE, True, anchor="ra")
        else:
            text(72, 770, "暂无模型调用记录", 17, MUTED)

        # footer
        text(44, 936, "余额来源：DeepSeek API　·　今日消耗按 token 估算并校正", 14, MUTED)
        text(856, 936, f"插件 {d['plugins']} · 平台 {d['platforms']}", 14, MUTED, anchor="ra")

        out_dir = str(DATA_DIR / "plugin_data" / "astrbot_stats")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "stats-latest.png")
        img.save(path, "PNG")
        return path
