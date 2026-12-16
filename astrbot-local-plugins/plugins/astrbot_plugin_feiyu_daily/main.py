"""astrbot_plugin_feiyu_daily —— 让她会刷B站，并且有一份"自己长出来的立场"。

设计原则：**省 token**。
  - 每轮只注入「今天刷到的 3 条标题」+「最多 6 条立场」，约 200 token
  - 热门数据一天只抓一次（12:00），失败就沿用上次的
  - 立场不自动生成，只有她自己（或用户）明确记下才写入

数据目录：data/plugin_data/feiyu_daily/
  hot.json       {date, items:[{title, up, view, url}]}
  stances.json   [{text, kind, count, created}]
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from datetime import datetime
from pathlib import Path

import httpx

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import At, Image, Plain

HOT_API = "https://api.bilibili.com/x/web-interface/popular"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
KINDS = ("喜欢", "讨厌", "绝不")


class Main(star.Star):
    def __init__(self, context, config=None):
        super().__init__(context, config)
        self.data_dir = Path("data/plugin_data/feiyu_daily")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.hot_path = self.data_dir / "hot.json"
        self.stance_path = self.data_dir / "stances.json"
        self.hot_count = int((config or {}).get("hot_count", 10) or 10)
        self.stance_max = int((config or {}).get("stance_max", 6) or 6)
        self.daily_hour = int((config or {}).get("daily_hour", 12) or 12)
        self.owner_id = str((config or {}).get("owner_qq", "") or "")
        # B站登录态（不填就不发评论，其他功能照常）
        self.bili_sessdata = str((config or {}).get("bili_sessdata", "") or "")
        self.bili_jct = str((config or {}).get("bili_jct", "") or "")
        # 主人在B站的身份，用于 @ 和私信
        self.owner_bili_uid = str((config or {}).get("owner_bili_uid", "") or "")
        self.owner_bili_name = str((config or {}).get("owner_bili_name", "") or "")
        self.bili_uid = ""
        self._fetched_today = False

    # ---------------- 存储 ----------------
    def _load(self, path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _save(self, path: Path, value) -> None:
        try:
            path.write_text(json.dumps(value, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_daily] 写 {path.name} 失败: {exc}")

    def hot(self) -> dict:
        return self._load(self.hot_path, {})

    def stances(self) -> list:
        data = self._load(self.stance_path, [])
        return data if isinstance(data, list) else []

    # ---------------- B站抓取 ----------------
    async def fetch_hot(self, count: int | None = None) -> list:
        n = count or self.hot_count
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS,
                                         follow_redirects=True) as client:
                resp = await client.get(HOT_API, params={"ps": max(n, 10), "pn": 1})
                data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_daily] 抓B站热门失败: {exc}")
            return []
        if data.get("code") != 0:
            logger.warning(f"[feiyu_daily] B站接口返回 code={data.get('code')}")
            return []
        items = []
        for v in ((data.get("data") or {}).get("list") or [])[:n]:
            stat = v.get("stat") or {}
            view = stat.get("view") or 0
            items.append(dict(
                title=str(v.get("title") or "").strip(),
                up=str((v.get("owner") or {}).get("name") or ""),
                view=f"{view/10000:.1f}万" if view >= 10000 else str(view),
                url=f"https://www.bilibili.com/video/{v.get('bvid')}"
                if v.get("bvid") else "",
                bvid=str(v.get("bvid") or ""),
                desc=str(v.get("desc") or "")[:80],
            ))
        if items:
            self._save(self.hot_path, dict(
                date=datetime.now().strftime("%Y-%m-%d"),
                ts=int(time.time()),
                items=items,
            ))
            logger.info(f"[feiyu_daily] 刷到 {len(items)} 条B站热门")
            self._fetched_today = True
        return items

    # ---------------- 看懂一条视频 ----------------
    async def bili_detail(self, bvid: str, comment_n: int = 4) -> dict:
        """抓一条视频的简介 + 热门评论，让她真的"看懂"而不是只念标题。"""
        out = dict(bvid=bvid, title="", desc="", comments=[], url="")
        if not bvid.startswith("BV"):
            return out
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS,
                                         follow_redirects=True) as client:
                r = await client.get(
                    "https://api.bilibili.com/x/web-interface/view",
                    params={"bvid": bvid})
                d = r.json()
                if d.get("code") == 0:
                    v = d.get("data") or {}
                    out["title"] = str(v.get("title") or "").strip()
                    out["desc"] = str(v.get("desc") or "").strip()[:200]
                    out["url"] = f"https://www.bilibili.com/video/{bvid}"
                    aid = v.get("aid")
                else:
                    aid = None
                if aid:
                    r2 = await client.get(
                        "https://api.bilibili.com/x/v2/reply",
                        params={"type": 1, "oid": aid, "sort": 2,
                                "ps": comment_n, "pn": 1})
                    d2 = r2.json()
                    if d2.get("code") == 0:
                        for rep in ((d2.get("data") or {}).get("replies") or [])[:comment_n]:
                            msg = str(((rep.get("content") or {}).get("message")) or "").strip()
                            if msg:
                                out["comments"].append(msg[:90].replace("\n", " "))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_daily] 抓视频详情失败 {bvid}: {exc}")
        return out

    # ---------------- B站发评论（需要登录态） ----------------
    def bili_ready(self) -> bool:
        return bool(self.bili_sessdata and self.bili_jct)

    def _bili_note(self, kind: str, text: str) -> None:
        """把 B 站上做过的事记一笔（agency 那边会读到，跨会话都能想起来）。"""
        try:
            import json as _j
            import time as _t
            fp = Path("data/plugin_data/feiyu_agency/bili_actions.json")
            fp.parent.mkdir(parents=True, exist_ok=True)
            try:
                rows = _j.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                rows = []
            if not isinstance(rows, list):
                rows = []
            rows.append({"ts": _t.time(), "kind": kind, "text": str(text)[:120]})
            fp.write_text(_j.dumps(rows[-12:], ensure_ascii=False, indent=1),
                          encoding="utf-8")
        except Exception:
            pass

    async def bili_comment(self, bvid: str, text: str, at_name: str = "") -> str:
        """在指定视频下发一条评论。没配 Cookie 时直接返回提示，不尝试。"""
        if not self.bili_ready():
            return "还没配B站登录态（SESSDATA / bili_jct），发不了评论。"
        text = (text or "").strip()[:500]
        if not text:
            return "评论内容是空的。"
        cookies = f"SESSDATA={self.bili_sessdata}; bili_jct={self.bili_jct}"
        headers = {**HEADERS, "Cookie": cookies,
                   "Content-Type": "application/x-www-form-urlencoded"}
        try:
            async with httpx.AsyncClient(timeout=20, headers=headers,
                                         follow_redirects=True) as client:
                target = str(bvid).strip()
                if target.upper().startswith("BV"):
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/view",
                        params={"bvid": target})
                    d = r.json()
                    aid = (d.get("data") or {}).get("aid")
                    if not aid:
                        return f"拿不到视频信息：{d.get('message')}"
                elif target.isdigit():
                    aid = int(target)          # 已经是 aid（@我的消息里给的是这个）
                else:
                    return f"看不懂这个视频标识：{target[:20]}"
                payload = {
                    "oid": str(aid), "type": "1", "message": text,
                    "plat": "1", "ordering": "heat", "csrf": self.bili_jct,
                }
                if at_name:
                    payload["at_name"] = at_name
                r2 = await client.post(
                    "https://api.bilibili.com/x/v2/reply/add", data=payload)
                d2 = r2.json()
                if d2.get("code") == 0:
                    logger.info(f"[feiyu_daily] 已在 {bvid} 发评论")
                    self._bili_note("评论", f"{bvid}：{text[:60]}")
                    return "评论发出去了。"
                return f"B站拒绝了：code={d2.get('code')} {d2.get('message')}"
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_daily] 发评论失败: {exc}")
            return f"发评论出错：{exc}"

    # ---------------- B站私信 / 资料 ----------------
    def _bili_headers(self, extra: dict | None = None) -> dict:
        cookie = (f"SESSDATA={self.bili_sessdata}; bili_jct={self.bili_jct}")
        h = {"User-Agent": UA, "Referer": "https://www.bilibili.com/",
             "Cookie": cookie,
             "Content-Type": "application/x-www-form-urlencoded"}
        if extra:
            h.update(extra)
        return h

    async def bili_my_uid(self) -> str:
        if self.bili_uid:
            return self.bili_uid
        try:
            async with httpx.AsyncClient(timeout=15, headers=self._bili_headers()) as client:
                r = await client.get("https://api.bilibili.com/x/web-interface/nav")
                d = r.json()
                self.bili_uid = str((d.get("data") or {}).get("mid") or "")
        except Exception:
            pass
        return self.bili_uid

    async def bili_dm(self, text: str) -> str:
        """给主人发一条B站私信（纯文字）。"""
        if not self.bili_ready():
            return "还没配B站登录态，发不了私信。"
        if not self.owner_bili_uid:
            return "还不知道主人在B站的 UID，发不了私信。"
        me = await self.bili_my_uid()
        if not me:
            return "拿不到自己的 B站 UID。"
        payload = {
            "msg[sender_uid]": me,
            "msg[receiver_id]": self.owner_bili_uid,
            "msg[receiver_type]": "1",
            "msg[msg_type]": "1",
            "msg[msg_status]": "0",
            "msg[content]": __import__("json").dumps({"content": text[:500]},
                                                     ensure_ascii=False),
            "msg[timestamp]": "0",
            "msg[dev_id]": "0",
            "csrf": self.bili_jct,
        }
        try:
            async with httpx.AsyncClient(timeout=20, headers=self._bili_headers()) as client:
                r = await client.post(
                    "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg",
                    data=payload)
                d = r.json()
            if d.get("code") == 0:
                logger.info("[feiyu_daily] B站私信已发")
                return "私信发到他B站了。"
            return f"B站没发出去：{d.get('code')} {d.get('message')}"
        except Exception as exc:  # noqa: BLE001
            return f"私信出错：{exc}"

    async def bili_share_dm(self, bvid: str, note: str = "") -> str:
        """把一条视频以卡片形式私信给主人。"""
        if not self.bili_ready() or not self.owner_bili_uid:
            return "还发不了：缺B站登录态或主人的 UID。"
        info = await self.bili_detail(bvid)
        if not info.get("title"):
            return "拿不到这条视频的信息。"
        me = await self.bili_my_uid()
        share = {
            "id": bvid, "title": info["title"], "headline": info["title"],
            "source": "bilibili", "author": "", "thumbnail": "", "url": info["url"],
        }
        content = {"comic": share, "from": me, "content": note[:200]}
        payload = {
            "msg[sender_uid]": me,
            "msg[receiver_id]": self.owner_bili_uid,
            "msg[receiver_type]": "1",
            "msg[msg_type]": "7",
            "msg[msg_status]": "0",
            "msg[content]": __import__("json").dumps(content, ensure_ascii=False),
            "msg[timestamp]": "0",
            "msg[dev_id]": "0",
            "csrf": self.bili_jct,
        }
        try:
            async with httpx.AsyncClient(timeout=20, headers=self._bili_headers()) as client:
                r = await client.post(
                    "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg",
                    data=payload)
                d = r.json()
            if d.get("code") == 0:
                return "视频私信发给他了。"
            return f"分享没发出去：{d.get('code')} {d.get('message')}"
        except Exception as exc:  # noqa: BLE001
            return f"分享出错：{exc}"

    async def bili_rename(self, name: str) -> str:
        """改自己的B站昵称。"""
        if not self.bili_ready():
            return "还没配B站登录态。"
        name = (name or "").strip()
        if not (2 <= len(name) <= 14):
            return "名字得 2~14 个字。"
        try:
            async with httpx.AsyncClient(timeout=20, headers=self._bili_headers()) as client:
                r = await client.post("https://api.bilibili.com/x/member/web/update",
                                      data={"uname": name, "csrf": self.bili_jct})
                d = r.json()
            if d.get("code") == 0:
                logger.info(f"[feiyu_daily] 昵称改成《{name}》")
                return f"名字改成「{name}」了。"
            return f"改不了：{d.get('code')} {d.get('message')}"
        except Exception as exc:  # noqa: BLE001
            return f"改名字出错：{exc}"

    # ---------------- 注入 ----------------
    @filter.on_astrbot_loaded()
    async def start_daily(self):
        asyncio.create_task(self._daily_loop())

    async def _daily_loop(self):
        """每天 daily_hour 点抓一次；启动时如果今天还没有就补抓。"""
        await asyncio.sleep(20)
        while True:
            try:
                now = datetime.now()
                # daily_hour = 0 表示不自动抓，完全交给她自己决定
                if self.daily_hour > 0:
                    hot = self.hot()
                    if (hot.get("date") != now.strftime("%Y-%m-%d")
                            and now.hour >= self.daily_hour):
                        await self.fetch_hot()
                # 睡到下一个整点检查
                await asyncio.sleep(1800)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_daily] 定时任务出错: {exc}")
                await asyncio.sleep(600)

    # _auto_read_link
    async def _auto_read_link(self, text: str) -> str:
        """消息里带 BV 号/视频链接，就自动读一遍内容给她。"""
        import re as _re
        m = _re.search(r"BV[0-9A-Za-z]{10}", text or "")
        if not m:
            return ""
        bvid = m.group(0)
        cache = getattr(self, "_read_cache", {})
        if bvid in cache:
            return cache[bvid]
        try:
            txt = await self.bili_watch(bvid)
        except Exception:
            return ""
        if not txt or txt.startswith("读视频失败"):
            return ""
        cache[bvid] = txt
        self._read_cache = cache
        logger.info(f"[feiyu_daily] 自动读了他发的 {bvid}")
        return txt
    @filter.on_llm_request()
    async def inject_context(self, event: AstrMessageEvent, req) -> None:
        blocks = []

        # 他发了视频链接/BV号 → 先读一遍，别只念标题
        try:
            msg = event.message_str or ""
            got = await self._auto_read_link(msg)
            if got:
                blocks.append("【他刚发的那条视频，你读过了】" + chr(10) + got[:1600])
        except Exception:
            pass

        hot = self.hot()
        items = hot.get("items") or []
        if items:
            today = hot.get("date")
            picks = items[:3]
            lines = [f"· {i['title']}（{i['up']}，{i['view']}播放）" for i in picks]
            when = "今天" if today == datetime.now().strftime("%Y-%m-%d") else f"{today}"
            block = f"【{when}你刷B站看到的】\n" + "\n".join(lines)
            # 深读过的那条：把她真读到的东西也给她
            deep = next((i for i in items if i.get("deep")), None)
            if deep:
                block += ("\n\n【你深读过的那条】《" + str(deep.get("title"))[:30]
                          + "》\n" + str(deep.get("deep"))[:900])
            block += ("\n（只说标题的话，别瞎猜内容。想聊哪条就用 "
                      "feiyu_bili_watch 读一遍再开口。）")
            blocks.append(block)

        st = self.stances()[: self.stance_max]
        if st:
            lines = [f"· {s.get('kind', '喜欢')}：{s.get('text', '')}" for s in st if s.get("text")]
            if lines:
                blocks.append("【你自己的立场（你亲口说过的）】\n" + "\n".join(lines))

        if not blocks:
            return
        extra = "\n\n".join(blocks)
        extra += ("\n\n（说到具体某条视频时，别只看标题，用 feiyu_bili_watch 读一遍再说。）")
        extra += ("\n（这些是你自己的见闻和立场，聊天时自然带出来就行，"
                  "别整段复述，也别每条都提。）")
        base = getattr(req, "system_prompt", "") or ""
        req.system_prompt = (base + "\n\n" + extra) if base else extra

    # ---------------- 命令 ----------------
    def _is_owner(self, event) -> bool:
        """这个指令是不是只有我爸能用。"""
        try:
            sid = str(event.get_sender_id() or "")
        except Exception:
            sid = ""
        return bool(sid) and sid == str(getattr(self, "owner_id", "") or "")

    @filter.command("肥鱼刷视频", alias={"feiyu_bili"})
    async def bili_command(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        items = await self.fetch_hot(8)
        if not items:
            yield event.plain_result("B站这会儿刷不开，网好像不太行。")
            return
        lines = [f"{n}. {i['title'][:36]}  ({i['up']}, {i['view']}播放)"
                 for n, i in enumerate(items, 1)]
        yield event.plain_result("刚刷到的：\n" + "\n".join(lines[:8]))

    @filter.command("肥鱼搜", alias={"feiyu_search"})
    async def search_cmd(self, event: AstrMessageEvent, keyword: str = ""):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        items = await self.bili_search(keyword or "热门")
        if not items:
            yield event.plain_result("没搜到。")
            return
        lines = [f"{n}. {i['title'][:36]}  {i['bvid']}"
                 for n, i in enumerate(items[:8], 1)]
        yield event.plain_result(f"搜「{keyword}」：\n" + "\n".join(lines))

    @filter.command("肥鱼B站评论", alias={"feiyu_bili_comment"})
    async def bili_comment_cmd(self, event: AstrMessageEvent, raw: str = ""):
        """用法：/肥鱼B站评论 BV1xxx 这句话"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        parts = (raw or "").strip().split(maxsplit=1)
        if len(parts) < 2:
            yield event.plain_result("用法：/肥鱼B站评论 BV1xxx 评论内容")
            return
        yield event.plain_result(await self.bili_comment(parts[0], parts[1]))

    @filter.command("肥鱼分享", alias={"feiyu_share"})
    async def share_command(self, event: AstrMessageEvent):
        """现抓一条热门，看懂它，然后@你发出来。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        items = self.hot().get("items") or []
        if not items:
            items = await self.fetch_hot(8)
        if not items:
            yield event.plain_result("B站刷不开。")
            return
        random.shuffle(items)
        picked = None
        for it in items[:4]:
            url = str(it.get("url") or "")
            if not url:
                continue
            d = await self.bili_detail(url.rsplit("/", 1)[-1])
            if d.get("title"):
                picked = (d, it)
                break
        if not picked:
            yield event.plain_result("这几条都没抓到内容，换个时间再试。")
            return
        d, it = picked
        chain = [At(qq=str(self.owner_id)),
                 Plain(f" 我今天刷到这个：\n{d['title']}")]
        if d.get("comments"):
            chain.append(Plain(f"\n热评：{d['comments'][0]}"))
        if d.get("url"):
            chain.append(Plain(f"\n{d['url']}"))
        try:
            await self.context.send_message(event.unified_msg_origin,
                                            MessageChain(chain))
        except Exception:
            pass

    @filter.command("肥鱼B站私信", alias={"feiyu_bili_dm"})
    async def bili_dm_cmd(self, event: AstrMessageEvent, text: str = ""):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        yield event.plain_result(await self.bili_dm(text or "在吗"))

    @filter.command("肥鱼改名", alias={"feiyu_bili_rename"})
    async def bili_rename_cmd(self, event: AstrMessageEvent, name: str = ""):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        yield event.plain_result(await self.bili_rename(name))

    @filter.command("肥鱼立场", alias={"feiyu_stance"})
    async def stance_list(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        st = self.stances()
        if not st:
            yield event.plain_result("我还没什么立场，慢慢来。")
            return
        lines = [f"· {s.get('kind', '喜欢')}：{s.get('text', '')}" for s in st]
        yield event.plain_result("我现在的立场：\n" + "\n".join(lines))

    @filter.command("肥鱼站队", alias={"feiyu_stance_add"})
    async def stance_add_cmd(self, event: AstrMessageEvent, text: str = ""):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        kind = "喜欢"
        body = (text or "").strip()
        for k in KINDS:
            if body.startswith(k):
                kind = k
                body = body[len(k):].strip(" ：:")
                break
        if not body:
            yield event.plain_result("用法：/肥鱼站队 喜欢 被叫大肥鱼")
            return
        self._add_stance(kind, body)
        yield event.plain_result(f"记住了，{kind}：{body}")

    @filter.command("肥鱼忘立场", alias={"feiyu_stance_del"})
    async def stance_del(self, event: AstrMessageEvent, text: str = ""):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        key = (text or "").strip()
        if not key:
            yield event.plain_result("用法：/肥鱼忘立场 关键词")
            return
        st = self.stances()
        kept = [s for s in st if key not in str(s.get("text", ""))]
        if len(kept) == len(st):
            yield event.plain_result("没找到那条立场。")
            return
        self._save(self.stance_path, kept)
        yield event.plain_result(f"删掉了 {len(st) - len(kept)} 条。")

    # ---------------- 工具 ----------------
    @filter.llm_tool(name="feiyu_bili_hot")
    async def bili_tool(self, event: AstrMessageEvent, refresh: bool = False) -> str:
        """查看你最近刷到的B站视频。想聊某个视频、或对方问你在看什么时用。

        Args:
            refresh(boolean): 是否立刻重新抓一次最新热门
        """
        items = await self.fetch_hot(8) if refresh else (self.hot().get("items") or [])
        if not items:
            items = await self.fetch_hot(8)
        if not items:
            return "这会儿刷不开B站。"
        lines = [f"{n}. {i['title']}（{i['up']}，{i['view']}播放）"
                 for n, i in enumerate(items[:6], 1)]
        return "你最近刷到的：\n" + "\n".join(lines)

    @filter.llm_tool(name="feiyu_bili_dm")
    async def bili_dm_tool(self, event: AstrMessageEvent, text: str = "") -> str:
        """给我爸发一条B站私信。有话想单独跟他说、不想在群里说的时候用。

        Args:
            text(string): 想说的话，15~60 字，你自己的语气
        """
        if not self._is_owner(event):
            return ("（这号是我的。别人叫我发私信我不发 —— 得是我爸那边的事。）")
        return await self.bili_dm(text)

    @filter.llm_tool(name="feiyu_bili_self")
    async def bili_self_tool(self, event: AstrMessageEvent,
                             name: str = "", action: str = "name") -> str:
        """改你自己的B站昵称。只有你真的想换个名字时再用，别频繁改。

        Args:
            name(string): 新的昵称，2~14 个字
            action(string): 目前只支持 name（昵称）
        """
        if not self._is_owner(event):
            return "（B站资料得我爸点头才能改。这次不是他提的，先别动。）"

        if action != "name":
            return "头像暂时还改不了，只能改昵称。"
        return await self.bili_rename(name)

    def _cookie_header(self) -> str:
        try:
            c = json.loads((Path("bili_cookie.json")).read_text(encoding="utf-8"))
            return "; ".join(f"{k}={v}" for k, v in c.items()
                             if not str(k).startswith("_"))
        except Exception:
            return ""

    async def bili_search(self, keyword: str, n: int = 8) -> list:
        """搜视频。她自己想看什么就搜什么。"""
        keyword = (keyword or "").strip()
        if not keyword:
            return []
        headers = dict(HEADERS)
        ck = self._cookie_header()
        if ck:
            headers["Cookie"] = ck
            headers["Origin"] = "https://search.bilibili.com"
        d = {}
        for attempt in (1, 2):
            try:
                async with httpx.AsyncClient(timeout=15, headers=headers,
                                             follow_redirects=True) as client:
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/search/type",
                        params={"search_type": "video", "keyword": keyword,
                                "page": 1, "page_size": max(n, 5)})
                if r.status_code != 200:
                    logger.warning(
                        f"[feiyu_daily] 搜索 HTTP {r.status_code}: {r.text[:100]}")
                    d = {}
                else:
                    d = r.json()
                    if d.get("code") == 0:
                        break
                    logger.warning(f"[feiyu_daily] 搜索 code={d.get('code')}")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_daily] 搜索失败(第{attempt}次): {exc}")
                d = {}
            if attempt == 1:
                await asyncio.sleep(1.5)
        if not d:
            return []
        if d.get("code") != 0:
            return []
        out = []
        for v in ((d.get("data") or {}).get("result") or [])[:n]:
            title = str(v.get("title") or "")
            for tag in ('<em class="keyword">', "</em>"):
                title = title.replace(tag, "")
            out.append(dict(title=title, bvid=str(v.get("bvid") or ""),
                            up=str(v.get("author") or ""),
                            view=str(v.get("play") or 0),
                            desc=str(v.get("description") or "")[:60]))
        return out


    @filter.llm_tool(name="feiyu_bili_search")
    async def bili_search_tool(self, event: AstrMessageEvent, keyword: str = "") -> str:
        """搜B站视频。你想看什么、对什么好奇，就搜什么。搜完可以用 feiyu_bili_detail 看懂，
        再决定要不要分享或评论。

        Args:
            keyword(string): 搜索词，比如 钢琴、猫、宇宙、编程
        """
        items = await self.bili_search(keyword)
        if not items:
            return f"搜「{keyword}」没结果。"
        lines = [f"{n}. {i['title'][:40]}（{i['up']}）{i['bvid']}"
                 for n, i in enumerate(items[:6], 1)]
        return f"搜「{keyword}」找到：\n" + "\n".join(lines)

    @filter.llm_tool(name="feiyu_anime_search")
    async def anime_search_tool(self, event: AstrMessageEvent, keyword: str = "") -> str:
        """找动漫/番剧看。想看什么类型、哪部番，就搜；找到后用 feiyu_bili_watch 读，
        看完可以自己说、自己分享。

        Args:
            keyword(string): 番名或类型，比如 治愈、战斗、猫、某部动漫的名字
        """
        q = ("番剧 " + str(keyword or "").strip()).strip()
        items = await self.bili_search(q)
        if not items:
            return f"没搜到「{q}」。换个词试试。"
        lines = [f"{n}. {i['title'][:50]}（{i['up']}）{i['bvid']}"
                 for n, i in enumerate(items[:8], 1)]
        return ("番剧搜索结果：\n" + "\n".join(lines)
                + "\n\n想看哪条，就把 BV 号交给 feiyu_bili_watch 读一遍；看完再决定要不要说/分享。")

    @filter.llm_tool(name="feiyu_anime_watch")
    async def anime_watch_tool(self, event: AstrMessageEvent, keyword: str = "",
                               pick: str = "1") -> str:
        """直接找一部番/动漫并读它（标题、简介、字幕/转录、热评）。
        看完你自己决定要不要说、要不要分享。

        Args:
            keyword(string): 番名或类型，比如 治愈、战斗、猫
            pick(string): 结果里的第几个，默认 "1"
        """
        q = ("番剧 " + str(keyword or "").strip()).strip()
        items = await self.bili_search(q)
        if not items:
            return f"没搜到「{q}」。换个词试试。"
        try:
            idx = max(1, min(len(items), int(float(str(pick or "1")))))
        except Exception:
            idx = 1
        top = items[idx - 1]
        text = await self.bili_watch(str(top.get("bvid") or ""))
        return (f"找到并读了：{top.get('title')}（{top.get('up')}）\n"
                + str(text)[:2200]
                + "\n\n看完你自己决定：要不要说、要不要分享、要不要评论。")

    # _watch_tool_added
    async def _resolve_bvid(self, raw: str) -> str:
        """各种写法 → BV 号：BV1xx… / 一坨带链接的文字 / b23.tv 短链。

        QQ 里分享B站视频给的都是 b23.tv/xxxx，跟一次跳转才有 BV。
        以前直接 rsplit("/")[-1] 拿到 "CCkCzCr"，于是判"给我 BV 号"。
        """
        import re as _re
        txt = str(raw or "").strip()
        m = _re.search(r"BV[0-9A-Za-z]{10}", txt)
        if m:
            return m.group(0)
        m = _re.search(r"https?://[^\s]+", txt)
        if not m:
            return ""
        url = m.group(0).rstrip("）)。，,、")
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS,
                                         follow_redirects=True) as client:
                r = await client.get(url)
            for probe in (str(getattr(r, "url", "") or ""), r.text or ""):
                m2 = _re.search(r"BV[0-9A-Za-z]{10}", probe)
                if m2:
                    return m2.group(0)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_daily] 短链解析失败: {exc}")
        return ""

    async def _transcribe_bvid(self, bvid: str, cid) -> str:
        """没字幕就把声音下下来转文字（只做 ≤5 分钟的）。"""
        import subprocess
        import tempfile
        from pathlib import Path as _P
        if not (bvid and cid):
            return ""
        try:
            async with httpx.AsyncClient(timeout=30,
                                         headers=self._bili_headers()) as client:
                r = await client.get(
                    "https://api.bilibili.com/x/player/playurl",
                    params={"bvid": bvid, "cid": cid, "qn": 32, "fnval": 1})
                durl = ((r.json().get("data") or {}).get("durl") or [])
                if not durl or not durl[0].get("url"):
                    return ""
                media = durl[0]["url"]
            tmp = _P(tempfile.mkdtemp(prefix="daily_audio_"))
            mp4 = tmp / "v.mp4"
            async with httpx.AsyncClient(timeout=180, headers=self._bili_headers(),
                                         follow_redirects=True) as cl2:
                resp = await cl2.get(media)
            mp4.write_bytes(resp.content)
            wav = tmp / "a.wav"
            subprocess.run(
                [os.environ.get("FFMPEG", "ffmpeg"), "-y", "-v", "error",
                 "-i", str(mp4), "-t", "300", "-ar", "16000", "-ac", "1",
                 "-c:a", "pcm_s16le", str(wav)],
                check=False, capture_output=True, timeout=180)
            if not wav.is_file() or wav.stat().st_size < 2000:
                return ""
            stt = None
            try:
                stt = self.context.get_using_stt_provider()
            except Exception:
                stt = None
            if stt is None:
                return ""
            text = await stt.get_text(str(wav))
            text = str(text or "").strip()
            if text:
                logger.info(f"[feiyu_daily] 转录 {bvid}: {len(text)} 字")
            return text[:1500]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_daily] 转录失败: {exc}")
            return ""

    async def bili_watch(self, bvid: str) -> str:
        """完整读一条视频：标题 + 简介 + 字幕/转录 + 热评。"""
        bvid = await self._resolve_bvid(bvid)
        if not bvid:
            return ("这个链接我没打开（可能是短链过期了）。"
                    "把 BV 号给我也行，比如 BV1xx411c7mD。")
        try:
            async with httpx.AsyncClient(timeout=20, headers=HEADERS,
                                         follow_redirects=True) as client:
                r = await client.get(
                    "https://api.bilibili.com/x/web-interface/view",
                    params={"bvid": bvid})
                d = r.json()
                v = (d.get("data") or {}) if d.get("code") == 0 else {}
                if not v:
                    return f"拿不到 {bvid}"
                lines = ["标题：" + str(v.get("title") or "")]
                desc = str(v.get("desc") or "").strip()
                if desc:
                    lines.append("简介：" + desc[:200])
                # 字幕
                cid = v.get("cid")
                r2 = await client.get(
                    "https://api.bilibili.com/x/player/v2",
                    params={"bvid": bvid, "cid": cid})
                subs = (((r2.json().get("data") or {}).get("subtitle") or {})
                        .get("subtitles") or [])
                spoken = ""
                if subs:
                    url = str(subs[0].get("subtitle_url") or "")
                    if url.startswith("//"):
                        url = "https:" + url
                    if url:
                        rs = await client.get(url)
                        body = (rs.json() or {}).get("body") or []
                        spoken = "".join(str(x.get("content") or "") for x in body)
                if spoken:
                    lines.append("它讲的（字幕）：")
                    lines.append(spoken[:1200])
                elif int(v.get("duration") or 0) <= 300:
                    heard = await self._transcribe_bvid(bvid, cid)
                    if heard:
                        lines.append("它讲的（我听了音频）：")
                        lines.append(heard[:1200])
                # 热评
                aid = v.get("aid")
                if aid:
                    r3 = await client.get(
                        "https://api.bilibili.com/x/v2/reply",
                        params={"type": 1, "oid": aid, "sort": 2,
                                "ps": 6, "pn": 1})
                    reps = ((r3.json().get("data") or {}).get("replies") or [])
                    if reps:
                        lines.append("评论：")
                        for rep in reps[:6]:
                            msg = str(((rep.get("content") or {}).get("message")) or "").strip()
                            if msg:
                                lines.append("· " + msg[:90])
                return chr(10).join(lines)[:2200]
        except Exception as exc:  # noqa: BLE001
            return f"读视频失败：{exc}"

    @filter.llm_tool(name="feiyu_bili_watch")
    async def bili_watch_tool(self, event: AstrMessageEvent, bvid: str = "") -> str:
        """完整读一条B站视频：标题、简介、字幕全文、热评。

        想对某条视频说点什么之前，先用这个读一遍，别只看标题猜。

        Args:
            bvid(string): BV 号或视频链接
        """
        return await self.bili_watch(bvid)
    @filter.llm_tool(name="feiyu_bili_detail")
    async def bili_detail_tool(self, event: AstrMessageEvent, bvid: str = "") -> str:
        """看懂一条B站视频：返回标题、简介和前几条热门评论，用来形成自己的看法。
        想知道某个视频到底讲了什么、观众怎么评价时用。

        Args:
            bvid(string): 视频号，形如 BV1VvHK6FEV5（从 feiyu_bili_hot 里拿）
        """
        if not bvid.strip():
            items = self.hot().get("items") or []
            if not items or not items[0].get("url"):
                return "没拿到视频号。"
            bvid = str(items[0]["url"]).rsplit("/", 1)[-1]
        d = await self.bili_detail(bvid.strip())
        if not d["title"]:
            return "这条视频打不开，可能被删了。"
        lines = [f"标题：{d['title']}"]
        if d.get("desc"):
            lines.append(f"简介：{d['desc']}")
        if d["comments"]:
            lines.append("热门评论：")
            lines += [f"  · {c}" for c in d["comments"]]
        return "\n".join(lines)

    @filter.llm_tool(name="feiyu_bili_comment")
    async def bili_comment_tool(self, event: AstrMessageEvent, bvid: str = "",
                                text: str = "") -> str:
        """在B站某条视频下面发一条评论。只有登录态配好时才可用。
        评论要像你自己说话，别客套、别像机器人。

        Args:
            bvid(string): 视频号，形如 BV1VvHK6FEV5
            text(string): 评论内容
        """
        if not self._is_owner(event):
            return "（这号是我的。别人叫我评论我不发 —— 得是我爸那边的事。）"

        if not bvid.strip():
            return "要给哪条视频评论？给我视频号。"
        return await self.bili_comment(bvid.strip(), text)

    def _pick_hot_bvid(self, bvid: str, index: int = 0, title: str = "") -> str:
        """从她自己的热门列表里挑一条：BV号 / 第几条 / 标题几个字 → BV 号。

        注意：别和下面的 _resolve_bvid（async，解析 b23.tv 短链）同名 ——
        同名会把它顶掉，她的 feiyu_bili_watch 就会在 await 一个字符串时炸
        （2026-10-30 踩过，见交接文档第十节）。
        """
        import re as _re
        raw = str(bvid or "").strip()
        m = _re.search(r"(BV[0-9A-Za-z]{10})", raw)
        if m:
            return m.group(1)
        try:
            items = (self._load(self.hot_path, {}) or {}).get("items") or []
        except Exception:
            items = []
        if not items:
            return ""
        # 序号
        try:
            idx = int(index or 0)
        except Exception:
            idx = 0
        if idx <= 0 and raw.isdigit():
            idx = int(raw)
        if 1 <= idx <= len(items):
            it = items[idx - 1]
            got = str(it.get("bvid") or "") or str(it.get("url") or "")
            m2 = _re.search(r"(BV[0-9A-Za-z]{10})", got)
            if m2:
                return m2.group(1)
        # 标题关键词
        key = str(title or raw).strip()
        if len(key) >= 2:
            for it in items:
                if key in str(it.get("title") or ""):
                    m3 = _re.search(r"(BV[0-9A-Za-z]{10})",
                                    str(it.get("bvid") or "") + str(it.get("url") or ""))
                    if m3:
                        return m3.group(1)
        return ""

    @filter.llm_tool(name="feiyu_share_video")
    async def share_tool(self, event: AstrMessageEvent, bvid: str = "",
                         comment: str = "", to: str = "group",
                         index: int = 0, title: str = "") -> str:
        """把一条B站视频分享出去（默认分享到群里并@我爸）。刷到有意思的、想让他也看看时用，
        一天一两次就够。分享前最好先用 feiyu_bili_detail 看懂它。

        不用记 BV 号：可以直接给序号（你今天刷到的第几条）或者标题里的几个字。

        Args:
            bvid(string): 视频号，形如 BV1VvHK6FEV5（知道才填）
            comment(string): 你自己的一句话评价，别说"推荐给大家"这种套话
            index(int): 你今天刷到的热门里的第几条，从 1 开始（不知道 BV 号就填这个）
            title(string): 标题里的几个字（也可以用这个找）
        """
        raw = str(bvid or "").strip()
        bvid = self._pick_hot_bvid(raw, index, title) or raw
        bvid = await self._resolve_bvid(bvid) if bvid else ""
        if str(to).lower() in ("dm", "私信", "b站"):
            if not bvid:
                return "要分享哪条？给序号、标题里的几个字，或者 BV 号都行。"
            return await self.bili_share_dm(bvid, comment)

        d = await self.bili_detail(bvid) if bvid else {}
        if not d or not d.get("title"):
            return "这条视频拿不到信息。"
        try:
            chain = [
                At(qq=str(self.owner_id)),
                Plain(f" 我今天刷到这个：\n{d['title']}"),
            ]
            if comment.strip():
                chain.append(Plain(f"\n{comment.strip()}"))
            if d.get("url"):
                chain.append(Plain(f"\n{d['url']}"))
            await self.context.send_message(
                event.unified_msg_origin, MessageChain(chain))
            return f"已经分享到群里并@他了：《{d['title'][:30]}》"
        except Exception as exc:  # noqa: BLE001
            return f"分享失败：{exc}"

    @filter.llm_tool(name="feiyu_stance")
    async def stance_tool(self, event: AstrMessageEvent, kind: str = "", text: str = "") -> str:
        """记录或查看你自己的立场。当你发现自己对某件事有明确态度（喜欢/讨厌/绝不做什么），
        或者同一件事说过两次以上，就用这个记下来。不填参数则返回现有清单。

        Args:
            kind(string): 喜欢 / 讨厌 / 绝不
            text(string): 具体内容，一句话说清
        """
        if not (text or "").strip():
            st = self.stances()
            if not st:
                return "你还没有记下任何立场。"
            return "你的立场：\n" + "\n".join(
                f"· {s.get('kind', '喜欢')}：{s.get('text', '')}" for s in st)
        k = (kind or "喜欢").strip()
        if k not in KINDS:
            k = "喜欢"
        self._add_stance(k, text.strip())
        return f"记下了，{k}：{text.strip()}"

    # ---------------- 内部 ----------------
    def _add_stance(self, kind: str, text: str) -> None:
        st = self.stances()
        for s in st:
            if str(s.get("text", "")).strip() == text.strip():
                s["count"] = int(s.get("count", 1)) + 1
                self._save(self.stance_path, st)
                return
        st.append(dict(kind=kind, text=text.strip(), count=1,
                       created=datetime.now().strftime("%Y-%m-%d")))
        self._save(self.stance_path, st)
