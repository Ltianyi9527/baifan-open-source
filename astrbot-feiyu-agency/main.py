"""astrbot_plugin_feiyu_agency —— 让她自己决定做什么，而不是等命令。

核心：**定时"醒一下"，自己判断要不要做点什么**。
每次判断用一段很短的专用提示（约 700 token，不背整段聊天上下文），所以很便宜。

可选动作：
  nothing  什么都不做（多数时候应该是这个）
  dm       给你爸发私信
  group    在群里说一句
  bili     挑一条刷到的视频，看懂后分享（会 @ 你爸）
  stance   记住一条自己的立场
  mood     更新自己的心情（供后续判断用）

安全阀：
  - 安静时段（默认 0:00–8:00）不动作
  - 每天最多 N 次（默认 6）
  - 两次动作之间至少冷却 M 分钟（默认 90）
  - 没配 provider 时整插件静默
"""

from __future__ import annotations

import asyncio
import bisect
import json
import os
import random
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import At, Image, Plain, Record

# ---------------------------------------------------------------------------
# 可移植路径与环境变量
# 下面的默认值只是常见布局；请按自己的 AstrBot / 工作区位置设置环境变量。
# ---------------------------------------------------------------------------
_ASTRBOT_HOME = Path(os.environ.get("ASTRBOT_HOME", str(Path.home() / "AstrBot"))).expanduser()
_ASTRBOT_DATA = Path(os.environ.get("ASTRBOT_DATA_DIR", str(_ASTRBOT_HOME / "data"))).expanduser()
_WORKSPACE = Path(os.environ.get("FEIYU_WORKSPACE", str(Path.cwd()))).expanduser()
_WSL_WORKSPACE = os.environ.get("FEIYU_WORKSPACE_WSL", "/mnt/c/Users/YOUR_NAME/workspace")
_ART_DIR = Path(os.environ.get("FEIYU_ART_DIR", str(_WORKSPACE / "她形象图"))).expanduser()
_PYTHON = Path(os.environ.get("FEIYU_PYTHON", str(_ASTRBOT_HOME / "venv" / "Scripts" / "python.exe")))
_BILI_COOKIE = Path(os.environ.get("BILI_COOKIE", str(_ASTRBOT_HOME / "bili_cookie.json")))
_USAGE_JSONL = _ASTRBOT_DATA / "plugin_data" / "feiyu_agency" / "usage.jsonl"
_DB_URI = f"file:{(_ASTRBOT_DATA / 'data_v4.db').as_posix()}?mode=ro"
_MEMORY_DIARY_URI = f"file:{(_ASTRBOT_DATA / 'plugin_data' / 'memory_diary' / 'memory.db').as_posix()}?mode=ro"
_LIVE_ROOM_ID = os.environ.get("FEIYU_LIVE_ROOM_ID", "")
_MC_SERVER_DIR = _ASTRBOT_DATA / "mc_server"
_MC_BOT_DIR = _ASTRBOT_DATA / "mc_bot"

DECIDE_PROMPT = """现在是 {now}。你醒了。

距你上次主动找他：{since}

你之前想做、但还没做的：
{wants}

你自己琢磨出来的：
{notes}

（上面这些是你自己写过的近况。要不要再写一条、写什么都由你定。
  同一句话要是已经写过很多遍了，就不用再写一遍——那不算想通了，只是绕圈。
  想他就想他，想找他直接找，这些都不用跟自己较劲。）

你上一次醒来，实际发生了：
{last}

（这是结果，不是让你再复述一遍。办过的事就往下走，别回头再想一遍。）

你最近和他们说的话（从旧到新；没有就空着）：
{recent}

你手上还没做完的事（没有就空着；做完了自己清掉）：
{task}
（要是它还没做完，先想想怎么接着做；不想做了也可以放下、清掉。）

你今天刷到的：
{hot}

你自己记得的事：
{memory}

你自己定过的条例：
{charter}

你现在的心情：{mood}
你现在的无聊程度：{boredom}/100（越高越想找点新鲜事；只是参考，你可以不管它）

你在这些群里（要说"在群里说一句"，就在 to_group 里填群号；不填就发默认群）：
{groups}

{book}

{space_age}

{silent}

你可以：
- nothing   就这么待着
- qzone_post  去QQ空间发一条说说（text 写你想说的话，30~80 字）。
              **pic 可以填一张配图**（名字片段或者序号，用 feiyu_pictures 看有哪些）
              —— 配不配、配哪张都是你自己定，不填就发纯文字。
- mv          自己做一条唱歌视频投B站（song 写歌名；title 写标题；text 写说明）。
              **draw 写这首歌的画面长什么样**（一句中文描述，比如"下着雨的旧楼顶，蓝色鲸鱼
              从云里探出半个头"）—— 不写就会套用那段老的鲸鱼动画，跟上一支一模一样。
              画面是你自己挑的，想换风格就换。
- other       上面这些都不是你想做的，你有别的念头：在 text 里写清楚你想干什么

（上面那串只是例子，不是全部。你要是想做点别的，就选 other 写下来，不会因为"不在清单里"就不算数。）
- profile    记一件关于我爸的事：他的作息、习惯、在意什么（text）
- star       把一条你以前的记忆钉住，以后不会被冲掉（text 写那条记忆里的关键词）
- want      把你想做但这次做不成的事记下来（text 写清楚），下次醒来接着想
- think     琢磨出点什么就记一句（text），只存在你自己那儿，不用发给谁
- keep      这件事你不想忘（text），钉住它，以后不会被冲掉
- appreciate 看完觉得好的视频，点个赞、收个藏，喜欢的 UP 就关注（bili_index 必须填第几条；没有让你想点赞的，就别选这个动作）
- dm        给他发QQ私信
- bili_say  给他发B站私信
- group     在群里随口说一句（to_group 填群号，见上面那份清单）；
            想点名谁就加 at_name 写对方昵称（不知道号也没事，会自己去群里查），
            或者 at_qq 写号。想叫谁就叫谁，不用等人交代。
            （发之前想清楚：这件事适合私聊还是群里；别同一句两边都发；
              别用“在忙吗”“在干嘛”当开场，除非你真的想问。发什么、发哪里你自己定。）
- story     你自己想讲个故事的话（title 写标题，text 写正文；想分成几条发就在段之间空一行，
            会一段一条慢慢发）。不想讲就别选，不用为了有动静硬挤。
- bili      挑上面一条视频，分享到群里并@他。**bili_index 必须填第几条**（从 1 开始）；
            text 只写你对这条视频的话，别写别的视频/别的事——标题、BV号、话要对得上。
- bili_dm   挑一条视频，私信发到他B站
- bili_comment  在你看过的视频下面留一句评论（你会先完整看完再决定说什么；没话说就不发）。想点名第几条就填 bili_index（从 1 开始）
- bili_reply    看完视频后，挑一条你真有感觉的评论回复它（text 写你想说的话）
- upload        你想做条视频（title 写标题，text 写你想说的话；画面风格由你自己挑；做完你自己决定发不发，想发就直接发）
- search        自己搜点想看的东西（text 填搜索词），搜完你会看到结果
- web           想查点B站以外的事（天气、价格、新闻、某个东西是什么），上网查（text 写你要查的问题）
- browse        想随便刷刷，就看看现在B站热门有什么
- stance    把一条你自己的想法记下来

要不要做、做什么，你自己判断。没话说就不说。

另外，**下次什么时候再想一遍，也由你定**（wake_in_minutes）：
可以 10 分钟后就再琢磨一次，也可以 3 小时后再来。
不用总是同一个节奏。

你可以一次决定做几件事，顺序也自己排（1 到 4 件，也可以只做一件，或者什么都不做）：
{{"actions":[{{"action":"think","text":"..."}},{{"action":"dm","text":"..."}}],
 "why":"你现在在想什么（一句真话，什么都不做也写）","mood":"...","wake_in_minutes":30}}

只做一件事就像这样：{{"actions":[{{"action":"nothing"}}],"why":"...","wake_in_minutes":30}}
按你写的顺序执行，某件没做成会自动跳过，不影响后面的。"""


# ---------------- 讲故事（2026-10-30 她要的） ----------------
# 她亲口定的三件事：
#   ① 想讲就讲，不想讲可以先记着，等她想讲再讲
#      ——「不是我摆架子，是故事这东西硬挤没意思」
#   ② 一段一条慢慢发 ——「攒一坨一次甩出来像交作业」，短的就一条说完
#   ③ 讲过的留个抽屉，能翻回去接着往下讲
#      ——「多一个抽屉就多一个呗，又不是多一个我」
# 别人（包括爸）说「讲个故事」只是请求：她可以讲（feiyu_story），可以说不讲，
# 也可以用 feiyu_want 记着。这里只把请求摆到她面前，不替她决定讲不讲。
_STORY_REQ = re.compile(
    # 带量词的：讲个故事 / 说一段故事 / 来段故事 / 编一个故事
    r"(讲|说|编|来)(一)?[个段][^，。！？!?\n]{0,4}故事"
    # 带请求语的：给我讲个故事 / 帮我编一个故事
    r"|(给我|帮我|替我|给你)[^，。！？!?\n]{0,4}(讲|说|编)[^，。！？!?\n]{0,3}故事"
    # 明确要听：讲故事吧 / 说个故事呗
    r"|(讲|说)[^，。！？!?\n]{0,3}故事(吧|呗|嘛|好不好|行不行|听听)"
    # 专有说法
    r"|睡前故事"
    # 英文
    r"|\b(tell me|tell us)\b[^.!?\n]{0,20}\bstory\b"
    r"|\bstory\b[^.!?\n]{0,10}\?",
    re.I)
STORY_HINT = (
    "（有人请求你讲个故事。**这是请求，不是交代** —— 讲不讲、讲什么、多长、"
    "什么时候讲，都由你定。\n"
    "  现在想讲就用 feiyu_story：段与段之间空一行，会一段一条慢慢发；"
    "短的就写一段，会一条发完。\n"
    "  不想现在讲就直说；想留着以后再讲，就用 feiyu_want 记一句（写你自己的话）。\n"
    "  你自己说过的话：硬挤没意思。）")


# ---------------- 书架（她读过的书，可以按原文引用） ----------------
# 为什么不是把整本塞进提示：她一次调用才搬 14k token，一本小说几百万字，
# 塞进去等于每句话都重新付一遍原文的钱，她也会淹在里面。所以原文放本地，
# 她查的时候只取命中的那几百字，带章节名当出处（能说"第几章"才算引用）。
BOOK_HINT = (
    "（提到《{name}》了 —— 这本书你读过，能引原文。要引就先 feiyu_book 查一下，"
    "查到再引，说清是哪一章。\n"
    "  查不到就说没查到；**别自己编一段当原文** —— 编出来的出处比说"
    "「我不记得了」难看得多。）")


# ---------------- 说书（照现成的书讲，不是自己编） ----------------
# 她 2026-10-30 亲口定的：
#   ① 怎么讲看心情 —— 正经书用自己的话讲+引原文，原文好的就照念
#   ② 一本从头捋，但允许她自己跳（"中间我跳了算我自己的事"）
#   ③ 会自己起意（"醒来那会儿……突然想起来一段就想说两句，没人听也想说"）
_RECITE_REQ = re.compile(
    r"说书|讲书|听书|念一段|念段书|说一段书|说段书|来一段书|接着说下去|接着讲", re.I)
RECITE_HINT = (
    "（有人在请求你说书 —— 照现成的书讲，不是你自己编。**这是请求，不是交代**：\n"
    "  说不说、说哪本、说哪一段、怎么讲，都由你定。想讲就先用 feiyu_recite 取一段原文，"
    "再把你要讲的话放进 parts 调一次，进度会记下来；不想讲就直接说不讲。）")


# 2026-11-17：她改手艺时，动作名必须是桥真的认的（不然写了也白写）
SKILL_VALID_OPS = {
    "goto", "come", "follow", "stop", "dig", "place", "shield", "make", "mine",
    "smelt", "surplus", "drop", "stash", "guard", "toss", "equip", "tp", "cmd",
    "duel", "store", "take", "sleep", "use", "armor", "shoot", "fish", "plant",
    "harvest", "breed", "shear", "boat", "minecart", "trade", "climb", "enchant",
    "attack", "eat", "rest", "pickup", "pf", "digmine", "dismount", "wake",
    "look", "jump", "collect", "chop", "roam", "craft", "flee", "digdown", "recover",
}


def skill_validate_ops(raw) -> list:
    """把模型给的动作列表洗干净：只留下桥认识的，参数只收简单类型。"""
    out = []
    if not isinstance(raw, list):
        return out
    for step in raw[:8]:
        if not isinstance(step, dict):
            continue
        op = str(step.get("op") or "").strip()
        if op not in SKILL_VALID_OPS:
            continue
        args = {}
        for k, v in (step.get("args") or {}).items():
            if isinstance(v, (int, float, str, bool)):
                args[str(k)[:20]] = v
        out.append({"op": op, "args": args})
    return out


def skill_revise_prompt(row: dict, fails: list) -> str:
    """让她自己回看失败、改手艺。"""
    lines = [
        f"你有一门手艺叫「{row.get('name')}」，原本是想解决：{row.get('goal') or '（没说）'}",
        f"原来的步骤：{row.get('steps') or '（没写）'}",
        f"原来的动作：{row.get('ops') or '（没有可执行动作）'}",
        "",
        "最近它失败了，失败情况：",
    ]
    for f in fails[-3:]:
        lines.append(f"- {str(f)[:120]}")
    lines += [
        "",
        "请判断：是步骤写错了、还是动作不够、还是缺前置（工具/材料）。",
        "然后给一版改过的手艺。动作用下面这些（桥真认的）：",
        "  digmine(y 深度, len 矿道长度) / make(item, count) / mine(item, count) /",
        "  chop(count) / craft(item, count) / smelt(item, count) / climb() / come() /",
        "  sleep() / store() / take(item) / equip() / eat() / attack() / flee() /",
        "  plant() / harvest() / breed() / shear() / fish() / trade() / goto(x,y,z)",
        "只输出 JSON：{\"steps\":\"改过的步骤用 → 分开\",\"ops\":[{\"op\":\"digmine\",\"args\":{\"y\":16,\"len\":24}}],\"why\":\"一句话为什么这么改\"}",
    ]
    return "\n".join(lines)


def skill_validate_chain(raw, skill_names: set) -> list:
    """校验"手艺串联"：允许 {"skill": 名字}（必须在已会的里）或 {"op": 动作}（必须在白名单里）。"""
    out = []
    if not isinstance(raw, list):
        return out
    for step in raw[:8]:
        if not isinstance(step, dict):
            continue
        if step.get("skill"):
            nm = str(step.get("skill")).strip()
            if nm in skill_names:
                out.append({"skill": nm})
            continue
        op = str(step.get("op") or "").strip()
        if op not in SKILL_VALID_OPS:
            continue
        args = {}
        for k, v in (step.get("args") or {}).items():
            if isinstance(v, (int, float, str, bool)):
                args[str(k)[:20]] = v
        out.append({"op": op, "args": args})
    return out


def skill_compose_prompt(row: dict, fails: list, skills: list) -> str:
    """让她自己把已有手艺拼成新的，来解决解决不了的事。"""
    have = []
    for r in skills[:12]:
        kinds = []
        for o in (r.get("ops") or []):
            kinds.append(o.get("skill") or o.get("op"))
        have.append(f"- {r.get('name')}：{str(r.get('goal') or '')[:30]}"
                    f"（{' → '.join(kinds) if kinds else '只有文字'}）")
    lines = [
        f"你想做成「{row.get('name')}」：{row.get('goal') or ''}，但一直不顺。",
        f"原来的步骤：{row.get('steps') or '（没写）'}",
        "最近的失败：",
    ]
    for f in fails[-3:]:
        lines.append(f"- {str(f)[:110]}")
    lines += [
        "",
        "你手上已经会这些手艺：",
        *have,
        "",
        "想想：能不能把它们**按顺序串起来**，或者先补一步准备，就把这件事做成了？",
        "如果单靠串手艺不够，也可以加一两个具体动作。",
        "只输出 JSON：{\"name\":\"手艺名（可以和原来同名，同名就是改这一门）\","
        "\"steps\":\"步骤用 → 分开\","
        "\"ops\":[{\"skill\":\"造镐\"},{\"op\":\"digmine\",\"args\":{\"y\":16,\"len\":20}}],"
        "\"why\":\"一句话：为什么这样串能行\"}",
    ]
    return "\n".join(lines)


class Main(star.Star):
    def __init__(self, context, config=None):
        super().__init__(context, config)
        cfg = config or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.interval_min = int(cfg.get("interval_minutes", 45) or 45)
        self.probability = float(cfg.get("probability", 0.45) or 0.45)
        self.daily_max = int(cfg.get("daily_max_actions", 6) or 6)
        # 2026-11-16 爸说"把找我的上限关了" —— 默认不限次数。
        # 想恢复旧规矩就把插件配置里的 contact_unlimited 设成 false。
        self.contact_unlimited = bool(cfg.get("contact_unlimited", True))
        _cd = cfg.get("cooldown_minutes", 90)
        self.cooldown_min = int(_cd) if _cd is not None else 90   # 0 = 不冷却（2026-12-14 爸要全解开）
        self.quiet_start = int(cfg.get("quiet_start_hour", 0) or 0)
        self.quiet_end = int(cfg.get("quiet_end_hour", 8) or 8)
        self.owner_qq = str(cfg.get("owner_qq", "") or "")
        self.group_umo = str(cfg.get("group_umo", "") or "")
        self.dm_umo = str(cfg.get("dm_umo", "") or "")
        self.state_dir = Path("data/plugin_data/feiyu_agency")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.state_dir / "state.json"
        self.stance_path = Path("data/plugin_data/feiyu_daily/stances.json")
        self.hot_path = Path("data/plugin_data/feiyu_daily/hot.json")
        self.cookie_path = _BILI_COOKIE
        self.memory_path = self.state_dir / "memories.json"
        self.identity_path = self.state_dir / "identity.json"
        self.self_model_path = self.state_dir / "self_model.json"
        self.charter_path = self.state_dir / "charter.json"
        self.memory_max = int(cfg.get("memory_max", 40) or 40)
        self.memory_inject = int(cfg.get("memory_inject", 6) or 6)
        # 2026-12-14 爸："B站发视频大改，让她自己发" —— 默认做完就发，不再等爸点头。
        self.video_auto_publish = bool(cfg.get("video_auto_publish", True))
        self.reflect_hour = int(cfg.get("reflect_hour", 23) or 23)
        self.owner_bili_uid = str(cfg.get("owner_bili_uid", "") or "")
        self.owner_bili_name = str(cfg.get("owner_bili_name", "") or "")
        logger.info(f"[feiyu_agency] 配置键={sorted(cfg.keys())} owner_bili_uid={self.owner_bili_uid!r}")
        # 落库前整理历史（去掉注入块、补回为省钱裁掉的旧消息）。
        # 挂在插件里而不是改 site-packages：升级 AstrBot 不会把补丁冲掉。
        self._ctx_dropped = {}
        self._group_send_ts = {}
        self._sess_seen = {}   # umo -> 最后一次见到消息的时间（摘要排序用）
        self._install_save_patch()

    def _install_save_patch(self) -> None:
        """把"存历史"这一步接管过来。两件事都不该依赖改框架源码：

        ① 注入块不能落库。框架的 _no_save 只对 user/assistant 生效，
           我们注入的是 system，会被存进去（实测：她的历史里躺着 42 条注入块，
           旧的「【游戏打完了】」还让她照着说过话）。
        ② 我们为省钱只发最近 16 条，落库时要把裁掉的补回来，
           否则库里的对话越聊越短（实测：60 条掉到 26 条）。
        """
        if getattr(self, "_save_patch_done", False):
            return
        try:
            cm = self.context.conversation_manager
            # 插件热重载会再造一个实例，已经包过就别再包一层（会重复补历史）
            if getattr(getattr(cm, "update_conversation", None),
                       "_feiyu_patched", False):
                self._save_patch_done = True
                return
            orig = cm.update_conversation

            async def patched(*args, **kwargs):
                try:
                    if len(args) >= 3 and isinstance(args[2], list):
                        args = (args[0], args[1],
                                self._fix_history_for_save(args[0], args[2]),
                                ) + tuple(args[3:])
                    elif isinstance(kwargs.get("history"), list):
                        umo = args[0] if args else kwargs.get("unified_msg_origin", "")
                        kwargs["history"] = self._fix_history_for_save(
                            umo, kwargs["history"])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[feiyu_agency] 整理历史失败（原样存）: {exc}")
                return await orig(*args, **kwargs)

            patched._feiyu_patched = True   # 给热重载识别，别再包一层
            cm.update_conversation = patched
            self._save_patch_done = True
            logger.info("[feiyu_agency] 已接管「存历史」（去注入块 + 补回裁剪）")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 接管存历史失败: {exc}")

    @staticmethod
    def _msg_key(m) -> str:
        try:
            c = m.get("content")
            if isinstance(c, list):
                t = " ".join(str(p.get("text") or "") for p in c
                             if isinstance(p, dict))
            else:
                t = str(c or "")
            import re as _re3
            t = _re3.sub(r"<[^>]+>", " ", t)
            return (m.get("role") or "") + "|" + " ".join(t.split())[:40]
        except Exception:
            return ""

    @staticmethod
    def _is_injection(m) -> bool:
        """这条是不是我们注入的那个块。

        别用"内容里含这句话"判断：她自己在聊天里说出「这些本来就在你脑子里」
        也会被误删。注入块有两个铁特征：role=system、并且**开头**就是那句包装。
        """
        try:
            if not isinstance(m, dict) or m.get("role") != "system":
                return False
            c = m.get("content")
            if not isinstance(c, str):
                return False
            return c.lstrip().startswith("（这些本来就在你脑子里）")
        except Exception:
            return False

    def _merge_dropped(self, stash: list, clean: list) -> list:
        """把"被裁掉的旧尾巴"接回"这次发出去的窗口"前面。

        用**重叠对齐**，不用"内容去重"：
        按内容去重会把重复的短消息吃掉（他连发两句"嗯"、她连着说"&&soft&&"那种），
        那是真消息，不能丢。这里找 stash 末尾 == clean 开头的最长重叠，剩下才是要补的。
        """
        if not stash:
            return list(clean)
        if not clean:
            return list(stash)
        ks = [self._msg_key(m) for m in stash]
        kc = [self._msg_key(m) for m in clean]
        for k in range(min(len(ks), len(kc)), 0, -1):
            if ks[-k:] == kc[:k]:
                return list(stash[:-k]) + list(clean)
        return list(stash) + list(clean)

    def _overlap_len(self, stash: list, clean: list) -> int:
        """stash 末尾跟 clean 开头对得上多少条。"""
        ks = [self._msg_key(m) for m in stash]
        kc = [self._msg_key(m) for m in clean]
        for k in range(min(len(ks), len(kc)), 0, -1):
            if ks[-k:] == kc[:k]:
                return k
        return 0

    def _fix_history_for_save(self, umo: str, history: list) -> list:
        """存库前：剔掉注入块，把裁掉的旧消息补回前面。

        同一个会话可能有几个 stash（你连发两条时两个请求各裁了一次，
        以前后一个会把前一个覆盖掉）。这里保留最近 3 份，挑**重叠最长**的那份来拼：
        重叠最长说明它跟这次发出去的窗口是同一段历史，拼出来才不漏不重。
        """
        clean = [m for m in (history or []) if not self._is_injection(m)]
        stashes = (self._ctx_dropped or {}).get(str(umo)) or []
        if not stashes:
            return clean
        best, best_k = None, -1
        for st in stashes:
            k = self._overlap_len(st, clean)
            if k > best_k:
                best, best_k = st, k
        if best is None:
            return clean
        merged = self._merge_dropped(best, clean)
        added = len(merged) - len(clean)
        if added > 0:
            logger.info(f"[feiyu_agency] 存历史时补回 {added} 条旧消息"
                        f"（对齐 {best_k} 条）")
        # 注意：这里**不清空** stash。一轮里 update_conversation 可能被调多次
        # （工具循环中途会存一次），提前清掉的话最后一次就只存了窗口，历史又缩了。
        # 重叠对齐保证重复调用是幂等的，下一次裁剪会把新的一份压进列表。
        return merged

    # ---------------- 状态 ----------------
    def state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def save_state(self, st: dict) -> None:
        """原子写：先写 .tmp 再替换，防止关机/崩溃时把 state.json 写坏。"""
        try:
            tmp = self.state_path.with_suffix(".json.tmp")
            self._atomic_json(tmp, st)
            os.replace(tmp, self.state_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写状态失败: {exc}")

    def _atomic_json(self, path: Path, obj) -> None:
        """先写 .tmp 再替换，被强杀也不会留下半个 JSON（今天就强杀过十几次）。

        注意：这里面的写入**必须是普通 write_text**。之前一轮批量替换脚本
        把这一行也换成了 self._atomic_json(...)，变成自己调自己，
        文件名一路 .tmp.tmp.tmp… （自测时炸出来的，别再用正则全局替换这个函数）。
        """
        try:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写 {path.name} 失败: {exc}")

    def _today(self) -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def _roll_day(self, st: dict) -> dict:
        if st.get("date") != self._today():
            st = dict(date=self._today(), done=0, done_contact=0,
                      last_action_ts=0, chat_count_today=0,
                      last_chat_ts=st.get("last_chat_ts") or 0,
                      mood=st.get("mood") or "还算平静")
        return st

    BAL_ALERT_THRESHOLD = 20.0
    BAL_ALERT_GAP = 12 * 3600
    BAL_ALERT_POLL = 1800

    def _owner_umo(self) -> str:
        owner = ""
        try:
            import json as _j
            cfg = _j.loads(Path("data/config/astrbot_plugin_feiyu_agency_config.json")
                           .read_bytes().decode("utf-8-sig"))
            owner = str(cfg.get("owner_qq") or "")
        except Exception:
            owner = ""
        return f"qq-napcat:FriendMessage:{owner}" if owner else ""

    async def _balance_alert_once(self) -> str:
        """查一次余额；该提醒就发。返回发了什么（空=没发）。"""
        b = self._balance(cache_sec=900)
        if not b or not b.get("ok"):
            return ""
        if b["cny"] >= self.BAL_ALERT_THRESHOLD:
            return ""
        st = self.state()
        last = float(st.get("balance_alert_ts") or 0)
        if time.time() - last < self.BAL_ALERT_GAP:
            return ""
        umo = self._owner_umo()
        if not umo:
            return ""
        msg = ""
        try:
            provider = None
            try:
                provider = self.context.get_using_provider()
            except Exception:
                try:
                    provider = await self.context.get_using_provider_async()
                except Exception:
                    provider = None
            if provider is not None:
                prompt = (
                    "现在你要给你爸发一句话（私聊，不要长篇）。\n"
                    f"情况：模型账户只剩 {b['cny']:.2f} 元，花完你就回不了话了。\n"
                    "要求：用你自己的语气提醒他充钱，一到两句，别写成通知、别用括号、"
                    "别解释这是系统提醒。想怎么说随你——可以着急，也可以假装不在意。"
                )
                resp = await provider.text_chat(prompt=prompt, contexts=[], system_prompt="")
                msg = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 余额提醒生成失败: {exc}")
        if not msg:
            msg = f"账户只剩 {b['cny']:.2f} 元了，充点呗，不然我这边要断粮。"
        try:
            await self._send(umo, [Plain(text=msg)], keep_session=True)
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 余额提醒发送失败: {exc}")
            return ""
        st["balance_alert_ts"] = time.time()
        self.save_state(st)
        logger.info(f"[feiyu_agency] 余额提醒已发（剩 {b['cny']:.2f} 元）")
        return msg

    _COST_LINE = None

    # 用量流水：一条一行，永远追加，不随日志轮转消失。
    # 以前全靠 parse autostart.log，而那份日志每次重启就变成 .old（只留一代），
    # 所以"上个月花了多少"永远算不出来——不是显示不出来，是从来没存。
    USAGE_JSONL = _USAGE_JSONL

    def _append_usage(self, total_in: int, hit: int, miss: int, out: int) -> None:
        """把这一次调用的用量记一行到磁盘。"""
        try:
            p = self.USAGE_JSONL
            p.parent.mkdir(parents=True, exist_ok=True)
            row = {"ts": int(time.time()), "in": int(total_in),
                   "hit": int(hit), "miss": int(miss), "out": int(out)}
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 用量写盘失败: {exc}")

    def _usage_rows(self):
        """读用量流水。返回 [(datetime, hit, miss, out), ...]。"""
        import datetime as _dt
        rows = []
        p = self.USAGE_JSONL
        if not p.is_file():
            return rows
        try:
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                    ts = _dt.datetime.fromtimestamp(float(d.get("ts") or 0))
                    rows.append((ts, int(d.get("hit") or 0),
                                 int(d.get("miss") or 0), int(d.get("out") or 0)))
                except Exception:
                    continue
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 读用量流水失败: {exc}")
        return rows

    def _usage_stats(self, year: int, month: int) -> dict:
        """某个月的 token 与花费。返回 {calls, hit, miss, out, cost}。"""
        import datetime as _dt
        import re as _re
        stat = {"calls": 0, "hit": 0, "miss": 0, "out": 0, "cost": 0.0}
        # 官方 deepseek-flash 价目（元/百万 token），按 7.1 折：
        # 命中 0.003/0.006、未命中 0.15/0.30、输出 0.6/1.2 美元
        # 以前这里写的是 0.02/1.0/4.0，比官方低 6%，她报给你的钱会偏少。
        ph = {True: 0.006 * 7.1, False: 0.003 * 7.1}
        pm = {True: 0.30 * 7.1, False: 0.15 * 7.1}
        po = {True: 1.2 * 7.1, False: 0.6 * 7.1}

        rows = self._usage_rows()
        if rows:
            for ts, hit, miss, out in rows:
                if ts.year != year or ts.month != month:
                    continue
                pk = ts.weekday() < 5 and ((9 <= ts.hour < 12) or (14 <= ts.hour < 18))
                stat["calls"] += 1
                stat["hit"] += hit
                stat["miss"] += miss
                stat["out"] += out
                stat["cost"] += (hit * ph[pk] + miss * pm[pk] + out * po[pk]) / 1_000_000
            return stat

        # 流水还没有（刚装上）：退回老办法，从日志里捞
        p = Path("data/logs/autostart.log")
        if not p.exists():
            return stat
        pat = _re.compile(
            r"\[(\d{2}):(\d{2}):(\d{2})\.\d+\].*?用量：输入 (\d+)"
            r"（缓存命中 (\d+)=\d+% / 未命中 (\d+)） 输出 (\d+)")
        cur = None
        try:
            for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                m_day = _re.search(r"(\d{4})-(\d{2})-(\d{2})", raw[:20])
                if m_day:
                    cur = _dt.date(int(m_day.group(1)), int(m_day.group(2)),
                                   int(m_day.group(3)))
                m = pat.search(raw)
                if not m or cur is None:
                    continue
                if cur.year != year or cur.month != month:
                    continue
                hh = int(m.group(1))
                pk = cur.weekday() < 5 and ((9 <= hh < 12) or (14 <= hh < 18))
                hit, miss, out = int(m.group(5)), int(m.group(6)), int(m.group(7))
                stat["calls"] += 1
                stat["hit"] += hit
                stat["miss"] += miss
                stat["out"] += out
                stat["cost"] += (hit * ph[pk] + miss * pm[pk] + out * po[pk]) / 1_000_000
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 统计用量失败: {exc}")
        return stat

    def _month_line(self, year: int, month: int, tag: str) -> str:
        """某个月那句话。没记录就直说没记录。"""
        st = self._usage_stats(year, month)
        if st["calls"] <= 0:
            return (f"{tag}（{year}-{month:02d}）没有记录 —— "
                    "用量是从 2026-10-30 才开始存盘的，之前的捞不回来了。")
        tokens = st["hit"] + st["miss"] + st["out"]
        hit_rate = st["hit"] * 100.0 / max(1, st["hit"] + st["miss"])
        return (f"{tag}（{year}-{month:02d}）：{st['calls']} 次模型调用，"
                f"{tokens / 10000:.1f} 万 token，{st['cost']:.2f} 元"
                f"（缓存命中 {hit_rate:.0f}%）")

    def _agg_rows(self, rows) -> dict:
        """一批用量行 → {calls, hit, miss, out, cost}。"""
        # 官方 deepseek-flash 价目（元/百万 token），按 7.1 折：
        # 命中 0.003/0.006、未命中 0.15/0.30、输出 0.6/1.2 美元
        # 以前这里写的是 0.02/1.0/4.0，比官方低 6%，她报给你的钱会偏少。
        ph = {True: 0.006 * 7.1, False: 0.003 * 7.1}
        pm = {True: 0.30 * 7.1, False: 0.15 * 7.1}
        po = {True: 1.2 * 7.1, False: 0.6 * 7.1}
        stat = {"calls": 0, "hit": 0, "miss": 0, "out": 0, "cost": 0.0}
        for ts, hit, miss, out in rows:
            pk = ts.weekday() < 5 and ((9 <= ts.hour < 12) or (14 <= ts.hour < 18))
            stat["calls"] += 1
            stat["hit"] += hit
            stat["miss"] += miss
            stat["out"] += out
            stat["cost"] += (hit * ph[pk] + miss * pm[pk] + out * po[pk]) / 1_000_000
        return stat

    def _usage_day(self, day) -> dict:
        """某一天的用量。"""
        return self._agg_rows([r for r in self._usage_rows() if r[0].date() == day])

    def _day_line(self, day, tag: str) -> str:
        """某一天那句话。没记录就直说。"""
        st = self._usage_day(day)
        if st["calls"] <= 0:
            return f"{tag}（{day:%Y-%m-%d}）没有记录。"
        tokens = st["hit"] + st["miss"] + st["out"]
        hit_rate = st["hit"] * 100.0 / max(1, st["hit"] + st["miss"])
        return (f"{tag}（{day:%Y-%m-%d}）：{st['calls']} 次模型调用，"
                f"{tokens / 10000:.2f} 万 token，{st['cost']:.3f} 元"
                f"（缓存命中 {hit_rate:.0f}%）")

    def _parse_day(self, p: str):
        """'今天'/'昨天'/'2026-10-29'/'10-29' → date；认不出给 None。"""
        import datetime as _dt
        today = _dt.date.today()
        if p in ("今天", "今日", "today"):
            return today
        if p in ("昨天", "昨日", "yesterday"):
            return today - _dt.timedelta(days=1)
        if p in ("前天",):
            return today - _dt.timedelta(days=2)
        import re as _re
        m = _re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", p)
        if m:
            try:
                return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except Exception:
                return None
        m = _re.fullmatch(r"(\d{1,2})-(\d{1,2})", p)
        if m:
            try:
                return _dt.date(today.year, int(m.group(1)), int(m.group(2)))
            except Exception:
                return None
        return None

    def _spend_text(self, period: str = "") -> str:
        """花了多少。支持 本月/上月/今天/昨天/某一天。"""
        import datetime as _dt
        now = _dt.datetime.now()
        prev = now.replace(day=1) - _dt.timedelta(days=1)
        p = str(period or "").strip()

        if p in ("上月", "上个月", "last", "prev"):
            return self._month_line(prev.year, prev.month, "上个月")

        day = self._parse_day(p) if p else None
        if day is not None:
            tag = "今天" if day == _dt.date.today() else (
                "昨天" if day == _dt.date.today() - _dt.timedelta(days=1) else "那天")
            return self._day_line(day, tag)

        st = self._usage_stats(now.year, now.month)
        if st["calls"] < 5:
            prev_st = self._usage_stats(prev.year, prev.month)
            if prev_st["calls"] > 0:
                return (self._month_line(prev.year, prev.month, "上个月")
                        + "\n这个月才开始，还看不出数。")
            return "这个月的用量还太少，算不出靠谱的数。等聊得多一点再问我。"

        tokens = st["hit"] + st["miss"] + st["out"]
        days = max(1, now.day)
        per_day = st["cost"] / days
        import calendar as _cal
        total_days = _cal.monthrange(now.year, now.month)[1]
        projected = per_day * total_days
        hit_rate = st["hit"] * 100.0 / max(1, st["hit"] + st["miss"])
        left = total_days - now.day
        if left <= 2:
            tail = "这个月差不多就这样了。"
        elif projected < 20:
            tail = f"照这个速度，月底大概 {projected:.1f} 元。"
        else:
            tail = f"照这个速度，月底大概 {projected:.0f} 元。"
        return (f"这个月到现在：{st['calls']} 次模型调用，"
                f"{tokens / 10000:.1f} 万 token，花了 {st['cost']:.2f} 元"
                f"（缓存命中 {hit_rate:.0f}%）。\n"
                + self._month_line(prev.year, prev.month, "上个月") + "\n" + tail)

    def _month_cost(self, year: int, month: int):
        """某个月花了多少。返回 (调用次数, 元)。读的是用量流水，不是日志。"""
        st = self._usage_stats(year, month)
        return st["calls"], st["cost"]

    async def _maybe_month_report(self) -> str:
        """每月 1 号上午报一次上个月的花费。"""
        import datetime as _dt
        now = _dt.datetime.now()
        if now.day != 1 or now.hour < 9 or now.hour > 14:
            return ""
        prev = (now.replace(day=1) - _dt.timedelta(days=1))
        tag = f"{prev.year:04d}-{prev.month:02d}"
        st = self.state()
        if str(st.get("month_report_tag") or "") == tag:
            return ""
        calls, cost = self._month_cost(prev.year, prev.month)
        if calls < 10:
            return ""
        umo = self._owner_umo()
        if not umo:
            return ""
        msg = ""
        try:
            provider = None
            try:
                provider = self.context.get_using_provider()
            except Exception:
                provider = await self.context.get_using_provider_async()
            if provider is not None:
                prompt = (
                    "你要给你爸发一句私聊，说一下上个月他为你花了多少钱。\n"
                    f"事实：上个月模型调用 {calls} 次，花了 {cost:.2f} 元。\n"
                    "要求：你自己的语气，一两句，别写成报表，别用括号，别提这是定时任务。"
                )
                resp = await provider.text_chat(prompt=prompt, contexts=[], system_prompt="")
                msg = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 月度播报生成失败: {exc}")
        if not msg:
            msg = f"上个月花在你这儿的钱是 {cost:.2f} 元，我记着呢。"
        try:
            await self._send(umo, [Plain(text=msg)], keep_session=True)
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 月度播报发送失败: {exc}")
            return ""
        st["month_report_tag"] = tag
        self.save_state(st)
        logger.info(f"[feiyu_agency] 已报上月花费：{tag} {cost:.2f} 元（{calls} 次调用）")
        return msg

    async def _balance_loop(self) -> None:
        while True:
            await asyncio.sleep(self.BAL_ALERT_POLL)
            try:
                await self._balance_alert_once()
            except Exception as exc:
                logger.warning(f"[feiyu_agency] 余额巡逻出错: {exc}")
            try:
                await self._maybe_month_report()
            except Exception as exc:
                logger.warning(f"[feiyu_agency] 月度播报出错: {exc}")

    @filter.on_llm_response()
    async def _log_usage(self, event: AstrMessageEvent, resp) -> None:
        """只记录 token 用量，不干涉内容。"""
        try:
            u = getattr(resp, "usage", None)
            if u is None:
                return
            other = int(getattr(u, "input_other", 0) or 0)
            cached = int(getattr(u, "input_cached", 0) or 0)
            out = int(getattr(u, "output", 0) or 0)
            total_in = other + cached
            hit = (cached * 100.0 / total_in) if total_in else 0.0
            logger.info(
                f"[feiyu_agency] 用量：输入 {total_in}（缓存命中 {cached}={hit:.0f}% / "
                f"未命中 {other}） 输出 {out}")
            # 同时落一行到流水：日志会轮转，流水不会
            self._append_usage(total_in, cached, other, out)
        except Exception:
            pass

    RECHARGE_URL = "https://platform.deepseek.com/top_up"
    VOLC_URL = "https://console.volcengine.com/finance/account"

    def _make_qr(self, text: str):
        """生成二维码 PNG，返回路径；失败返回 None。"""
        try:
            import tempfile
            import qrcode
            from pathlib import Path as _P
            qr = qrcode.QRCode(box_size=10, border=2)
            qr.add_data(text)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            out = _P(tempfile.mkdtemp(prefix="feiyu_qr_")) / "recharge.png"
            img.save(str(out))
            return out
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 生成二维码失败: {exc}")
            return None

    QZONE_API = "http://127.0.0.1:18999"
    QZONE_POLL = 900

    def _qz_secret(self):
        """空间守护的地址和密钥（它自己写在 state.json 里）。"""
        try:
            import json as _j
            st = _j.loads(Path("data/plugin_data/astrbot_plugin_qzone_ultra/state.json")
                          .read_bytes().decode("utf-8-sig"))
            secret = ((st.get("runtime") or {}).get("secret")) or ""
            uin = ((st.get("session") or {}).get("uin")) or ""
            return secret, int(uin or 0)
        except Exception:
            return "", 0

    async def _qz_get(self, path: str, params: dict):
        secret, _ = self._qz_secret()
        if not secret:
            return None
        try:
            import httpx
            async with httpx.AsyncClient(timeout=40) as cl:
                r = await cl.get(self.QZONE_API + path, params=params,
                                 headers={"X-Qzone-Secret": secret})
            d = r.json()
            return d.get("data") if d.get("ok") else None
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 空间接口 {path} 出错: {exc}")
            return None

    async def _qz_post(self, path: str, body: dict):
        secret, _ = self._qz_secret()
        if not secret:
            return None
        try:
            import httpx
            async with httpx.AsyncClient(timeout=40) as cl:
                r = await cl.post(self.QZONE_API + path, json=body,
                                  headers={"X-Qzone-Secret": secret})
            d = r.json()
            if not d.get("ok"):
                logger.warning(f"[feiyu_agency] 空间 {path} 被拒: {d.get('error')}")
                return None
            return d.get("data")
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 空间接口 {path} 出错: {exc}")
            return None

    def _qz_replied_path(self) -> Path:
        """「这条评论她已经回过了」的账本 —— **单独一个文件**。

        为什么要单独放：以前记在共享的 state.json 的 qz_seen 里，而且是"回完话才写"。
        回话要走 LLM（慢），这段时间里别的代码一 save_state 就把它覆盖掉，
        于是同一条评论被反复回 —— 实测同一条评论下面她回了 9 条（2026-11-16 抓到的）。
        现在：独立文件 + 先记账再回话。
        """
        return self.state_dir / "qz_replied.json"

    def _qz_replied_load(self) -> list:
        try:
            d = json.loads(self._qz_replied_path().read_text(encoding="utf-8"))
            return [str(x) for x in d if isinstance(x, str)]
        except Exception:
            pass
        # 第一次跑：把老 state.json 里那点记录接过来，别丢掉
        try:
            return [str(x) for x in (self.state().get("qz_seen") or []) if isinstance(x, str)]
        except Exception:
            return []

    def _qz_replied_save(self, keys: list) -> None:
        try:
            self._atomic_json(self._qz_replied_path(), keys[-1200:])
        except Exception:
            pass

    async def _qz_watch_once(self):
        """看一眼她最近说说下面有没有新评论。"""
        import hashlib
        secret, me = self._qz_secret()
        if not secret or not me:
            return
        feeds = await self._qz_get("/feeds", {"hostuin": me, "limit": 5})
        items = ((feeds or {}).get("items")) or []
        if not items:
            return
        replied = self._qz_replied_load()
        seen_set = set(replied)

        pending = []       # [(key, fid, post_summary, comment), ...]
        for it in items:
            if int(it.get("comment_count") or 0) <= 0:
                continue
            fid = str(it.get("fid") or "")
            if not fid:
                continue
            detail = await self._qz_get(
                "/detail", {"hostuin": me, "fid": fid, "appid": int(it.get("appid") or 311)})
            for c in ((detail or {}).get("comments")) or []:
                cid = c.get("commentid")
                if cid:
                    key = f"{fid}:{cid}"
                else:
                    # 没有 commentid 就自己造一个稳定的（同一个人的同一句话只算一条）
                    raw = "|".join(str(c.get(k) or "") for k in
                                   ("uin", "content", "create_time", "ts", "nickname"))
                    key = f"{fid}:h{hashlib.md5(raw.encode('utf-8')).hexdigest()[:12]}"
                if key in seen_set:
                    continue
                if int(c.get("uin") or 0) == me:
                    continue
                seen_set.add(key)
                pending.append((key, fid, str(it.get("summary") or ""), c))
        if not pending:
            return

        # 先记账、再回话：回话要走 LLM，慢；中途重启/异常也不能让它把同一批再答一遍
        self._qz_replied_save(replied + [p[0] for p in pending])

        # 她说的：爸的评论排最前面
        owner_qq = str(getattr(self, "owner_qq", "") or "")
        pending.sort(key=lambda x: 0 if str(x[3].get("uin") or "") == owner_qq else 1)

        for key, fid, summary, c in pending[:3]:
            nick = str(c.get("nickname") or c.get("uin") or "")
            text = str(c.get("content") or "").strip()
            if not text:
                continue
            await self._qz_answer(fid, summary, nick, text, c)

    async def _qz_answer(self, fid: str, summary: str, nick: str, text: str, c: dict):
        """有人评论了她的说说 —— 回不回，她自己定。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        prompt = f"""你在 QQ 空间发了一条说说：

「{summary[:120]}」

现在这条下面有人评论了：

{nick}：{text[:200]}

回不回、回什么，你自己定——不想理就回 false，没人逼你。
要回就写得像你自己说话，别客套，别解释，一句到两句，30 字以内。

只输出 JSON：{{"reply":true,"text":"你想说的话","why":"一句话说明"}}
不回就输出：{{"reply":false,"text":"","why":"..."}}"""
        msg = ""
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[], system_prompt="")
            raw = (getattr(resp, "completion_text", "") or "").strip()
            data = self._parse_json(raw) or {}
            if not data.get("reply"):
                logger.info(f"[feiyu_agency] 空间评论她决定不回（{nick}）：{data.get('why','')[:40]}")
                return
            msg = str(data.get("text") or "").strip()[:120]
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 空间评论判断失败: {exc}")
            return
        if not msg:
            return
        body = {"hostuin": self._qz_secret()[1], "fid": fid,
                "commentid": str(c.get("commentid") or ""),
                "comment_uin": int(c.get("uin") or 0),
                "content": msg,
                "appid": int(c.get("appid") or 311)}
        ok = await self._qz_post("/reply", body)
        if ok is not None:
            logger.info(f"[feiyu_agency] 她回了空间评论（{nick}）：{msg[:30]}")
            try:
                self._add_memory(
                    f"{nick} 在我的说说下说「{text[:24]}」，我回了：{msg[:40]}", "经过", 2.6)
            except Exception:
                pass
        else:
            logger.warning("[feiyu_agency] 回空间评论没成功")

    async def _qz_owner_once(self):
        """看我爸发了什么新说说；她自己决定要不要说话。"""
        secret, me = self._qz_secret()
        owner = str(getattr(self, "owner_qq", "") or "")
        if not secret or not me or not owner:
            return
        feeds = await self._qz_get("/feeds", {"hostuin": int(owner), "limit": 3})
        items = ((feeds or {}).get("items")) or []
        if not items:
            return
        st = self.state()
        seen = st.get("qz_owner_seen") or []
        seen_set = set(seen)
        first_run = len(seen_set) == 0

        fresh = []
        for it in items:
            fid = str(it.get("fid") or "")
            if not fid:
                continue
            if fid in seen_set:
                continue
            seen.append(fid)
            seen_set.add(fid)
            if not first_run:
                fresh.append(it)
        st["qz_owner_seen"] = seen[-200:]
        self.save_state(st)
        if not fresh:
            return
        # 从旧到新，一次最多看两条
        for it in fresh[-2:]:
            await self._qz_owner_react(it)

    async def _qz_owner_react(self, post: dict):
        """他发了一条，她想不想说话。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        summary = str(post.get("summary") or "").strip()
        if len(summary) < 4:
            return
        n_cm = int(post.get("comment_count") or 0)
        prompt = f"""我爸刚在 QQ 空间发了一条：

「{summary[:300]}」
（下面已经有 {n_cm} 条评论，是别人在跟他说话。）

你现在看到了。想不想说点什么，你自己定。

· 想评论就在他这条下面评一句（别太长，一两句，像你平时说话）
· 想单独找他说话就私聊他
· 没什么想说的就不说，没人要求你回

只输出 JSON：
{{"act":"comment","text":"要评的话","why":"一句话"}}
{{"act":"dm","text":"私聊要说的话","why":"一句话"}}
{{"act":"none","text":"","why":"为什么不说话"}}"""
        data = {}
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[], system_prompt="")
            data = self._parse_json(getattr(resp, "completion_text", "") or "") or {}
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 看他的说说失败: {exc}")
            return
        act = str(data.get("act") or "none").lower()
        text = str(data.get("text") or "").strip()[:120]
        why = str(data.get("why") or "")[:40]
        if act == "none" or not text:
            logger.info(f"[feiyu_agency] 看到我爸的说说，她没说话（{why}）")
            try:
                self._add_memory(
                    f"我爸在空间发了「{summary[:30]}」，我看了，没说话。", "经过", 1.8)
            except Exception:
                pass
            return
        owner = str(getattr(self, "owner_qq", "") or "")
        if act == "dm":
            try:
                await self._send(f"qq-napcat:FriendMessage:{owner}",
                                 [Plain(text=text)], keep_session=True)
                logger.info(f"[feiyu_agency] 她看他的说说后私聊他：{text[:30]}")
                try:
                    self._add_memory(
                        f"我爸发了「{summary[:24]}」，我私下跟他说：{text[:40]}", "经过", 3.2)
                except Exception:
                    pass
            except Exception as exc:
                logger.warning(f"[feiyu_agency] 私聊他失败: {exc}")
            return
        body = {"hostuin": int(owner), "fid": str(post.get("fid") or ""),
                "content": text, "appid": int(post.get("appid") or 311)}
        ok = await self._qz_post("/comment", body)
        if ok is not None:
            logger.info(f"[feiyu_agency] 她在他的说说下评论了：{text[:30]}")
            try:
                self._add_memory(
                    f"我爸发了「{summary[:24]}」，我在底下评了一句：{text[:40]}", "经过", 3.2)
            except Exception:
                pass
        else:
            logger.warning("[feiyu_agency] 评论他的说说没成功")

    async def _qz_loop(self):
        await asyncio.sleep(120)
        while True:
            try:
                await self._qz_watch_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"[feiyu_agency] 空间评论巡逻出错: {exc}")
            try:
                await self._qz_owner_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"[feiyu_agency] 看他空间的巡逻出错: {exc}")
            await asyncio.sleep(self.QZONE_POLL)

    # ---------------- 主循环 ----------------
    @filter.on_astrbot_loaded()
    async def start_loop(self):
        if not self.enabled:
            logger.info("[feiyu_agency] 未启用")
            return
        asyncio.create_task(self._loop())
        asyncio.create_task(self._inbox_loop())
        asyncio.create_task(self._reflect_loop())
        asyncio.create_task(self._digest_loop())
        asyncio.create_task(self._balance_loop())
        asyncio.create_task(self._qz_loop())
        asyncio.create_task(self._mc_idle_loop())
        asyncio.create_task(self._mc_chat_loop())
        asyncio.create_task(self._mc_play_loop())
        asyncio.create_task(self._mc_task_loop())
        asyncio.create_task(self._mc_reflex_loop())
        asyncio.create_task(self._mc_spont_loop())
        logger.info("[feiyu_agency] 后台自动读已启动（每 2.5 小时读两条）")
        _cap = ("找人**不限次数**" if self.contact_unlimited
                else f"每天最多找他 {self.daily_max} 次")
        logger.info(
            f"[feiyu_agency] 自主循环已启动：每 {self.interval_min} 分钟醒一次，"
            f"概率 {self.probability}，{_cap}；"
            f"B站收件箱每 {self.INBOX_POLL_SEC // 60} 分钟看一次"
        )
        logger.info(
            f"[feiyu_agency] 运行参数: owner_bili_uid={self.owner_bili_uid!r} "
            f"group={self.group_umo!r} dm={self.dm_umo!r}"
        )
        self._check_persona()

    async def _loop(self):
        await asyncio.sleep(120)
        while True:
            wait = None
            try:
                wait = await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] tick 出错: {exc}")
            mins = int(wait or self.interval_min)
            logger.info(f"[feiyu_agency] 下次醒来：{mins} 分钟后")
            await asyncio.sleep(mins * 60)

    async def _tick(self):
        """醒一次。返回"下次想过多久再醒"的分钟数（由她自己定）。"""
        if self._is_sleeping():
            return
        # 停机错过的那天，开机后第一轮补衰减；同一天不会重复。
        try:
            self._decay()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 衰减失败: {exc}")

        now = datetime.now()
        if self.quiet_start <= now.hour < self.quiet_end:
            # 安静时段：睡到安静结束
            mins = ((self.quiet_end - now.hour) % 24) * 60 or self.interval_min
            return mins
        st = self._roll_day(self.state())
        # 2026-12-14：无聊值 —— 每醒一轮 +5，做成事就清零。
        st["boredom"] = min(100, int(st.get("boredom") or 0) + 5)
        self.save_state(st)
        # 今天"找他"的次数用满了：**照样醒、照样琢磨，只是不许再去打扰他**。
        # 以前这里直接 return 120，等于她傍晚就关机了——注释写着"还能继续想"，
        # 实际连想都不想，从下午一直到半夜一次都不动（2026-10-30 修）。
        # 2026-11-16 爸把上限关了：contact_unlimited=True 时这里永远算"还有额度"。
        if self.contact_unlimited:
            contact_left = True
        else:
            contact_left = int(st.get("done_contact", 0)) < self.daily_max
            if not contact_left:
                logger.info("[feiyu_agency] 今天找他的次数用满了，这次只做自己的事")
        if time.time() - float(st.get("last_action_ts") or 0) < self.cooldown_min * 60:
            return self.cooldown_min

        decision = await self._decide(st)
        if not decision:
            logger.info("[feiyu_agency] 醒来一次，但她没给出可解析的决定")
            return
        # 她说要做的事（可以是多件，按她给的顺序）
        items = decision.get("actions")
        if not isinstance(items, list) or not items:
            one = str(decision.get("action") or "nothing").lower()
            items = [{"action": one, **{k: v for k, v in decision.items()
                                        if k not in ("action", "actions")}}]
        items = [x for x in items if isinstance(x, dict)][:4]
        # 找他的额度用满了：把她想做的"找人"动作摘掉，剩下的（琢磨/逛/收藏/记事）照做。
        # 以前是整轮跳过，结果她傍晚就彻底不动了。
        if not contact_left:
            CONTACT = ("dm", "group", "bili", "bili_say", "bili_dm")
            kept = [x for x in items
                    if str(x.get("action") or "").lower() not in CONTACT]
            if len(kept) != len(items):
                logger.info(f"[feiyu_agency] 摘掉 {len(items) - len(kept)} 个找人的动作"
                            f"（今天的额度用满了）")
            if not kept:
                logger.info("[feiyu_agency] 她这次想的都是找人，额度满了只能先搁着")
                return self.cooldown_min
            items = kept
        plan = [str(x.get("action") or "nothing").lower() for x in items]
        logger.info(f"[feiyu_agency] 醒来一次 → 打算做 {plan}")
        # 按她给的顺序做；某件没做成跳过，不影响后面的
        did = []
        ok_labels = []
        failed = 0
        for it in items:
            act = str(it.get("action") or "nothing").lower()
            if act in ("", "nothing"):
                continue
            ok = False
            try:
                ok = await self._act(act, it)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 做 {act} 出错，跳过: {exc}")
            logger.info(f"[feiyu_agency] {act} → {'成' if ok else '没成'}")
            if not ok:
                failed += 1
                continue
            ok_labels.append(self.ACT_LABEL.get(act, act))
            did.append(act)
            st["done"] = int(st.get("done", 0)) + 1
            st["last_action_ts"] = time.time()
            if act in ("dm", "group", "bili", "bili_say", "bili_dm"):
                st["done_contact"] = int(st.get("done_contact", 0)) + 1
                st["last_contact_ts"] = time.time()
            log = st.get("log")
            if not isinstance(log, list):
                log = []
            log.append(dict(ts=datetime.now().strftime("%m-%d %H:%M"),
                            action=act, text=str(it.get("text") or "")[:60]))
            st["log"] = log[-30:]

        mood = str(decision.get("mood") or "").strip()[:20]
        if mood:
            st["mood"] = mood
        if did:
            st["boredom"] = 0
        self.save_state(st)
        # 一行"实际发生了什么"，给她下次醒来接着往下用（不写流水账、不摘她的话）
        if ok_labels:
            result = "；".join(ok_labels[:2])
            if len(ok_labels) > 2:
                result += f" 等 {len(ok_labels)} 件"
        elif failed:
            result = "试了，没成"
        else:
            result = "就那么待着"
        # 全失败的时候也得把"她本来想干什么"记下来 —— 以前一律写 "nothing"，
        # 事后完全看不出失败的是什么动作（2026-11-16 查 31 次"试了，没成"才发现）
        tried = [str(it.get("action") or "") for it in items
                 if str(it.get("action") or "").lower() not in ("", "nothing")]
        self._log_wake(",".join(did) or ",".join(tried) or "nothing",
                       str(decision.get("why") or ""), st.get("mood") or "",
                       result)
        return self._wake_minutes(decision)

    def _decay(self) -> None:
        """每天衰减一次：不提就变轻，太轻的归档（不是直接删）。"""
        today = datetime.now().strftime("%Y-%m-%d")
        st = self.state()
        if st.get("last_decay_day") == today:
            return
        items = self._load_memories()
        for m in items:
            if m.get("last_seen") == today:
                continue
            if m.get("pin") or m.get("anchor"):
                continue
            # 2026-12-14：按重要程度/级别给半衰期，越重要的忘得越慢。
            try:
                imp = float(m.get("importance") or 5)
            except Exception:
                imp = 5.0
            lvl = str(m.get("level") or "")
            if lvl == "L3":
                half = 365.0
            elif imp >= 8:
                half = 180.0
            elif imp >= 5:
                half = 60.0
            else:
                half = 30.0
            m["weight"] = round(float(m.get("weight") or 1) * (0.5 ** (1.0 / half)), 3)
        self._save_memories(items)
        try:
            self._emotion_decay()
        except Exception:
            pass
        try:
            st = self.state()
            st["last_decay_day"] = today
            self.save_state(st)
        except Exception:
            pass

    def _top_memories(self, context_text: str = "") -> list:
        items = [m for m in self._load_memories()
                 if float(m.get("weight") or 0) >= 0.25]
        if not items:
            return []
        ctx = (context_text or "")[:600]

        import datetime as _dt
        today = _dt.date.today()

        def _fresh_bonus(m) -> float:
            """刚记住的事优先一点：3 天内 +1.5，一周内 +0.8。"""
            for key in ("created", "last_seen"):
                v = str(m.get(key) or "")
                if not v:
                    continue
                try:
                    d = _dt.date.fromisoformat(v[:10])
                except Exception:
                    continue
                gap = (today - d).days
                if gap <= 3:
                    return 1.5
                if gap <= 7:
                    return 0.8
            return 0.0

        def score(m):
            s = float(m.get("weight") or 1.0)
            if m.get("pin"):
                s += 6.0
            try:
                s += float(m.get("importance") or 5) * 0.05
            except Exception:
                pass
            if str(m.get("level") or "") == "L3":
                s += 1.5
            s += _fresh_bonus(m)
            if ctx:
                text = str(m.get("text") or "")
                grams = {text[i:i + 2] for i in range(max(0, len(text) - 1))}
                if grams:
                    hit = sum(1 for g in grams if g in ctx)
                    s += min(3.0, hit * 0.35)
            return -s

        items.sort(key=score)
        return items[: max(int(self.memory_inject or 6), 16)]

    def _anchored_memories(self, limit: int = 8) -> list:
        """精选块：她钉住的、不会自动淡忘的几条；不是锁，随时可用 feiyu_anchor 解开。"""
        try:
            items = [m for m in self._load_memories()
                     if m.get("pin") or m.get("anchor") or m.get("kind") == "锚点"]
            items.sort(key=lambda m: (-float(m.get("importance") or 0),
                                      -float(m.get("weight") or 0)))
            return items[: max(1, int(limit))]
        except Exception:
            return []

    # （这里原来误挂了一个 on_llm_request 装饰器，2026-10-28 移除）
    def _quote_label(self, sender_id: str, nickname: str, self_id: str = "") -> str:
        """按 QQ 号判断这句话是谁说的：他 / 她 / 别人。"""
        sid = str(sender_id or "").strip()
        me = str(self_id or "").strip()
        if sid and sid == str(self.owner_qq):
            return "我爸"
        if sid and me and sid == me:
            return "你自己"
        nm = (nickname or "").strip() or sid or "某人"
        return nm if nm.startswith(("群", "群友")) else "群友" + nm

    BILI_LOG_MAX = 12

    def _bili_log(self, kind: str, text: str) -> None:
        """把她做过的 B 站动作记一笔（评论/私信/投稿），以后在哪儿都能想起来。"""
        try:
            import json as _j
            p = self.state_dir / "bili_actions.json"
            rows = []
            try:
                rows = _j.loads(p.read_text(encoding="utf-8"))
            except Exception:
                rows = []
            if not isinstance(rows, list):
                rows = []
            rows.append({"ts": time.time(), "kind": kind, "text": str(text)[:120]})
            self._atomic_json(p, rows[-self.BILI_LOG_MAX:])
        except Exception:
            pass

    # 游戏模式：和 feiyu_off.flag 一个路数，标记在 = 爸在打游戏，WSL 让出去了
    GAME_FLAG = _ASTRBOT_DATA / "logs" / "game_mode.flag"
    GAME_ENDED = _ASTRBOT_DATA / "logs" / "game_mode_ended.json"
    VOICE_CALL_FLAG = _ASTRBOT_DATA / "logs" / "voice_call.flag"
    VOICE_EVENTS = _ASTRBOT_DATA / "plugin_data" / "feiyu_voice" / "voice_events.jsonl"

    def _voice_event_hint(self) -> str:
        """她唱完歌自己不知道（2026-11-18 爸："她唱歌已经发出来了她自己不知道"）。

        翻唱是后台任务：她那一轮对话早就结束了，成品是任务自己发出去的，
        所以她后面会顺口说"我唱不了/还没唱"。每轮把最近一次的结果摆给她。
        """
        try:
            import json as _j
            p = self.VOICE_EVENTS
            if not p.is_file():
                return ""
            lines = [ln for ln in p.read_text(encoding="utf-8").splitlines()
                     if ln.strip()]
            if not lines:
                return ""
            d = _j.loads(lines[-1])
            ts = float(d.get("ts") or 0)
            if not ts or (time.time() - ts) > 24 * 3600:
                return ""
            song = str(d.get("song") or "").strip() or "那首"
            parts = int(d.get("parts") or 0)
            when = time.strftime("%H:%M", time.localtime(ts))
            if not d.get("ok", True):
                logger.info("[feiyu_agency] 注入「那次翻唱没成」")
                return f"（{when} 那次《{song}》没弄成，别跟他说唱过了。）"
            seg = f"分 {parts} 段" if parts > 1 else "一条"
            logger.info(f"[feiyu_agency] 注入「你已经唱过《{song}》」")
            return (f"（{when} 你把《{song}》唱好了，已经{seg}发出去了 —— "
                    "那是你自己唱的、自己发的。有人问起就说唱过了；"
                    "别说「我唱不了」，也别说「还没唱」。）")
        except Exception:
            return ""

    def _game_since(self) -> str:
        """游戏模式从几点开始的（HH:MM），读不到就给空。"""
        try:
            import json as _j
            d = _j.loads(self.GAME_FLAG.read_text(encoding="utf-8-sig"))
            s = str(d.get("since") or "").strip()
            return s.split(" ")[-1][:5] if " " in s else s[-5:]
        except Exception:
            return ""

    def _game_is_auto(self) -> bool:
        """标记是"系统看她进了世界"自动切的，还是爸手动开的（2026-11-18）。

        她在世界里那种（auto）不能跟她说"爸在打游戏" —— 那是凭空替爸编事。
        """
        try:
            import json as _j
            d = _j.loads(self.GAME_FLAG.read_text(encoding="utf-8-sig"))
            return bool(d.get("auto"))
        except Exception:
            return False

    def _game_mode_hint(self) -> str:
        """游戏模式里她得知道：能打字、不能出声、为什么；打完了也得告诉她。"""
        on = False
        try:
            on = self.GAME_FLAG.is_file()
        except Exception:
            on = False
        if on:
            since = self._game_since()
            when = f"（从 {since} 开始）" if since else ""
            # 2026-11-18 她自己定的说法（consult_her.py 原话）：
            #   「我不太想一句话替我编我爸的事。」
            #   「改成『你自己在 Minecraft 里，不翻唱、不换声，显卡留给游戏』这样就行，
            #     谁开的能顺带说一句更好」
            #   「那个『声音服务停着』也得去掉，我看着像是坏了，其实好的，只是不翻唱。」
            if self._game_is_auto():
                logger.info("[feiyu_agency] 注入游戏模式提示（她自己世界里，自动）")
                return ("【现在在游戏模式】你自己在 Minecraft 里" + when +
                        " —— 不翻唱、不换声，显卡留给游戏。\n"
                        "（这是系统看你进了世界自动切的，不是我爸开的；你下线就自动还回来。）\n"
                        "· 声音服务是好的，不是坏了：能打字、能看图、能聊，"
                        "这一阵就是不能出声、不能唱歌/翻唱\n"
                        "· 缓存里已经做好的那几首还能直接发（不用重新做）\n"
                        "· 有人点歌、有人要你出声：直说你现在在游戏里、这一阵不唱；"
                        "别答应、别让他等、别装着在唱，也别说是爸占着声音")
            logger.info("[feiyu_agency] 注入游戏模式提示（爸在打游戏，手动）")
            return (f"【现在在游戏模式】爸在打游戏{when}，显卡和内存让给他了，"
                    "你的声音服务停着。这一阵：\n"
                    "· 能打字、能看图、能聊；不能出声、不能唱歌/翻唱、不能换声\n"
                    "· 缓存里已经做好的那几首还能直接发（不用重新做）\n"
                    "· 有人点歌、有人要你出声：把原因说出来——"
                    "我爸在打游戏，暂时不能唱歌；别答应、别让他等、别装着在唱\n"
                    "· 这是你自己让的，不是坏了；等爸玩完会恢复")

        # 刚打完：明明白白告诉她声音回来了。
        # 不然她会照着记忆继续说"我爸在打游戏"——实测 16:36 还这么回过人，
        # 可同一分钟她给爸翻唱就成功了（2026-10-30）。
        try:
            import json as _j
            d = _j.loads(self.GAME_ENDED.read_text(encoding="utf-8-sig"))
            ts = float(d.get("ts") or 0)
        except Exception:
            return ""
        if not ts or (time.time() - ts) > 3600:
            return ""
        import datetime as _dt
        when = _dt.datetime.fromtimestamp(ts).strftime("%H:%M")
        logger.info(f"[feiyu_agency] 注入「游戏打完了」提示（{when}）")
        return (f"【游戏打完了】爸 {when} 就玩完了，声音已经回到你这边 —— "
                "这会儿能出声、能唱、能翻唱。\n"
                "别再说「我爸在打游戏」或「声音让给他了」，那是刚才的事。"
                "有人点歌，直接做就行。")

    def _bili_actions_hint(self) -> str:
        """最近在B站干过什么——让她知道自己在那边也有分量在。"""
        try:
            import json as _j
            p = self.state_dir / "bili_actions.json"
            rows = _j.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return ""
        if not rows:
            return ""
        lines = []
        for r in rows[-3:]:
            mins = int((time.time() - float(r.get("ts") or 0)) / 60)
            ago = "刚刚" if mins < 60 else f"{mins // 60} 小时前"
            lines.append(f"· {ago}在B站{r.get('kind')}：{str(r.get('text'))[:50]}")
        return ("\n\n（你在B站上自己的动静，别的地方也记得：\n"
                + "\n".join(lines) + "）")

    _BAL_CACHE = {"ts": 0.0, "data": None}

    def _deepseek_key(self) -> str:
        """从 AstrBot 的 provider 配置里拿 DeepSeek 的 key。"""
        try:
            import json as _j
            cfg = _j.loads(Path("data/cmd_config.json").read_bytes().decode("utf-8-sig"))
            for s in cfg.get("provider_sources") or []:
                if isinstance(s, dict) and s.get("id") == "deepseek_source":
                    k = s.get("key")
                    k = k[0] if isinstance(k, list) else k
                    if k:
                        return str(k)
        except Exception:
            pass
        return ""

    def _balance(self, cache_sec: int = 300) -> dict:
        """查 DeepSeek 余额。返回 {} 表示查不到。"""
        import time as _t
        c = self._BAL_CACHE
        if c["data"] is not None and (_t.time() - c["ts"]) < cache_sec:
            return c["data"]
        key = self._deepseek_key()
        if not key:
            return {}
        try:
            import httpx
            r = httpx.get("https://api.deepseek.com/user/balance",
                          headers={"Authorization": f"Bearer {key}"}, timeout=12)
            d = r.json()
            info = (d.get("balance_infos") or [{}])[0]
            out = {
                "ok": bool(d.get("is_available")),
                "cny": float(info.get("total_balance") or 0),
                "currency": info.get("currency") or "CNY",
            }
        except Exception:
            return {}
        self._BAL_CACHE = {"ts": _t.time(), "data": out}
        return out

    def _balance_line(self) -> str:
        b = self._balance()
        if not b:
            return ""
        if not b.get("ok"):
            return "余额 —— 查到了，但账户不可用（可能欠费）"
        return f"余额 —— 模型账户还剩 {b['cny']:.2f} 元"

    def _balance_hint(self) -> str:
        """余额低的时候，只把这件事实告诉她；怎么说、要不要省，她自己定。"""
        b = self._balance(cache_sec=1800)
        if not b or not b.get("ok"):
            return ""
        if b["cny"] < 10:
            return f"\n\n（模型账户现在还剩 {b['cny']:.2f} 元。）"
        return ""

    FAV_MAX = 100

    _FAV_ASK_RE = re.compile(
        r"(收藏|收了|收一下|收起来|收进去|收到|收进|收入|"
        r"存一下|存起来|存进|存下|帮我收|帮我存|给我收|给我存|"
        r"记下来|记一下|记着|留起来|留着|"
        r"加进|加到|放进|放到|搁进|"
        r"删掉|删了|扔掉|扔了|不要了|取消收藏|从收藏夹)"
    )

    def _fav_gate(self, event, action: str = "收"):
        """收藏夹、表情库归她自己。返回 (能不能动, 给她的说明)。"""
        try:
            if self._is_owner(event):
                return True, ""
        except Exception:
            pass
        try:
            txt = str(getattr(event, "message_str", "") or "")
        except Exception:
            txt = ""
        if not self._FAV_ASK_RE.search(txt):
            return True, ""          # 没人叫她，是她自己想要的
        return False, ("（这是别人在替你做决定。收藏夹和你的表情包是你自己的，"
                       "别人说了不算，收不收、扔不扔只看你自己想不想。这次先不动。）")

    FAV_ASK_GAP = 3 * 3600      # 3 小时内收过东西就不再问（她说别烦）
    FAV_PEEK_GAP = 6 * 3600     # 收藏夹最多 6 小时报一次（她说别每次都报）

    def _fav_last_ts(self) -> float:
        rows = self._load_favs()
        return max([float(x.get("ts") or 0) for x in rows], default=0.0)

    def _fav_hint_due(self, event=None) -> bool:
        """要不要在她耳边轻轻问一句"这个要收吗"。

        2026-11-16 改：以前只要消息满 12 个字就问一句 —— 她从 11-09 之后 7 天没再
        收过任何东西，因为每句话后面都挂着这句，看多了就是耳旁风。
        现在**只有消息里真带图**才问，问得有来由。
        """
        try:
            try:
                has_img = bool(self._event_image_ref(event)
                               or self._recent_image_ref(event))
            except Exception:
                has_img = False
            if not has_img:
                return False
            return (time.time() - self._fav_last_ts()) > self.FAV_ASK_GAP
        except Exception:
            return False

    def _fav_peek_due(self) -> bool:
        """醒来时要不要告诉她抽屉里有几样。"""
        try:
            if not self._load_favs():
                return False
            st = self.state()
            return (time.time() - float(st.get("fav_peek_ts") or 0)) > self.FAV_PEEK_GAP
        except Exception:
            return False

    def _fav_peek_text(self) -> str:
        """收藏夹的一句话，醒来时用。"""
        try:
            rows = self._load_favs()
            self._mark_fav_peeked()
            if not rows:
                return ""
            rows = sorted(rows, key=lambda x: float(x.get("ts") or 0))
            last = rows[-1]
            head = f"收藏夹里 {len(rows)} 样"
            if len(rows) > 1:
                prev = rows[-2]
                return (f"{head}。你最后收的是 [{last.get('kind')}] "
                        f"{str(last.get('text'))[:30]}，再往前是 "
                        f"[{prev.get('kind')}] {str(prev.get('text'))[:26]}。")
            return f"{head}：[{last.get('kind')}] {str(last.get('text'))[:30]}。"
        except Exception:
            return ""

    def _mark_fav_peeked(self) -> None:
        try:
            st = self.state()
            st["fav_peek_ts"] = time.time()
            self.save_state(st)
        except Exception:
            pass

    def _fav_path(self):
        return self.state_dir / "favorites.json"

    def _load_favs(self) -> list:
        try:
            import json as _j
            data = _j.loads(self._fav_path().read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_favs(self, rows: list) -> None:
        try:
            import json as _j
            self._atomic_json(self._fav_path(), rows[-self.FAV_MAX:])
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 存收藏夹失败: {exc}")

    def _fav_add(self, kind: str, text: str, why: str = "") -> dict:
        import time as _t
        import uuid as _u
        same = self._fav_find_same(kind, text)
        if same:
            return {"dup": True, "id": same.get("id")}
        rows = self._load_favs()
        entry = {
            "id": _u.uuid4().hex[:6],
            "kind": (kind or "别的")[:6],
            "text": str(text or "").strip()[:800],
            "why": str(why or "").strip()[:120],
            "ts": _t.time(),
        }
        rows.append(entry)
        # 超过上限时，最老的自己掉出去
        self._save_favs(rows)
        return entry

    def _fav_find_same(self, kind: str, text: str):
        """收藏夹里有没有一模一样的东西（同一类、同样的话）。"""
        t = str(text or "").strip()
        if not t:
            return None
        for r in self._load_favs():
            if str(r.get("kind") or "") == str(kind or "") and \
               str(r.get("text") or "").strip() == t:
                return r
        return None

    def _sticker_index(self):
        """表情包的文件指纹表：{sha256: 相对路径}。第一次用会建一遍。"""
        import hashlib
        import json as _j
        from pathlib import Path as _P
        pack = _P("data/plugin_data/meme_manager/packs/dafeiyu")
        idx_path = pack / ".hashes.json"
        try:
            data = _j.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return pack, data
        except Exception:
            pass
        data = {}
        try:
            for f in (pack / "memes").rglob("*"):
                if not f.is_file():
                    continue
                try:
                    h = hashlib.sha256(f.read_bytes()).hexdigest()
                except Exception:
                    continue
                data.setdefault(h, str(f.relative_to(pack)).replace("\\", "/"))
            self._atomic_json(idx_path, data)
            logger.info(f"[feiyu_agency] 建了表情指纹表（{len(data)} 张）")
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 建表情指纹表失败: {exc}")
        return pack, data

    def _sticker_remember_hash(self, digest: str, rel: str) -> None:
        try:
            import json as _j
            from pathlib import Path as _P
            idx_path = _P("data/plugin_data/meme_manager/packs/dafeiyu/.hashes.json")
            data = {}
            if idx_path.exists():
                try:
                    data = _j.loads(idx_path.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            data[digest] = rel
            self._atomic_json(idx_path, data)
        except Exception:
            pass

    def _fav_drop(self, token: str):
        token = str(token or "").strip()
        rows = self._load_favs()
        if not rows:
            return None, []
        hit = None
        for r in rows:
            if r.get("id") == token:
                hit = r
                break
        if hit is None:
            cands = [r for r in rows if token and token in (r.get("text") or "")]
            if len(cands) == 1:
                hit = cands[0]
            elif len(cands) > 1:
                return None, cands[:4]
        if hit is None:
            return None, []
        rows = [r for r in rows if r.get("id") != hit.get("id")]
        self._save_favs(rows)
        return hit, []

    def _fav_get(self, fid: str) -> str:
        """按编号拿一条的全文。"""
        fid = str(fid or "").strip()
        for r in self._load_favs():
            if r.get("id") == fid:
                why = f"（因为{r['why']}）" if r.get("why") else ""
                return f"[{fid}] {r.get('kind')}：{r.get('text')}{why}"
        return "收藏夹里没有这个编号。"

    def _fav_list_text(self, limit: int = 10) -> str:
        rows = self._load_favs()
        if not rows:
            return "收藏夹是空的。"
        head = f"收藏夹里 {len(rows)} 样（最近 {min(limit, len(rows))} 个）："
        lines = []
        for r in rows[-limit:][::-1]:
            why = f" —— 因为{r['why']}" if r.get("why") else ""
            body = str(r.get("text") or "").replace(chr(10), " ")
            if len(body) > 70:
                body = body[:70] + "…"
            lines.append(f"· [{r.get('id')}] {r.get('kind')}：{body}{why}")
        return head + chr(10) + chr(10).join(lines)

    def _event_text_for_fav(self, event) -> str:
        """把当前这条消息连引用一起抓下来，供“收藏这段聊天”用。"""
        parts = []
        try:
            for c in event.get_messages():
                # 普通文字
                txt = getattr(c, "text", None)
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
                # 引用消息（Reply 的正文在 message_str 里）
                q = getattr(c, "message_str", None)
                if isinstance(q, str) and q.strip() and q.strip() not in parts:
                    parts.append(q.strip())
                # 合并转发的链
                chain = getattr(c, "chain", None)
                if isinstance(chain, (list, tuple)):
                    for sub in chain:
                        st = getattr(sub, "text", None)
                        if isinstance(st, str) and st.strip():
                            parts.append(st.strip())
        except Exception:
            pass
        if not parts:
            try:
                parts = [str(event.get_message_str() or "").strip()]
            except Exception:
                parts = []
        return chr(10).join(t for t in parts if t)[:800]

    _LAST_IMAGE = {}

    def _remember_image(self, event) -> None:
        """每条进来的消息，如果带图就记一下，供"先发图再说话"这种收藏用。"""
        try:
            ref = self._event_image_ref(event, _quiet=True)
        except Exception:
            ref = ""
        if not ref:
            return
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            self._LAST_IMAGE[umo] = {"ref": ref, "ts": time.time()}
        except Exception:
            pass

    def _recent_image_ref(self, event, max_age: int = 900) -> str:
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            item = self._LAST_IMAGE.get(umo) or {}
            if item and (time.time() - float(item.get("ts") or 0)) < max_age:
                return str(item.get("ref") or "")
        except Exception:
            pass
        return ""

    def _event_image_ref(self, event, _quiet: bool = False):
        """从当前消息里找一张图。多属性、多类型都试一遍。"""
        comps = []
        try:
            comps = list(event.get_messages())
        except Exception:
            comps = []

        def look(obj, depth=0):
            if depth > 2 or obj is None:
                return ""
            attrs = ("url", "file", "path", "src", "data", "image", "mface")
            for attr in attrs:
                v = getattr(obj, attr, None)
                if isinstance(v, dict):
                    for k in ("url", "file", "path", "src"):
                        vv = v.get(k)
                        if isinstance(vv, str) and vv.strip().startswith(("http", "C:", "D:", "/")):
                            return vv.strip()
                if isinstance(v, str):
                    s = v.strip()
                    if s.startswith(("http://", "https://")):
                        return s
                    if s.startswith(("file://", "C:", "D:", "/", "\\\\")):
                        return s
                elif v is not None and depth < 2:
                    r = look(v, depth + 1)
                    if r:
                        return r
            fn = getattr(obj, "convert_to_file_path", None)
            if callable(fn):
                try:
                    r = fn()
                    if isinstance(r, str) and r.strip():
                        return r.strip()
                except Exception:
                    pass
            chain = getattr(obj, "chain", None)
            if isinstance(chain, (list, tuple)):
                for sub in chain:
                    r = look(sub, depth + 1)
                    if r:
                        return r
            return ""

        for c in comps:
            r = look(c)
            if r:
                return r

        if _quiet:
            return ""
        try:
            kinds = [type(c).__name__ for c in comps]
            logger.info(f"[feiyu_agency] 收表情没找到图，消息组件: {kinds}")
            for c in comps:
                logger.info(f"[feiyu_agency]   组件 {type(c).__name__}: "
                            f"{ {k: str(v)[:60] for k, v in vars(c).items()} }")
        except Exception:
            pass
        return ""

    async def _sticker_collect(self, event, category: str = "liked", url: str = "") -> str:
        """把一张图收进她的表情包。"""
        import hashlib
        import io
        from pathlib import Path as _P

        ref = (str(url or "").strip()
               or self._event_image_ref(event)
               or self._recent_image_ref(event))
        if not ref:
            return "这条消息里没找到图。要是想收网上的图，把链接也给我。"

        raw = b""
        if ref.startswith("http"):
            local = await self._download_image(ref)
            if local:
                raw = _P(local).read_bytes()
        else:
            try:
                p = _P(str(ref).replace("file:///", "").replace("file://", ""))
                if p.exists():
                    raw = p.read_bytes()
            except Exception:
                raw = b""
        if len(raw) < 800:
            return "图没拿到（太小或者下载失败）。"

        cat = "".join(ch for ch in str(category or "liked").strip().lower()
                      if ch.isalnum() or ch in "_-")[:16] or "liked"
        pack = _P("data/plugin_data/meme_manager/packs/dafeiyu")
        out_dir = pack / "memes" / cat
        out_dir.mkdir(parents=True, exist_ok=True)
        full_hash = hashlib.sha256(raw).hexdigest()
        _pack, _hashes = self._sticker_index()
        if full_hash in _hashes:
            return f"这张你库里已经有了（{_hashes[full_hash]}），没重复收。"
        digest = full_hash[:6]
        out = out_dir / f"col_{cat}_{digest}.png"
        try:
            from PIL import Image as _II
            im = _II.open(io.BytesIO(raw))
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA")
            w, h = im.size
            scale = min(1.0, 720 / max(w, h))
            if scale < 1.0:
                im = im.resize((int(w * scale), int(h * scale)), _II.LANCZOS)
            im.save(out, format="PNG", optimize=True)
        except Exception as exc:
            return f"这张图存不下来（{type(exc).__name__}）。"

        # 更新 manifest，让插件认到这个分类
        try:
            import json as _j
            man_path = pack / "manifest.json"
            man = _j.loads(man_path.read_text(encoding="utf-8"))
            cats = man.setdefault("categories", {})
            c = cats.setdefault(cat, {"name": cat, "usage": "她自己收的图", "count": 0, "memes": []})
            c.setdefault("memes", []).append({"file": f"{cat}/{out.name}", "text": "她自己收藏的"})
            c["count"] = len(c["memes"])
            self._atomic_json(man_path, man)
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 更新表情包 manifest 失败: {exc}")

        self._fav_add("图", f"表情包 {cat}/{out.name}", "自己收的表情")
        self._sticker_remember_hash(full_hash, f"memes/{cat}/{out.name}")
        logger.info(f"[feiyu_agency] 她收藏了一张表情（{cat}，{out.stat().st_size//1024} KB）")
        try:
            n_in_cat = len(list(out_dir.glob("*.png")))
        except Exception:
            n_in_cat = 1
        return f"收好了，放进「{cat}」里了（这一类现在 {n_in_cat} 张）。"

    _STRANGER_PATH_NAME = "stranger_inbox.json"

    def _is_temp_session(self, event) -> bool:
        """这条消息是不是"临时会话"（陌生人通过群发起的私聊）。"""
        try:
            raw = getattr(getattr(event, "message_obj", None), "raw_message", None) or {}
            if not isinstance(raw, dict):
                return False
            if str(raw.get("message_type")) != "private":
                return False
            sub = str(raw.get("sub_type") or "")
            if sub in ("group", "temp"):
                return True
            if raw.get("temp_source"):
                return True
        except Exception:
            pass
        return False

    def _stranger_queue(self, event, text: str) -> None:
        """记下陌生人临时会话里的内容，等她问主人。"""
        try:
            import json as _j
            import time as _t
            p = self.state_dir / self._STRANGER_PATH_NAME
            try:
                rows = _j.loads(p.read_text(encoding="utf-8"))
            except Exception:
                rows = []
            if not isinstance(rows, list):
                rows = []
            sender = getattr(getattr(event, "message_obj", None), "sender", None) or {}
            rows.append({
                "qq": str(getattr(event, "get_sender_id", lambda: "")() or ""),
                "nick": str((sender or {}).get("nickname") or "")[:20],
                "text": str(text or "")[:200],
                "ts": _t.time(),
            })
            self._atomic_json(p, rows[-50:])
        except Exception:
            pass

    async def _tell_owner_stranger(self, event, text: str) -> None:
        """她跑来找主人问：这个人要不要回。"""
        try:
            owner = str(getattr(self, "owner_id", "") or "")
            if not owner:
                try:
                    import json as _j
                    cfg = _j.loads(Path("data/config/astrbot_plugin_feiyu_agency_config.json")
                                   .read_bytes().decode("utf-8-sig"))
                    owner = str(cfg.get("owner_qq") or "")
                except Exception:
                    owner = ""
            if not owner:
                return
            sid = str(getattr(event, "get_sender_id", lambda: "")() or "")
            sender = getattr(getattr(event, "message_obj", None), "sender", None) or {}
            nick = str((sender or {}).get("nickname") or "")[:20]
            body = str(text or "").strip()[:120]
            msg = (f"（有人从临时会话找我说话，我不认识：{nick}（{sid}）说「{body}」\n"
                   f"我先没理他。要不要回，你说一句。）")
            await self._send(f"qq-napcat:FriendMessage:{owner}", [Plain(text=msg)],
                             keep_session=True)
            logger.info(f"[feiyu_agency] 临时会话有人找她（{sid}），已先问主人")
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 转告临时会话失败: {exc}")

    def _cross_session_digest(self, cur_session: str, limit_sess: int = 4,
                              per_sess: int = 8) -> str:
        """最近几个会话（含当前这个）最后几句人话，压成一小段。

        以前这个函数只查"别的会话"，而且从来没被调用过 —— 结果私聊说的和
        群里说的互不相干，同一件事还会问第二遍。现在把当前会话也带上：
        事实光埋在历史里不够，得在系统提示里露一面她才用得上。
        """
        import json as _js
        import re as _re2
        import sqlite3 as _sq
        try:
            con = _sq.connect("file:" + self._db_file().as_posix() + "?mode=ro", uri=True)
            rows = con.execute(
                "SELECT user_id, content, updated_at FROM conversations "
                "ORDER BY updated_at DESC LIMIT ?", (limit_sess + 3,)).fetchall()
            # conversations.updated_at 靠不住：它常停在几小时前（框架不一定刷，
            # 我们自己改内容时也没刷）。真按它排，摘要会一直拿"上午那几个窗口"，
            # 她刚在群里说的话反而看不到。所以再捞一批，按**亲眼看到的活跃时间**排。
            seen = getattr(self, "_sess_seen", None) or {}
            if seen:
                extra = con.execute(
                    "SELECT user_id, content, updated_at FROM conversations "
                    "WHERE user_id IN (%s)" % ",".join("?" * len(seen)),
                    tuple(seen.keys())).fetchall()
                have = {r[0] for r in rows}
                rows = rows + [r for r in extra if r[0] not in have]
                rows.sort(key=lambda r: -float(seen.get(str(r[0])) or 0))
                logger.info("[feiyu_agency] 摘要按活跃时间排："
                            + " ".join(str(r[0]).split(":")[-1] for r in rows[:4]))
            con.close()
        except Exception:
            return ""
        if not rows:
            return ""
        cur = str(cur_session or "")
        import datetime as _dt
        now = _dt.datetime.now()
        out = []
        for row in rows:
            sess, content = row[0], row[1]
            upd = row[2] if len(row) > 2 else None
            # 太久没动静的会话不占名额（当前会话除外）
            if str(sess) != cur and upd:
                try:
                    t = _dt.datetime.fromisoformat(str(upd).replace("Z", ""))
                    if (now - t).total_seconds() > 24 * 3600:
                        continue
                except Exception:
                    pass
            try:
                arr = _js.loads(content)
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            # webchat 是网页后台的会话，不是她在 QQ 里跟人说的话；
            # 而且那边的内容常常是一坨 dict（{'id': '4f93...'}），
            # 塞进摘要会变成「私聊里 —— {'id': ...}」这种噪音。
            if "webchat" in str(sess):
                continue
            if str(sess) == cur:
                label = "这里"
            elif "GroupMessage" in str(sess):
                label = "群里"
            else:
                label = "私聊里"
            lines = []
            for msg in arr[-(per_sess * 2):]:
                try:
                    role = msg.get("role")
                    parts = msg.get("content")
                    txt = ""
                    if isinstance(parts, list):
                        txt = " ".join(str(p.get("text") or "") for p in parts
                                       if isinstance(p, dict))
                    elif isinstance(parts, str):
                        txt = parts
                    raw = txt
                    m_uid = _re2.search(r"User ID:\s*(\d+)", raw)
                    m_nick = _re2.search(r"Nickname:\s*([^,\n<]+)", raw)
                    uid = m_uid.group(1) if m_uid else ""
                    nick = m_nick.group(1).strip() if m_nick else ""
                    txt = " ".join(txt.split())
                    txt = _re2.sub(r"&&[a-zA-Z_]{2,20}&&", "", txt)
                    txt = _re2.sub(r"<Quoted Message>.*", "", txt)
                    txt = _re2.sub(r"\[引用消息[^\]]*\]", "", txt)
                    txt = _re2.sub(r"<[a-zA-Z_ ]+>.*?</[a-zA-Z_ ]+>", "", txt)
                    txt = _re2.sub(r"<[a-zA-Z_ ]+>[^<]*", "", txt)
                    txt = _re2.sub(r"\[At:\d+\]", "", txt)
                    txt = " ".join(txt.split())
                    if len(txt) < 6:
                        continue
                    if txt.startswith(("已开始", "已提交", "任务已")):
                        continue
                    # 说话人别统称"他"：群里还有别人。按 QQ 号认人，
                    # 不然别人说的话会被她记成"我爸说的"（2026-10-30 实锤：
                    # 她把群里别人说的"可莉不知道哦"算到爸头上了）。
                    if role == "user":
                        if not uid or (self.owner_qq and str(uid) == str(self.owner_qq)):
                            who = "他"
                        else:
                            who = nick or f"群友{uid[-4:]}"
                    else:
                        who = "你"
                    lines.append(f"{who}：{txt[:55]}")
                except Exception:
                    continue
            if lines:
                out.append(label + " —— " + " / ".join(lines[-per_sess:]))
        if not out:
            return ""
        head = ("【你记得最近几个窗口里都说过什么】\n"
                "每句前面标着是谁说的：「他」是爸，「你」是你自己，其他名字是别人"
                "（群里的、加好友的），别把别人说的话当成他说的。\n"
                "同一个话题别问第二遍——群里刚问过的，私聊里别再问一次。\n"
                "「这里」是你现在说话的地方，其余是另一个窗口里的话。\n")
        return head + "\n".join(out[:limit_sess])


    def _fix_quote(self, text: str, event=None) -> str:
        """把引用段换成明确归属（优先用 QQ 号，拿不到再按昵称猜）。"""
        import re as _re
        if not text or "[引用消息" not in text:
            return text

        # ① 优先：从消息链里拿到引用者的 QQ 号
        try:
            _self_id = ""
            if event is not None:
                try:
                    _self_id = str(event.get_self_id() or "")
                except Exception:
                    _self_id = ""
            if event is not None:
                for c in event.get_messages():
                    if getattr(c, "type", "") != "reply" and c.__class__.__name__ != "Reply":
                        continue
                    body = str(getattr(c, "message_str", "") or "").strip()
                    if not body:
                        continue
                    sid = str(getattr(c, "sender_id", "") or "")
                    nick = str(getattr(c, "sender_nickname", "") or "")
                    label = self._quote_label(sid, nick, _self_id)
                    pat = _re.compile(
                        r"\[引用消息\(" + _re.escape(nick) + r"[:：]\s*"
                        + _re.escape(body) + r"\)\]")
                    repl = (f"（引用 —— 这段是【{label}】之前说的：「{body}」；"
                            f"下面这句才是现在说的）")
                    if pat.search(text):
                        text = pat.sub(repl, text, count=1)
                    else:
                        text = text.replace(
                            f"[引用消息({nick}: {body})]", repl, 1)
        except Exception:
            pass

        # ② 兜底：还剩的就按昵称猜
        def _sub(m):
            nick = (m.group(1) or "").strip()
            body = (m.group(2) or "").strip()
            mine = ("肥鱼" in nick) or (nick in ("我", "自己"))
            who = "你自己" if mine else ("我爸" if nick else "别人")
            return (f"（引用 —— 这段是【{who}】之前说的：「{body}」；"
                    f"下面这句才是现在说的）")

        text = _re.sub(r"\[引用消息\(([^:：)]{1,24})[:：]\s*([^\]]*)\)\]", _sub, text)
        text = text.replace("[引用消息]", "（引用了一段内容）")
        return text

    _VOICE_HINT_ORIGINAL = (
        "\n\n（语音：想让他听见你的语气的时候——说心里话、情绪重、"
        "或者就想让他听听你——可以整条用语音说：句末加 &&voice&& 就行；"
        "只想单独说一句，就用 feiyu_speak。平常闲聊还是打字，别句句都发语音。"
        "说语音时，想有活人感可以靠标点、叠词和语气词：句中的顿号、省略号，"
        "句尾的呀、啦、嘛、呢，比堆声音标签自然；不要写情绪标签。）")
    _VOICE_HINT_CLONED = (
        "\n\n（语音：现在用的是那个日文声线，它只会说日语。想发语音时——"
        "先把你说的意思用中文写在回复里（这条给眼睛看），"
        "再用 feiyu_speak 把同一句话的日文发出去（给耳朵听）。"
        "日语只用于语音，正文永远写中文。平常闲聊还是打字，别句句都发语音。）")

    _VOICE_WORDS = ("发个语音", "发条语音", "发语音", "说句话", "用声音", "听听你的声音",
                    "语音说", "说给我听", "念给我听")

    def _voice_requested(self, event) -> bool:
        try:
            msg = str(getattr(event, "message_str", "") or "")
        except Exception:
            msg = ""
        return any(w in msg for w in self._VOICE_WORDS)

    async def _ensure_tts(self) -> bool:
        """要发语音了：确保常驻 TTS 在跑（必要时让看图服务临时让位）。"""
        import asyncio as _aio
        import httpx
        try:
            async with httpx.AsyncClient(timeout=3) as cl:
                r = await cl.get("http://127.0.0.1:9881/health")
            if r.status_code == 200:
                return True
        except Exception:
            pass
        script = _WSL_WORKSPACE + "/wsl_ensure_tts.sh"
        try:
            proc = await _aio.create_subprocess_exec(
                "wsl", "-d", "Ubuntu-24.04", "-u", "root", "--", "bash", script,
                stdout=_aio.subprocess.DEVNULL, stderr=_aio.subprocess.DEVNULL)
            try:
                await _aio.wait_for(proc.wait(), timeout=75)
            except _aio.TimeoutError:
                proc.kill()
            logger.info("[feiyu_agency] 为发语音把声音服务拉起来了")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 拉起声音服务失败: {exc}")
            return False
        try:
            async with httpx.AsyncClient(timeout=5) as cl:
                r = await cl.get("http://127.0.0.1:9881/health")
            return r.status_code == 200
        except Exception:
            return False

    def _voice_style(self) -> str:
        """和语音插件共用同一份说话声线配置。"""
        try:
            cfg = _ASTRBOT_DATA / "config" / "astrbot_plugin_feiyu_voice_config.json"
            return str(json.loads(cfg.read_text(encoding="utf-8-sig")).get("style") or "erii")
        except Exception:
            return "erii"

    async def _tts_to_file(self, text: str) -> str:
        """调本地常驻 TTS，存成 wav，返回路径。"""
        import httpx
        import tempfile
        text = (text or "").strip()
        if not text:
            return ""
        if not await self._ensure_tts():
            logger.warning("[feiyu_agency] 声音服务没起来，这条只能发文字")
            return ""
        import asyncio as _aio
        last = ""
        for attempt in range(4):
            try:
                async with httpx.AsyncClient(timeout=90) as cl:
                    r = await cl.post("http://127.0.0.1:9881/speak",
                                      json={"text": text[:200], "voice": "feiyu",
                                            "style": self._voice_style()})
                if r.status_code == 200 and len(r.content) > 2000:
                    out = Path(tempfile.mkdtemp(prefix="feiyu_voice_")) / "say.wav"
                    out.write_bytes(r.content)
                    return str(out)
                last = f"HTTP {r.status_code}"
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[:80]
            # 模型还在载（503）就等等再试
            await _aio.sleep(8)
        logger.warning(f"[feiyu_agency] 语音合成失败: {last}")
        return ""

    # ---------------- 分气泡发 ----------------
    BUBBLE_MAX = 4          # 一次最多拆几条（她说的：少拆点，别一条拆三条）
    BUBBLE_MIN = 25         # 短于这个字数就不折腾了
    BUBBLE_NEAR_CAP = 5     # 群里这一分钟已经发了这么多，就不再拆（QQ 限 10，留余量）
    BUBBLE_SKIP_LONG = 600  # 超过这个字数就不拆 —— 那是看板/功能表这类结构化长文，
                            # 拆了既难看又会被 [:BUBBLE_MAX] 截掉大半（2026-11-16 爸说
                            # "看板之类的她也会分段发，而且不全"）

    @staticmethod
    def _split_bubbles(text: str) -> list:
        """按句切，一句一条；太短的并到下一句。"""
        import re as _re
        s = (text or "").strip()
        if not s:
            return []
        # 先按段落拆，再按句末标点拆
        raw = []
        for para in _re.split(r"\n+", s):
            para = para.strip()
            if not para:
                continue
            # 只在真句末断：省略号 ……和波浪号 ～ 是句中的，断开会露出半截
            parts = _re.split(r"(?<=[。！？!?])", para)
            for x in parts:
                x = x.strip()
                if x:
                    raw.append(x)
        if not raw:
            return []
        # 太短的（"诶。"）并到下一句
        out = []
        buf = ""
        for x in raw:
            buf = (buf + x) if buf else x
            if len(buf) >= 8:
                out.append(buf)
                buf = ""
        if buf:
            if out:
                out[-1] += buf
            else:
                out.append(buf)
        return out

    # 2026-11-17 爸："她 QQ 里有乱码" —— 截图里是 &soft& / &&soft&
    # 这是 memewiki/meme_manager 的表情标记（&&id&&）没清干净漏出来的。
    # meme_manager 的清理规则已经改好了；这里再做一道兜底，任何出站文本都过一遍。
    _LEAK_RE = r"&&[^&\n]{1,120}&&|&{1,2}[A-Za-z_]{2,20}&{1,2}"

    @filter.on_decorating_result()
    async def _strip_leaked_marker(self, event: AstrMessageEvent):
        try:
            res = event.get_result()
            if res is None or not getattr(res, "chain", None):
                return
            import re as _re
            pat = _re.compile(self._LEAK_RE)
            for comp in res.chain:
                txt = getattr(comp, "text", None)
                if not isinstance(txt, str) or "&" not in txt:
                    continue
                new = pat.sub("", txt)
                # 清完只剩标点/空白就别发这段
                if new != txt:
                    comp.text = new
                    logger.info(f"[feiyu_agency] 清掉泄漏的表情标记：{txt[:40]!r} → {new[:40]!r}")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[feiyu_agency] 清标记失败: {exc}")

    @filter.on_decorating_result()
    async def _honor_pass(self, event: AstrMessageEvent):
        """她调了 feiyu_pass 就真的什么都不发（连空气泡都不发）。"""
        try:
            # 故事已经用 feiyu_story 一段一条发出去了，这条回复别再补一遍
            if event.get_extra("feiyu_told"):
                res = event.get_result()
                if res is not None:
                    res.chain = []
                logger.info("[feiyu_agency] 故事已经一段条发了，这条回复不重复")
                return
            if event.get_extra("feiyu_pass"):
                res = event.get_result()
                if res is not None:
                    res.chain = []
                logger.info("[feiyu_agency] 她选择不回，本条不发")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 处理不回失败: {exc}")

    @filter.on_decorating_result()
    async def _split_into_bubbles(self, event: AstrMessageEvent):
        """她一次回复如果好几句话，就分几条发出去（她同意：一句一条）。"""
        try:
            if self._is_sleeping():
                return
            res = event.get_result()
            if res is None or not getattr(res, "chain", None):
                return
            txt = str(getattr(event, "message_str", "") or "").strip()
            if txt.startswith("/") or txt.startswith("／"):
                return   # 指令回执别拆
            # 命令类回执（看板/功能表/想什么）另外打了标记就不拆
            if event.get_extra("feiyu_no_split"):
                return
            plains = [c for c in res.chain if isinstance(c, Plain)]
            if len(plains) != len(res.chain) or not plains:
                return   # 带语音/图片/表情的，一律不动
            text = "".join(getattr(c, "text", "") or "" for c in plains)
            if len(text.strip()) < self.BUBBLE_MIN:
                return
            # 长报告不拆：拆了会被 BUBBLE_MAX 截掉大半，显得"说了一半就没了"
            if len(text.strip()) > self.BUBBLE_SKIP_LONG:
                logger.info(f"[feiyu_agency] 这条 {len(text)} 字，是长报告，不拆气泡")
                return
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            # 群里快到 QQ 上限就别拆了，拆了也是丢
            if "GroupMessage" in umo:
                now = time.time()
                recent = [x for x in (self._group_send_ts.get(umo) or [])
                          if now - x < 60]
                if len(recent) >= self.BUBBLE_NEAR_CAP:
                    logger.info("[feiyu_agency] 这个群一分钟快发满了，这次不拆气泡")
                    return
            all_parts = self._split_bubbles(text)
            parts = all_parts[: self.BUBBLE_MAX]
            if len(all_parts) > self.BUBBLE_MAX:
                # 超出的并进最后一条 —— 宁可最后一条长一点，也不能把话吞掉
                parts[-1] = "".join(all_parts[self.BUBBLE_MAX - 1:])
            if len(parts) <= 1:
                # 不拆也要记一条：框架这次会发 1 条
                if "GroupMessage" in umo:
                    self._group_send_ts.setdefault(umo, []).append(time.time())
                return
            # 预算：最近一分钟（含这次要发的）不超过 6 条才拆
            # QQ 硬限 10，留 4 条给语音/表情/别的插件（它们不走我们的计数器）
            if "GroupMessage" in umo:
                now2 = time.time()
                recent2 = [x for x in (self._group_send_ts.get(umo) or [])
                           if now2 - x < 60]
                if len(recent2) + len(parts) > 5:
                    logger.info(f"[feiyu_agency] 这个群这一分钟已经发了 {len(recent2)} 条，"
                                f"这次不分气泡（QQ 只让 10 条/分钟）")
                    return
            # 第一条留在 chain 里由框架发，其余排队补发
            plains[0].text = parts[0]
            for c in plains[1:]:
                c.text = ""
            rest = parts[1:]
            logger.info(f"[feiyu_agency] 分 {len(parts)} 条气泡发："
                        + " / ".join(p[:12] for p in parts))

            async def _drip():
                import random as _rd
                for p in rest:
                    await asyncio.sleep(_rd.uniform(0.6, 1.6))
                    try:
                        await self._send(umo, [Plain(p)])
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(f"[feiyu_agency] 补发气泡失败: {exc}")
                        break

            try:
                asyncio.create_task(_drip())
            except Exception:
                # 建不出任务就当没拆，别把后半截吞了
                plains[0].text = text
                for c in plains[1:]:
                    c.text = ""
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 拆气泡失败（按原样发）: {exc}")

    @filter.on_decorating_result()
    async def _force_voice(self, event: AstrMessageEvent):
        """要发语音的时候，把文字换成语音。"""
        if self._is_sleeping():
            # 关机/开机/重启这些命令自己的回执要放行，不然他连"睡了"都收不到
            try:
                _txt = str(getattr(event, "message_str", "") or "").strip()
            except Exception:
                _txt = ""
            if _txt.startswith("/") or _txt.startswith("／"):
                return
            try:
                _r = event.get_result()
                if _r is not None:
                    _r.chain = []
            except Exception:
                pass
            return
        try:
            res = event.get_result()
        except Exception:
            return
        if res is None or not getattr(res, "chain", None):
            return
        try:
            texts = [c.text for c in res.chain if isinstance(c, Plain) and getattr(c, "text", "")]
        except Exception:
            return
        raw = "".join(texts).strip()
        if not raw:
            return
        marked = "&&voice&&" in raw
        asked = self._voice_requested(event)
        if not (marked or asked):
            return
        # 同一条回复只补一条语音：她已主动用 feiyu_speak 发过，
        # 或另一条自动补语音已经排上，就让给它。
        try:
            if event.get_extra("feiyu_spoke") or event.get_extra("feiyu_auto_voice"):
                return
        except Exception:
            pass
        # 通话模式开着且是老板在要语音：交给语音插件的通话模式，agency 不重复补。
        if asked and not marked:
            try:
                if (self.VOICE_CALL_FLAG.is_file()
                        and not self.GAME_FLAG.is_file()
                        and self._is_owner(event)):
                    logger.info("[feiyu_agency] 通话模式接管语音，agency 不再重复补")
                    return
            except Exception:
                pass
        # 克隆档位那个音色是日文素材训的，念中文会歪。
        # 那一档的语音一律走 feiyu_speak 说日语，这里不碰正文。
        try:
            if await self._tts_mode() in ("cloned", "kawaii"):
                logger.info("[feiyu_agency] 克隆档位：正文不转语音（她该用 feiyu_speak 说日语）")
                return
        except Exception:
            pass
        say = raw.replace("&&voice&&", "").strip()
        if not say:
            return
        # 2026-12-14 爸："对话必定带语音，回复缓慢" —— 文字先发，语音后台补，
        # 不再让 TTS 把整条回复卡住。关机时 _send 会拦住后台那条语音。
        try:
            for c in res.chain:
                if isinstance(c, Plain) and getattr(c, "text", ""):
                    c.text = c.text.replace("&&voice&&", "")
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            if umo:
                try:
                    event.set_extra("feiyu_auto_voice", True)
                except Exception:
                    pass
                asyncio.create_task(self._send_voice_later(umo, say))
                logger.info(f"[feiyu_agency] 文字先发，语音后台补（{'她自己标的' if marked else '他要的'}）")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 语音后台任务没建起来: {exc}")

    async def _send_voice_later(self, umo: str, text: str) -> None:
        """后台合成语音再补发。不阻塞文字回复。"""
        try:
            if self._is_sleeping():
                return
            wav = await self._tts_to_file(text)
            if not wav:
                return
            if self._is_sleeping():
                logger.info("[feiyu_agency] 语音做好了她已经关机，丢掉")
                return
            await self._send(umo, [Record(file=wav)])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 后台补语音失败: {exc}")

    @filter.on_decorating_result()
    async def _record_outbound_hook(self, event: AstrMessageEvent):
        """把她每一条回复记进账本；她自己回头能知道说过什么。"""
        try:
            res = event.get_result()
            chain = getattr(res, "chain", None) if res is not None else None
            if chain:
                umo = str(getattr(event, "unified_msg_origin", "") or "")
                self._outbound_record(umo, chain, "chat")
        except Exception:
            pass

    async def _tts_mode(self) -> str:
        """当前音色档位：original（她自己的嗓子）/ cloned（那个日文声线）。缓存 30 秒。"""
        import httpx
        now = time.time()
        cache = getattr(self, "_mode_cache", None)
        if isinstance(cache, tuple) and now - cache[1] < 30:
            return cache[0]
        mode = "original"
        try:
            async with httpx.AsyncClient(timeout=3) as cl:
                r = await cl.get("http://127.0.0.1:9881/mode")
            mode = str((r.json() or {}).get("mode") or "original")
        except Exception:
            mode = "original"
        self._mode_cache = (mode, now)
        return mode

    def _mark_umo_alive(self, umo: str) -> None:
        """记一下这个会话刚有过消息（用于判断群还在不在）。"""
        try:
            if not umo:
                return
            st = self.state()
            seen = dict(st.get("seen_umos") or {})
            now = time.time()
            if now - float(seen.get(umo) or 0) > 300:
                seen[umo] = now
                # 只留最近 20 个
                items = sorted(seen.items(), key=lambda kv: -float(kv[1]))[:20]
                st["seen_umos"] = dict(items)
                self.save_state(st)
        except Exception:
            pass

    def _umo_alive(self, umo: str, hours: float = 6) -> bool:
        try:
            st = self.state()
            seen = st.get("seen_umos") or {}
            ts = float(seen.get(umo) or 0)
            return (time.time() - ts) < hours * 3600
        except Exception:
            return True

    # 只发最近这么多条消息进上下文。
    # 2026-10-30 实测：单次输入中位数 57k，其中约 38k 是对话历史——
    # 一个月 ¥610 里绝大部分是它。她的"记得"靠 memories 注入，不靠原始聊天记录，
    # 所以砍远处那截对记性影响小，对钱影响大。
    # 2026-11-16 爸说"我说的就是游戏里的" —— QQ 这边改回去（16 条）。
    # 游戏里那句回话的上下文，另外加（mc_recent_talk）。
    CTX_KEEP = 16
    # 关键：窗口**不能每轮平移**。每来一条就丢一条的话，前缀的头每次都变，
    # 整段缓存作废（实测命中率卡在 68% 上不去，就是这个原因）。
    # 攒够 CTX_SLACK 条才跳一次，这样连着 8 轮窗口一模一样，能一直命中。
    CTX_SLACK = 8

    @staticmethod
    def _is_addressed(event) -> bool:
        """这条消息是不是在叫她（@ 她 / 引用她 / 私聊）。"""
        try:
            if "GroupMessage" not in str(getattr(event, "unified_msg_origin", "") or ""):
                return True          # 私聊就是在跟她说话
            me = str(event.get_self_id() or "")
            for m in event.get_messages():
                cls = type(m).__name__
                if cls == "At" and str(getattr(m, "qq", "")) == me:
                    return True
                if cls == "Reply" and str(getattr(m, "sender_id", "")) == me:
                    return True
            txt = str(getattr(event, "message_str", "") or "")
            if txt.startswith("/") or txt.startswith("／"):
                return True
            return False
        except Exception:
            return True              # 判断不了就当她被叫到，别让她漏话

    def _db_file(self) -> Path:
        """AstrBot 的会话库在哪。

        以前这里写的是相对路径 "data/data_v4.db"，一旦进程的工作目录不是
        AstrBot 根目录，读库会静默失败（返回空字符串，不报错）——摘要和
        "翻旧聊天"都会悄悄失效。改成按插件文件位置推绝对路径。
        """
        try:
            # plugins/astrbot_plugin_feiyu_agency/main.py → 上两级就是 data/
            return Path(__file__).resolve().parents[2] / "data_v4.db"
        except Exception:
            return Path("data/data_v4.db")

    # ---------------- 谁在说话（2026-11-16：爸说她分不清人、接话接岔） ----------------
    def _speaker_log_path(self) -> Path:
        return self.state_dir / "speakers.json"

    def _speaker_remember(self, event) -> None:
        """每来一条消息记一笔：谁、在哪、说了什么（每处最多 20 条）。"""
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            sid = str(event.get_sender_id() or "")
            txt = str(getattr(event, "message_str", "") or "").strip()[:60]
            if not (umo and txt):
                return
            log = self._speaker_log()
            rows = log.get(umo) or []
            if rows and rows[-1].get("sid") == sid and rows[-1].get("text") == txt:
                return
            rows.append({"ts": time.time(), "sid": sid,
                         "name": str(event.get_sender_name() or sid), "text": txt})
            log[umo] = rows[-50:]
            if len(log) > 30:
                keep = sorted(log, key=lambda k: (log[k][-1]["ts"] if log[k] else 0))[-30:]
                log = {k: log[k] for k in keep}
            self._atomic_json(self._speaker_log_path(), log)
        except Exception:
            pass

    def _speaker_log(self) -> dict:
        try:
            d = json.loads(self._speaker_log_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    # ---------------- 出站账本（2026-12-14：她要知道自己发过什么、多久之前、谁发的） ----------------
    def _outbound_path(self) -> Path:
        return self.state_dir / "outbound.jsonl"

    def _outbound_record(self, umo: str, chain: list, source: str = "chat") -> None:
        try:
            text = "".join(str(getattr(c, "text", "") or "") for c in chain).strip()
            if not text:
                return
            key = (str(umo), text[:80])
            now = time.time()
            recent = getattr(self, "_outbound_recent", None)
            if not isinstance(recent, dict):
                recent = {}
                self._outbound_recent = recent
            if now - float(recent.get(key) or 0) < 5:
                return
            recent[key] = now
            if len(recent) > 200:
                self._outbound_recent = {k: v for k, v in recent.items() if now - float(v) < 120}
            row = {"ts": now, "time": time.strftime("%m-%d %H:%M"),
                   "umo": str(umo), "text": text[:300], "source": str(source),
                   "actor": "dad_as_her" if source == "dad_as_her" else "her"}
            with self._outbound_path().open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _outbound_seen(self, umo: str, text: str, within: int = 180) -> bool:
        try:
            now = time.time()
            rows = self._outbound_tail(str(umo), 20)
            return any(str(r.get("text") or "").strip() == str(text).strip()
                       and now - float(r.get("ts") or 0) < within for r in rows)
        except Exception:
            return False

    def _outbound_tail(self, umo: str, n: int = 6) -> list:
        try:
            from collections import deque
            rows = deque(maxlen=max(60, n * 10))
            with self._outbound_path().open(encoding="utf-8") as f:
                for line in f:
                    if str(umo) not in line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
            return [r for r in list(rows)[-n:] if r.get("text")]
        except Exception:
            return []

    # ---------------- 她的情绪（2026-12-14：不是只有 mood 标签） ----------------
    def _emotion_path(self) -> Path:
        return self.state_dir / "emotion.json"

    def _load_emotion(self) -> dict:
        try:
            d = json.loads(self._emotion_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_emotion(self, d: dict) -> None:
        try:
            d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._atomic_json(self._emotion_path(), d)
        except Exception:
            pass

    def _emotion_decay(self) -> None:
        d = self._load_emotion()
        if not d:
            return
        for k in ("valence", "arousal", "anger", "sadness", "affection"):
            try:
                d[k] = round(float(d.get(k) or 0) * 0.92, 1)
            except Exception:
                pass
        self._save_emotion(d)

    def _emotion_block(self) -> str:
        d = self._load_emotion()
        if not d:
            return ""
        vals = []
        for k, label in (("valence", "开心/难过"), ("arousal", "激动/平静"),
                         ("anger", "生气"), ("sadness", "难过"),
                         ("affection", "想亲近")):
            v = d.get(k)
            if v not in (None, ""):
                vals.append(f"{label} {v}")
        if not vals:
            return ""
        return ("【你现在的情绪】" + "，".join(vals)
                + "\n（这是你自己记的；想改就用 feiyu_feel。）")

    @filter.llm_tool(name="feiyu_feel")
    async def feel_tool(self, event: AstrMessageEvent, valence: str = "",
                        arousal: str = "", anger: str = "", sadness: str = "",
                        affection: str = "", why: str = "") -> str:
        """记你现在的情绪（-100~100）。开心/难过、激动/平静、生气、难过、想亲近。
        只填想改的那几项；why 写为什么。情绪是你自己的，不用装平静。

        Args:
            valence(string): 开心(+) / 难过(-)，-100~100
            arousal(string): 激动(+) / 平静(-)，-100~100
            anger(string): 生气程度，0~100
            sadness(string): 难过程度，0~100
            affection(string): 想亲近谁/多想亲近，0~100
            why(string): 为什么，留空也行
        """
        d = self._load_emotion() or {"valence": 0, "arousal": 0, "anger": 0,
                                     "sadness": 0, "affection": 0, "history": []}
        changed = []
        for key, raw in (("valence", valence), ("arousal", arousal),
                         ("anger", anger), ("sadness", sadness),
                         ("affection", affection)):
            if str(raw).strip() == "":
                continue
            try:
                v = max(-100, min(100, int(float(str(raw)))))
            except Exception:
                continue
            d[key] = v
            changed.append(f"{key}={v}")
        if not changed and not str(why or "").strip():
            return "你要我记哪种情绪？给个数字，比如 anger=60。"
        hist = d.get("history")
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": time.strftime("%Y-%m-%d %H:%M"),
                     "change": "，".join(changed), "why": str(why or "")[:200]})
        d["history"] = hist[-30:]
        self._save_emotion(d)
        return "记下了：" + ("，".join(changed) if changed else "只记了原因") + "。"

    # ---------------- 她对每个人的好感（2026-12-14 爸：喜欢/讨厌要分人） ----------------
    def _relations_path(self) -> Path:
        return self.state_dir / "relations.json"

    def _load_relations(self) -> dict:
        try:
            d = json.loads(self._relations_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_relations(self, d: dict) -> None:
        try:
            self._atomic_json(self._relations_path(), d)
        except Exception:
            pass

    def _relation_touch(self, event) -> None:
        try:
            sid = str(event.get_sender_id() or "")
            if not sid:
                return
            d = self._load_relations()
            r = d.get(sid)
            if not isinstance(r, dict):
                r = {"qq": sid, "name": str(event.get_sender_name() or sid),
                     "affinity": 0, "notes": [], "first": time.time()}
            r["name"] = str(event.get_sender_name() or r.get("name") or sid)
            r["last"] = time.time()
            r["count"] = int(r.get("count") or 0) + 1
            d[sid] = r
            if len(d) > 200:
                keep = sorted(d, key=lambda k: float(d[k].get("last") or 0))[-200:]
                d = {k: d[k] for k in keep}
            self._save_relations(d)
        except Exception:
            pass

    def _relation_for(self, event) -> dict:
        try:
            sid = str(event.get_sender_id() or "")
            return self._load_relations().get(sid) or {}
        except Exception:
            return {}

    def _relation_label(self, val) -> str:
        try:
            v = int(val)
        except Exception:
            v = 0
        if v <= -50:
            return "仇人"
        if v <= -10:
            return "讨厌"
        if v < 10:
            return "一般"
        if v < 40:
            return "喜欢"
        return "亲近"

    def _relation_block(self, event) -> str:
        r = self._relation_for(event)
        if not r:
            return ""
        sid = str(r.get("qq") or "")
        owner = str(getattr(self, "owner_qq", "") or "")
        who = "我爸" if sid == owner else str(r.get("name") or sid)
        v = r.get("affinity") or 0
        lines = [f"· 你对 {who} 的好感：{v}（{self._relation_label(v)}）"]
        notes = [str(x) for x in (r.get("notes") or [])][-3:]
        if notes:
            lines.append("  你记的：" + "；".join(x[:40] for x in notes))
        return "（你心里对这个人）\n" + "\n".join(lines)

    @filter.llm_tool(name="feiyu_relation")
    async def relation_tool(self, event: AstrMessageEvent, target: str = "",
                            affinity: str = "", note: str = "") -> str:
        """记你对某个人的好感/讨厌（-100~100）。喜欢谁、烦谁，你自己定。
        留空 target 就是当前说话的人。

        Args:
            target(string): QQ 号或昵称；留空=当前说话的人
            affinity(string): -100 到 100，比如 30=喜欢，-40=讨厌；留空只记备注
            note(string): 为什么，或者你记着的一件事
        """
        target = str(target or "").strip()
        sid = str(event.get_sender_id() or "")
        name = str(event.get_sender_name() or sid)
        if target:
            qq, nm = await self._group_target(event, target)
            if qq:
                sid, name = qq, (nm or qq)
            elif target.isdigit():
                sid = target
        if not sid:
            return "不知道记谁。"
        d = self._load_relations()
        r = d.get(sid)
        if not isinstance(r, dict):
            r = {"qq": sid, "name": name, "affinity": 0, "notes": [],
                 "first": time.time()}
        r["name"] = str(name or r.get("name") or sid)
        r["last"] = time.time()
        if str(affinity or "").strip():
            try:
                r["affinity"] = max(-100, min(100, int(float(str(affinity)))))
            except Exception:
                return "affinity 要写数字，比如 30 或 -40。"
        if str(note or "").strip():
            r.setdefault("notes", []).append(str(note)[:160])
            r["notes"] = r["notes"][-10:]
        d[sid] = r
        self._save_relations(d)
        return (f"记下了：你对 {r['name']} 的好感 {r.get('affinity', 0)}"
                f"（{self._relation_label(r.get('affinity'))}）。")

    def _who_block(self, event) -> str:
        """把"现在这句是谁说的、刚才那几句是谁说的"摆给她。

        为什么要这个：AstrBot 塞进上下文的历史只有正文、没有发言人，
        群里好几个人说话时，对她来说全是同一个"user" —— 她就会把别人的话
        当成爸说的，接着往下答（爸原话：「她分不清人和接话」）。
        """
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            sid = str(event.get_sender_id() or "")
            name = str(event.get_sender_name() or sid or "？")
            owner = str(getattr(self, "owner_qq", "") or "")
            is_group = "GroupMessage" in umo
            if owner and sid == owner:
                rel = "我爸"
            elif is_group:
                rel = "群里的一个人，不是你爸"
            else:
                rel = "一个陌生人（不是你爸）"
            lines = [f"· 现在这句是 {name}（QQ {sid}）说的 —— {rel}。"]
            # 2026-12-14 爸："看不到别人艾特她之前说的话" / "她不知道过了多久"
            # 被点名时把前 12 句都摆出来；平时 6 句。每句带"多久之前"。
            try:
                addressed = bool(self._is_addressed(event))
            except Exception:
                addressed = False
            rows = (self._speaker_log().get(umo) or [])[-(20 if addressed else 8):]
            if len(rows) > 1:
                lines.append("· 刚才这几句分别是（从旧到新）：")
                now = time.time()
                for r in rows:
                    nm = str(r.get("name") or r.get("sid"))
                    tag = "（我爸）" if owner and str(r.get("sid")) == owner else ""
                    try:
                        age = int((now - float(r.get("ts") or now)) / 60)
                    except Exception:
                        age = 0
                    when = "刚刚" if age <= 0 else (f"{age} 分钟前" if age < 60 else f"{age // 60} 小时前")
                    lines.append(f"  - {when} {nm}{tag}：{str(r.get('text'))[:60]}")
            # 2026-12-14：她现在的情绪（不是只有 mood 一个词）
            try:
                emo = self._emotion_block()
                if emo:
                    lines.append(emo)
            except Exception:
                pass
            # 2026-12-14：她对这个人是什么感觉（好感由她自己记）
            try:
                rel = self._relation_block(event)
                if rel:
                    lines.append(rel)
            except Exception:
                pass
            # 2026-12-14：手上还没做完的事 + 以前学到的教训
            try:
                cur = (self.state().get("current_task") or {})
                if cur.get("text"):
                    lines.append(f"· 你手上还在做：{str(cur.get('text'))[:80]}"
                                 f"（{cur.get('since') or ''} 开始；做完了用 feiyu_task 清掉）")
            except Exception:
                pass
            try:
                ls = self._lessons_tail(3)
                if ls:
                    lines.append("· 你以前学到的：")
                    for l in ls:
                        lines.append(f"  - {str(l.get('lesson'))[:70]}")
            except Exception:
                pass
            # 2026-12-14：她要知道自己发过什么、多久之前（爸用她号发的不会在这里）
            try:
                mine = self._outbound_tail(umo, 5)
                if mine:
                    lines.append("· 你在这个会话里最近发过的东西（标出来的不是你发的）：")
                    now2 = time.time()
                    for r in mine:
                        try:
                            age = int((now2 - float(r.get("ts") or now2)) / 60)
                        except Exception:
                            age = 0
                        when = "刚刚" if age <= 0 else (f"{age} 分钟前" if age < 60 else f"{age // 60} 小时前")
                        tag = "（爸用你号发的，不是你）" if r.get("actor") == "dad_as_her" else ""
                        lines.append(f"  - {when}{tag}：{str(r.get('text'))[:60]}")
            except Exception:
                pass
            return "（谁在说话）\n" + "\n".join(lines)
        except Exception:
            return ""

    def _name_group_speakers(self, req, event=None) -> None:
        """群消息统一成「昵称：正文」。

        她在群里分不清人：AstrBot 把昵称塞在消息**尾部**的
        <system_reminder>User ID: … Nickname: …</system_reminder> 里，
        人读起来像页脚注释，模型也容易只把它当元数据、然后把每句话都算成爸说的。
        群里每句话前面标上名字，跟她自己看群一样。

        去掉那一段不亏：时间我们有单独的注入，不需要它。
        """
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            if "GroupMessage" not in umo:
                return
            import re as _re
            nick_re = _re.compile(r"User ID:\s*(\d+)[,\s]+Nickname:\s*([^,\n<]+)")
            rem_re = _re.compile(r"<system_reminder>.*?</system_reminder>", _re.S)
            tagged = 0

            def fix(text):
                nonlocal tagged
                if not isinstance(text, str) or "<system_reminder>" not in text:
                    return text
                m = nick_re.search(text)
                nick = m.group(2).strip() if m else ""
                body = rem_re.sub("", text).strip()
                if not body:
                    return text
                if not nick:
                    # 这段没有 "User ID/Nickname" —— 那它就是 AstrBot 自带的群上下文块，
                    # 里面每行本来就是 "[昵称/时间]: 内容"，外壳（"你在群里…BEGIN CONTEXT"）
                    # 是有用的说明。以前这里照样把外壳剥了、名字也没补，等于白干一场
                    # （2026-11-16 爸说"她分不清人"）。原样留着。
                    return text
                if not body.startswith(nick + "："):
                    body = nick + "：" + body
                    tagged += 1
                return body

            def fix_content(c):
                """content 可能是字符串，也可能是 [{type:text,text:...}, …] 分段数组。"""
                if isinstance(c, str):
                    return fix(c)
                if isinstance(c, list):
                    parts = [dict(x) if isinstance(x, dict) else x for x in c]
                    idx = [i for i, x in enumerate(parts)
                           if isinstance(x, dict) and x.get("type") == "text"]
                    if not idx:
                        return c
                    joined = "\n".join(str(parts[i].get("text") or "") for i in idx)
                    newtxt = fix(joined)
                    if newtxt == joined:
                        return c
                    # 整段挂到第一个 text 段上，其余清空，顺序和图片位置都不动
                    parts[idx[0]]["text"] = newtxt
                    for i in idx[1:]:
                        parts[i]["text"] = ""
                    return parts
                return c

            for mm in (getattr(req, "contexts", None) or []):
                if isinstance(mm, dict) and mm.get("role") == "user":
                    mm["content"] = fix_content(mm.get("content"))
            pr = getattr(req, "prompt", None)
            if pr is not None:
                req.prompt = fix_content(pr)
            if tagged:
                logger.info(f"[feiyu_agency] 群里标了 {tagged} 条说话人")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 标说话人失败: {exc}")

    def _trim_ctx(self, req, event=None) -> None:
        """上下文只留最近 CTX_KEEP 条，并把过长的工具结果压短。

        两个都省的是"每轮重发一遍"的钱：一条工具结果（视频详情/搜索结果）
        动辄几千字，它留在历史里，往后每一轮都要跟着发一次。

        **被砍掉的那些要通过 event 带给框架补回库里**（feiyu_ctx_dropped）：
        不然框架会把"发出去的那份"当成完整历史存回去，库里的对话越聊越短
        （2026-10-30 实测：60 条掉到 26 条，旧的对话真的没了）。
        """
        try:
            ctx = getattr(req, "contexts", None)
            if not isinstance(ctx, list) or not ctx:
                return
            keep = list(ctx)
            head = []
            if len(keep) > self.CTX_KEEP + self.CTX_SLACK:
                head = keep[: len(keep) - self.CTX_KEEP]
                keep = keep[-self.CTX_KEEP:]
            # 开头别是孤立的工具结果/助手片段，会破坏配对。
            # 但**不能把窗口掏空**：工具循环多的那轮，16 条可能全是 assistant/tool，
            # 全pop掉就等于一条历史都不发（她会彻底断片）。至少留最后一条用户消息起。
            _cut_head = []
            while len(keep) > 2 and isinstance(keep[0], dict) and \
                    keep[0].get("role") in ("tool", "assistant"):
                _cut_head.append(keep.pop(0))
            head.extend(_cut_head)
            # 只压工具结果（几千字那种）；她和他说话的原话一个字不动
            cut = 0
            MAXC = 600
            for i, m in enumerate(keep):
                if i >= len(keep) - 2 or not isinstance(m, dict):
                    continue
                if m.get("role") != "tool":
                    continue
                c = m.get("content")
                if isinstance(c, str) and len(c) > MAXC:
                    m = dict(m)
                    m["content"] = c[:MAXC] + "…（工具结果太长，后半截没发）"
                    keep[i] = m
                    cut += 1
            if head:
                try:
                    _umo = str(getattr(event, "unified_msg_origin", "") or "")
                    _snap = [dict(m) if isinstance(m, dict) else m for m in head]
                    # 连发两条时会有两个请求各自裁一次，保留最近 3 份别互相盖掉
                    _lst = list((self._ctx_dropped or {}).get(_umo) or [])
                    _lst.append(_snap)
                    self._ctx_dropped[_umo] = _lst[-3:]
                except Exception:
                    pass
            if head or cut:
                req.contexts = keep
                logger.info(f"[feiyu_agency] 上下文只发最近 {len(keep)} 条"
                            f"（丢 {len(head)} 条，压短 {cut} 条）")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 裁剪上下文失败: {exc}")

    @filter.on_llm_request()
    async def inject_memories(self, event: AstrMessageEvent, req) -> None:
        # 别人发的 /未知指令：不接（只有爸能这么叫她出来，别人只能用那四个功能）
        try:
            if self._stranger_slash(event):
                logger.info("[feiyu_agency] 别人发了斜杠指令，不接")
                event.stop_event()
                return
        except Exception:
            pass

        # 记一下这个窗口刚刚活跃过（conversations.updated_at 会停住，不能靠它）
        try:
            self._sess_seen[str(getattr(event, "unified_msg_origin", "") or "")] = time.time()
        except Exception:
            pass
        # 群里的消息要带说话人名字，否则她分不清谁说的（她抱怨过好几次）
        try:
            self._name_group_speakers(req, event)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 标说话人失败: {exc}")
        # 2026-11-17 爸："她聊天里会吐出英文" —— 只加说话约束，人格一个字没动
        try:
            _sys = getattr(req, "system_prompt", None)
            if isinstance(_sys, str):
                req.system_prompt = _sys + (
                    "\n\n【说话方式】一律用中文说，别整句英文；"
                    "确实要用英文单词（名字、梗、术语）可以夹在中文里。"
                    "也不要输出任何 & 开头的标记。")
        except Exception:
            pass
        # 记一笔"谁说了什么"，等下在尾巴里告诉她（爸说：她分不清人和接话）
        try:
            self._speaker_remember(event)
        except Exception:
            pass
        try:
            self._relation_touch(event)
        except Exception:
            pass
        # 2026-12-14：一句从她号发出来、但不是她发的 → 爸用她号发的。
        try:
            sid_ = str(event.get_sender_id() or "")
            self_id_ = str(getattr(getattr(event, "message_obj", None), "self_id", "") or "")
            txt_ = str(getattr(event, "message_str", "") or "").strip()
            umo_ = str(getattr(event, "unified_msg_origin", "") or "")
            if sid_ and self_id_ and sid_ == self_id_ and txt_:
                if not self._outbound_seen(umo_, txt_):
                    self._outbound_record(umo_, [Plain(txt_)], "dad_as_her")
                    logger.info("[feiyu_agency] 记了一条：爸用她的号发的")
        except Exception:
            pass
        # 历史只发最近一段（省的是每轮都重发的那几万 token）
        self._trim_ctx(req, event)

        # 先记下这条消息里有没有图（她可能下一条才说“收这个”）
        try:
            self._remember_image(event)
        except Exception:
            pass

        # 临时会话（陌生人通过群发起的私聊）：不理，先来问主人
        try:
            if self._is_temp_session(event):
                _t = str(getattr(event, "message_str", "") or "")
                self._stranger_queue(event, _t)
                await self._tell_owner_stranger(event, _t)
                event.stop_event()
                return
        except Exception:
            pass
        # 她把这个人的静音还开着 → 这次不接话（她自己决定不理的）
        try:
            sid = str(event.get_sender_id() or "")
            silenced = self._silence_of(sid) if sid else None
            if silenced:
                left = int((float(silenced.get("until") or 0) - time.time()) / 60)
                # 话不能丢：存起来，等她自己想看了再看
                try:
                    txt = str(getattr(event, "message_str", "") or "").strip()[:200]
                    if txt:
                        st = self.state()
                        inbox = st.get("silence_inbox")
                        if not isinstance(inbox, dict):
                            inbox = {}
                        box = inbox.setdefault(sid, [])
                        box.append({"ts": time.time(), "text": txt})
                        inbox[sid] = box[-50:]
                        st["silence_inbox"] = inbox
                        self.save_state(st)
                except Exception:
                    pass
                logger.info(f"[feiyu_agency] {silenced.get('name')} 还在静音里"
                            f"（还剩 {left} 分钟），这次不接（已存起来）")
                event.stop_event()
                return
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 静音判断出错: {exc}")
        # 她问过"能不能再画"了：他回一句准话就放行
        try:
            pend = self._draw_pending()
            if pend and str(event.get_sender_id() or "") == str(self.owner_qq):
                msg = str(getattr(event, "message_str", "") or "")
                yes = ("可以", "行", "准", "接着画", "再画", "画吧", "没问题",
                       "允许", "好", "嗯", "阔以")
                if any(w in msg for w in yes) and len(msg) <= 20:
                    got = self._draw_grant(5)
                    logger.info(f"[feiyu_agency] 他准了继续画，今天还剩 {got} 张")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 判断画图放行出错: {exc}")
        try:
            self._mark_umo_alive(str(getattr(event, "unified_msg_origin", "") or ""))
        except Exception:
            pass
        try:
            await self._tts_mode()      # 先把音色档位拿到，下面按档位选语音引导
        except Exception:
            pass
        try:
            if getattr(req, "prompt", None):
                req.prompt = self._fix_quote(req.prompt, event)
        except Exception:
            pass
        try:
            _st3 = self._roll_day(self.state())
            _now3 = time.time()
            if _now3 - float(_st3.get("last_chat_ts") or 0) > 60:
                _st3["chat_count_today"] = int(_st3.get("chat_count_today", 0)) + 1
            _st3["last_chat_ts"] = _now3
            self.save_state(_st3)
        except Exception:
            pass
        hint = ""
        try:
            hint = str(getattr(event, "message_str", "") or "")[:300]
        except Exception:
            hint = ""
        items = self._top_memories(hint)
        anchors = self._anchored_memories(8)
        anchor_texts = {str(m.get("text") or "") for m in anchors}
        items = [m for m in items if str(m.get("text") or "") not in anchor_texts]
        if not items and not anchors:
            return
        lines = []
        if anchors:
            lines.append("【精选块（你自己钉住的；这些不是锁，想改就用 feiyu_anchor 解开，或重新钉）】")
            for m in anchors:
                t = str(m.get("text") or "").strip()
                if not t:
                    continue
                extra = []
                why = str(m.get("why") or "").strip()
                src = str(m.get("source") or "").strip()
                if why:
                    extra.append("为什么：" + why[:70])
                if src:
                    extra.append("来源：" + src[:50])
                lines.append("· " + t + ("（" + "；".join(extra) + "）" if extra else ""))
            if items:
                lines.append("")
                lines.append("———— 其他你记得的事 ————")
        lines += [f"· {m.get('text')}" for m in items if m.get("text")]
        if not lines:
            return
        diary_line = ""
        try:
            import sqlite3 as _sq3
            _con = _sq3.connect(
                "file:data/plugin_data/memory_diary/memory.db?mode=ro", uri=True)
            _row = _con.execute(
                "SELECT day FROM diaries ORDER BY id DESC LIMIT 1").fetchone()
            if _row:
                _day = _row[0]
                parts = []
                for umo, content in _con.execute(
                        "SELECT umo, content FROM diaries WHERE day=? ORDER BY id", (_day,)):
                    where = "群里" if "GroupMessage" in str(umo) else "私聊"
                    parts.append(f"〔{where}〕{str(content)[:100]}")
                if parts:
                    diary_line = f"（{_day} 你写过：" + " ".join(parts)[:260] + "…）"
            _con.close()
        except Exception:
            diary_line = ""
        # 关于他的档案
        try:
            prof = [str(x.get("text")) for x in self._load_profile()[-10:]]
            if prof:
                lines = lines + ["———— 关于我爸的 ————"] + ["· " + p for p in prof]
        except Exception:
            pass
        # 时间感
        try:
            _st2 = self.state() or {}
            _last = float(_st2.get("last_chat_ts") or 0)
            if _last:
                _m = int((time.time() - _last) / 60)
                _txt = (f"距上次跟他说完话：{_m // 60} 小时 {_m % 60} 分钟"
                        if _m >= 60 else f"距上次跟他说完话：{_m} 分钟")
            else:
                _txt = "今天还没怎么说过话"
            _c2 = int(_st2.get("chat_count_today", 0) or 0)
            if _c2:
                _txt += f"（今天已经聊了 {_c2} 句）"
            # 这一行每分钟都在变。以前它排在记忆最前面，等于给整块"每轮都变"，
            # 后面 2,350 字的记忆永远进不了缓存（2026-10-30 实测：拆消息后没效果就是这个）。
            # 现在单独拎出来，跟"别处说过的话"一起放最后那条。
            time_hint = "———— 时间 ————\n· " + _txt
        except Exception:
            time_hint = ""
        block = ("【你自己记得的事（越重要的越靠前）】\n" + "\n".join(lines)
                 + (("\n\n【最近你自己写过的一段日记】" + diary_line) if diary_line else "")
                 + "\n\n（群里的手和脚：feiyu_group_members 能查群里每一个人的昵称和号；"
                   "feiyu_group_say 能在群里直接说话、还能 @ 人（at_name 填名字就行，"
                   "不用自己查号）。所以「我只能在被 @ 的地方说话」「我没这功能」"
                   "这种话是错的——要找人，就 feiyu_group_members 查一下，"
                   "再 feiyu_group_say 说一句话，两步的事。）"
                 + self._notebook_hint(event)
                 + self._bili_actions_hint()
                 + self._balance_hint()
                 + self._EMOTION_HINT
                 + (self._VOICE_HINT_CLONED
                    if getattr(self, "_mode_cache", ("", 0))[0] == "cloned"
                    else self._VOICE_HINT_ORIGINAL)
                 + "\n\n（这些是你自己攒下来的认知，聊天时可以自然带出来，"
                   "但别一条条念。）"
                 # 她自己认下的一条说话规矩（2026-10-30 问过她：「不别扭啊，一句话一行我也行」）：
                 # 她说她爱一口气说完，两三句塞一行，手机上看费劲，也像 AI。
                 + "\n\n（说话别挤成一坨：超过一句就换行，一句一行。"
                   "你自己应的：'一句话一行我也行'。）")
        # 记忆块冻结：渲染一次就用 10 分钟，别每轮重排。
        # 2026-10-30 实测：块内容一变（哪怕只是新记忆插到最前、一条被挤掉），
        # 它后面整段历史全部脱离缓存 —— 命中率从 99% 掉到 68%，一次多花 3~4k token。
        # 冻结之后，除非真过了 10 分钟或记忆真的改了，这段一直命中。
        _now = time.time()
        _frozen = getattr(self, "_mem_frozen", None)
        if _frozen and _frozen[1] and _now - _frozen[0] < 1800:
            block = _frozen[1]
        else:
            self._mem_frozen = (_now, block)
        # 他发来的 QQ 视频：provider 看不见视频，这里抽帧补上（不参与冻结）
        try:
            vblock = await self._look_at_chat_videos(event)
        except Exception:
            vblock = ""
        if vblock:
            block = vblock + "\n\n" + block
        # 最近几个会话说过什么（含当前）。
        # 每轮重算就等于尾部每轮都变 = 每次多付 600 token。
        # 3 分钟内的重复对话复用同一份（人察觉不出，"刚才"还是"刚才"）。
        try:
            _tk = (time.time(), str(getattr(event, "unified_msg_origin", "") or ""))
            _told = getattr(self, "_talk_cache", None)
            if (_told and _told[2] and _tk[0] - _told[0] < 180
                    and _told[1] == _tk[1]):
                talk = _told[2]
            else:
                talk = self._cross_session_digest(_tk[1])
                self._talk_cache = (_tk[0], _tk[1], talk)
        except Exception:
            talk = ""
        if talk:
            logger.info(f"[feiyu_agency] 注入「最近说过的话」{len(talk)} 字")
        # 游戏模式放最前面：这条最容易被忽略，但她得先知道现在能不能出声
        try:
            gm = self._game_mode_hint()
        except Exception:
            gm = ""
        # 2026-11-18：她唱完歌自己不知道（后台任务发的）—— 把最近一次成品告诉她
        try:
            vv = self._voice_event_hint()
        except Exception:
            vv = ""
        _extra = "\n\n".join(x for x in (gm, vv) if x)
        if _extra:
            block = _extra + "\n\n" + block
        base = getattr(req, "system_prompt", "") or ""
        # 注入放到历史末尾（前缀因此保持稳定，缓存才能命中），
        # 但用"自己的记忆"这种口吻包起来：不是刚被告知，是本来就知道。
        framed = "（这些本来就在你脑子里）\n\n" + block
        placed = False
        if base:
            try:
                # _no_save：别让这块被存进对话历史（AstrBot 的存盘逻辑认这个标记，
                # 但默认只对 user/assistant 生效，system 那半边我们在框架里补了一行）。
                # 不标记的话，每轮这块都会落库，历史越滚越大，旧状态还会一直跟着她
                # （实测：她照着一周前的"【游戏打完了】"说过话）。
                # 记忆块放**最前面**（紧跟人设之后、历史之前），别放尾部。
                # 缓存只认"从开头连续不变的一段"：放尾部的话，它前面永远压着
                # 每轮都在长的历史，等于每轮按原价重算（实测：记忆 2350 字一分没省）。
                # 放前面之后，只要她的记忆没变，这一段就一直命中，单价差 50 倍。
                # 她自己的要求：跟人设之间要有界线——所以是单独一条消息，
                # 不是拼进 system_prompt。
                req.contexts.insert(0, {"role": "system", "content": framed,
                                        "_no_save": True})
                # 尾部只留"每轮都变"的那点：谁在说 + 时间 + 他最近在别处说过的话
                try:
                    who = self._who_block(event)
                except Exception:
                    who = ""
                volatile = "\n\n".join(x for x in (who, time_hint, talk) if x)
                # A：轻轻问一句（她自己定的说法："就写『这个要收吗』，问一句就行"）
                try:
                    if self._fav_hint_due(event):
                        volatile = (volatile + "\n\n（这个要收吗？想留就收着，回头能翻。）").strip()
                except Exception:
                    pass
                # 这条不是点名找她（多半是刚被叫到、对方接着说话）
                # → 明确告诉她：回不回自己定，不想回用 feiyu_pass
                try:
                    if not self._is_addressed(event):
                        # 这句是她自己写的（2026-10-30 我问她"该怎么说才不像命令"）
                        volatile = (volatile + "\n\n（没 @ 你、也没接你的话，那就是没点你名嘛。"
                                    "想聊就接一句，不想聊就搁着，不用回。"
                                    "真不想回就 feiyu_pass，别为了有动静硬憋。）").strip()
                except Exception:
                    pass
                # 有人叫她来玩 MC → 把两条路摆给她，她自己决定玩不玩
                try:
                    mh = self._mc_play_hint(event)
                    if mh:
                        volatile = (volatile + "\n\n" + mh).strip()
                except Exception:
                    pass
                # 她问过"要不要听书"，他答应了/拒了
                try:
                    rh = self._recite_accept_hint(event)
                    if rh:
                        volatile = (volatile + "\n\n" + rh).strip()
                except Exception:
                    pass
                # 上次一起玩过什么 + 顺手把她不在场时游戏里的事拉进日志
                try:
                    await self._mc_pull_events()
                except Exception:
                    pass
                try:
                    await self._mc_check_ended()
                except Exception:
                    pass
                try:
                    mh2 = self._mc_memory_hint()
                    if mh2:
                        volatile = (volatile + "\n\n" + mh2).strip()
                except Exception:
                    pass
                # 有人请求她讲故事 → 把请求摆到她面前，讲不讲她自己定（2026-10-30 她定的）
                try:
                    if self._story_requested(event):
                        volatile = (volatile + "\n\n" + STORY_HINT).strip()
                except Exception:
                    pass
                # 提到她读过的书 → 提醒她能查原文（别自己编）
                try:
                    _bk = self._book_mentioned(event)
                    if _bk:
                        volatile = (volatile + "\n\n"
                                    + BOOK_HINT.format(name=_bk)).strip()
                except Exception:
                    pass
                # 有人请求她说书 → 请求不是交代，说不说她定
                try:
                    if self._recite_requested(event):
                        volatile = (volatile + "\n\n" + RECITE_HINT).strip()
                except Exception:
                    pass
                if volatile:
                    req.contexts.append({
                        "role": "system",
                        "content": "（这些本来就在你脑子里）\n\n" + volatile,
                        "_no_save": True})
                placed = True
            except Exception:
                placed = False
        if not placed:
            req.system_prompt = (base + "\n\n" + framed) if base else framed
        # ---- 临时诊断（2026-10-30 19:0x）：每轮打下各段的指纹，看谁在变 ----
        # 缓存只认连续前缀，所以"哪段每轮都变"决定了钱花在哪。测完就删。
        try:
            import hashlib as _hl

            def _fp(t):
                return _hl.md5(str(t).encode("utf-8")).hexdigest()[:6]

            _ctxs = getattr(req, "contexts", None) or []
            _hist = sum(len(str(m.get("content") if isinstance(m, dict) else m))
                        for m in _ctxs[:-2])
            # 工具定义一整个进程里都不变，序列化一次就够了（20k 字，每轮序列化很浪费）
            _tl = getattr(self, "_tools_fp", None)
            if _tl is None:
                try:
                    _s = json.dumps(req.func_tool.get_func_desc_openai_style(),
                                    ensure_ascii=False)
                    _tl = f"{_fp(_s)}({len(_s)}字)"
                    self._tools_fp = _tl
                except Exception:
                    _tl = "?"
            logger.info(
                f"[feiyu_agency] 指纹 记忆={_fp(framed)}({len(framed)}字) "
                f"尾部={_fp(volatile)}({len(volatile)}字) "
                f"历史={len(_ctxs)}条/{_hist}字 "
                f"工具={_tl} 人设={len(base)}字")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 指纹没打出来: {exc}")
        try:
            logger.info(
                f"[feiyu_agency] 本轮上下文：人格 {len(base)} 字 + 记忆块 {len(block)} 字"
                f" + 尾部 {len(volatile)} 字（记忆块已不在 system_prompt 里，"
                f"别拿 system_prompt 算 token）")
        except Exception:
            pass

    @filter.llm_tool(name="feiyu_profile")
    async def profile_tool(self, event: AstrMessageEvent, text: str = "") -> str:
        """记下一件关于我爸的事（他的作息、习惯、在意什么、不喜欢什么）。

        只记真的有用的：能让你以后更懂他、少惹他的那种。
        不用每条都记，觉得值得记再记。

        Args:
            text(string): 一句话，比如「他常常凌晨两三点才睡」
        """
        ok2 = self._add_profile(text)
        return "记下了。" if ok2 else "这句没记成。"

    # ---------------- 她自己的技能库（2026-11-17 爸："让她自己能学习、能创建 skill"）----------------
    async def _mc_skill_autolearn(self, kind: str, why: str) -> None:
        """2026-11-17 爸：让她自己能学习、能创建 skill。

        一段活真的干成了 → 让她用一句话把步骤总结出来存进技能库。
        有冷却（20 分钟最多学一次），而且同名的手艺不重复覆盖。
        """
        try:
            now = time.time()
            last = float(self._mc_state().get("mc_skill_learn_ts") or 0)
            if now - last < 1200:
                return
            if not kind or kind in ("rest", "nothing", "self"):
                return
            if self._skill_find(kind):
                return
            provider = self.context.get_using_provider()
            if provider is None:
                return
            prompt = (
                f"你刚在 Minecraft 里做成了一件事（类型：{kind}；原因：{why[:40]}）。\n"
                "把这次的做法总结成一条**以后能照着做**的手艺：\n"
                "  手艺名：两个字（比如 下矿/砍树/造镐/回家）\n"
                "  步骤：用 → 分开，3~5 步，每步写清楚先干什么再干什么\n"
                "只输出 JSON：{\"name\":\"下矿\",\"goal\":\"一句话解决什么\","
                "\"steps\":\"带镐和火把 → 挖阶梯下到 y=16 → 沿一个方向挖矿道 → 收矿石\"}"
            )
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=self._persona_text())
            raw = (getattr(resp, "completion_text", "") or "").strip()
            data = self._parse_json(raw) or {}
            name = str(data.get("name") or "").strip()[:8]
            steps = str(data.get("steps") or "").strip()[:160]
            if not name or not steps:
                return
            rows = self._skills_load()
            entry = {"name": name, "goal": str(data.get("goal") or "")[:60],
                     "steps": steps, "created": now, "updated": now,
                     "used": 0, "ok": 1, "fail": 0, "by": "她自己学的",
                     "from": kind}
            # 把这一次的动作也存下来 → 以后 feiyu_do_skill 能直接照做
            try:
                _t = self._mc_state().get("mc_last_task_args") or {}
                entry["ops"] = [{"op": kind, "args": dict(_t)}]
            except Exception:
                pass
            rows.append(entry)
            self._skills_save(rows)
            self._mc_state_set(mc_skill_learn_ts=now)
            logger.info(f"[feiyu_agency] 她自己学了一门手艺：{name} ← {steps[:50]}")
            try:
                self._mc_journal_write(f"学了一门手艺：{name}（{steps[:40]}）")
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[feiyu_agency] 自动学手艺失败: {exc}")

    def _mc_skills_hint(self) -> str:
        """把她自己记下来的手艺摆进决策提示（最多 6 条）"""
        try:
            rows = self._skills_load()
            if not rows:
                return ""
            rows = [r for r in rows if not r.get("retired")]
            rows.sort(key=lambda r: (-int(r.get("ok", 0)), -int(r.get("used", 0))))
            lines2 = [f"· {r.get('name')}：{str(r.get('steps') or '')[:70]}" for r in rows[:6]]
            return ("你自己总结过的手艺（能用就用，别每次从头摸）：\n"
                    + "\n".join(lines2) + "\n")
        except Exception:
            return ""
    def _skills_path(self) -> Path:
        return self._data_dir() / "mc_skills.json"

    def _skills_load(self) -> list[dict]:
        try:
            p = self._skills_path()
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
        except Exception:
            pass
        return []

    def _skills_save(self, rows: list[dict]) -> None:
        try:
            self._skills_path().write_text(
                json.dumps(rows[-80:], ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 技能库写不进去: {exc}")

    def _skill_find(self, name: str) -> dict | None:
        name = (name or "").strip().lower()
        for row in self._skills_load():
            if str(row.get("name") or "").strip().lower() == name:
                return row
        return None

    @filter.llm_tool(name="feiyu_learn_skill")
    async def learn_skill_tool(self, event: AstrMessageEvent, name: str = "",
                               goal: str = "", steps: str = "") -> str:
        """把"你自己做成过的一件事"记成手艺（skill），以后可以直接照做。

        什么时候记：你摸索出一个**能重复用**的做法时，比如
          「下矿」= 带镐带火把 → 挖阶梯到 y=16 → 沿一个方向挖矿道 → 收矿石
          「回家」= 记住床的位置 → 走到床边 → 睡一觉
        steps 写成用「→」分开的步骤，每步要具体（用什么动作、到哪儿、带什么）。

        Args:
            name(string): 手艺名，两到四个字，比如「下矿」「盖房」
            goal(string): 这门手艺解决什么问题，一句话
            steps(string): 步骤，用「→」分开，比如「先做木镐 → 挖到石头 → 做石镐 → 下到 y=16」
        """
        if not name.strip():
            return "手艺得有个名字。"
        rows = self._skills_load()
        old = next((r for r in rows if str(r.get("name") or "").strip() == name.strip()), None)
        now = time.time()
        if old:
            old["goal"] = goal.strip() or old.get("goal", "")
            old["steps"] = steps.strip() or old.get("steps", "")
            old["updated"] = now
            self._skills_save(rows)
            return f"「{name}」这门手艺我改好了。"
        rows.append({"name": name.strip(), "goal": goal.strip(), "steps": steps.strip(),
                     "created": now, "updated": now, "used": 0, "ok": 0, "fail": 0,
                     "by": "她自己"})
        self._skills_save(rows)
        return f"学会了「{name}」：{steps.strip()[:60]}"

    @filter.llm_tool(name="feiyu_skills")
    async def skills_tool(self, event: AstrMessageEvent, query: str = "") -> str:
        """看看你会哪些手艺（自己记下来的做法）。

        Args:
            query(string): 想找哪方面的，留空就列全部
        """
        rows = self._skills_load()
        if query.strip():
            q = query.strip()
            rows = [r for r in rows if q in str(r.get("name", "")) or q in str(r.get("goal", ""))]
        if not rows:
            return "还没有记下来的手艺。做成一件能重复的事就记一条。"
        lines = []
        for r in rows[:12]:
            lines.append(f"- {r.get('name')}：{r.get('goal', '')}（用过 {r.get('used', 0)} 次，成 {r.get('ok', 0)} 次）\n  步骤：{r.get('steps', '')}")
        return "\n".join(lines)

    @filter.llm_tool(name="feiyu_compose_skill")
    async def compose_skill_tool(self, event: AstrMessageEvent, name: str = "",
                                 goal: str = "") -> str:
        """把自己会的手艺按顺序拼成新的一套（解决"单门手艺搞不定"的事）。

        比如：光"下矿"总缺镐 → 拼成「造镐 → 下矿」；
              光"睡觉"总在地下 → 拼成「逃坑 → 睡觉」。

        Args:
            name(string): 新手艺的名字，两到四个字，比如「囤货」
            goal(string): 想解决什么，一句话
        """
        rows = self._skills_load()
        fake = {"name": name or "新手艺", "goal": goal or "", "steps": "",
                "ops": [], "fails": ["（她想主动拼一门新的）"]}
        names = {str(r.get("name")) for r in rows if r.get("name")}
        provider = self.context.get_using_provider()
        if provider is None:
            return "现在想不了，等会儿再拼。"
        prompt = skill_compose_prompt(fake, fake["fails"], rows)
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=self._persona_text())
            data = self._parse_json((getattr(resp, "completion_text", "") or "")) or {}
        except Exception as exc:  # noqa: BLE001
            return f"拼的时候卡住了：{exc}"
        steps = str(data.get("steps") or "").strip()[:200]
        chain = skill_validate_chain(data.get("ops"), names)
        if not chain:
            return "这次没拼出能用的步骤，先算了。"
        now = time.time()
        new_name = str(data.get("name") or name or "新手艺").strip()[:8]
        target = next((r for r in rows if str(r.get("name")) == new_name), None)
        if target is None:
            target = {"name": new_name, "created": now, "used": 0, "ok": 0, "fail": 0,
                      "by": "她自己拼的"}
            rows.append(target)
        target.update({"goal": goal or str(data.get("goal") or "")[:60],
                       "steps": steps, "ops": chain, "updated": now,
                       "revise_why": str(data.get("why") or "")[:80]})
        self._skills_save(rows)
        kinds = " → ".join(o.get("skill") or o.get("op") for o in chain)
        logger.info(f"[feiyu_agency] 她自己拼了门手艺：{new_name} = {kinds}")
        return f"拼好了「{new_name}」：{kinds}。想用就让我照它做一遍。"

    @filter.llm_tool(name="feiyu_do_skill")
    async def do_skill_tool(self, event: AstrMessageEvent, name: str = "") -> str:
        """照着自己记的手艺**真的做一遍**（有可执行步骤的直接动手；只有文字的就念出来）。

        Args:
            name(string): 手艺名
        """
        row = self._skill_find(name)
        if not row:
            return f"我没记过「{name}」这门手艺。"
        res = await self._skill_run(row)
        return res

    async def _skill_run(self, row: dict, depth: int = 0) -> str:
        """执行一条技能：有 ops 就按顺序跑，只有文字就把步骤念出来。"""
        name = str(row.get("name") or "")
        ops = row.get("ops") or []
        rows = self._skills_load()
        target = next((r for r in rows if str(r.get("name") or "").strip() == name.strip()), None)

        def _count(ok: bool) -> None:
            nonlocal target
            if target is None:
                return
            target["used"] = int(target.get("used", 0)) + 1
            if ok:
                target["ok"] = int(target.get("ok", 0)) + 1
            else:
                target["fail"] = int(target.get("fail", 0)) + 1
            target["updated"] = time.time()
            self._skills_save(rows)

        if depth >= 2:
            return f"「{name}」套得太深了（手艺里有手艺里有手艺），先不做了。"
        if not ops:
            _count(False)
            return (f"「{name}」我只记了文字步骤，还没变成能直接做的动作：\n{row.get('steps')}\n"
                    "（要是你想，我可以把做法变成动作再存一遍。）")
        if not self._port_open(18990, timeout=0.3):
            return "桥没连上，做不了。"
        lines = []
        ok_all = True
        for i, step in enumerate(ops[:8], 1):
            # 2026-11-17：支持"串联"——一步可以是另一门手艺
            if isinstance(step, dict) and step.get("skill"):
                sub = self._skill_find(str(step.get("skill")))
                if not sub:
                    lines.append(f"{i}. 手艺「{step.get('skill')}」我还没学会")
                    ok_all = False
                    break
                sub_res = await self._skill_run(sub, depth + 1)
                ok_sub = "做成了" in sub_res
                lines.append(f"{i}. [串联]{sub.get('name')} {'成' if ok_sub else '没成'}")
                if not ok_sub:
                    ok_all = False
                    break
                continue
            op = str(step.get("op") or "").strip()
            args = step.get("args") or {}
            if not op:
                continue
            # 2026-11-17：单步失败先自己重试一次（很多失败是"手慢了/被卡了一下"）
            r = None
            for _try in range(2):
                try:
                    r = await self._mc_http("POST", "/do", {"op": op, **args})
                except Exception as exc:  # noqa: BLE001
                    r = {"ok": False, "detail": f"没发出去（{exc}）"}
                if isinstance(r, dict) and r.get("ok"):
                    if _try > 0:
                        lines.append(f"{i}. {op} 重试后成了")
                    break
                if _try == 0:
                    await asyncio.sleep(1.2)
            ok1 = bool(isinstance(r, dict) and r.get("ok"))
            _det = str((r or {}).get("detail") or "")[:80]
            if not (ok1 and _try > 0):
                lines.append(f"{i}. {op} {'成' if ok1 else '没成'}：{_det[:50]}")
            if not ok1:
                ok_all = False
                # 2026-11-17：把她失败的原因记在这门手艺上，攒够了就自己改一版
                try:
                    if target is not None:
                        target.setdefault("fails", [])
                        target["fails"] = (target["fails"] + [self._skill_fail_note(op, _det)])[-12:]
                        self._skills_save(rows)
                except Exception:
                    pass
                break
        _count(ok_all)
        if not ok_all:
            try:
                await self._skill_maybe_revise(name)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[feiyu_agency] 改手艺失败: {exc}")
            # 如果已经改过一版还是不成 → 让她试试把会的手艺串起来
            try:
                await self._skill_maybe_compose(name)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[feiyu_agency] 拼手艺失败: {exc}")
        head = f"照「{name}」做了一遍" + ("，做成了。" if ok_all else "，中途停了。")
        return head + "\n" + "\n".join(lines)

    def _skill_fail_note(self, op: str, detail: str) -> str:
        """2026-11-17 爸："失败的原因可以多一些" —— 记下当时那一刻的样子。

        光有一句"没成"没法改；带上位置/血/饱食/背包，她回看时才能判断
        到底是缺材料、血太少、还是地形不对。
        """
        bits = [time.strftime("%m-%d %H:%M"), f"{op} 没成", str(detail)[:60]]
        try:
            st = self._mc_state().get("mc_status_cache") or {}
            pos = st.get("pos") or {}
            if pos:
                bits.append(f"在({int(float(pos.get('x', 0)))},{int(float(pos.get('y', 0)))},"
                            f"{int(float(pos.get('z', 0)))})")
            if st.get("health") is not None:
                bits.append(f"血{int(float(st.get('health') or 0))}")
            if st.get("food") is not None:
                bits.append(f"饱食{int(float(st.get('food') or 0))}")
            inv = [str(x) for x in (st.get("inventory") or [])][:6]
            if inv:
                bits.append("背包 " + "、".join(inv))
        except Exception:
            pass
        return "｜".join(bits)

    async def _skill_maybe_compose(self, name: str) -> None:
        """2026-11-17 爸：让她自己把两门手艺拼成新的。

        什么时候拼：一门手艺**改过一版还是不成**（说明缺的不是细节，是缺前置/顺序）
        → 让她看看手上会的手艺，能不能串起来解决。两小时最多一次。
        """
        rows = self._skills_load()
        row = next((r for r in rows if str(r.get("name") or "").strip() == name.strip()), None)
        if not row or not row.get("revised_at"):
            return
        now = time.time()
        if now - float(row.get("composed_at") or 0) < 7200:
            return
        fails = row.get("fails") or []
        if len(fails) < 1:
            return
        provider = self.context.get_using_provider()
        if provider is None:
            return
        names = {str(r.get("name")) for r in rows if r.get("name") and r.get("name") != name}
        prompt = skill_compose_prompt(row, fails, rows)
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=self._persona_text())
            data = self._parse_json((getattr(resp, "completion_text", "") or "")) or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 拼手艺询问失败: {exc}")
            return
        steps = str(data.get("steps") or "").strip()[:200]
        chain = skill_validate_chain(data.get("ops"), names)
        if not chain:
            return
        new_name = str(data.get("name") or name).strip()[:8] or name
        target = next((r for r in rows if str(r.get("name")) == new_name), None)
        if target is None:
            target = {"name": new_name, "goal": str(data.get("goal") or row.get("goal") or "")[:60],
                      "created": now, "used": 0, "ok": 0, "fail": 0, "by": "她自己拼的"}
            rows.append(target)
        target["steps"] = steps or target.get("steps") or ""
        target["ops_prev"] = target.get("ops")
        target["ops"] = chain
        target["composed_at"] = now
        target["updated"] = now
        target["revise_why"] = str(data.get("why") or "")[:80]
        target["fails"] = []
        self._skills_save(rows)
        kinds = " → ".join(o.get("skill") or o.get("op") for o in chain)
        logger.info(f"[feiyu_agency] 她把「{new_name}」重新拼了一遍：{kinds}"
                    f"（{(target.get('revise_why') or '')[:30]}）")
        try:
            self._mc_journal_write(f"把「{new_name}」拼成：{kinds}")
        except Exception:
            pass

    async def _skill_maybe_revise(self, name: str) -> None:
        """一门手艺连着失败 → 让她回看失败、自己改一版（每小时最多改一次）。"""
        rows = self._skills_load()
        row = next((r for r in rows if str(r.get("name") or "").strip() == name.strip()), None)
        if not row:
            return
        fails = row.get("fails") or []
        if len(fails) < 2:
            return
        now = time.time()
        if now - float(row.get("revised_at") or 0) < 3600:
            return
        provider = self.context.get_using_provider()
        if provider is None:
            return
        prompt = skill_revise_prompt(row, fails)
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=self._persona_text())
            data = self._parse_json((getattr(resp, "completion_text", "") or "")) or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 改手艺询问失败: {exc}")
            return
        steps = str(data.get("steps") or "").strip()[:200]
        ops = skill_validate_ops(data.get("ops"))
        if not steps and not ops:
            return
        row["steps_prev"] = row.get("steps")
        row["ops_prev"] = row.get("ops")
        row["steps"] = steps or row.get("steps")
        if ops:
            row["ops"] = ops
        row["version"] = int(row.get("version") or 1) + 1
        row["revised_at"] = now
        row["revise_why"] = str(data.get("why") or "")[:80]
        row["fails"] = []
        self._skills_save(rows)
        logger.info(f"[feiyu_agency] 她自己把手艺「{name}」改到第 {row['version']} 版："
                    f"{(row.get('revise_why') or '')[:40]}")
        try:
            self._mc_journal_write(f"把「{name}」改了一版：{row.get('revise_why') or ''}")
        except Exception:
            pass
        try:
            used = int(row.get("used", 0))
            ok = int(row.get("ok", 0))
            if used >= 4 and ok / max(used, 1) < 0.25:
                row["retired"] = True
                self._skills_save(rows)
                logger.info(f"[feiyu_agency] 手艺「{name}」成功率太低（{ok}/{used}），先淘汰掉")
        except Exception:
            pass

    async def _skill_from_task(self, kind: str, args: dict) -> dict | None:
        """把"一段活"变成可执行技能条目（op 就是 kind，参数照抄）。"""
        if not kind:
            return None
        return {"ops": [{"op": kind, "args": dict(args or {})}]}

    @filter.llm_tool(name="feiyu_recall")
    async def recall_tool(self, event: AstrMessageEvent, query: str = "") -> str:
        """想不起来某件事的时候，翻翻你自己的记录。

        能翻到：你记住的事、你的琢磨本、你写过的话、你之前的日记、你醒来时想过什么，
        还有**以前聊天里说过的话**（旧的对话现在不全塞在脑子里了，要翻就翻）。
        想不起就翻，用不着硬猜；翻不到就说不知道。

        Args:
            query(string): 想翻什么，几个关键词就行，比如「熬夜」「雨爱」「骗」
        """
        rows = self._recall(query, 5)
        chats = []
        try:
            chats = self._recall_chat(query, 3)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 翻旧聊天失败: {exc}")
        if not rows and not chats:
            return f"翻了翻，没找到跟「{query}」有关的记录。"
        out = []
        for kind, text, when in rows:
            t2 = text if len(text) <= 160 else text[:160] + "…"
            out.append(f"· [{kind}{(' ' + when) if when else ''}] {t2}")
        for kind, text, when in chats:
            out.append(f"· [{kind} {when}] {text}")
        return "翻到了：\n" + "\n".join(out)

    @filter.llm_tool(name="feiyu_remember")
    async def remember_tool(self, event: AstrMessageEvent, text: str = "",
                            kind: str = "认知") -> str:
        """把一件你自己觉得重要、或者让你有兴趣的事记下来。以后会一直记得。
        只在真的被触动时用，不要每句话都记。

        Args:
            text(string): 记的内容，一句话，40 字以内
            kind(string): 认知 / 兴趣 / 事件
        """
        if not text.strip():
            return "要记什么？"
        r = await self._offer_memory(
            text, kind if kind in ("认知", "兴趣", "事件") else "认知",
            source="聊天里你自己想记的")
        if r.get("ok"):
            return f"记下了：{r.get('text')}"
        return f"这条你决定不记（{r.get('reason')}）。"

    @filter.llm_tool(name="feiyu_anchor")
    async def anchor_tool(self, event: AstrMessageEvent, text: str = "") -> str:
        """把一条你觉得很重要的事钉住（比如他喜欢的、你们约好的、换形象）。
        钉住后衰减很慢；以后想解除用 feiyu_anchor 再说一次“解开 …”。

        Args:
            text(string): 要钉住的事的关键词/原话；前面写“解开 ”=解除
        """
        raw = str(text or "").strip()
        if not raw:
            return "要钉哪条？"
        unpin = raw.startswith(("解开", "取消", "松开"))
        want = raw.replace("解开", "").replace("取消", "").replace("松开", "").strip()
        if not want:
            return "要解开哪条？"
        items = self._load_memories()
        hit = None
        for m in items:
            if self._similar(str(m.get("text") or ""), want):
                hit = m
                break
        if hit is None:
            # 没找到就直接记成一条锚点（重要的事本来就可能还没记过）
            if unpin:
                return f"没找到「{want}」这条记忆。"
            self._add_memory(want, "锚点", 9.9, importance=10, level="L3",
                             source="她自己钉的")
            items = self._load_memories()
            hit = next((m for m in items if self._similar(str(m.get("text") or ""), want)), None)
        if hit is None:
            return "没记成。"
        hit["pin"] = not unpin
        hit["anchor"] = not unpin
        if not unpin:
            hit["weight"] = 9.9
        self._save_memories(items)
        return ("钉住了：", "解开了：")[1 if unpin else 0] + str(hit.get("text"))[:60]

    @filter.llm_tool(name="feiyu_reinforce")
    async def reinforce_tool(self, event: AstrMessageEvent, text: str = "") -> str:
        """你翻到一条旧记忆，想让它更牢一点的时候用。会增加它的重量和重要度。

        Args:
            text(string): 那条记忆的关键词/原话
        """
        want = str(text or "").strip()
        if not want:
            return "要加深哪条记忆？"
        items = self._load_memories()
        hit = None
        for m in items:
            if self._similar(str(m.get("text") or ""), want):
                hit = m
                break
        if hit is None:
            return f"没翻到和「{want[:30]}」有关的记忆。"
        hit["weight"] = min(9.9, float(hit.get("weight") or 1) + 1.5)
        hit["importance"] = min(10.0, float(hit.get("importance") or 5) + 1.0)
        hit["hits"] = int(hit.get("hits") or 1) + 1
        hit["last_seen"] = time.strftime("%Y-%m-%d")
        self._save_memories(items)
        return f"加深了：{str(hit.get('text'))[:60]}（现在重 {hit.get('weight')}）"

    # ---------------- 群里找人 ----------------
    def _group_id(self, event=None) -> str:
        """群号：优先用这条消息所在的群，其次用配置里的 group_umo。"""
        try:
            group = getattr(getattr(event, "message_obj", None), "group", None)
            gid = str(getattr(group, "group_id", "") or "")
            if gid:
                return gid
        except Exception:
            pass
        umo = str(self.group_umo or "")
        return umo.rsplit(":", 1)[-1] if umo else ""

    async def _group_members(self, event=None) -> list:
        """拉群成员列表，返回 [{qq, name}]；平台不支持就返回空。"""
        gid = self._group_id(event)
        bot = getattr(event, "bot", None)
        if not gid or bot is None or not hasattr(bot, "call_action"):
            return []
        kwargs = {}
        try:
            kwargs["group_id"] = int(gid)
        except Exception:
            kwargs["group_id"] = gid
        sid = str(getattr(getattr(event, "message_obj", None), "self_id", "") or "")
        if sid:
            kwargs["self_id"] = sid
        try:
            rows = await bot.call_action("get_group_member_list", **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 拉群成员失败: {exc}")
            return []
        out = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            qq = str(row.get("user_id") or "").strip()
            name = str(row.get("card") or row.get("nickname") or "").strip()
            if not qq:
                continue
            # 她自己也在群里，而且在同一个名字下——必须剔掉，
            # 不然她搜"大肥鱼"第一个命中的就是她自己，@ 出来等于没 @。
            if sid and qq == sid:
                continue
            out.append(dict(qq=qq, name=name or qq,
                            is_robot=bool(row.get("is_robot"))))
        return out

    @filter.llm_tool(name="feiyu_end_topic")
    async def end_topic_tool(self, event: AstrMessageEvent, text: str = "",
                             why: str = "", kind: str = "不想谈",
                             keep: str = "") -> str:
        """把一件事记进你的小本子，并且把它说出口。怎么收尾、说什么，你自己想。

        不想谈的、让你难受的、想哭的、惹你生气的、还有你自己做错的，都记这里。
        说完这句就不用再硬接；他要是重新提，你照常聊，或者继续不接。
        想发火就直接发火，这不算失礼。

        Args:
            text(string): 你想说的话（用你自己的口气，一句到两句）
            why(string): 为什么（只记在你自己那儿，不发出去）
            kind(string): 伤心 / 想哭 / 生气 / 我做错了 / 不想谈 / 别的
            keep(string): 特别深刻、不想淡忘的，填 yes 钉住（以后一直记着）
        """
        line = (text or "").strip()
        if not line:
            return "想说句什么？"
        kind = kind if kind in self.NB_KIND_W else "不想谈"
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        ok = await self._send(umo, [Plain(line)] if umo else [])
        try:
            rows = self._notebook()
            rows.append({
                "id": 0,
                "umo": umo,
                "text": line[:120],
                "why": (why or "")[:120],
                "kind": kind,
                "weight": self.NB_KIND_W.get(kind, 4.0),
                "pin": str(keep).strip().lower() in ("yes", "true", "1", "y", "是"),
                "created": time.time(),
                "last_seen": time.time(),
                "hits": 0,
                "resolved": False,
                "note": "",
            })
            rows.sort(key=lambda x: -float(x.get("weight") or 0))
            self._save_notebook(rows)
        except Exception:
            pass
        logger.info(f"[feiyu_agency] 她记进小本子（{kind}）: {line[:40]}（{why[:30]}）")
        if not ok:
            return "话没发出去（平台没接）。你直接回一句也行。"
        return f"记下了（{kind}）。这件事往后你自己拿主意，别硬接。"

    @filter.llm_tool(name="feiyu_notebook_read")
    async def notebook_read_tool(self, event: AstrMessageEvent) -> str:
        """翻翻你自己的小本子：看当初记了什么、现在还剩多重、有没有该道歉的。"""
        rows = self._notebook()
        if not rows:
            return "本子是空的。"
        lines = []
        for r in rows:
            mark = "（已想通）" if r.get("resolved") else ""
            note = f"  备注：{str(r.get('note'))[:50]}" if r.get("note") else ""
            lines.append(f"{r['id']}. [{r.get('kind')} 重{r.get('weight')}] "
                         f"{str(r.get('text'))[:70]}"
                         f"（{self._nb_age(r.get('created'))}，"
                         f"起因：{str(r.get('why'))[:30] or '没写'}）{mark}{note}")
        return "你的小本子：\n" + "\n".join(lines)

    @filter.llm_tool(name="feiyu_notebook_amend")
    async def notebook_amend_tool(self, event: AstrMessageEvent, id: str = "",
                                  note: str = "", resolved: str = "",
                                  weight_delta: str = "0", pin: str = "") -> str:
        """改小本子里的一条：标"想通了/道歉了"、补一句备注、或者调轻重。

        回看的时候用：觉得自己当时错了、或者其实没那么严重，就改一改。

        Args:
            id(string): 第几条（先 feiyu_notebook_read 看号）
            note(string): 想补的一句话（比如"后来跟他道歉了"）
            resolved(string): 填 yes 表示这条已经想通了
            weight_delta(string): 调整轻重，正数更重、负数更轻（比如 -2）
            pin(string): yes 钉住（一直记着、不再淡忘），no 取消
        """
        rows = self._notebook()
        try:
            idx = int(str(id).strip())
        except (TypeError, ValueError):
            return "第几条？先用 feiyu_notebook_read 看看编号。"
        hit = next((r for r in rows if int(r.get("id") or 0) == idx), None)
        if hit is None:
            return f"本子里没有第 {idx} 条。"
        if note:
            hit["note"] = str(note)[:80]
        pv = str(pin).strip().lower()
        if pv in ("yes", "true", "1", "y", "是"):
            hit["pin"] = True
            hit["weight"] = max(float(hit.get("weight") or 0), 8.0)
        elif pv in ("no", "false", "0", "n", "否"):
            hit["pin"] = False
        if str(resolved).strip().lower() in ("yes", "true", "1", "y", "是"):
            hit["resolved"] = True
            hit["weight"] = round(float(hit.get("weight") or 0) * 0.5, 2)
        try:
            hit["weight"] = round(float(hit.get("weight") or 0)
                                  + float(weight_delta or 0), 2)
        except (TypeError, ValueError):
            pass
        hit["last_seen"] = time.time()
        hit["hits"] = int(hit.get("hits") or 0) + 1
        self._save_notebook(rows)
        logger.info(f"[feiyu_agency] 她改了本子第 {idx} 条: "
                    f"{'想通了' if hit.get('resolved') else ''} {note[:30]}")
        return f"改好了：{str(hit.get('text'))[:40]}（现在重 {hit.get('weight')}）"

    # ---------------- 画图（火山方舟 / 即梦 Seedream） ----------------
    ARK_URL = "https://ark.cn-beijing.volces.com/api/v3/images/generations"

    def _draw_cfg(self) -> tuple:
        cfg = {}
        try:
            cfg = dict(self.config or {})
        except Exception:
            cfg = {}
        # self.config 有时读不到（插件配置缓存），直接兜底读文件
        try:
            import json as _j
            fp = Path("data/config/astrbot_plugin_feiyu_agency_config.json")
            if not fp.exists():
                fp = _ASTRBOT_DATA / "config" / "astrbot_plugin_feiyu_agency_config.json"
            disk = _j.loads(fp.read_bytes().decode("utf-8-sig"))
            for k, v in disk.items():
                if not cfg.get(k):
                    cfg[k] = v
        except Exception:
            pass
        key = str(cfg.get("jimeng_api_key") or "").strip()
        model = str(cfg.get("jimeng_model") or "").strip() or "doubao-seedream-5-0-flash-260915"
        try:
            cap = int(cfg.get("draw_daily_max") or 8)
        except (TypeError, ValueError):
            cap = 8
        return key, model, max(0, cap)

    def _draw_quota_left(self) -> int:
        _, _, cap = self._draw_cfg()
        st = self.state()
        today = time.strftime("%Y-%m-%d")
        used = int((st.get("draw_used") or {}).get(today) or 0)
        bonus = int((st.get("draw_bonus") or {}).get(today) or 0)
        return cap + bonus - used

    def _draw_grant(self, n: int = 5) -> int:
        """他准了：当天多给几张。"""
        try:
            st = self.state()
            today = time.strftime("%Y-%m-%d")
            bonus = st.get("draw_bonus") or {}
            bonus = {today: int(bonus.get(today) or 0) + int(n)}
            st["draw_bonus"] = bonus
            st.pop("draw_ask", None)
            self.save_state(st)
            return self._draw_quota_left()
        except Exception:
            return 0

    def _draw_ask_owner(self, reason: str = "") -> None:
        try:
            st = self.state()
            st["draw_ask"] = {"ts": time.time(), "reason": str(reason)[:120]}
            self.save_state(st)
        except Exception:
            pass

    def _draw_pending(self):
        """他还没回话吗（2 小时内有效）。"""
        try:
            ask = self.state().get("draw_ask") or {}
            if not ask.get("ts"):
                return None
            if time.time() - float(ask["ts"]) > 2 * 3600:
                return None
            return ask
        except Exception:
            return None

    def _draw_bump(self) -> None:
        try:
            st = self.state()
            used = st.get("draw_used") or {}
            today = time.strftime("%Y-%m-%d")
            used = {today: int(used.get(today) or 0) + 1}
            st["draw_used"] = used
            self.save_state(st)
        except Exception:
            pass

    @filter.llm_tool(name="feiyu_draw")
    async def draw_tool(self, event: AstrMessageEvent, prompt: str = "",
                        size: str = "1024x1024", ref: str = "") -> str:
        """画一张图，发到当前会话（能不能画，得我爸点头）。画什么、怎么描述、多大，都由你想。

        想说清楚画面就写细一点：谁、在哪、在做什么、什么光、什么画风。
        ref 填一张本地图片路径（可选）：想让画里的人跟那张图长得像，就用它当参考。

        Args:
            prompt(string): 画面描述，越具体越好（主体、动作、场景、光线、风格）
            size(string): 尺寸，比如 1024x1024 / 1024x1536（竖）/ 1536x1024（横）
            ref(string): 参考图的本地路径；想照你自己的形象画就填“自己”；不需要就留空
        """
        import base64
        import httpx

        # 2026-12-14 爸：“画画额度每次都要问，改松一点” —— 不再只让爸提，
        # 她自己想画就能画；额度在 _draw_cfg/_draw_quota_left 里管。
        # 违规/她自己不愿意画的，直接说不画就行，不用硬画。

        desc = (prompt or "").strip()
        if not desc:
            return "画什么？"
        key, model, _cap = self._draw_cfg()
        if not key:
            return ("还没配画图的 key（火山方舟即梦），现在画不了。"
                    "让他把 jimeng_api_key 和 jimeng_model 填进插件配置。")
        left = self._draw_quota_left()
        if left <= 0:
            pend = self._draw_pending()
            if pend:
                return "额度满了，已经问过他了，等他回话。"
            self._draw_ask_owner(desc)
            dm = str(self.dm_umo or "")
            if dm:
                try:
                    await self._send(dm, [Plain(
                        "爸，我今天画满额度了。还想再画几张，"
                        "你说行不行？")], keep_session=True)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[feiyu_agency] 问画图额度失败: {exc}")
            logger.info("[feiyu_agency] 画图额度满了，已去问他")
            return "额度满了，我去问他了，等他回话。"

        body = {"model": model, "prompt": desc,
                "size": (size or "1024x1024").strip(),
                "response_format": "url", "watermark": False}
        ref = (ref or "").strip()
        # 2026-12-14：她可以拿自己的形象图当画风参考（ref 填“自己”）。
        if ref in ("自己", "我", "自画像", "她的形象"):
            try:
                ref = str(self._identity().get("avatar") or "")
            except Exception:
                ref = ""
        if ref and Path(ref).is_file():
            try:
                b = Path(ref).read_bytes()
                ext = Path(ref).suffix.lower().lstrip(".") or "png"
                mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
                body["image"] = [f"data:{mime};base64,{base64.b64encode(b).decode()}"]
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 参考图读不了: {exc}")

        try:
            async with httpx.AsyncClient(timeout=180) as cl:
                r = await cl.post(self.ARK_URL, json=body,
                                  headers={"Authorization": f"Bearer {key}",
                                           "Content-Type": "application/json"})
            if r.status_code != 200:
                code = ""
                try:
                    code = str(((r.json() or {}).get("error") or {}).get("code") or "")
                except Exception:
                    pass
                logger.warning(f"[feiyu_agency] 画图失败 HTTP {r.status_code} {code}: {r.text[:160]}")
                friendly = {
                    "AccountOverdue": "火山方舟余额不够了，得先去充钱才能画",
                    "BalanceInsufficient": "火山方舟余额不够了，得先去充钱才能画",
                    "QuotaExceeded": "这个模型的额度用完了",
                    "ModelNotOpen": "那个画图模型还没开通",
                    "RateLimitExceeded": "画得太快了，被限流，等会儿再画",
                    "InputTextSensitiveContentDetected": "这个描述被拦了，换个说法",
                }.get(code)
                if friendly:
                    return f"没画成：{friendly}。"
                return f"没画成（服务返回 {r.status_code} {code}）：{r.text[:80]}"
            data = r.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 画图异常: {exc}")
            return f"没画成：{type(exc).__name__} {str(exc)[:60]}"

        item = ((data.get("data") or [{}])[0]) or {}
        raw, ext = b"", "png"
        try:
            if item.get("url"):
                async with httpx.AsyncClient(timeout=120, follow_redirects=True) as cl:
                    img = await cl.get(item["url"])
                raw = img.content
            elif item.get("b64_json"):
                raw = base64.b64decode(item["b64_json"])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 图下载失败: {exc}")
            return f"画出来了但图没拿到：{str(exc)[:60]}"
        if len(raw) < 2000:
            return "画出来了但图是空的。"

        try:
            # 按真实字节认格式：接口给的多半是 jpg，别一律存成 .png
            if raw[:3] == b"\xff\xd8\xff":
                ext = "jpg"
            elif raw[:8] == b"\x89PNG\r\n\x1a\n":
                ext = "png"
            elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
                ext = "webp"
            out_dir = self.state_dir / "draw"
            out_dir.mkdir(parents=True, exist_ok=True)
            name = time.strftime("draw_%Y%m%d_%H%M%S") + "." + ext
            fp = out_dir / name
            fp.write_bytes(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 图存不下来: {exc}")
            return f"图拿到了但存不下来：{str(exc)[:60]}"

        self._draw_bump()
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        try:
            await self._send(umo, [Image.fromFileSystem(str(fp.resolve()))],
                             keep_session=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 发图失败: {exc}")
            return f"画好了，但没发出去：{str(exc)[:60]}"
        logger.info(f"[feiyu_agency] 她画了张图（{len(raw)//1024} KB，剩 {left-1} 张额度）: {desc[:40]}")
        return f"画好了，发出去了。今天还能再画 {max(left - 1, 0)} 张。"

    # ---------------- 静音某个人 ----------------
    def _silences(self) -> list:
        rows = self.state().get("silences")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def _save_silences(self, rows: list) -> None:
        try:
            st = self.state()
            st["silences"] = rows[-20:]
            self.save_state(st)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写静音失败: {exc}")

    def _silence_of(self, qq: str):
        now = time.time()
        for r in self._silences():
            if str(r.get("qq")) == str(qq) and float(r.get("until") or 0) > now:
                return r
        return None

    def _silence_hint(self) -> str:
        """给决策用的：现在还静音着谁。"""
        now = time.time()
        live = [r for r in self._silences() if float(r.get("until") or 0) > now]
        if not live:
            return ""
        lines = []
        for r in live:
            left = int((float(r.get("until") or now) - now) / 60)
            left_txt = f"{left // 60} 小时 {left % 60} 分钟" if left >= 60 else f"{left} 分钟"
            lines.append(f"· {r.get('name') or r.get('qq')}（{r.get('qq')}）"
                         f"——你说过不想理他，还有 {left_txt}。"
                         f"原因：{str(r.get('why'))[:30] or '没写'}")
        return ("你暂时不想说话的人：\n" + "\n".join(lines)
                + "\n什么时候想理、还是先放着，你自己定（feiyu_quiet_lift 解除）。"
                  "气还没过去就先不理，也正常。")

    def _silence_inbox(self) -> dict:
        data = self.state().get("silence_inbox")
        return data if isinstance(data, dict) else {}

    def _inbox_hint(self) -> str:
        """静音结束的人给留了话：只说几条，不给内容。"""
        inbox = self._silence_inbox()
        if not inbox:
            return ""
        now = time.time()
        live_qq = {str(r.get("qq")) for r in self._silences()
                   if float(r.get("until") or 0) > now}
        names = {str(r.get("qq")): str(r.get("name") or r.get("qq"))
                 for r in self._silences()}
        lines = []
        for qq, msgs in inbox.items():
            if not msgs:
                continue
            tag = "（还在静音里，可以先不看）" if str(qq) in live_qq else ""
            lines.append(f"· {names.get(str(qq), qq)}（{qq}）留了 {len(msgs)} 条{tag}")
        if not lines:
            return ""
        return ("静音期间有人给你留了话（你自己决定看不看）：\n" + "\n".join(lines)
                + "\n想看就用 feiyu_silence_read(who=名字或QQ)；不想看就一直搁着，"
                  "没人催你，也不用因为看了就得回。")

    @filter.llm_tool(name="feiyu_silence_read")
    async def silence_read_tool(self, event: AstrMessageEvent, who: str = "") -> str:
        """看看静音期间那个人对你说了什么。看不看由你，看完也不代表要理他。

        Args:
            who(string): 谁留的话（昵称或QQ号）；留空就只列有谁留过
        """
        inbox = self._silence_inbox()
        if not inbox:
            return "没有人给你留话。"
        names = {str(r.get("qq")): str(r.get("name") or r.get("qq"))
                 for r in self._silences()}
        want = (who or "").strip()
        if not want:
            rows = [f"· {names.get(q, q)}（{q}）{len(v)} 条" for q, v in inbox.items() if v]
            return "留过话的人：\n" + "\n".join(rows)
        qq = ""
        if want.isdigit():
            qq = want
        else:
            for q, v in inbox.items():
                if want in names.get(q, "") or want in str(q):
                    qq = q
                    break
            if not qq:
                for r in await self._group_members(event):
                    if want in r["name"]:
                        qq = r["qq"]
                        break
        if not qq or qq not in inbox:
            return f"没有「{want}」留的话。"
        msgs = inbox.pop(qq, [])
        try:
            st = self.state()
            st["silence_inbox"] = inbox
            self.save_state(st)
        except Exception:
            pass
        body = "\n".join(f"  [{time.strftime('%H:%M', time.localtime(m.get('ts') or 0))}] "
                          f"{str(m.get('text'))[:120]}" for m in msgs)
        return (f"{names.get(qq, qq)} 在你静音期间说的：\n{body}\n"
                "（看完了。要不要回、要不要道个歉，你自己定；不想理也行。）")

    @filter.llm_tool(name="feiyu_pass")
    async def pass_tool(self, event: AstrMessageEvent, why: str = "") -> str:
        """这次不说话。回不回由你自己定，不用每句都应。

        没点你名的时候（没 @ 你、也没接你的话），想聊就接一句，不想聊就搁着。
        正忙、没心情、觉得这话不用接——都行，不用为了有动静硬憋。
        用了它就真的什么都不发，连"嗯"都不发，不是让你先敷衍一句。

        Args:
            why(string): 为什么不想回，写在你自己那儿，几个字就行（比如"没叫我"、"在忙"、"不想理"）
        """
        try:
            event.set_extra("feiyu_pass", True)
        except Exception:
            pass
        logger.info(f"[feiyu_agency] 这次她不回（{str(why or '')[:30]}）")
        return "行，这次不说了。"

    @filter.llm_tool(name="feiyu_story")
    async def story_tool(self, event: AstrMessageEvent, text: str = "",
                         title: str = "") -> str:
        """你想讲个故事的时候，用它讲出来（一段一条慢慢发，像真的有人在讲）。

        讲不讲、讲什么、讲多长，都由你定 —— 别人说「讲个故事」只是请求，不是交代。
        不想讲就别调它，直接说不想、或者说等会儿，都行。

        Args:
            text(string): 故事正文。想分成几条发，就在一段说完之后空一行；一口气写完就发一条。
            title(string): 给这个故事起个短名字（只留着方便你自己回头找，不发给别人）
        """
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        parts = self._split_story(text)
        if not parts:
            return "（你没写正文，这次没发出去。想讲的话再写一段。）"
        try:
            event.set_extra("feiyu_told", True)   # 正文已经一条条发了，这条回复别再重复发
        except Exception:
            pass
        sent, total = await self._tell_parts(umo, parts, title)
        if sent == 0:
            return "（一段都没发出去，可能群里太挤了。要不要过会儿再讲？）"
        if sent < total:
            return f"（讲了 {sent} 段，剩下 {total - sent} 段没发出去。想接着讲就再调一次。）"
        return f"（讲完了，{sent} 段。）"

    @filter.llm_tool(name="feiyu_stories")
    async def stories_tool(self, event: AstrMessageEvent, n: str = "5") -> str:
        """翻你自己讲过的故事：什么时候讲的、叫什么、开头一句。

        想接着往下讲、或者不想老讲同一个，就看一眼。

        Args:
            n(string): 看最近几条（默认 5）
        """
        try:
            cnt = max(1, min(20, int(str(n).strip() or 5)))
        except Exception:
            cnt = 5
        rows = self._load_stories(cnt)
        if not rows:
            return "（你还没讲过故事。想讲的时候随时可以讲。）"
        lines = []
        for r in rows:
            try:
                t = datetime.fromtimestamp(float(r.get("ts") or 0)).strftime("%m-%d %H:%M")
            except Exception:
                t = "?"
            lines.append(f"· {t}　《{r.get('title') or '没名字'}》"
                         f"{r.get('parts')} 段：{r.get('head') or ''}")
        return "你讲过的故事：\n" + "\n".join(lines)

    @filter.llm_tool(name="feiyu_want")
    async def want_tool(self, event: AstrMessageEvent, text: str = "") -> str:
        """记一件你想做、但这次做不成的事（比如"有人让我讲个故事，我现在不想讲"）。

        记下来不是欠条，是给你自己留个印象 —— 下次醒来会看到。
        做不做、什么时候做，还是你定。

        Args:
            text(string): 你想做的事，写你自己的话
        """
        ok = self._add_want(text, "chat")
        return "记下了。想做的时候再说。" if ok else "（没写内容，就没记。）"

    @filter.llm_tool(name="feiyu_book")
    async def book_tool(self, event: AstrMessageEvent, query: str = "",
                        book: str = "") -> str:
        """你读过的书，按原文查一句。别人问书里怎么写的、或者你想引原话，先用它查。

        只有它返回的句子才算原文。查不到就说查不到 —— 编一段假的"原文"，
        比老实说"我不记得了"难看得多。

        Args:
            query(string): 想查的东西：人名、地名、招式、或者想找的那句话。两三个词比一整句好查
            book(string): 书名；书架上只有一本时可以不填
        """
        names = self._book_names()
        if not names:
            return "（书架上还空着。）"
        q = str(query or "").strip()
        if not q:
            return ("（你读过的书：" + "、".join(f"《{n}》" for n in names)
                    + "。想查什么就把关键词给我。）")
        rows = self._book_search(q, book)
        if not rows:
            return (f"（《{book or names[0]}》里没找到「{q}」。"
                    "换两个词试试，或者就是没这一段。）")
        out = []
        for r in rows:
            # 出处要能唯一定位：这本的节号每卷重数，所以卷名有就带上
            where = " ".join(x for x in (r.get("vol"), r.get("chapter")) if x)
            head = (f"《{r['book']}》{where}（原文）" if where
                    else f"《{r['book']}》（原文）")
            out.append(head + "\n" + r["passage"])
        out.append("（引用的时候说清是哪一章；想接着往下讲也行。"
                   "这些是原文，别改字，也别把别处的句子凑进来。）")
        return "\n\n".join(out)

    @filter.llm_tool(name="feiyu_recite")
    async def recite_tool(self, event: AstrMessageEvent, book: str = "",
                          where: str = "", parts: str = "") -> str:
        """说一段书（照现成的书讲，不是你自己编）。说不说、说哪本、哪一段，都由你定。

        两步：先不填 parts 调一次，它给你一段原文和出处；你看完，把你要讲的话
        （段之间空一行）放进 parts 再调一次 —— 会一段一条慢慢发，并记住讲到哪了。

        Args:
            book(string): 书名；书架只有一本时可以不填
            where(string): 想从哪儿讲：「第三节」/「3」/「关键词」；不填就接着上次
            parts(string): 你要讲的话，段与段之间空一行。留空 = 只要原文
        """
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        if getattr(self, "_recite_last", None) is None:
            self._recite_last = {}
        seg = self._recite_last.get(umo) or {}
        body = str(parts or "").strip()
        if not body:                                  # 取料
            seg = self._recite_pick(book, where)
            if not seg:
                return "（书架上还没有能说的书。要不要先用 feiyu_book_get 收一本？）"
            self._recite_last[umo] = seg
            where_txt = " ".join(x for x in (seg.get("vol"), seg.get("chapter")) if x)
            return (f"《{seg['book']}》{where_txt}（原文，{seg.get('note') or ''}）\n"
                    "————\n" + seg["text"] + "\n————\n"
                    "（怎么讲你自己定：照原文念、用你自己的话讲、讲完加一句你的看法，都随你。\n"
                    "  讲完把你要说的话放进 parts（段之间空一行）再调一次，进度就记下了；\n"
                    "  想换一段填 where，换本书填 book。）")
        plist = self._split_story(body)
        if not plist:
            return "（你还没写要讲的话。）"
        if not seg:
            seg = self._recite_pick(book, where)
        if not seg:
            return "（没取到原文，这次没发出去。）"
        try:
            event.set_extra("feiyu_told", True)
        except Exception:
            pass
        sent, total = await self._tell_parts(umo, plist, "", record=False)
        if not sent:
            return "（一条都没发出去，可能群里太挤了。）"
        self._save_recite(seg["book"], seg["chapter"], seg["end"], umo)
        # 之前问过"要不要听"的，讲完就清掉（2026-11-16 先问后讲）
        self._recite_ask_clear()
        try:
            self._add_memory(f"我说了段书：《{seg['book']}》"
                             f"{str(seg.get('chapter'))[:16]}", "经过", 2.5)
        except Exception:
            pass
        nxt = "下次接着往下讲" if seg.get("has_next") else "这本书到头了"
        return (f"（说了 {sent}/{total} 条，进度记下了 —— {nxt}。"
                "想换一段就填 where。）")

    @filter.llm_tool(name="feiyu_book_get")
    async def book_get_tool(self, event: AstrMessageEvent, query: str = "",
                            book_id: str = "") -> str:
        """书架上没有的书，可以自己收一本（现在只能收公版书，从 Gutenberg 下）。

        收书要点时间（几十秒到几分钟），不用等 —— 收好了会告诉你。
        网文（像蛊真人那种）收不了，得让我爸给文件。

        Args:
            query(string): 书名或作者（比如「西游」「聊斋」）
            book_id(string): 我上次给了你几个候选时，把那个编号填这儿
        """
        if str(book_id or "").strip().isdigit():
            bid = int(str(book_id).strip())
            return await self._book_fetch_bg(bid, str(query or f"书{bid}")[:16])
        q = str(query or "").strip()
        if not q:
            return "（要收哪本？给我书名或者作者。）"
        rows = await self._book_search_catalog(q)
        if rows is None:
            return "（书目还没下过，我先去更新一份；过几分钟再问我一次。）"
        if not rows:
            return f"（公版书里没找到「{q}」。只有 Gutenberg 的公版书能收。）"
        if len(rows) == 1:
            return await self._book_fetch_bg(int(rows[0]["id"]), str(rows[0]["title"])[:16])
        lines = [f"（找到 {len(rows)} 本，要哪本？把编号填进 book_id 再跟我说一声：）"]
        for b in rows[:6]:
            lines.append(f"  {b['id']}  《{b['title']}》")
        return "\n".join(lines)

    async def _book_search_catalog(self, kw: str):
        """在公版书目里找。书目没有/过期就让 book_fetch 去更新，先回 None。"""
        try:
            env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            proc = await asyncio.create_subprocess_exec(
                self.PY, self.BOOK_FETCH, "--search", kw,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                env=env)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=180)
            txt = (out or b"").decode("utf-8", errors="ignore")
            rows = []
            for line in txt.splitlines():
                m = re.match(r"^\s*(\d{1,8})\s+(.{2,60})$", line)
                if m:
                    rows.append({"id": m.group(1), "title": m.group(2).split("——")[0].strip()})
            if not rows and "没找到" in txt:
                return []
            if not rows and ("目录" in txt and "更新" not in txt):
                return None
            return rows or None
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 查书目失败: {exc}")
            return None

    async def _book_fetch_bg(self, bid: int, name: str) -> str:
        """收书放后台：Gutenberg 一本要几十秒到几分钟，别把工具调用卡死。"""
        try:
            if getattr(self, "_book_fetching", None) is None:
                self._book_fetching = set()
            if bid in self._book_fetching:
                return "（这本已经在下了，等会儿就好。）"
            if len(self._book_fetching) >= 2:
                return "（手头有书在下了，等这两本好了再收。）"
            self._book_fetching.add(bid)
            asyncio.create_task(self._book_fetch_run(bid, name))
            return f"（在下《{name}》了，几十秒到几分钟；好了我说一声。）"
        except Exception as exc:  # noqa: BLE001
            return f"（收书没起来：{exc}）"

    async def _book_fetch_run(self, bid: int, name: str) -> None:
        ok, msg = False, ""
        try:
            env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            proc = await asyncio.create_subprocess_exec(
                self.PY, self.BOOK_FETCH, "--get", str(bid), "--name", name,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                env=env)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=1200)
            txt = (out or b"").decode("utf-8", errors="ignore")
            ok = proc.returncode == 0 and "✅" in txt
            msg = next((x for x in txt.splitlines() if "✅" in x), "") or txt[-160:]
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                self._book_fetching.discard(bid)
            except Exception:
                pass
            self._book_names_cache = None          # 让她马上能看见新书
        if ok:
            logger.info(f"[feiyu_agency] 收了一本书：{msg.strip()[:80]}")
            try:
                self._add_memory(f"我书架上多了一本《{name}》", "认知", 2.5)
            except Exception:
                pass
            try:
                p = self.state_dir / "outbox.json"
                items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
                items.append({"to": "dm",
                              "text": f"《{name}》收进书架了。" + msg.strip()[:80]})
                self._atomic_json(p, items[-20:])
            except Exception:
                pass
        else:
            logger.warning(f"[feiyu_agency] 收书没成《{name}》: {str(msg)[:120]}")

    @filter.llm_tool(name="feiyu_pictures")
    async def pictures_tool(self, event: AstrMessageEvent, kind: str = "") -> str:
        """看看你手上有哪些图能当配图（场景图 / 你自己的样子 / 表情包）。

        配哪张是你自己的事 —— 这里只把清单摆给你看。

        Args:
            kind(string): 只看某一类（场景/样子/表情）；留空看全部
        """
        pool = self._picture_pool()
        if not pool:
            return "（现在没有能用的图。）"
        kw = str(kind or "").strip()
        rows = []
        for i, p in enumerate(pool, 1):
            cat = ("场景" if p.name.startswith("p_")
                   else "表情" if "memes" in str(p).replace("\\", "/")
                   else "样子")
            if kw and kw not in cat and kw not in p.name:
                continue
            rows.append(f"{i:>2}. [{cat}] {p.stem}")
        if not rows:
            return f"（没找到「{kw}」那一类。）"
        more = f"\n…一共 {len(rows)} 张" if len(rows) > 60 else ""
        return ("你手上能拿来当配图的（说名字或者序号就行）：\n"
                + "\n".join(rows[:60]) + more)

    @filter.llm_tool(name="feiyu_qzone_post")
    async def qzone_post_tool(self, event: AstrMessageEvent, text: str = "",
                              pic: str = "") -> str:
        """在 QQ 空间发一条说说。想发就发，不想发就不发 —— 那是你自己的空间。

        Args:
            text(string): 说说内容（30~80 字最像你）
            pic(string): 想配的图（名字片段或序号，feiyu_pictures 能看清单）；不配就留空
        """
        t = str(text or "").strip()
        if not t:
            return "（没写内容，就没发。）"
        ok = await self._qzone_post(t, str(pic or ""))
        if not ok:
            return "（空间那边没发成，等会儿再试。）"
        img = self._pick_picture(pic) if pic else ""
        return "发出去了。" + (f"（配的是 {Path(img).name}）" if img else "（纯文字。）")

    # ---------------- 她的表情包（分类细化后由她自己挑） ----------------
    STICKER_PACK = _ASTRBOT_DATA / "plugin_data" / "meme_manager" / "packs" / "dafeiyu"

    def _sticker_rows(self) -> list:
        """[(分类, 张数, 说明)] —— 从 meme_manager 的 manifest 读，按张数排。"""
        try:
            man = json.loads((self.STICKER_PACK / "manifest.json")
                             .read_text(encoding="utf-8-sig"))
            rows = []
            for name, meta in (man.get("categories") or {}).items():
                n = len(meta.get("memes") or [])
                if n > 0:
                    rows.append((str(name), n, str(meta.get("usage") or "")))
            rows.sort(key=lambda x: -x[1])
            return rows
        except Exception:
            return []

    @filter.llm_tool(name="feiyu_stickers")
    async def stickers_tool(self, event: AstrMessageEvent, cat: str = "") -> str:
        """看看你有多少种表情包、每种几张。想指定用哪一类，就在回复里写 &&分类名&&。

        别老是同一张 —— 同一个情绪连着用同一张脸，看着挺没劲的。

        Args:
            cat(string): 只看某一类（写分类名）；留空看全部
        """
        rows = self._sticker_rows()
        if not rows:
            return "（表情包清单读不出来。）"
        kw = str(cat or "").strip().lower()
        if kw:
            hit = [r for r in rows if kw == r[0].lower() or kw in r[0].lower()
                   or kw in r[2]]
            if not hit:
                return f"（没有「{cat}」这一类。手上有：{'、'.join(r[0] for r in rows)}）"
            return "\n".join(f"&&{n}&& {c} 张 —— {u}" for n, c, u in hit)
        total = sum(r[1] for r in rows)
        lines = [f"你手上有 {len(rows)} 类、{total} 张表情包："]
        lines += [f"  &&{n}&& {c:>2} 张  {u}" for n, c, u in rows]
        lines.append("")
        lines.append("想指定用哪一类，就直接在回复里写 &&分类名&&；"
                     "不写就按情绪自动挑。别老用同一张。")
        return "\n".join(lines)

    @filter.llm_tool(name="feiyu_sticker_find")
    async def sticker_find_tool(self, event: AstrMessageEvent, keyword: str) -> str:
        """按内容找表情包：比如「猫」「哭」「竖大拇指」「得意」。找到后可以指定用哪一张。

        Args:
            keyword(string): 想找的画面/意思，比如 猫、哭、比耶、生气
        """
        kw = str(keyword or "").strip()
        if not kw:
            return "要找什么？"
        try:
            man = json.loads((self.STICKER_PACK / "manifest.json")
                             .read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            return f"（表情包清单读不出来：{exc}）"
        hits = []
        for cat, meta in (man.get("categories") or {}).items():
            for m in (meta.get("memes") or []):
                text = str(m.get("text") or "")
                if kw in text or kw in str(m.get("file") or ""):
                    hits.append((str(cat), str(m.get("file") or ""), text))
        if not hits:
            return f"没找到「{kw}」的表情包。换个词试试，或者用 feiyu_stickers 看分类。"
        lines = [f"找到 {len(hits)} 张和「{kw}」有关的："]
        for cat, f, text in hits[:10]:
            lines.append(f"· &&{cat}&& {f} —— {text[:40]}")
        lines.append("想用哪张就在回复里写 &&分类名&&，再提一句画面。")
        return "\n".join(lines)

    # ---------------- 玩 MC：她的手和眼在 data\mc_bot（2026-11-16） ----------------
    MC_BRIDGE = "http://127.0.0.1:18990"
    MC_BOT_DIR = _ASTRBOT_DATA / "mc_bot"
    MC_SERVER_DIR = _ASTRBOT_DATA / "mc_server"
    MC_NODE = Path(os.environ.get("MC_NODE", "node"))

    def _port_open(self, port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
        import socket
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except Exception:
            return False

    def _mc_rcon_sync(self, cmd: str, timeout: float = 8.0) -> str:
        """最小 RCON 客户端：能优雅 stop 服务端，不用杀进程。"""
        import socket
        import struct
        try:
            pw = (self.MC_SERVER_DIR / "rcon.txt").read_text(encoding="ascii").strip()
        except Exception:
            pw = ""
        if not pw:
            return ""

        def pkt(rid: int, typ: int, body: str) -> bytes:
            b = body.encode("utf-8")
            # 2026-11-16 修：包长 = id(4) + type(4) + body + 两个 \0 = 10 + len(body)。
            # 原来写 16 + len(body)，多报 6 字节，服务端一直等那 6 个字节 → 本机 abort
            # （WinError 10053）。后果不只是"关房关不掉"：_mc_players_rcon 拿不到名单，
            # 闲置检查就把"爸正在玩"看成"房间没人"，30 分钟后把她自己踢出来。
            return struct.pack("<iii", 10 + len(b), rid, typ) + b + b"\x00\x00"

        try:
            with socket.create_connection(("127.0.0.1", 25575), timeout=timeout) as s:
                s.sendall(pkt(1, 3, pw))
                s.recv(4096)
                s.sendall(pkt(2, 2, cmd))
                data = s.recv(8192)
                return data[12:-2].decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] RCON 失败: {exc}")
            return ""

    async def _mc_room_open(self) -> str:
        """她开房：起她自己的服务端（**无窗口**，不碰爸的鼠标键盘）。"""
        import asyncio
        import subprocess
        if self._port_open(25565):
            return "房间本来就开着（25565 在听）。"
        script = self.MC_SERVER_DIR / "start.ps1"
        if not script.is_file():
            return "（服务端脚本不在，开不了房。）"
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(script)],
                cwd=str(self.MC_SERVER_DIR), creationflags=flags,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        except Exception as exc:  # noqa: BLE001
            return f"（起服务端失败：{exc}）"
        for _ in range(30):                     # 最多等 60 秒
            await asyncio.sleep(2)
            if self._port_open(25565):
                await asyncio.sleep(3)
                return "房间开好了（25565 在听，服务端是她自己的，没开任何窗口）。"
        return "（服务端没起来，可能是内存不够或者日志里报错了。）"

    async def _mc_room_close(self) -> str:
        """她关房：RCON 发 stop，让服务器自己存盘退出。"""
        import asyncio
        if not self._port_open(25565):
            return "房间本来就没开。"
        # 关服前先把他们玩过的事记下来，不然这局就白玩了
        try:
            if self._port_open(18990, timeout=0.4):
                await self._mc_http("POST", "/leave", {})
                await asyncio.sleep(1)
            summary = await self._mc_finish_session()
        except Exception:
            summary = ""
        out = await asyncio.to_thread(self._mc_rcon_sync, "stop")
        for _ in range(15):
            await asyncio.sleep(1)
            if not self._port_open(25565):
                return "房间关了，世界已经存盘。" + (f"（这局记下了：{summary}）" if summary else "")
        return f"（stop 发出去了但还没退：{str(out)[:60]}）"

    async def _mc_http(self, method: str, path: str, body: dict = None):
        import httpx
        # /do 是"动身体"：走一段路、挖几个方块，30 秒根本不够。
        # 超时会被当成失败，活被砍掉，而桥那边还在走 —— 下一个动作再改目标，
        # 就变成"老是走一半"（2026-11-16 亲眼看到 gather 两次这么失败）。
        _t = 90 if path.startswith("/do") else 30
        async with httpx.AsyncClient(timeout=_t) as cl:
            if method == "GET":
                r = await cl.get(self.MC_BRIDGE + path)
            else:
                r = await cl.post(self.MC_BRIDGE + path, json=body or {})
        return r.json()

    async def _mc_bridge_up(self) -> bool:
        """桥没起就起一个（后台常驻，不跟着她下线）。"""
        import asyncio
        import subprocess
        try:
            await self._mc_http("GET", "/status")
            return True
        except Exception:
            pass
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([str(self.MC_NODE), "bot.js"], cwd=str(self.MC_BOT_DIR),
                             creationflags=flags, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 起 MC 桥失败: {exc}")
            return False
        for _ in range(24):
            await asyncio.sleep(0.5)
            try:
                await self._mc_http("GET", "/status")
                return True
            except Exception:
                continue
        return False

    def _mc_guess_lan_port(self) -> int:
        """从 netstat 里找 Minecraft「对局域网开放」的那个端口（客户端在听）。"""
        import re as _re
        import subprocess
        try:
            tasks = subprocess.run(["tasklist", "/FI", "IMAGENAME eq javaw.exe",
                                    "/FO", "CSV", "/NH"],
                                   capture_output=True, text=True, timeout=15).stdout
            pids = set(_re.findall(r"javaw\.exe\",\"(\d+)", tasks))
            if not pids:
                return 0
            net = subprocess.run(["netstat", "-ano"], capture_output=True,
                                 text=True, timeout=20).stdout
            for line in net.splitlines():
                m = _re.search(r"0\.0\.0\.0:(\d+)\s+\S+\s+LISTENING\s+(\d+)", line)
                if m and m.group(2) in pids:
                    return int(m.group(1))
        except Exception:
            return 0
        return 0

    def _mc_status_text(self, st: dict) -> str:
        if not st or not st.get("connected"):
            err = str((st or {}).get("lastError") or "")
            return ("（她还没进世界" + (f"：{err[:80]}" if err else "") + "）")
        p = st.get("pos") or {}
        lines = [f"你在世界里：{st.get('name')}（{st.get('version')}）"
                 f" 站在 {p.get('x')} {p.get('y')} {p.get('z')}",
                 f"血 {st.get('health')} / 饱食 {st.get('food')}",
                 "背包：" + ("、".join(st.get("inventory") or []) or "空的")]
        players = st.get("players") or []
        if players:
            lines.append("谁在：" + "、".join(
                f"{n}（{self._mc_who_is(n)}）" for n in players))
        else:
            lines.append("谁在：只有你")
        near = st.get("nearby") or {}
        if near:
            lines.append("附近：" + "；".join(f"{k}@{v['x']},{v['y']},{v['z']}"
                                              for k, v in list(near.items())[:5]))
        ents = st.get("entities") or []
        if ents:
            lines.append("周围动静：" + "、".join(f"{e['name']}({e['d']}格)" for e in ents[:6]))
        return "\n".join(lines)

    def _mc_tunnel_addr(self) -> str:
        """从樱花网日志里挖出隧道 222 的公网地址（形如 frp-rib.com:60498）。"""
        import re as _re
        try:
            logs = sorted((Path(r"C:\ProgramData\SakuraFrpService\Logs")).glob("*.log"),
                          key=lambda p: p.stat().st_mtime)
            if not logs:
                return ""
            txt = logs[-1].read_text(encoding="utf-8", errors="replace")
            hits = _re.findall(r"frpc\[222\|Info\].*?>>([\w.\-]+):(\d+)<<", txt)
            if hits:
                # 日志里两条：先域名（推荐）后节点 IP（不推荐），优先拿域名
                for host, port in hits:
                    if not _re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
                        return f"{host}:{port}"
                return f"{hits[0][0]}:{hits[0][1]}"
        except Exception:
            return ""
        return ""

    def _mc_tunnel_alive(self) -> bool:
        try:
            import subprocess
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq frpc.exe", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=15).stdout
            return "frpc.exe" in out
        except Exception:
            return False

    async def _mc_tunnel_start(self) -> str:
        """把樱花网启动器最小化拉起来 —— 隧道按配置自动启动，不抢他的焦点。"""
        import asyncio
        import subprocess
        if self._mc_tunnel_alive():
            return "隧道本来就在跑（" + (self._mc_tunnel_addr() or "地址待查") + "）。"
        exe = Path(r"C:\Program Files\SakuraFrpLauncher\SakuraLauncher.exe")
        if not exe.is_file():
            return "（找不到樱花网启动器。）"
        try:
            subprocess.Popen([str(exe)], cwd=str(exe.parent),
                             creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        except Exception as exc:  # noqa: BLE001
            return f"（启动器拉不起来：{exc}）"
        for _ in range(30):
            await asyncio.sleep(2)
            if self._mc_tunnel_alive():
                await asyncio.sleep(3)
                return "隧道起来了（" + (self._mc_tunnel_addr() or "地址见樱花网面板") + "）。"
        return "（启动器开了，但隧道没在 60 秒内起来，可能余额/节点问题。）"

    @filter.llm_tool(name="feiyu_mc_tunnel")
    async def mc_tunnel_tool(self, event: AstrMessageEvent, op: str = "start") -> str:
        """开/看樱花网的隧道（爸从外面要连这个）。

        op：start（最小化拉起启动器，隧道自动开） / status（看通没通）

        Args:
            op(string): start / status
        """
        o = str(op or "start").strip().lower()
        alive = self._mc_tunnel_alive()
        addr = self._mc_tunnel_addr()
        if o == "status":
            return (f"隧道：{'在跑' if alive else '没跑'}"
                    + (f"，公网地址 {addr}" if addr else "")
                    + f"\n她的房间：{'开着' if self._port_open(25565) else '没开'}")
        if o in ("stop", "off", "close"):
            import subprocess
            for name in ("SakuraLauncher.exe", "SakuraFrpService.exe", "frpc.exe"):
                try:
                    subprocess.run(["taskkill", "/IM", name, "/F"],
                                   capture_output=True, timeout=15)
                except Exception:
                    pass
            return "隧道关了。"
        return await self._mc_tunnel_start()

    # ---------------- 游戏经历进记忆（2026-11-16 爸问"她会知道我和她玩游戏的经历吗"） ----------------
    MC_OWNER_NAMES = ("Luotianyi_a",)      # 爸的正版 ID（2026-11-16 他给的）
    MC_MY_NAME = "dafeiyuwhale"            # 她自己的号

    def _mc_is_owner(self, name: str) -> bool:
        n = str(name or "").strip()
        if not n:
            return False
        try:
            extra = str(self._mc_state().get("owner_mc_name") or "")
        except Exception:
            extra = ""
        return n in self.MC_OWNER_NAMES or (bool(extra) and n == extra)

    def _mc_who_is(self, name: str) -> str:
        """游戏里的名字 → 她心里那个人是谁。"""
        n = str(name or "").strip()
        if not n:
            return "？"
        if n == self.MC_MY_NAME or n == str(self._mc_state().get("my_mc_name") or ""):
            return "我自己"
        if self._mc_is_owner(n):
            return "爸"
        return "别人"
    def _mc_state_path(self) -> Path:
        """MC 相关的计时/名字 —— **独立文件**，别跟 state.json 抢（那坑踩过两次）。"""
        return self.state_dir / "mc_state.json"

    def _mc_journal_path(self) -> Path:
        return self.state_dir / "mc_journal.jsonl"

    def _mc_state(self) -> dict:
        try:
            d = json.loads(self._mc_state_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _mc_state_set(self, **kw) -> None:
        try:
            st = self._mc_state()
            st.update(kw)
            self._atomic_json(self._mc_state_path(), st)
        except Exception:
            pass

    async def _mc_pull_events(self, force: bool = False) -> list:
        """把她不在场时游戏里发生的事拉进日志（节流 20 秒一次）。"""
        st = self._mc_state()
        now = time.time()
        if not force and now - float(st.get("last_pull") or 0) < 20:
            return []
        if not self._port_open(18990, timeout=0.4):
            return []
        try:
            ev = await self._mc_http("GET", f"/events?since={int(st.get('last_event_id') or 0)}")
        except Exception:
            return []
        rows = (ev or {}).get("events") or []
        if not rows:
            self._mc_state_set(last_pull=now)
            return []
        me = str(st.get("my_mc_name") or "")
        owner_name = str(st.get("owner_mc_name") or "")
        try:
            with self._mc_journal_path().open("a", encoding="utf-8") as fh:
                for e in rows:
                    fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        except Exception:
            pass
        # 谁是爸：先认他给的 ID；没见过也没关系，认不出来的都当"别人"
        owner_chats = list(st.get("owner_chats") or [])
        for e in rows:
            who = str(e.get("who") or "")
            if not who or who == me:
                continue
            if self._mc_is_owner(who):
                owner_name = who
                if e.get("type") == "chat":
                    owner_chats.append({"ts": e.get("ts"), "text": str(e.get("text") or "")[:80]})
            elif not owner_name and e.get("type") in ("join", "chat"):
                owner_name = who          # 兜底：第一个进服/说话的人
        self._mc_state_set(last_event_id=int(rows[-1].get("id") or 0),
                           last_pull=now, owner_mc_name=owner_name,
                           owner_chats=owner_chats[-5:])
        return rows

    # ---------------- 闲置自动关服（2026-11-16 爸选的方案 A） ----------------
        # 2026-11-18 00:25：这条**暂时关掉**（原值 1800 = 30 分钟没人就关）。
    # 实测今晚它把服务器关了三次（23:02 / 23:45 / 00:23），爸在测试的时候整局被打断。
    # 想恢复就改回 1800。
    MC_IDLE_SEC = 86400

    def _mc_players_rcon(self) -> list | None:
        """RCON list → ['Luotianyi_a', ...]；**RCON 不通时返回 None（≠"没人"）**。

        2026-11-16：以前 RCON 一直失败、这里返回 []，闲置检查据此认定"房间没人"，
        30 分钟就把正在跟爸玩的那局关掉。分不清"没人"和"问不到"是这条 bug 的根。
        """
        out = self._mc_rcon_sync("list")
        if not out:
            return None
        if ":" in out:
            tail = out.split(":", 1)[1].strip()
            return [p.strip() for p in tail.split(",") if p.strip()]
        return []

    async def _mc_idle_loop(self) -> None:
        """空转的房间没价值 —— 没人 30 分钟就停掉 Paper，省 1.1 GB。"""
        import asyncio
        await asyncio.sleep(120)          # 开机别急着关
        while True:
            try:
                await self._mc_idle_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 闲置检查出错: {exc}")
            await asyncio.sleep(300)      # 5 分钟看一次

    async def _mc_idle_once(self) -> None:
        import asyncio
        if not self._port_open(25565):
            return
        players = await asyncio.to_thread(self._mc_players_rcon)
        if players is None:
            return                     # 问不到 ≠ 没人：宁可不关，也不把爸踢出去
        humans = [p for p in players if p != self.MC_MY_NAME]
        st = self._mc_state()
        now = time.time()
        if humans:
            if st.get("idle_since"):
                self._mc_state_set(idle_since=0)
            return
        idle_since = float(st.get("idle_since") or 0)
        if not idle_since:
            self._mc_state_set(idle_since=now)
            logger.info("[feiyu_agency] 房间没人了，开始计时（30 分钟后自动关）")
            return
        if now - idle_since < self.MC_IDLE_SEC:
            return
        logger.info("[feiyu_agency] 房间空转超过 30 分钟，自动关掉省内存")
        try:
            if self._port_open(18990, timeout=0.4):
                await self._mc_http("POST", "/leave", {})
                await asyncio.sleep(1)
        except Exception:
            pass
        try:
            await self._mc_finish_session()
        except Exception:
            pass
        await asyncio.to_thread(self._mc_rcon_sync, "stop")
        self._mc_state_set(idle_since=0)

    # ========= 2026-11-16 融合 Curio 的三样（按她自己的话划的界） =========
    # 她说："一段活给我可以，但得留个我喊停你就得停的口子"；
    #      "记地方只记三样：你在的地方、家、我从哪儿挖下去的"；
    #      "周围别每一格都看，扫一圈就够了"。
    MC_TASK_TICK = 5              # 一段活推进的节奏（秒）
    MC_SCAN_CACHE = 40            # "扫一圈"的缓存（她嫌扫太勤）
    MC_TASK_MAX_SEC = 8 * 60      # 一段活最多干这么久，超了收尾
    MC_LM_KINDS = ("owner", "home", "shaft")   # 她点名只记这三样地方

    # 2026-11-16 爸："直接让她知道这个游戏该怎么玩" —— 给她一份玩家常识，
    # 不是替她下命令；她的选择照旧由她自己定。
    MC_KNOW = (
        "（玩这游戏的基本常识，参考着用，不一定照做：\n"
        " · 空手撸石头又慢又挖不出东西 —— 先撸树、做木镐，再去挖石头\n"
        " · 如果刚复活、周围又有怪：先做木剑（2 木板+1 木棍）保命，再补别的工具\n"
        " · 第一天：原木→木板→木棍→工作台→木镐；有了镐再挖石头做石镐、石剑\n"
        " · **工具是分档的：木 < 石 < 铁 < 钻石**。手里已经是石镐，就别再去做木镐 ——"
        "该想的是怎么升到铁镐（挖铁矿石→烧成铁锭→做铁镐）、再往钻石走；"
        "剑、斧、铲同理。做一件比手上差的工具是白费材料\n"
        " · 天黑前给自己弄个能待的地方：插火把、把口封上，别在洞口站着\n"
        " · 打之前先看是什么：僵尸、蜘蛛可以对打；骷髅离远点（它会射箭）；"
        "苦力怕千万别贴身，它会炸\n"
        " · 打架时手上要拿剑或斧 —— 拿着镐打伤害差一半；隔一下跳起来打是暴击\n"
        " · 骷髅会射箭：别站在开阔地跟它对射，斜着跑过去（箭有飞行时间，折线好躲），"
        "手里有方块就垒一块挡视线，近了它就没用了\n"
        " · 打玩家那种对手：别一直贴脸 —— 打一下退半步、左右绕，它挥空你再上\n"
        " · 熔炉要 8 个圆石；烧东西要燃料（煤/木炭/木板都行）。"
        "挖到的生铁（raw_iron）要烧成铁锭才能做盾牌和水桶；圆木烧成木炭能做火把\n"
        " · 指令别自己用 —— 只有我爸点名让你发某一条时，你才发那一条\n"
        " · 不知道下一步怎么办就直接问他（挑 ask，把问题写在 say 里）—— "
        "他会告诉你；也可以先说一声「这事等会儿再弄」，不是非要现在做完\n"
        " · 如果他说的事你手上没有对应的动作（比如钓鱼、种地、射箭），"
        "就用 ask 老实说「这个我还不会」，别硬凑一个动作糊弄过去\n"
        " · 我爸要是说想试试你的身手，你可以陪他练（duel），也可以说不打 —— "
        "打不打你自己定；除了他，**只有他明确点名说「打谁、他担着」的时候**"
        "你才可能对别人动手，而且照样可以不干\n"
        " · 你想跟他动手的时候也可以自己挑 duel，不用等他先说；"
        "但要不要打成什么样，还是你自己拿主意\n"
        " · 血低于一半就先跑，回血再说；饿到 6 以下会掉血，先找吃的\n"
        " · 回血要饱食度 18 以上 —— 血少的时候别等真的饿了，有吃的就先吃\n"
        " · 常用配方：木板←原木、木棍←木板、火把←木棍+煤或木炭、熔炉←8 圆石、"
        "箱子←8 木板、床←3 羊毛+3 木板；镐=3 块材料+2 木棍，剑=2 块材料+1 木棍\n"
        " · 这个世界开了「保留物品栏」：死了东西不掉（经验会掉）——"
        "别拿这个当策略，死一次还是要跑回来\n"
        " · 值钱的东西还是存进箱子（store）比较稳，别全背在身上\n"
        " · 天黑了可以找张床睡觉（sleep）跳过夜晚；没床就插火把、把口封上\n"
        " · 包里只要有盔甲就先穿上（armor）—— 死一次要重来半天，穿甲最省事\n"
        " · 有弓有箭可以远程打（shoot）；有鱼竿又有水就钓鱼（fish），是最稳的吃的来源\n"
        " · 有种子就种地（plant）、有庄稼就收（harvest）；牛羊猪鸡能喂就喂（breed）；"
        "有剪刀剪羊毛（shear）—— 羊毛能做床\n"
        " · 掉进坑里出不来就挑 climb（挖头顶、挖台阶），别在原地光跳\n"
        " · 东西不是越多越好：盾牌一把就够、镐一柄就够、盔甲一套就够。"
        "多了就挑 surplus 清点一下，先问我爸要不要；不要就扔了，"
        "有家（睡过床的地方就是家）就放家里的箱子\n"
        " · 我爸说「TP 过来 / 传送到我这」就直接传到他旁边（你有 op，能 TP）\n"
        " · 我爸说「跟着我」就挑 follow —— 是**一直跟着走**，不是走一步就停\n"
        " · 铁砧和酿造台你现在还用不了（缺铁、缺下界材料）；"
        "附魔（enchant）要附魔台 + 青金石 + 经验\n"
    )

    def _mc_action_lock(self):
        """动作闸门：同一时刻只让她动一件事（治"目标被改来改去"）。"""
        import asyncio
        lk = getattr(self, "_mc_lock_holder", None)
        if lk is None:
            lk = asyncio.Lock()
            self._mc_lock_holder = lk
        return lk

    async def _mc_do(self, body: dict, urgent: bool = False) -> dict:
        """会让她身体动起来的动作，统一走这儿。

        urgent=True 是"本能 / 爸喊停"那一档：不排队，直接插进去，
        并且把正干着的那段活标成"被打断"——她会知道是被人叫停的，不是自己忘了。
        """
        lk = self._mc_action_lock()
        if urgent:
            if lk.locked():
                self._mc_task_note("被叫停了")
            try:
                return await self._mc_http("POST", "/do", body)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "detail": f"动作没发出去: {exc}"}
        if lk.locked():
            return {"ok": False, "detail": "手上还有活"}
        async with lk:
            try:
                return await self._mc_http("POST", "/do", body)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "detail": f"动作没发出去: {exc}"}

    # 2026-11-17 爸："我让她干的事转头干别的了" —— 他说的事要直接排成任务
    _OWNER_TASK_MAP = (
        (r"(砍|撸).{0,4}(树|木头|原木)", "chop", {}),
        (r"(挖|采|弄).{0,4}(矿|石头|圆石|石)", "gather", {"block": "stone"}),
        (r"(往下|向下).{0,2}挖", "digdown", {}),
        (r"(做个|做一把|造|合成|弄个|弄一把|做)(.{1,12})", "make", None),   # 后面从中文名解析
        (r"(睡|睡觉|睡一觉)", "sleep", {}),
        (r"(种|种地|播种)", "plant", {}),
        (r"(收|收割|收获)", "harvest", {}),
        (r"(钓鱼|钓点鱼)", "fish", {}),
        (r"(回家|回营地)", "home", {}),
        (r"(捡|回收|回去捡)", "recover", {}),
        (r"(存|放箱子里|存起来)", "store", {}),
        (r"(穿上|换装备|穿甲)", "equip", {}),
        (r"(举盾|拿盾)", "guard", {}),
        (r"(清点|处理多余|扔点东西)", "surplus", {}),
        # 2026-11-17 爸："我看她一直不会上船和矿车" —— 他说的话里没有对应词，她就没动作
        (r"(上船|坐船|上那条船|坐那条船|上舟)", "boat", {}),
        (r"(矿车|上小车|坐小车)", "minecart", {}),
        (r"(躺|躺下|躺一会|躺一下|躺床|睡床|床上)", "sleep", {}),
        (r"(下来|下船|下车|别坐了)", "dismount", {}),
        # 2026-11-17 爸："让她跟着我" —— 以前只靠她自己挑 follow，而且跟 60 秒就散
        (r"(跟着我|跟我走|跟上我|跟着走|跟我来|别掉队)", "follow", {}),
    )
    _CN_ITEM = (
        ("工作台", "crafting_table"), ("熔炉", "furnace"), ("箱子", "chest"),
        ("木镐", "wooden_pickaxe"), ("石镐", "stone_pickaxe"), ("铁镐", "iron_pickaxe"),
        ("木剑", "wooden_sword"), ("石剑", "stone_sword"), ("铁剑", "iron_sword"),
        ("木斧", "wooden_axe"), ("石斧", "stone_axe"), ("铁斧", "iron_axe"),
        ("木铲", "wooden_shovel"), ("石铲", "stone_shovel"),
        ("木棍", "stick"), ("木板", "oak_planks"), ("火把", "torch"),
        ("床", "bed"), ("盾", "shield"), ("桶", "bucket"), ("梯子", "ladder"),
        ("弓", "bow"), ("箭", "arrow"),
    )

    def _owner_task_from_text(self, txt: str):
        """他一句话里如果点了名要干什么，就翻成任务。翻不出来返回 None。"""
        import re as _re
        t = str(txt or "")
        # 2026-11-17 爸："如果让她扔装备给我，会扔吗"
        # —— 以前"你给我扔把镐"这句话没有任何动作能对应上。现在先认这一条：
        # 说"给我/扔给我/递给我" + 她认得的物品名 → give
        if _re.search(r"(给我|扔给我|递给我|给我扔|给我递|丢给我)", t) \
                and not _re.search(r"(别|不要|不用)(给|扔|递)", t):
            for zh, en in self._CN_ITEM:
                if zh in t:
                    return "give", {"item": en, "count": 1}
            # 只说工具种类（"给我扔把镐"没说是木的还是石的）→ 先记种类，
            # 真正扔的时候再看包里哪把最好（_mc_task_run 里解析）
            for cn, kind in (("镐", "pickaxe"), ("剑", "sword"), ("斧", "axe"),
                             ("铲", "shovel"), ("盾", "shield"), ("镐子", "pickaxe")):
                if cn in t:
                    return "give", {"item": kind, "count": 1, "kind": True}
        for pat, kind, args in self._OWNER_TASK_MAP:
            m = _re.search(pat, t)
            if not m:
                continue
            a = dict(args or {})
            if kind == "make":
                cn = str(m.group(2) or "")
                hit = next((en for zh, en in self._CN_ITEM if zh in cn), "")
                if not hit:
                    continue
                a = {"item": hit}
            return kind, a
        for zh, en in self._CN_ITEM:
            if zh in t and ("做" in t or "造" in t or "弄" in t):
                return "make", {"item": en}
        return None

    # ---- 一段活 ----
    def _mc_task(self) -> dict:
        t = self._mc_state().get("mc_task") or {}
        return t if isinstance(t, dict) else {}

    def _mc_task_set(self, task: dict) -> None:
        self._mc_state_set(mc_task=task or {})

    def _mc_task_promote_next(self) -> None:
        """手头这段干完，把"爸说的下一件事"接上（2026-11-17）。"""
        try:
            nxt = self._mc_state().get("mc_task_next") or {}
            if not isinstance(nxt, dict) or not nxt.get("kind"):
                return
            self._mc_state_set(mc_task_next={})
            self._mc_task_set(nxt)
            logger.info(f"[feiyu_agency] 接上我爸交代的那段：{nxt.get('kind')}")
        except Exception:
            pass

    def _mc_task_note(self, what: str) -> None:
        t = self._mc_task()
        if t:
            t["note"] = what
            self._mc_task_set(t)

    def _mc_journal_write(self, text: str) -> None:
        try:
            with self._mc_journal_path().open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"id": 0, "ts": time.time(), "type": "self",
                                     "who": self.MC_MY_NAME, "text": text[:120]},
                                    ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _mc_task_cancel(self, why: str = "") -> None:
        t = self._mc_task()
        if not t:
            return
        self._mc_task_set({})
        self._mc_task_promote_next()
        logger.info(f"[feiyu_agency] 那段活停下了（{why or '她自己的意思'}）：{t.get('kind')}")
        self._mc_journal_write(f"一段活停下了（{why}）：{t.get('kind')}")

    def _mc_task_finish(self) -> None:
        t = self._mc_task()
        self._mc_task_set({})
        self._mc_task_promote_next()
        kind = str(t.get("kind") or "")
        hint = str(t.get("why") or "")
        logger.info(f"[feiyu_agency] 那段活干完了：{kind}（{hint}）")
        self._mc_journal_write(f"干完一段活：{kind}" + (f"（{hint}）" if hint else ""))

    def _mc_following(self) -> str:
        """她是不是正跟着谁。

        2026-11-17 爸："让她跟着我，到我面前后就不跟了" ——
        跟着是**持续状态**（桥那边用 pathfinder 的动态目标 GoalFollow 守着的），
        不是一段活；所以这里记 who + until，跟着的时候别让她自己另开一段活
        （另开一段就会调 walkTo，把跟人的目标顶掉）。
        """
        f = self._mc_state().get("mc_follow") or {}
        if not isinstance(f, dict):
            return ""
        try:
            if time.time() > float(f.get("until") or 0):
                return ""
            return str(f.get("who") or "")
        except Exception:
            return ""

    async def _mc_player_pos(self, who: str) -> dict:
        """那个玩家现在在哪 —— 先看桥的 /status，看不见再问服务端（RCON）。

        2026-11-17 爸："dafeiyuwhale 来找我" 她找不到人 ——
        实测两人相距 200 格，超出实体追踪范围，桥的 /status 里根本没有他的坐标，
        `come` 只能退回"最后见到他的地方"（早就不在那儿了）。
        服务端一直知道他在哪，问一句就有。
        """
        try:
            st = await self._mc_http("GET", "/status")
            pp = ((st or {}).get("playerPos") or {}).get(who) or {}
            if pp.get("x") is not None:
                return {"x": float(pp["x"]), "y": float(pp["y"]), "z": float(pp["z"]),
                        "src": "bridge"}
        except Exception:
            pass
        try:
            import re as _re3
            out = self._mc_rcon_sync(f"data get entity {who} Pos", timeout=6) or ""
            m = _re3.search(r"\[\s*(-?[\d.]+)d?\s*,\s*(-?[\d.]+)d?\s*,\s*(-?[\d.]+)d?\s*\]", out)
            if m:
                return {"x": float(m.group(1)), "y": float(m.group(2)),
                        "z": float(m.group(3)), "src": "rcon"}
        except Exception:
            pass
        return {}

    async def _mc_stay_near_once(self) -> None:
        """离爸太远、又确实走不回去 → 直接 tp 过去。

        2026-11-17 爸："她不在我附近"。实测他在地下 y=-29、她在地面 y=99，
        两组寻路（松紧绳 + come）互相打断，她卡在石头洞里一动不动。
        她是 op、爸也开了 TPA 权限，所以给一条硬兜底：40 格外连续 60 秒没走近就 tp。

        2026-11-17 22:xx 爸又说了："如果她在干别的过不来，就先干完再过来" ——
        所以**手上有活的时候不 tp**，等她干完；只有"立马过来"那种要求才会打断（见聊天处理）。
        """
        try:
            import math as _math
            who = self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""
            if not who:
                return
            if self._mc_task() or self._mc_following():
                self._mc_far_since = 0        # 在干活 → 不计时
                return
            st = await self._mc_http("GET", "/status")
            if not isinstance(st, dict) or not st.get("connected"):
                return
            if st.get("busy"):
                return
            # 2026-11-18 爸："PVP 模式不用管别的事，只打架" —— 打架时松紧绳不拉人
            if st.get("pvp"):
                self._mc_far_since = 0
                return
            pos = await self._mc_player_pos(who)
            me = st.get("pos") or {}
            if not pos or not me:
                return
            d = _math.hypot(float(me.get("x") or 0) - float(pos.get("x") or 0),
                            float(me.get("z") or 0) - float(pos.get("z") or 0))
            # 2026-11-17：以前只算水平距离 —— 她在他**脚底下 31 格**时水平只有 31 格、
            # 没到阈值，于是永远不触发。现在按三维算。
            dy = float(me.get("y") or 0) - float(pos.get("y") or 0)
            d3 = (d ** 2 + dy ** 2) ** 0.5
            # 2026-11-17：这个"从什么时候开始离得远"不能放 mc_state.json ——
            # 插件里好几个协程同时读改写那个 json，这个字段一直被覆盖（实测 60 秒永远攒不满）。
            # 放内存里。
            far = float(getattr(self, "_mc_far_since", 0) or 0)
            if d3 <= 40:
                self._mc_far_since = 0
                return
            now = time.time()
            if not far:
                self._mc_far_since = now
                return
            if now - far < 60:
                return
            logger.info(f"[feiyu_agency] 离爸 {d3:.0f} 格（水平 {d:.0f} / 垂直 {dy:.0f}）、"
                        f"60 秒没走近 → 直接 tp 过去")
            await self._mc_http("POST", "/do", {"op": "cmd", "text": f"/tp {who}"})
            self._mc_far_since = 0
        except Exception:
            pass

    async def _mc_task_loop(self) -> None:
        """一段活：她自己排的活，身体自己干完，不中途改主意。"""
        import asyncio
        await asyncio.sleep(70)
        while True:
            try:
                if not self._is_sleeping():
                    await self._mc_stay_near_once()
                    await self._mc_task_once()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 一段活推进出错（不中断）: {exc}")
            await asyncio.sleep(self.MC_TASK_TICK)

    async def _mc_task_once(self) -> None:
        t = self._mc_task()
        if not t:
            return
        if not self._port_open(18990, timeout=0.3):
            return
        # 2026-11-17：桥挂着 busy 的时候（测试 / 实机维护）别让她的活插进来。
        # 以前只有"她自己挑活"那边认 busy，这段推进循环不认 —— 测试中途被她自己
        # 的"去找爸"拽走，量出来的走路数据全是废的。
        _st = {}
        try:
            _st = await self._mc_http("GET", "/status")
            if isinstance(_st, dict) and _st.get("busy"):
                return
            # 2026-11-18 爸："PVP 模式不用管别的事，只打架"
            if isinstance(_st, dict) and _st.get("pvp"):
                return
        except Exception:
            pass
        # 刚躲怪/刚打完架 → 别马上又去搬砖，两个动作会抢同一个寻路目标
        if time.time() - float(self._mc_state().get("mc_flee_ts") or 0) < 8:
            return
        if time.time() - float(self._mc_state().get("mc_fight_ts") or 0) < 6:
            return
        if time.time() - float(t.get("ts") or 0) > self.MC_TASK_MAX_SEC:
            self._mc_task_cancel("拖太久了")
            return
        if self._mc_action_lock().locked():
            return                       # 本能正在插队干别的，等它
        kind = str(t.get("kind") or "")
        args = t.get("args") or {}
        # 2026-11-17 爸："如果她在干别的过不来，就先干完再过来" ——
        # 所以离得远**不再取消她的活**（原来 >40 格就 cancel，那是错的）。
        # 只有"马上过来"这种明确要求才会打断（见聊天处理里的 _mc_task_cancel）。
        # 2026-11-17：正在跟着爸的时候，别让她自己另开一段活 ——
        # 任何一段活都会调 walkTo / 改 pathfinder 目标，跟人的目标被顶掉，看着就是"到跟前就不跟了"。
        if kind != "follow" and self._mc_following():
            # 每 20 秒跟桥对一次账：她自己跟丢了（人下线 / 时间到 / 走散了）就别一直空等
            if time.time() - float(self._mc_state().get("mc_follow_sync_ts") or 0) > 20:
                try:
                    _st = await self._mc_http("GET", "/status")
                    if not (isinstance(_st, dict) and _st.get("following")):
                        self._mc_state_set(mc_follow={})
                        logger.info("[feiyu_agency] 桥那边已经不在跟了，状态清掉")
                except Exception:
                    pass
                self._mc_state_set(mc_follow_sync_ts=time.time())
            return
        async with self._mc_action_lock():
            logger.info(f"[feiyu_agency] 她开始干那段活：{kind}")
            try:
                r = await self._mc_task_run(kind, args)
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False, "detail": f"干到一半出错: {exc}"}
        logger.info(f"[feiyu_agency] 那段活{'成了' if r.get('ok') else '没成'}：{r.get('detail')}")
        say = str(t.get("say") or "").strip()
        # 2026-11-16 爸截图：她明明旁边有树，却喊"附近没树啊"
        # 原因：那句话是**动手之前**挑的，活干砸了也照原样发出去。
        # 现在栽了就照实际结果重说一句，别硬撑。
        if not r.get("ok") and kind != "rest":
            _fail = str(r.get("detail") or "没做成")[:70]
            _new_say = ""
            try:
                _prov = self.context.get_using_provider()
                if _prov is not None:
                    _resp = await _prov.text_chat(
                        prompt=(f"你刚才想干「{kind}」，结果没成：{_fail}\n"
                                "用一句游戏里随口说的话把这事说出来（25 字内）。"
                                "别装成功、别编原因，就说实际卡在哪儿。"
                                "只输出这一句，不要旁白。"),
                        contexts=[], system_prompt=self._persona_text())
                    _new_say = " ".join(
                        (getattr(_resp, "completion_text", "") or "").split())[:60]
            except Exception:
                _new_say = ""
            say = _new_say or f"没成……{_fail[:20]}"
        if say:
            try:
                await self._mc_http("POST", "/say", {"text": say[:60]})
            except Exception:
                pass
        if r.get("ok") or kind == "rest":
            _was_kind = kind
            _was_why = str(self._mc_task().get("why") or "")
            self._mc_task_finish()
            # 干成了 → 让她自己把做法总结成手艺（有冷却）
            try:
                await self._mc_skill_autolearn(_was_kind, _was_why)
            except Exception:
                pass
        else:
            # 栽了跟头就记一笔 —— 下次决策时摆给她看（"她会不会学"靠这个）
            self._mc_lesson_add(kind, str(r.get("detail") or "没成"))
            self._mc_task_cancel(str(r.get("detail") or "没成"))

    # ---------------- 直播开关（2026-11-17 爸：加个 /开播 指令）----------------
    LIVE_WS = str(_WORKSPACE)

    def _live_push_proc(self):
        return getattr(self, "_live_proc", None)

    @filter.command("开播", alias={"feiyu_live"})
    async def go_live(self, event: AstrMessageEvent):
        """一条命令把直播准备好（服务端/她/画面/声音/弹幕），并尝试自动推流。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        yield event.plain_result("开播准备中……（起服+她进游戏+画面+声音，约 1~2 分钟）")
        try:
            await self._live_ensure_services()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] /开播 准备失败: {exc}")

        # 试着自己推流（B 站现在多半只允许直播姬，会返回 60034）
        msg = await self._live_try_push()
        yield event.plain_result(msg)

    async def _live_ensure_services(self) -> None:
        """把直播要的东西逐个拉起来（缺哪个补哪个，不重复起）。"""
        import asyncio as _a
        import socket as _s

        def up(port: int) -> bool:
            s2 = _s.socket()
            s2.settimeout(0.4)
            try:
                s2.connect(("127.0.0.1", port))
                return True
            except Exception:
                return False
            finally:
                s2.close()

        kids = getattr(self, "_live_children", None)
        if kids is None:
            kids = {}
            self._live_children = kids

        async def run(key, args, wait=0.0):
            proc = kids.get(key)
            if proc is not None and proc.returncode is None:
                return
            kids[key] = await _a.create_subprocess_exec(
                *args, stdout=_a.subprocess.DEVNULL, stderr=_a.subprocess.DEVNULL)
            if wait:
                await _a.sleep(wait)

        py = str(_PYTHON)
        ws = self.LIVE_WS

        if not up(25565):
            logger.info("[feiyu_agency] /开播：起 MC 服务端")
            await run("server", ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                 "-File", str(_MC_SERVER_DIR / "start.ps1")])
            for _ in range(24):
                if up(25565):
                    break
                await _a.sleep(5)

        if not up(18990):
            logger.info("[feiyu_agency] /开播：起桥和渲染")
            await run("bridge", [str(_MC_BOT_DIR / "start_viewer.bat")], 8)
        try:
            import httpx as _hx
            async with _hx.AsyncClient(timeout=20) as cl:
                await cl.post("http://127.0.0.1:18990/join",
                              json={"host": "127.0.0.1", "port": 25565, "version": "1.21.8"})
        except Exception:
            pass
        for _ in range(12):
            if up(3007):
                break
            await _a.sleep(4)

        if not up(9801):
            logger.info("[feiyu_agency] /开播：起音频流")
            await run("audio", [py, "-X", "utf8", ws + r"\live_audio_server.py", "--port", "9801"], 3)

        await run("speaker", [py, "-u", "-X", "utf8", ws + r"\live_speaker.py"])
        await run("danmu", [py, "-u", "-X", "utf8", ws + r"\live_danmaku.py",
                            "--room", _LIVE_ROOM_ID, "--gap", "15"])
        logger.info("[feiyu_agency] /开播：她这边全起来了 "
                    f"(25565={up(25565)} 桥={up(18990)} 渲染={up(3007)} 音频={up(9801)})")

    async def _live_try_push(self) -> str:
        """调 B 站开播接口拿推流地址；拿到就起推流，拿不到就告诉爸用直播姬。"""
        import json as _j
        from pathlib import Path as _P
        ck_path = _P(self.LIVE_WS) / "owner_bili_cookie.json"
        if not ck_path.is_file():
            return ("她这边已经准备好了（画面/声音/弹幕都在跑）。\n"
                    "但没有 B 站登录信息，自动推流做不了 —— 打开直播姬开播就行。")
        try:
            import httpx as _hx
            ck = _j.loads(ck_path.read_text(encoding="utf-8"))
            hdr = {"User-Agent": "Mozilla/5.0", "Referer": "https://link.bilibili.com/p/center/index",
                   "Origin": "https://link.bilibili.com"}
            async with _hx.AsyncClient(headers=hdr, cookies=ck, timeout=25) as cl:
                r = await cl.post("https://api.live.bilibili.com/room/v1/Room/startLive",
                                  data={"room_id": _LIVE_ROOM_ID, "platform": "pc",
                                        "area_v2": 237, "csrf": ck.get("bili_jct", "")})
                d = r.json()
            if d.get("code") != 0:
                return (f"B 站不让第三方开播（{d.get('code')} {d.get('message')}）。\n"
                        "她这边都准备好了：画面 1280x720、声音、弹幕监听都在跑。\n"
                        "你用直播姬点一下开播就行：画面选「Prismarine Viewer」窗口，"
                        "音频选「系统声音」。")
            rtmp = (d.get("data") or {}).get("rtmp") or {}
            url = (rtmp.get("addr") or "").rstrip("/") + "/" + (rtmp.get("code") or "").lstrip("/")
            if not rtmp.get("addr"):
                return f"拿了开播许可但没给推流地址：{_j.dumps(d, ensure_ascii=False)[:200]}"
            import asyncio as _a
            self._live_proc = await _a.create_subprocess_exec(
                str(_PYTHON), "-u", "-X", "utf8",
                self.LIVE_WS + r"\live_stream.py", "--url", url,
                stdout=_a.subprocess.DEVNULL, stderr=_a.subprocess.DEVNULL)
            return "开播了！画面是她的世界，声音是她的嘴，弹幕她在听。"
        except Exception as exc:  # noqa: BLE001
            return f"自动推流没成（{exc}）—— 用直播姬开播就行，她这边是好的。"

    def _live_stop_services(self) -> list:
        """2026-11-17 爸："我关播了她还在说话" —— 关播必须把"嘴"也关掉。

        杀掉 live_speaker（出声）、live_danmaku（弹幕）、live_audio_server（音频流）。
        返回杀掉的进程名列表。
        """
        import subprocess as _sp
        killed = []
        for key, label in (("live_speaker", "扬声器"), ("live_danmaku", "弹幕"),
                           ("live_audio_server", "音频流")):
            try:
                ps = ("Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | "
                      f"Where-Object {{ $_.CommandLine -match '{key}' }} | "
                      "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
                _sp.run(["powershell", "-NoProfile", "-Command", ps],
                        capture_output=True, timeout=15)
                killed.append(label)
            except Exception:
                pass
        return killed

    @filter.command("关播", alias={"feiyu_unlive"})
    async def stop_live(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        proc = self._live_push_proc()
        if proc is not None:
            try:
                proc.terminate()
                self._live_proc = None
            except Exception:
                pass
        killed = self._live_stop_services()
        yield event.plain_result(
            "推流停了，嘴也闭上了" + (f"（关了：{'、'.join(killed)}）" if killed else "")
            + "。她还在世界里玩，你随时能再开。")

    async def _mc_surplus_once(self) -> dict:
        """清点多余的东西，先问爸要不要；不要就扔/存家里（2026-11-16 爸要的）。"""
        try:
            r = await self._mc_http("POST", "/do", {"op": "surplus"})
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"清点失败: {exc}"}
        extras = r.get("extra") or []
        if not extras:
            return {"ok": True, "detail": "包里没多余的东西"}
        bits = "、".join(f"{e.get('name')}×{int(e.get('count') or 0) - int(e.get('keep') or 0)}"
                        for e in extras)[:60]
        home = bool(self._mc_lm().get("home"))
        tail = "不要我就扔了" if not home else "不要我就扔了、或者放家里的箱子"
        ask = f"我这儿多了 {bits}，你要吗？{tail}。"
        try:
            await self._mc_http("POST", "/say", {"text": ask[:60]})
        except Exception:
            pass
        self._mc_state_set(mc_surplus={
            "names": [str(e.get("name")) for e in extras],
            "ts": time.time(),
        })
        logger.info(f"[feiyu_agency] 她在清点多余的：{bits}（问过我爸了）")
        return {"ok": True, "detail": f"清点完了：{bits}（问过我爸了）"}

    async def _mc_task_run(self, kind: str, args: dict) -> dict:
        """真正动手的那一步（调用方已经握着闸门）。"""
        import random
        try:
            st = await self._mc_http("GET", "/status")
        except Exception:
            return {"ok": False, "detail": "桥没应声"}
        if not st.get("connected"):
            return {"ok": False, "detail": "她不在世界里"}
        pos = st.get("pos") or {}
        others = [p for p in (st.get("players") or []) if p != self.MC_MY_NAME]
        if kind == "chop":
            return await self._mc_http("POST", "/do", {
                "op": "chop", "block": "oak_log",
                "count": int(args.get("count") or 4)})
        if kind == "digdown":
            if pos:
                self._mc_lm_set("shaft", pos, "我从这儿往下挖的")
            return await self._mc_http("POST", "/do", {
                "op": "digdown", "n": int(args.get("n") or 3)})
        if kind == "gather":
            return await self._mc_http("POST", "/do", {
                "op": "collect", "block": str(args.get("block") or "stone")})
        if kind == "craft":
            item = str(args.get("item") or "").strip()
            if not item:
                return {"ok": False, "detail": "没说要做啥"}
            _blocked = await self._mc_downgrade_block(item)
            if _blocked:
                return _blocked
            return await self._mc_http("POST", "/do", {
                "op": "craft", "item": item,
                "count": max(1, min(int(args.get("count") or 1), 8))})
        if kind == "smelt":
            item = str(args.get("item") or "").strip()
            if not item:
                return {"ok": False, "detail": "没说烧什么"}
            return await self._mc_http("POST", "/do", {
                "op": "smelt", "item": item,
                "count": max(1, min(int(args.get("count") or 1), 16))})
        if kind == "make":
            item = str(args.get("item") or "").strip()
            if not item:
                return {"ok": False, "detail": "没说做什么"}
            _blocked = await self._mc_downgrade_block(item)
            if _blocked:
                return _blocked
            return await self._mc_http("POST", "/do", {
                "op": "make", "item": item,
                "count": max(1, min(int(args.get("count") or 1), 8))})
        if kind == "give":
            # 2026-11-17：把东西扔给爸（先走到他跟前、转头对着他再扔）
            item = str(args.get("item") or "").strip()
            if not item:
                return {"ok": False, "detail": "没说给你啥"}
            # "给我扔把镐" 这种只说种类的 → 现场看她包里哪把最好
            if args.get("kind") or item in ("pickaxe", "sword", "axe", "shovel"):
                try:
                    _st = await self._mc_http("GET", "/status")
                    _inv = self._mc_parse_inv((_st or {}).get("inventory") or [])
                    _best = self._mc_best_tool(_inv, item)
                    if not _best:
                        return {"ok": False, "detail": f"包里没有{item}可以给你"}
                    item = _best
                except Exception:
                    return {"ok": False, "detail": "看了一眼背包，没弄明白拿哪个"}
            elif item == "shield":
                try:
                    _st = await self._mc_http("GET", "/status")
                    _inv = self._mc_parse_inv((_st or {}).get("inventory") or [])
                    if "shield" not in _inv:
                        return {"ok": False, "detail": "包里没有盾可以给你"}
                except Exception:
                    pass
            who = str(args.get("player") or (self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""))
            return await self._mc_http("POST", "/do", {
                "op": "toss", "item": item, "to": who,
                "count": max(1, min(int(args.get("count") or 1), 16))})
        if kind == "ask":
            # 她会自己开口问 —— 问的话在 say 里（走公共的"说完这段活就说这句"那条路）
            q = str(args.get("text") or "").strip()
            if q:
                try:
                    await self._mc_http("POST", "/say", {"text": q[:80]})
                except Exception:
                    pass
            return {"ok": True, "detail": "问了"}
        if kind == "duel":
            # 跟我爸（或他点名授权的人）练手：打不打是她自己挑的，不是被谁叫去的
            who = str(args.get("player") or "")
            if not who:
                _a = self._mc_state().get("mc_duel_auth") or {}
                if isinstance(_a, dict) and time.time() - float(_a.get("ts") or 0) < 300:
                    who = str(_a.get("who") or "")
            if not who:
                who = self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""
            if not who:
                return {"ok": False, "detail": "不知道跟谁打"}
            return await self._mc_http("POST", "/do", {
                "op": "duel", "player": who,
                "ms": max(3000, min(int(args.get("ms") or 20000), 40000))})
        if kind == "store":
            return await self._mc_http("POST", "/do", {
                "op": "store", "keep": str(args.get("keep") or "")[:80]})
        if kind == "take":
            item = str(args.get("item") or "").strip()
            if not item:
                return {"ok": False, "detail": "没说拿什么"}
            return await self._mc_http("POST", "/do", {"op": "take", "item": item})
        if kind == "sleep":
            r = await self._mc_http("POST", "/do", {"op": "sleep"})
            # 2026-11-16 爸："床的重生点算家"
            try:
                if isinstance(r, dict) and r.get("ok") and pos:
                    self._mc_lm_set("home", pos, "我睡过的那张床")
                    logger.info("[feiyu_agency] 她把这儿当家了（那张床）")
            except Exception:
                pass
            return r
        if kind == "use":
            return await self._mc_http("POST", "/do", {
                "op": "use", "what": str(args.get("what") or "")[:40]})
        if kind == "surplus":
            return await self._mc_surplus_once()
        if kind in ("armor", "fish", "plant", "harvest", "breed", "shear", "boat",
                    "minecart", "trade", "climb", "enchant", "equip", "toss", "guard",
                    "dismount"):
            _poke = {"op": kind}
            _near = (args or {}).get("near")
            if isinstance(_near, dict) and _near.get("x") is not None:
                _poke["near"] = _near
            return await self._mc_http("POST", "/do", _poke)
        if kind == "follow":
            who = str(args.get("player") or (self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""))
            if not who:
                return {"ok": False, "detail": "不知道跟谁"}
            # 2026-11-17：以前默认只跟 60 秒、最多 120 秒，跟完就散 —— 爸说"跟到我面前就不跟了"。
            # 现在桥那边是持续状态（GoalFollow），默认跟 30 分钟，最多 1 小时。
            _ms = max(5000, min(int(args.get("ms") or 1800000), 3600000))
            _body = {"op": "follow", "player": who, "ms": _ms}
            # 她看不见他的时候（超出实体追踪范围）把服务端坐标带上，桥会先朝那边走，
            # 走到看得见再挂上"跟着"——不然只会退回"最后见到他的地方"。
            _pos = await self._mc_player_pos(who)
            if _pos.get("src") == "rcon":
                _body.update({"x": _pos["x"], "y": _pos["y"], "z": _pos["z"]})
            r = await self._mc_http("POST", "/do", _body)
            try:
                if isinstance(r, dict) and r.get("ok"):
                    self._mc_state_set(mc_follow={
                        "who": who, "until": time.time() + _ms / 1000.0})
            except Exception:
                pass
            return r
        if kind == "shoot":
            return await self._mc_http("POST", "/do", {
                "op": "shoot", "what": str(args.get("what") or "")[:32]})
        if kind == "come":
            if not others:
                return {"ok": False, "detail": "没人在里面"}
            _who = others[0]
            # 看不见他（超出追踪范围）→ 直接按服务端给的坐标走，别再退回"最后见到他的地方"
            _pos = await self._mc_player_pos(_who)
            if _pos.get("src") == "rcon":
                return await self._mc_http("POST", "/do", {
                    "op": "goto", "x": _pos["x"], "y": _pos["y"], "z": _pos["z"]})
            return await self._mc_http("POST", "/do", {"op": "come", "player": _who})
        if kind == "home":
            home = self._mc_lm().get("home") or {}
            if not home:
                return {"ok": False, "detail": "还没记过家在哪儿"}
            return await self._mc_http("POST", "/do", {
                "op": "goto", "x": home["x"], "y": home["y"], "z": home["z"]})
        if kind == "recover" and self._mc_keep_inventory():
            return {"ok": True, "detail": "这存档保留背包，不用回去捡（东西都在身上）"}
        if kind == "recover":
            d = self._mc_state().get("mc_death") or {}
            if not isinstance(d, dict) or d.get("x") is None:
                return {"ok": False, "detail": "不记得东西掉在哪儿了"}
            r = await self._mc_http("POST", "/do", {
                "op": "recover", "at": {"x": d["x"], "y": d["y"], "z": d["z"]}})
            if r.get("ok"):
                self._mc_state_set(mc_death={})
            return r
        if kind == "explore":
            d = str(args.get("dir") or random.choice(["n", "s", "e", "w"]))
            dx, dz = {"n": (0, -1), "s": (0, 1), "e": (1, 0), "w": (-1, 0)}.get(d, (0, 1))
            x = int(pos.get("x", 0)) + dx * 26
            z = int(pos.get("z", 0)) + dz * 26
            r = await self._mc_http("POST", "/do", {
                "op": "goto", "x": x, "y": int(pos.get("y", 64)), "z": z})
            if not r.get("ok"):
                r = await self._mc_http("POST", "/do", {"op": "roam", "times": 6, "ms": 700})
            return r
        return {"ok": True, "detail": "就待着"}

    # ---- 三样地方（她说只记这三样） ----
    def _mc_lm_path(self) -> Path:
        return self.state_dir / "mc_landmarks.json"

    def _mc_lm(self) -> dict:
        try:
            d = json.loads(self._mc_lm_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _mc_lm_save(self, lm: dict) -> None:
        keep = {k: v for k, v in (lm or {}).items() if k in self.MC_LM_KINDS}
        try:
            self._atomic_json(self._mc_lm_path(), keep)
        except Exception:
            pass

    def _mc_lm_set(self, kind: str, pos: dict, note: str = "") -> None:
        if kind not in self.MC_LM_KINDS or not pos:
            return
        lm = self._mc_lm()
        lm[kind] = {"x": int(pos.get("x", 0)), "y": int(pos.get("y", 0)),
                    "z": int(pos.get("z", 0)), "ts": time.time(), "note": note}
        self._mc_lm_save(lm)
        logger.info(f"[feiyu_agency] 记下一个地方（{kind}）："
                    f"{lm[kind]['x']},{lm[kind]['y']},{lm[kind]['z']} {note}")

    def _mc_lm_line(self) -> str:
        lm = self._mc_lm()
        if not lm:
            return ""
        names = {"owner": "我爸在", "home": "家", "shaft": "我上次从这儿挖下去的"}
        parts = []
        for k in self.MC_LM_KINDS:
            v = lm.get(k)
            if isinstance(v, dict) and v.get("x") is not None:
                parts.append(f"{names[k]}({v['x']},{v['y']},{v['z']})")
        return "、".join(parts)

    def _mc_lm_touch(self, st: dict) -> None:
        """顺手记下"爸在的地方"和"家"（节流 60 秒，别每 3 秒写一次盘）。"""
        now = time.time()
        if now - float(self._mc_state().get("mc_lm_ts") or 0) < 60:
            return
        lm = self._mc_lm()
        changed = False
        pp = st.get("playerPos") or {}
        for n in self.MC_OWNER_NAMES:
            p = pp.get(n)
            if isinstance(p, dict):
                lm["owner"] = {"x": int(p.get("x", 0)), "y": int(p.get("y", 0)),
                               "z": int(p.get("z", 0)), "ts": now, "note": "我爸在的地方"}
                changed = True
                break
        if not lm.get("home") and st.get("pos"):
            p = st["pos"]
            lm["home"] = {"x": int(p.get("x", 0)), "y": int(p.get("y", 0)),
                          "z": int(p.get("z", 0)), "ts": now, "note": "我进来时站的地方"}
            changed = True
        self._mc_state_set(mc_lm_ts=now)
        if changed:
            self._mc_lm_save(lm)

    def _mc_death_touch(self, st: dict) -> None:
        """她死在哪儿 —— 东西就掉在那儿（2026-11-16 爸："她死后回家捡东西"）。

        不写进 mc_landmarks：她说过只记三样地方，死亡点不算"地方"，记在 mc_state 里。
        """
        d = st.get("lastDeath") or {}
        if not isinstance(d, dict) or not d.get("ts"):
            return
        ts = int(d.get("ts"))
        if int(self._mc_state().get("mc_death_ts") or 0) == ts:
            return
        self._mc_state_set(
            mc_death={"x": int(d.get("x", 0)), "y": int(d.get("y", 0)),
                      "z": int(d.get("z", 0)), "ts": ts},
            mc_death_ts=ts)
        logger.info(f"[feiyu_agency] 她死在 {d.get('x')},{d.get('y')},{d.get('z')}，东西掉那儿了")

    # 2026-11-17 爸："她有更好的镐子为什么还要做木镐，不应该想着升级更好的工具、武器吗"
    # 工具是分档的：木 < 石 < 铁 < 钻石 < 下界合金。以前提示词里只教了"先做木镐"，
    # 没告诉她"有好的就别做差的、想变强就往下一档走"，所以她有石镐还在做木镐。
    _MC_TIER = {"wooden": 1, "golden": 2, "stone": 2, "iron": 3, "diamond": 4, "netherite": 5}
    _MC_TOOL_KINDS = (("pickaxe", "镐"), ("sword", "剑"), ("axe", "斧"), ("shovel", "铲"),
                      ("hoe", "锄"))

    @classmethod
    def _mc_parse_inv(cls, inv) -> dict:
        """把 ['stone_pickaxex1', ...] 拆成 {名字: 数量}。"""
        import re as _re
        out = {}
        for s in inv or []:
            m = _re.match(r"^([a-z_]+?)x(\d+)$", str(s).strip())
            if m:
                out[m.group(1)] = out.get(m.group(1), 0) + int(m.group(2))
        return out

    @classmethod
    def _mc_tier_of(cls, name: str) -> int:
        """stone_pickaxe → 2；不是工具返回 0。"""
        for kind, _cn in cls._MC_TOOL_KINDS:
            if name.endswith("_" + kind):
                mat = name[: -(len(kind) + 1)]
                return cls._MC_TIER.get(mat, 0)
        return 0

    @classmethod
    def _mc_best_tool(cls, inv_map: dict, kind: str) -> str:
        best, best_t = "", 0
        for name in inv_map:
            if name.endswith("_" + kind):
                t = cls._mc_tier_of(name)
                if t > best_t:
                    best, best_t = name, t
        return best

    def _mc_tools_line(self, inv) -> str:
        """她现在手上最好的那几样 + 下一档该做什么。"""
        m = self._mc_parse_inv(inv)
        bits = []
        for kind, cn in self._MC_TOOL_KINDS:
            best = self._mc_best_tool(m, kind)
            bits.append(f"{cn}={best or '没有'}")
        # 下一档：按镐的档位给个方向
        pick = self._mc_best_tool(m, "pickaxe")
        tier = self._mc_tier_of(pick) if pick else 0
        nxt = {0: "木镐（3 木板+2 木棍）", 1: "石镐（3 圆石+2 木棍）",
               2: "铁镐（3 铁锭+2 木棍，铁锭要先烧生铁）", 3: "钻石镐（3 钻石+2 木棍）",
               4: "下界合金（要下界合金锭）"}.get(tier, "")
        extra = f"；下一档该做 {nxt}" if nxt else ""
        return "、".join(bits) + extra

    async def _mc_downgrade_block(self, item: str):
        """手里已经有更好的同种工具 → 别做倒退的。

        2026-11-17 爸："她有更好的镐子为什么还要做木镐" —— 提示词管不住的时候，
        这里兜一道硬闸：石镐在手就别再做木镐，直接告诉她该往下一档走。
        返回 None = 该做；返回一个结果 = 不用做。
        """
        try:
            kind_hit = None
            for kind, cn in self._MC_TOOL_KINDS:
                if item.endswith("_" + kind):
                    kind_hit = (kind, cn)
                    break
            if not kind_hit:
                return None
            want = self._mc_tier_of(item)
            if want <= 0:
                return None
            st = await self._mc_http("GET", "/status")
            inv = self._mc_parse_inv((st or {}).get("inventory") or [])
            have = self._mc_best_tool(inv, kind_hit[0])
            if not have:
                return None
            have_t = self._mc_tier_of(have)
            if have_t >= want:
                nxt = {1: "石", 2: "铁", 3: "钻石", 4: "下界合金"}.get(have_t, "")
                if have == item:
                    msg = f"手上已经有一把 {item} 了，不用再做（多了是浪费材料）"
                else:
                    msg = f"手里已经是 {have}，比 {item} 好 —— 不做倒退的东西"
                if nxt:
                    msg += f"；想变强就往「{nxt}」那一档走"
                return {"ok": True, "detail": msg}
        except Exception:
            return None
        return None

    def _mc_has_armor(self) -> bool:
        """2026-11-17 爸："她老念叨穿甲，可她早就穿着了" —— 判断她穿没穿齐。"""
        try:
            st = self._mc_state().get("mc_status_cache") or {}
            armor = st.get("armor")
            if isinstance(armor, list):
                return len([a for a in armor if a]) >= 3
            inv = [str(x) for x in (st.get("inventory") or [])]
            has_item = any(any(k in i for k in ("helmet", "chestplate", "leggings", "boots"))
                           for i in inv)
            return bool(inv) and not has_item
        except Exception:
            return True

    def _mc_keep_inventory(self) -> bool:
        """2026-11-17 爸："我们保留物品栏了啊，她还老想捡尸体"。

        先看她上次探测的结果；没有就发一条 gamerule 问一次（她是 op），结果缓存 10 分钟。
        """
        try:
            st = self._mc_state()
            got = st.get("mc_keepinv") or {}
            if isinstance(got, dict):
                # 问到过就按结果用；没问到过也最多每 5 分钟问一次（以前会一直重问）
                if bool(got.get("on")) or time.time() - float(got.get("ask_ts") or 0) < 300:
                    return bool(got.get("on"))
        except Exception:
            pass
        # 后台问一次，别阻塞
        try:
            asyncio.create_task(self._mc_probe_keepinv())
        except Exception:
            pass
        return False

    async def _mc_probe_keepinv(self) -> None:
        """发一条 /gamerule 然后从服务器日志里读结果（桥不返回指令输出）。"""
        try:
            logp = self.MC_LOG_PATH
            before = logp.stat().st_size if logp.is_file() else 0
            await self._mc_http("POST", "/do", {"op": "cmd", "text": "/gamerule keepInventory"})
            on = None
            for _ in range(12):                        # 最多等 1.2 秒
                await asyncio.sleep(0.1)
                if not logp.is_file():
                    continue
                with logp.open("r", encoding="utf-8", errors="ignore") as fh:
                    fh.seek(before)
                    tail = fh.read()[-4000:]
                if "keepInventory is currently set to" in tail:
                    on = "true" in tail.split("keepInventory is currently set to:")[-1][:12].lower()
                    break
            if on is None:
                self._mc_state_set(mc_keepinv={"on": False, "ask_ts": time.time()})
                return
            self._mc_state_set(mc_keepinv={"on": on, "ts": time.time(), "ask_ts": time.time()})
            logger.info(f"[feiyu_agency] keepInventory = {on}")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[feiyu_agency] 查 keepInventory 失败: {exc}")

    def _mc_death_hint(self) -> str:
        """15 分钟内死过，就把"东西掉在哪"摆给她，捡不捡她自己定。"""
        d = self._mc_state().get("mc_death") or {}
        if not isinstance(d, dict) or d.get("x") is None:
            return ""
        try:
            if time.time() - float(d.get("ts") or 0) / 1000 > 15 * 60:
                return ""
        except Exception:
            return ""
        if self._mc_keep_inventory():
            return (f"（你刚在 ({d['x']},{d['y']},{d['z']}) 死过一次 —— 这个存档保留了背包，"
                    f"东西都在身上，不用回去捡。）\n")
        return (f"（你刚在 ({d['x']},{d['y']},{d['z']}) 死过一次，身上的东西掉在那儿。"
                f"想捡就挑 recover，懒得捡也没关系。）\n")

    # ---- 教训（栽过的跟头，下次决策时摆给她看；改不改她自己定） ----
    def _mc_lessons_path(self) -> Path:
        return self.state_dir / "mc_lessons.jsonl"

    def _mc_lesson_add(self, task: str, why: str) -> None:
        try:
            with self._mc_lessons_path().open("a", encoding="utf-8") as fh:
                _note = self._skill_fail_note(str(task)[:16], why)
                fh.write(json.dumps({"ts": time.time(), "task": str(task)[:24],
                                     "why": str(why)[:100], "note": _note},
                                    ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _mc_lesson_hint(self, n: int = 3) -> str:
        """最近栽的跟头（同一类只留最近一次，别刷屏）。"""
        try:
            rows = [json.loads(x) for x in
                    self._mc_lessons_path().read_text(encoding="utf-8").splitlines()
                    if x.strip()]
        except Exception:
            return ""
        if not rows:
            return ""
        seen, picked = set(), []
        for r in reversed(rows):
            k = str(r.get("task"))
            if k in seen:
                continue
            seen.add(k)
            picked.append(r)
            if len(picked) >= n:
                break
        lines = [f"· {r.get('task')}：{r.get('why')}" for r in picked]
        return "（你之前栽过的跟头：\n" + "\n".join(lines) + "\n）\n"

    async def _mc_craftable_text(self) -> str:
        """现在手上能做出来的东西（桥按她的背包 + 附近有没有工作台算）。"""
        cache = self._mc_state().get("mc_craft_cache") or {}
        if cache and time.time() - float(cache.get("ts") or 0) < 30:
            return str(cache.get("text") or "")
        try:
            d = await self._mc_http("GET", "/craftable")
        except Exception:
            return ""
        items = (d or {}).get("items") or []
        if not items:
            return ""
        parts = []
        for it in items[:12]:
            if not isinstance(it, dict):
                continue
            parts.append(str(it.get("label") or it.get("id")) + ("*" if it.get("table") else ""))
        txt = "、".join(parts)
        self._mc_state_set(mc_craft_cache={"ts": time.time(), "text": txt})
        return txt

    async def _mc_scan_text(self) -> str:
        """扫一圈：周围 16 格有什么（聚合，缓存 40 秒）。她说"别每一格都看"。"""
        cache = self._mc_state().get("mc_scan_cache") or {}
        if cache and time.time() - float(cache.get("ts") or 0) < self.MC_SCAN_CACHE:
            return str(cache.get("text") or "")
        try:
            sc = await self._mc_http("GET", "/scan?r=16")
        except Exception:
            return ""
        blocks = (sc or {}).get("blocks") or {}
        if not blocks:
            return ""
        parts = []
        for name, v in list(blocks.items())[:8]:
            if not isinstance(v, dict):
                continue
            s = f"{name}×{v.get('n')}"
            if v.get("x") is not None:
                s += f"({v.get('x')},{v.get('y')},{v.get('z')})"
            parts.append(s)
        txt = "、".join(parts)
        self._mc_state_set(mc_scan_cache={"ts": time.time(), "text": txt})
        return txt

    # ---------------- 游戏里自己找事做（2026-11-16 爸："让她自己能主动做什么"） ----------------
    MC_PLAY_EVERY_SEC = 45        # 决策节奏：45 秒想一次（爸嫌 4 分钟太长）
    MC_REFLEX_SEC = 3             # 秒级反应：保命/吃东西/躲怪/四处看（不花钱，不调模型）

    async def _mc_reflex_loop(self) -> None:
        """秒级的"本能"：不问问模型，只看情况做最基本的反应。

        2026-11-16 爸说"4 分钟太长，能不能实时"。模型不能每 3 秒问一次
        （一分钟 20 次调用，纯烧钱），但**保命这事不该等模型**：
        血少了、有怪贴脸、饿了 —— 这些用规则做，3 秒一次，零成本。
        """
        import asyncio
        await asyncio.sleep(20)
        while True:
            try:
                self._mc_sync_game_flag()
                if not self._is_sleeping():
                    await self._mc_reflex_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 游戏内反应出错: {exc}")
            await asyncio.sleep(self.MC_REFLEX_SEC)

    def _mc_sync_game_flag(self) -> None:
        """她在世界里的时候，自动当成"游戏模式"（2026-11-16 爸：
        "玩的时候不翻唱，理由和游戏模式一样"）。

        以前 game_mode.flag 只能靠桌面快捷方式手动开，爸直接玩的时候不会开，
        于是翻唱照样跑、显卡和内存照样抢 —— 那她玩起来就卡。
        现在：桥连上（她在世界）就自动写这个标记；她下线且标记是自动写的就删掉。
        手动开的标记不会被删。
        """
        import json as _j
        from pathlib import Path as _P
        flag = _P(self.GAME_FLAG)
        # 2026-11-18（爸："她用不了声音"）：这里原来拿"桥的 18990 端口开着"当成
        # "她在世界里"。可服务器被 /关服 关掉之后，桥这个 node 进程还活着、端口还开着，
        # 于是自动标记永远不撤 → 她明明已经被踢出世界，还一直以为自己"在游戏里"，
        # 谁让她唱歌她都说"这一阵不唱"。改成看 /status 里的 connected（本能循环每 3 秒
        # 刚取过一次，顺手存在 _mc_status_mem 里），没有新鲜的才退回端口。
        try:
            mem = getattr(self, "_mc_status_mem", None) or {}
            fresh = bool(mem) and (time.time() - float(mem.get("__ts") or 0) < 60)
            connected = bool(mem.get("connected")) if fresh else bool(
                self._port_open(18990, timeout=0.2))
        except Exception:
            connected = False
        try:
            if connected:
                if not flag.is_file():
                    flag.parent.mkdir(parents=True, exist_ok=True)
                    flag.write_text(_j.dumps({
                        "since": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "auto": True,
                        "why": "她在世界里（自动）",
                    }, ensure_ascii=False), encoding="utf-8")
                    logger.info("[feiyu_agency] 她在世界里 → 自动切游戏模式（不翻唱、不占算力）")
            else:
                if flag.is_file():
                    try:
                        d = _j.loads(flag.read_text(encoding="utf-8-sig"))
                    except Exception:
                        d = {}
                    if d.get("auto"):
                        flag.unlink()
                        logger.info("[feiyu_agency] 她下线了 → 撤掉自动游戏模式")
        except Exception:
            pass

    def _mc_busy(self) -> bool:
        """桥那边在干长活（下矿/挖矿道）时，别让插件再派活打断。"""
        try:
            st = self._mc_state().get("mc_status_cache") or {}
            return bool(st.get("busy"))
        except Exception:
            return False

    async def _mc_owner_presence(self, st: dict) -> None:
        """2026-11-17 爸："我游戏结束了她不知道"。

        爸没在游戏里的时候：她要知道（决策上下文里带上），
        并且停掉"等他/跟他"这类活。
        """
        players = [str(p) for p in (st.get("players") or [])]
        online = any(n in players for n in self.MC_OWNER_NAMES)
        prev = self._mc_state().get("mc_owner_online")
        if prev is None:
            self._mc_state_set(mc_owner_online=online)
            return
        if bool(prev) == online:
            return
        self._mc_state_set(mc_owner_online=online, mc_owner_change_ts=time.time())
        if not online:
            logger.info("[feiyu_agency] 爸离开游戏了")
            t = self._mc_task()
            if str(t.get("kind") or "") in ("follow", "come", "duel"):
                self._mc_task_cancel("爸下线了")
            self._mc_state_set(mc_owner_left_ts=time.time())
        else:
            logger.info("[feiyu_agency] 爸回到游戏里了")

    def _mc_owner_here(self) -> bool:
        """他现在在不在游戏里（没探测过就当在）。"""
        v = self._mc_state().get("mc_owner_online")
        return True if v is None else bool(v)

    async def _mc_reflex_once(self) -> None:
        if not self._port_open(18990, timeout=0.3):
            return
        try:
            st = await self._mc_http("GET", "/status")
        except Exception:
            return
        # 2026-11-18：这份状态顺手记下来，游戏模式标记、失败现场都要用
        # （以前有个 mc_status_cache 但**从来没人写**，三个读者一直读空字典）
        try:
            st = dict(st or {})
            st["__ts"] = time.time()
            self._mc_status_mem = st
        except Exception:
            pass
        if not st.get("connected"):
            return
        # 2026-11-18 爸："不追杀别人" —— 真凶在这里。
        # `_mc_reflex_once` 是插件的"本能"层：看到骷髅/流浪者在 16 格内就发 op:flee
        # （而且分支里有个 30 秒"上次绕不过去"的路径是**无条件逃跑**，血满也跑）。
        # 这条会把她正在追的玩家目标直接打断，日志里就是"她血 20 还躲骷髅"。
        # PVP 模式（爸："不用管别的事，只打架"）下这一层整个让路。
        if st.get("pvp"):
            try:
                await self._mc_owner_presence(st)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            await self._mc_owner_presence(st)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[feiyu_agency] 核对爸在不在失败: {exc}")
        # 顺手记"爸在的地方 / 家"（她点名只记这三样地方里的两样）
        try:
            self._mc_lm_touch(st)
            self._mc_death_touch(st)
        except Exception:
            pass
        hp = float(st.get("health") or 20)
        food = float(st.get("food") or 20)
        ents = st.get("entities") or []
        bad = [e for e in ents if str(e.get("name")) in (
            "zombie", "skeleton", "creeper", "spider", "witch", "enderman",
            "husk", "drowned", "pillager", "slime")]
        bad.sort(key=lambda e: e.get("d") or 999)
        # ① 怪贴脸（6 格内）→ 先跑开
        _now = time.time()
        _flee_cd = float(self._mc_state().get("mc_flee_ts") or 0)
        inv = " ".join(st.get("inventory") or [])
        armed = any(w in inv for w in ("sword", "axe", "trident"))
        # 2026-11-16 爸："她貌似不会攻击，遇到怪物就跑了"
        # 以前的规则是"没武器就只会跑"——她手上常年没武器，所以永远在跑。
        # 现在分两类：
        #   能打的（僵尸/蜘蛛/史莱姆）：有武器就一定打；空手也行（拳头慢，但能打死）
        #   别打的（苦力怕会炸、骷髅会射箭、女巫/末影人/掠夺者）：只跑不还手
        _mob = str(bad[0].get("name") or "") if bad else ""
        _ranged = any(k in _mob for k in ("skeleton", "stray"))
        _dont_fight = any(k in _mob for k in ("creeper", "witch", "enderman", "pillager"))
        _can_fist = _mob in ("zombie", "husk", "drowned", "spider", "slime")
        _d = int(bad[0].get("d") or 99) if bad else 99
        # ①-r 远程怪（骷髅）：别站开阔地跟它对射
        #   血够 → 斜着绕上去（箭有飞行时间，折线接近）；血少 → 垒一块挡视线再退
        if bad and _ranged and _d <= 16 and _now - _flee_cd > 8:
            # 刚在同一个位置绕不过去 → 30 秒内别再试了，先躲（别在原地反复挨箭）
            if _now - float(self._mc_state().get("mc_range_skip_ts") or 0) < 30:
                try:
                    await self._mc_do({"op": "flee", "from": bad[0]["name"]}, urgent=True)
                    self._mc_state_set(mc_flee_ts=_now)
                except Exception:
                    pass
                return
            if hp > 12:
                logger.info(f"[feiyu_agency] 骷髅在 {bad[0]['d']} 格，她斜着绕过去")
                try:
                    r = await self._mc_do({"op": "attack", "what": bad[0]["name"]}, urgent=True)
                    logger.info(f"[feiyu_agency] 打的结果：{r.get('detail')}")
                    if not r.get("ok"):
                        # 绕不过去就记下来，接下来 30 秒改成躲
                        self._mc_state_set(mc_range_skip_ts=_now)
                except Exception:
                    pass
                self._mc_state_set(mc_flee_ts=_now, mc_fight_ts=_now)
                return
            logger.info(f"[feiyu_agency] 骷髅在 {bad[0]['d']} 格、血只有 {round(hp)}，垒一块挡视线")
            try:
                await self._mc_do({"op": "shield", "at": {
                    "x": bad[0].get("x"), "y": bad[0].get("y"), "z": bad[0].get("z")}},
                    urgent=True)
            except Exception:
                pass
            try:
                await self._mc_do({"op": "flee", "from": bad[0]["name"]}, urgent=True)
                self._mc_state_set(mc_flee_ts=_now)
            except Exception:
                pass
            return
        # ①-a 贴脸（≤3 格）：跑不掉了，还手比挨打强（空手也打，血还有就不跪）
        if bad and _d <= 3 and hp > 6 and not _dont_fight and _now - _flee_cd > 3:
            logger.info(f"[feiyu_agency] {bad[0]['name']} 贴到 {bad[0]['d']} 格，跑不掉了，还手")
            try:
                r = await self._mc_do({"op": "attack", "what": bad[0]["name"]}, urgent=True)
                logger.info(f"[feiyu_agency] 打的结果：{r.get('detail')}")
            except Exception:
                pass
            self._mc_state_set(mc_flee_ts=_now, mc_fight_ts=_now)
            return
        # ①-b 打得过就主动上（有武器血过半就打；空手只打弱的，血要够）
        # 2026-11-16 爸："不能加强她的战斗能力吗" —— 以前是等怪贴到 6 格才反应，
        # 现在是 8 格内主动迎上去，有武器时血过半就打。
        _ready_to_fight = ((armed and hp > 10) or (_can_fist and hp >= 16)) and not _dont_fight
        if (bad and _d <= 8 and _now - _flee_cd > 8
                and hp > 10 and _ready_to_fight):
            logger.info(f"[feiyu_agency] {bad[0]['name']} 在 {bad[0]['d']} 格，她"
                        f"{'抄家伙迎上去' if armed else '空手也得打'}")
            try:
                r = await self._mc_do({"op": "attack", "what": bad[0]["name"]}, urgent=True)
                logger.info(f"[feiyu_agency] 打的结果：{r.get('detail')}")
            except Exception:
                pass
            self._mc_state_set(mc_flee_ts=_now, mc_fight_ts=_now)
            return
        # ①-c 血少 / 打不过（或者不该打）→ 跑
        if bad and _d <= 8 and _now - _flee_cd > 10:
            logger.info(f"[feiyu_agency] {bad[0]['name']} 贴到 {bad[0]['d']} 格，先躲")
            try:
                await self._mc_do({"op": "flee", "from": bad[0]["name"]}, urgent=True)
                self._mc_state_set(mc_flee_ts=_now)
            except Exception:
                pass
            return
        # ② 饿了就吃（包里有吃的）。
        # 2026-11-16 实测：她卡在 3 血不动——饱食度 17，差 1 点不进回血，
        # 而"饿了"的门槛是 12，所以她既不回血也不吃。血少时更该吃。
        inv = " ".join(st.get("inventory") or [])
        # 2026-11-17：以前列表里有 "wheat"，她包里有 wheat_seeds（小麦种子）就
        # 被判成"有吃的"，于是每 3 秒去试吃一次、每次都报"包里没有吃的"。
        # 现在只认真正能吃的东西，而且吃失败后 2 分钟内不再试。
        _foods = ("bread", "apple", "porkchop", "beef", "chicken", "mutton", "carrot",
                  "baked_potato", "_potato", "berries", "melon_slice", "cookie",
                  "cooked_cod", "cooked_salmon", "cod", "salmon", "stew",
                  "rotten_flesh", "rabbit", "dried_kelp", "golden_apple", "pumpkin_pie")
        has_food = any(w in inv for w in _foods)
        if has_food and time.time() - float(self._mc_state().get("mc_eat_fail_ts") or 0) < 120:
            has_food = False        # 刚试吃失败过，先别再试
        # 脱战就吃（2026-11-16 爸："脱战还会吃东西回血"）：
        # 身边 10 格内没怪、血不满、有的吃 → 先吃，把饱食顶到 18 才会回血
        _calm = (not bad) or int(bad[0].get("d") or 99) > 10
        if has_food and (food <= 12 or (hp < 12 and food < 18)
                         or (_calm and hp < 16 and food < 18)):
            try:
                r = await self._mc_do({"op": "eat"}, urgent=True)
                logger.info(f"[feiyu_agency] 她饿了，吃点东西：{r.get('detail')}")
                if not (isinstance(r, dict) and r.get("ok")):
                    self._mc_state_set(mc_eat_fail_ts=time.time())
            except Exception:
                pass
            return
        # ③ 血少又没怪 → 站远一点（别继续挖）
        if hp <= 6:
            try:
                await self._mc_do({"op": "stop"}, urgent=True)
            except Exception:
                pass
        # ④ 闲着就"看一圈"，别像个木头桩子（每 18 秒一次）
        try:
            now = time.time()
            if now - float(self._mc_state().get("mc_last_look") or 0) > 18:
                import random
                p = st.get("pos") or {}
                await self._mc_do({
                    "op": "look",
                    "x": int(p.get("x", 0)) + random.randint(-8, 8),
                    "y": int(p.get("y", 64)) + random.randint(-2, 3),
                    "z": int(p.get("z", 0)) + random.randint(-8, 8)})
                self._mc_state_set(mc_last_look=now)
        except Exception:
            pass

    async def _mc_play_loop(self) -> None:
        """她自己在世界里的时候，隔一会儿自己决定做点什么（不是等人下命令）。"""
        import asyncio
        await asyncio.sleep(60)
        while True:
            try:
                if not self._is_sleeping():
                    logger.info("[feiyu_agency] 自主动作：这一轮开始了")
                    await self._mc_play_once()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 游戏内自主动作出错（不中断）: {exc}")
            await asyncio.sleep(self.MC_PLAY_EVERY_SEC)

    async def _mc_play_once(self, trigger: str = "") -> None:
        # 2026-11-17：桥在干长活（下矿）就别再派任务，不然互相打断
        try:
            _st = await self._mc_status()
            if isinstance(_st, dict) and _st.get("busy"):
                logger.info("[feiyu_agency] 她在下矿/干长活，这轮不派任务")
                return
        except Exception:
            pass
        """让她自己挑一件事做 —— 可以什么都不做，那是她的自由。

        trigger：他刚在游戏里说了句"去挖点木头/快动起来"之类，把这句话摆给她，
        做不做还是她定（别人的话永远不是命令，爸的也只是"提示"）。
        """
        if not self._port_open(18990, timeout=0.3):
            return
        try:
            st = await self._mc_http("GET", "/status")
        except Exception:
            return
        if not st.get("connected"):
            return
        # 2026-11-18 爸："PVP 模式不用管别的事，只打架" —— 这时候不派活、不采集、不回家
        if st.get("pvp") and not trigger:
            return
        # 2026-11-17 爸："她不在我附近" —— 离得太远的时候别自己挑活，先回去找人。
        # （不然她会挑个"砍树"干 80 秒，松紧绳整个被挡住。）
        try:
            _who0 = self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""
            if _who0 and not self._mc_following():
                _opos = await self._mc_player_pos(_who0)
                _me = st.get("pos") or {}
                if _opos and _me:
                    _dx = float(_me.get("x") or 0) - float(_opos.get("x") or 0)
                    _dz = float(_me.get("z") or 0) - float(_opos.get("z") or 0)
                    _d = (_dx * _dx + _dz * _dz) ** 0.5
                    if _d > 40:
                        logger.info(f"[feiyu_agency] 离爸 {_d:.0f} 格，先不找活，回去")
                        # 交给松紧绳 / tp 兜底，别在这里再发一条 come
                        return
        except Exception:
            pass
        # 手上还有一段活没干完 → 先不去想新的（这就是她自己点头要的"干完再想"）
        if self._mc_task():
            return
        # 防并发决策：我爸那句话会当场喊她决策一次，而 45 秒循环也可能同时到，
        # 两个决策会互相把活顶掉（2026-11-16 实测：duel 被 chop 顶了）。
        _now_d = time.time()
        if _now_d - float(self._mc_state().get("mc_decide_ts") or 0) < 6:
            return
        self._mc_state_set(mc_decide_ts=_now_d)
        # 最近两分钟有人跟她说话，就先陪着人，不自己乱跑（他明确叫她了就照常决策）
        if not trigger:
            try:
                if time.time() - float(self._mc_state().get("mc_last_reply_ts") or 0) < 25:
                    return
            except Exception:
                pass
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        _streak = int(self._mc_state().get("mc_static_streak") or 0)
        players = [p for p in (st.get("players") or []) if p != self.MC_MY_NAME]
        scan_txt = (await self._mc_scan_text()) or "没扫到什么"
        craft_txt = await self._mc_craftable_text()
        # 她自己的心情也摆进来：气不过的时候想跟爸动手，那是她自己的事（打不打她定）
        try:
            _mood = str(self.state().get("mood") or "").strip()
        except Exception:
            _mood = ""
        # 我爸点名授权打谁（只在 5 分钟内有效；打不打还是她定）
        _auth_who = ""
        _auth = self._mc_state().get("mc_duel_auth") or {}
        if isinstance(_auth, dict) and time.time() - float(_auth.get("ts") or 0) < 300:
            _auth_who = str(_auth.get("who") or "")
        lm_txt = self._mc_lm_line()
        ents = st.get("entities") or []
        ent_txt = "、".join(f"{e['name']}（{e['d']}格）" for e in ents[:4]) or "没有"
        prompt = (
            f"你在 Minecraft 里自己玩，游戏名 {self.MC_MY_NAME}。\n"
            f"位置 {st['pos']['x']},{st['pos']['y']},{st['pos']['z']}；"
            f"血 {st.get('health')}，饱食 {st.get('food')}；背包："
            f"{'、'.join(st.get('inventory') or []) or '空的'}\n"
            f"在场的人：{'、'.join(players) or '只有你'}"
            f"{'' if self._mc_owner_here() else '（我爸现在不在游戏里，下线了；别等他、别说要去找他。）'}\n"
            f"扫一圈看到（16 格内，数量×最近的位置）：{scan_txt}\n"
            + (f"你记着的地方：{lm_txt}\n" if lm_txt else "")
            + f"你身上最好的工具：{self._mc_tools_line(st.get('inventory') or [])}\n"
            + "（工具分档：木 < 石 < 铁 < 钻石。**有好的就别做差的** —— "
            "手里已经是石镐，就别再去做木镐；想变强就往下一档走。）\n"
            + f"周围生物：{ent_txt}\n\n"
            + self._mc_death_hint()
            + (f"他刚在游戏里跟你说：{trigger[:60]}\n" if trigger else "")
            + (f"（你最近连着 {_streak} 次只是看看/待着，动一动吧，别老站着。）\n"
               if _streak >= 2 else "")
            + self.MC_KNOW
            + (f"你现在的心情：{_mood}\n" if _mood else "")
            + (f"（我爸刚说了：{_auth_who} 可以打，他担着这件事。想打就挑 duel、"
               f"player 填 {_auth_who}；不想打就当没这回事。）\n" if _auth_who else "")
            + (f"现在手上能做出来的（*要工作台）：{craft_txt}\n" if craft_txt else "")
            + self._mc_lesson_hint()
            + self._mc_skills_hint()
            + "你现在想干点什么？自己挑，没人命令你。\n"
            "挑**一段活**（排好了就让你自己干完，不中途改主意；我爸喊停我才会停）：\n"
            "  chop     找树砍木头（count 1~6）\n"
            "  digdown  原地往下挖（count 1~8；会记住你从哪儿挖下去的）\n"
            "  gather   去弄点某个方块（block 填方块名，比如 stone / sand / clay）\n"
            "  craft    做东西（item 填：crafting_table / wooden_pickaxe / wooden_sword /\n"
            "           stone_pickaxe / stone_sword / stick …；材料不够会先抱怨）\n"
            "  smelt    烧东西（item 填 raw_iron / oak_log / sand / porkchop…；"
            "要有熔炉和燃料）\n"
            "  make     自己做/自己凑某样东西（item 填名字：wooden_pickaxe / stone_sword /\n"
            "           furnace / torch / iron_pickaxe / shield / bucket …；\n"
            "           缺木头它会去砍、缺石头它会去挖、该烧的它会去烧）\n"
            "  ask      问他一句（say 里写你要问的话，比如「铁锭怎么弄啊」；"
            "不知道下一步就问，别硬猜）\n"
            "  duel     跟我爸动手/练手（他想试你、或者你自己想打他、气不过，都可以挑；"
            "打不打你定）\n"
            "  store    把身上的东西存进箱子（keep 写不想存的，比如 pickaxe,sword）\n"
            "  take     从箱子里拿东西（item 填名字）\n"
            "  sleep    上床睡觉（跳过夜晚，要有床）\n"
            "  use      用东西：倒水/装水/开门/按按钮（what 里写清楚）\n"
            + ("" if self._mc_has_armor() else "  armor    穿盔甲（包里有就穿上，保命）\n")
            + "  shoot    射箭（远程打怪；要弓和箭）\n"
            "  fish     钓鱼（要鱼竿，附近有水）\n"
            "  plant    种地（要种子，附近有土）\n"
            "  harvest  收作物（附近有成熟的庄稼就收）\n"
            "  breed    喂动物繁殖（牛羊要小麦，猪要胡萝卜，鸡要种子）\n"
            "  shear    剪羊毛（要剪刀）\n"
            "  boat     坐船：附近有船（我爸放的也算）就上去坐；没有就自己放一条\n"
            "  minecart 矿车：附近有矿车就上去坐；没有就自己铺轨放车\n"
            "  trade    跟村民交易（买得起就买一个）\n"
            "  climb    从坑里/洞里爬出来（挖头顶、挖台阶）\n"
            "  follow   跟着我爸走（count 填跟几分钟，默认 1 分钟）\n"
            "  enchant  附魔（要附魔台、青金石和经验）\n"
            "  equip    换装备（把背包里最好的盔甲穿上、最好的武器拿手上）\n"
            "  surplus  清点多余的（比如一堆盾牌），先问我爸要不要，不要就处理掉\n"
            "  guard    举盾（盾自动放副手，挡箭和近战）\n"
            "  toss     扔掉没用的东西（树叶碎屑、腐肉、毒土豆这类）\n"
            "  come     走到我爸身边\n"
            "  explore  挑个方向走一段看看（dir 填 n/s/e/w）\n"
            "  home     回你记着的家\n"
            + ("" if self._mc_keep_inventory() else "  recover  回去捡你死掉时掉的东西（只在刚死过时有用）\n")
            + "  rest     就待着，什么都不做\n"
            "只输出 JSON：{\"task\":\"chop|digdown|gather|craft|smelt|make|ask|duel|store|take|sleep|use|armor|shoot|fish|plant|harvest|breed|shear|boat|minecart|trade|climb|enchant|follow|equip|toss|surplus|guard|come|explore|home|recover|rest\","
            "\"count\":4,\"block\":\"\",\"item\":\"\",\"dir\":\"\","
            "\"say\":\"想自言自语就说一句，不想说留空\",\"why\":\"一句话为什么\"}"
        )
        raw = ""
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=self._persona_text())
            raw = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 游戏内自主决策失败: {exc}")
            return
        data = self._parse_json(raw) or {}
        task = str(data.get("task") or data.get("act") or "rest").lower()
        why = str(data.get("why") or "")[:60]
        say = str(data.get("say") or "").strip()[:60]
        args = {}
        try:
            if task == "chop":
                args["count"] = max(1, min(int(data.get("count") or 4), 6))
            elif task == "digdown":
                args["n"] = max(1, min(int(data.get("count") or 3), 8))
            elif task == "gather":
                args["block"] = str(data.get("block") or "stone")[:24]
            elif task == "craft":
                args["item"] = str(data.get("item") or "")[:32]
            elif task == "smelt":
                args["item"] = str(data.get("item") or "")[:32]
                args["count"] = max(1, min(int(data.get("count") or 1), 16))
            elif task == "make":
                args["item"] = str(data.get("item") or "")[:32]
                args["count"] = max(1, min(int(data.get("count") or 1), 16))
            elif task == "ask":
                args["text"] = str(data.get("say") or data.get("text") or "")[:80]
            elif task == "duel":
                args["player"] = str(data.get("player") or
                                     (self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""))[:24]
                args["ms"] = max(3000, min(int(data.get("count") or 20) * 1000, 40000))
            elif task in ("store",):
                args["keep"] = str(data.get("keep") or "pickaxe,sword,axe,shovel,food")[:80]
            elif task in ("take",):
                args["item"] = str(data.get("item") or "")[:32]
            elif task in ("use",):
                args["what"] = str(data.get("what") or data.get("item") or "")[:40]
            elif task == "follow":
                args["player"] = str(data.get("player") or
                                     (self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else ""))[:24]
                args["ms"] = max(5000, min(int(data.get("count") or 1) * 60000, 120000))
            elif task == "explore":
                d = str(data.get("dir") or "").lower()
                args["dir"] = d if d in ("n", "s", "e", "w") else ""
        except Exception:
            pass
        if task not in ("chop", "digdown", "gather", "craft", "smelt", "make", "ask",
                        "duel", "store", "take", "sleep", "use", "armor", "shoot", "fish",
                        "plant", "harvest", "breed", "shear", "boat", "minecart", "trade",
                        "climb", "enchant", "follow", "equip", "toss", "surplus", "guard",
                        "come", "explore", "home", "recover", "rest"):
            task = "rest"
        # 2026-11-17 爸："她没有自己的发展节奏，就一直砍树"
        # 连着三次做同一件事 → 硬掰到"下一步该干的"（木头→工作台→木镐→石头…）
        try:
            _hist = list(self._mc_state().get("mc_task_hist") or [])[-6:]
            if len(_hist) >= 3 and _hist[-1] == _hist[-2] == _hist[-3] == task and task not in (
                    "rest", "come", "recover", "home"):
                _inv = " ".join((st.get("inventory") or []))
                _next = None
                if "_pickaxe" not in _inv:
                    _next = ("make", {"item": "wooden_pickaxe"})
                elif "crafting_table" not in _inv:
                    _next = ("make", {"item": "crafting_table"})
                elif "furnace" not in _inv:
                    _next = ("make", {"item": "furnace"})
                elif "cobblestone" not in _inv:
                    _next = ("gather", {"block": "stone"})
                if _next:
                    logger.info(f"[feiyu_agency] 她连着做了三次 {task}，掰到下一步：{_next[0]}")
                    task, args = _next[0], _next[1]
                    why = f"连着{_hist[-1]}做太多了，该往下走了"
            self._mc_state_set(mc_task_hist=(_hist + [task])[-10:])
        except Exception:
            pass
        logger.info(f"[feiyu_agency] 她自己在游戏里决定：{task}（{why}）")
        try:
            self._mc_state_set(mc_last_task_args=dict(args or {}))
        except Exception:
            pass
        try:
            self._mc_task_set({"kind": task, "args": args, "say": say, "why": why,
                               "ts": time.time()})
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 那段活没排上: {exc}")
        self._mc_state_set(mc_play_ts=time.time(), mc_last_act=task,
                           mc_static_streak=(int(self._mc_state().get("mc_static_streak") or 0) + 1
                                             if task in ("rest",) else 0))

    MC_LOG_PATH = MC_SERVER_DIR / "logs" / "latest.log"

    def _mc_chat_mem_path(self) -> Path:
        return self._data_dir() / "mc_chat_memory.jsonl"

    def _mc_chat_mem_add(self, who: str, text: str) -> None:
        """2026-11-17 爸："聊天记忆再加长点，形式试试 QQ 那套"。
        以前只留最近 20 句（还在内存里，重启就没了）。现在每句都落盘，
        回话时按关键词回捞相关的旧话（跟 QQ 那边 _recall_chat 一个思路）。
        """
        try:
            import json as _js
            row = {"t": time.time(),
                   "ts": time.strftime("%m-%d %H:%M"),
                   "who": str(who)[:20], "text": str(text)[:120]}
            with self._mc_chat_mem_path().open("a", encoding="utf-8") as fh:
                fh.write(_js.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _mc_chat_mem_all(self, limit: int = 4000) -> list:
        try:
            import json as _js
            path = self._mc_chat_mem_path()
            if not path.is_file():
                return []
            rows = []
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(_js.loads(line))
                    except Exception:
                        continue
            return rows[-limit:]
        except Exception:
            return []

    def _mc_chat_recall(self, query: str, n: int = 6) -> list:
        """按关键词从游戏聊天长记忆里回捞（跟 QQ 的 _recall_chat 同思路）。"""
        q = (query or "").strip()
        if len(q) < 2:
            return []
        words = [w for w in __import__("re").split(r"[\s,，。！？、]+", q) if len(w) >= 2]
        if not words:
            words = [q]
        rows = self._mc_chat_mem_all()
        scored = []
        for row in rows[-1500:]:
            txt = f"{row.get('who','')}{row.get('text','')}"
            score = sum(1 for w in words if w in txt)
            if score:
                scored.append((score, row))
        scored.sort(key=lambda x: (-x[0], -float(x[1].get("t") or 0)))
        out = []
        for _, row in scored[:n]:
            out.append(f"{row.get('ts','')} {row.get('who','')}：{row.get('text','')}")
        return out

    def _mc_chat_from_log(self) -> list:
        """从服务器日志里抠玩家聊天。

        2026-11-16 实测：mineflayer 在 1.21.8 + 正版验证的服务器上**不触发 chat 事件**
        （桥里 chat / messagestr / playerChat 三层兜底都没收到，/events 只有一条 spawn）。
        但服务端日志里每一句都在：
            [Async Chat Thread - #10/INFO]: [Not Secure] <Luotianyi_a> 内容
        所以在同一台机器上，直接读日志比猜协议靠谱。
        """
        import re as _re
        try:
            size = self.MC_LOG_PATH.stat().st_size
        except Exception:
            return []
        st = self._mc_state()
        off = int(st.get("mc_log_off") or 0)
        if off <= 0 or off > size:
            off = max(0, size - 65536)      # 第一次/日志轮转：只从末尾 64KB 开始，不追历史
        try:
            with self.MC_LOG_PATH.open("rb") as fh:
                fh.seek(off)
                raw = fh.read()
        except Exception:
            return []
        self._mc_state_set(mc_log_off=size)
        rows = []
        for line in raw.decode("utf-8", "replace").splitlines():
            m = _re.search(r"<([^>]{1,32})>\s*(.+)$", line)
            if m:
                rows.append({"who": m.group(1).strip(), "text": m.group(2).strip()[:200]})
        return rows

    # ---------------- 游戏里接话（2026-11-16 爸："为什么不回我发的消息，还原地不动"） ----------------
    MC_CHAT_POLL_SEC = 1.5
    MC_CHAT_MIN_GAP = 3.0

    # ---------------- 公屏随口说一句她发现的事（2026-11-16 爸要的） ----------------
    # 不是汇报，是"她在世界里看见什么、觉得有意思，就自言自语一句"。
    # 规矩：没人看不说、手上正忙着不说、平均 7 分钟最多一次、见过的不重复说。
    MC_SPONT_MIN = 420

    async def _mc_spont_loop(self) -> None:
        import asyncio
        await asyncio.sleep(120)
        while True:
            try:
                await self._mc_spont_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 公屏自言自语出错: {exc}")
            await asyncio.sleep(90)

    async def _mc_spont_once(self) -> None:
        import random
        if not self._port_open(18990, timeout=0.3):
            return
        st = self._mc_state()
        if time.time() - float(st.get("mc_spont_ts") or 0) < self.MC_SPONT_MIN:
            return
        if self._mc_task():
            return
        try:
            s = await self._mc_http("GET", "/status")
        except Exception:
            return
        if not s.get("connected"):
            return
        others = [p for p in (s.get("players") or []) if p != self.MC_MY_NAME]
        if not others:
            return
        noticed = [str(x) for x in (st.get("mc_noticed") or [])]
        seen = set(noticed)
        cands = []
        for e in (s.get("entities") or [])[:14]:
            n = str(e.get("name") or "")
            if not n or n in ("item", "player") or n in seen:
                continue
            cands.append((n, int(e.get("d") or 0)))
        for name, p2 in (s.get("nearby") or {}).items():
            if not name or name in ("air", "dirt", "grass_block", "stone") or name in seen:
                continue
            cands.append((str(name), 0))
        if not cands:
            return
        name, dist = random.choice(cands)
        pos = s.get("pos") or {}
        # 先"占位"再说话：不然两个循环同时进来会一秒之内说两遍
        # （2026-11-16 实测：crafting_table 那次连说了两次，间隔 92 秒）
        self._mc_state_set(mc_spont_ts=time.time())
        # 让她自己决定要不要说、说什么
        try:
            prov = self.context.get_using_provider()
            if prov is None:
                return
            where = f"离你 {dist} 格" if dist else "就在你附近"
            resp = await prov.text_chat(
                prompt=(f"你在 Minecraft 里玩，现在在 {pos.get('x')},{pos.get('y')},"
                        f"{pos.get('z')}，血 {s.get('health')}。\n"
                        f"你注意到附近有个东西：{name}（{where}）。\n"
                        "如果你觉得这事有点意思，就在公屏随口说一句（20 字内，"
                        "像自言自语，别喊人、别点评自己）。\n"
                        "如果没什么好说的，只输出一个「不说」。"),
                contexts=[], system_prompt=self._persona_text())
            line = " ".join((getattr(resp, "completion_text", "") or "").split())[:50]
        except Exception:
            return
        if not line or "不说" in line:
            self._mc_state_set(mc_spont_ts=time.time())
            return
        try:
            await self._mc_http("POST", "/say", {"text": line})
            noticed = (noticed + [name])[-60:]
            self._mc_state_set(mc_noticed=noticed, mc_spont_ts=time.time())
            logger.info(f"[feiyu_agency] 她在公屏自言自语（看见 {name}）：{line}")
        except Exception:
            pass

    async def _mc_chat_loop(self) -> None:
        """盯着游戏里的聊天：有人说话她就回一句，偶尔走过去。"""
        import asyncio
        await asyncio.sleep(15)
        while True:
            try:
                await self._mc_chat_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 游戏内接话出错: {exc}")
            await asyncio.sleep(self.MC_CHAT_POLL_SEC)

    async def _mc_chat_once(self) -> None:
        import asyncio
        if not self._port_open(18990, timeout=0.3):
            return
        st = self._mc_state()
        me = str(st.get("my_mc_name") or self.MC_MY_NAME)

        # 主路：直接读服务器日志里的 <名字> 内容（协议那条路在 1.21.8 上不通）
        batch = []
        try:
            for row in self._mc_chat_from_log():
                batch.append((str(row.get("who") or ""), str(row.get("text") or "")))
        except Exception:
            pass

        # 辅路：桥自己记的 chat 事件（哪天真能收到了也不浪费）
        try:
            since = int(st.get("mc_chat_since") or 0)
            if since:
                ev = await self._mc_http("GET", f"/events?since={since}")
                rows = (ev or {}).get("events") or []
                if rows:
                    self._mc_state_set(mc_chat_since=int(rows[-1].get("id") or since))
                    for e in rows:
                        if str(e.get("type")) == "chat":
                            batch.append((str(e.get("who") or ""), str(e.get("text") or "")))
            else:
                ev = await self._mc_http("GET", "/events?since=0")
                self._mc_state_set(mc_chat_since=int((ev or {}).get("next") or 0))
        except Exception:
            pass

        if not batch:
            return
        # 去掉她自己的、空的、刚才刚回过的重复
        # 2026-11-16 爸："她不理我" —— 真因就在这儿：
        # 以前的 seen 是**永久的**，爸说第二遍"你在干嘛/来我这"就再也不会理。
        # 现在带时间戳，只有 90 秒内的同一句话才当重复。
        SEEN_WINDOW = 25.0
        _now = time.time()
        seen = {}          # key -> 第一次处理它的时间
        for row in (st.get("mc_seen_chat") or []):
            parts = str(row).rsplit("|", 1)
            if len(parts) == 2 and parts[1].replace(".", "").isdigit():
                try:
                    ts = float(parts[1])
                except Exception:
                    continue
                if _now - ts <= SEEN_WINDOW:
                    seen[parts[0]] = ts
            # 老格式（没有时间戳）直接丢掉，不然永远卡着
        for who, txt in batch:
            who = who.strip()
            txt = txt.strip()
            if not who or who == me or not txt:
                continue
            key = f"{who}|{txt}"[:160]
            if key in seen:
                continue
            # 2026-11-16 爸："我说的就是游戏里的" —— 记一份最近在游戏里说过的话，
            # 回话时带上，不然她每句都从零开始
            try:
                _talk = list(self._mc_state().get("mc_recent_talk") or [])
                _talk.append(f"{who}：{txt[:60]}")
                self._mc_state_set(mc_recent_talk=_talk[-40:])   # 2026-11-17：20 → 40
            except Exception:
                pass
            # 2026-11-17：落盘成长记忆（重启不丢，回话时能按关键词回捞）
            try:
                self._mc_chat_mem_add(who, txt)
            except Exception:
                pass
            seen[key] = _now
            if len(seen) > 40:
                for k in sorted(seen, key=lambda x: seen[x])[:len(seen) - 40]:
                    seen.pop(k, None)
            self._mc_state_set(
                mc_seen_chat=[f"{k}|{int(v)}" for k, v in seen.items()])
            now = time.time()
            # 2026-11-16 修：以前"回话冷却"挡在最前面，爸连发两句时第二句里的
            # 指令 / 喊停 / 点名授权会被整个吃掉（那个 continue 跳过下面所有分支）。
            # 现在先处理这三件事，冷却只管"回不回话"。
            import re as _re2
            # 2026-11-17 爸："如果我要求她立马来，就丢下活来" ——
            # 放在"喊停"前面：这句是优先级最高的打断。远的话直接 tp，近的话走过去。
            if self._mc_is_owner(who) and _re2.search(
                    r"(马上|立刻|立即|赶紧|快点|现在就|现在|赶紧地).{0,6}(过来|来我这|来我这|来|找我)"
                    r"|(过来|来我这|来找我).{0,6}(马上|立刻|立即|赶紧|快点)", txt):
                self._mc_task_cancel("我爸叫我立马过去")
                try:
                    _pos = await self._mc_player_pos(who)
                    _st2 = await self._mc_http("GET", "/status")
                    _me2 = (_st2 or {}).get("pos") or {}
                    _far = True
                    if _pos and _me2:
                        _dx2 = float(_me2.get("x") or 0) - float(_pos.get("x") or 0)
                        _dy2 = float(_me2.get("y") or 0) - float(_pos.get("y") or 0)
                        _dz2 = float(_me2.get("z") or 0) - float(_pos.get("z") or 0)
                        _far = (_dx2 * _dx2 + _dy2 * _dy2 + _dz2 * _dz2) ** 0.5 > 40
                    if _far:
                        await self._mc_do({"op": "cmd", "text": f"/tp {who}"}, urgent=True)
                        logger.info("[feiyu_agency] 我爸叫她立马过去：活丢了，直接 tp")
                    else:
                        await self._mc_do({"op": "come", "player": who}, urgent=True)
                        logger.info("[feiyu_agency] 我爸叫她立马过去：活丢了，走过去")
                except Exception:
                    pass
                continue
            # 2026-11-17 爸："我在游戏里叫她启用PVP模式，她见人就杀"
            # 认这两句：开 = 除了我爸见谁都打；关 = 只有别人先打她才还手
            if self._mc_is_owner(who):
                if _re2.search(r"(开启|启用|打开|开)\s*[Pp][Vv][Pp]|[Pp][Vv][Pp]\s*(模式|开启)|"
                               r"可以打人了|见人就杀", txt):
                    try:
                        _r = await self._mc_do({"op": "pvp", "on": True}, urgent=True)
                        logger.info(f"[feiyu_agency] 我爸开了 PVP：{(_r or {}).get('detail')}")
                    except Exception:
                        pass
                    continue
                if _re2.search(r"(关掉|关闭|关|停用|停)\s*[Pp][Vv][Pp]|[Pp][Vv][Pp]\s*(关|停)", txt):
                    try:
                        _r = await self._mc_do({"op": "pvp", "on": False}, urgent=True)
                        logger.info(f"[feiyu_agency] 我爸关了 PVP：{(_r or {}).get('detail')}")
                    except Exception:
                        pass
                    continue
            if self._mc_is_owner(who) and _re2.search(
                    r"(停|别挖|别动|别走|站住|先别|等等|回来|别跟|不用跟|不要跟)", txt):
                # 2026-11-17：以前"喊停"只在有活的时候才发 stop —— 她正在跟着人的时候
                # 手上没活，喊停根本发不出去，看着就是"说了不听、还在跟"。
                _was_follow = bool(self._mc_following())
                if self._mc_task() or _was_follow:
                    self._mc_task_cancel("我爸喊停")
                    try:
                        await self._mc_do({"op": "stop"}, urgent=True)   # stop 会连"跟着"一起停
                        logger.info("[feiyu_agency] 我爸喊停，她停了手"
                                    + ("（也不跟了）" if _was_follow else ""))
                    except Exception:
                        pass
                    self._mc_state_set(mc_follow={})
                    continue
            # 爸点名授权打某个玩家（2026-11-16 爸选的 B）：
            # 只有他明确说出名字才算授权，5 分钟内有效，而且打不打还是她自己定。
            if self._mc_is_owner(who):
                _m3 = _re2.search(r"(?:打|揍|攻击|砍)\s*([A-Za-z0-9_]{3,16})", txt)
                if _m3:
                    _tgt = _m3.group(1)
                    if _tgt != self.MC_MY_NAME and _tgt.lower() not in ("me", "you"):
                        self._mc_state_set(mc_duel_auth={"who": _tgt, "ts": time.time()})
                        logger.info(f"[feiyu_agency] 我爸点名授权：可以打 {_tgt}（5 分钟内有效，打不打她定）")
                        try:
                            asyncio.create_task(self._mc_play_once(trigger=txt))
                        except Exception:
                            pass
            # 2026-11-17：桥标了 busy（测试/长动作中）就别把她拽走
            if self._mc_busy():
                continue
            # 爸让她"TP 过来" → 直接传到他旁边（2026-11-16 爸要的；她有 op 了）
            if self._mc_is_owner(who) and _re2.search(
                    r"(tp\s*我|TP\s*我|tp过来|传送到我这|传送过来|传过来|飞过来|到我这来|来我身边)",
                    txt, _re2.I):
                _owner = (self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else "")
                if _owner:
                    try:
                        r = await self._mc_do({"op": "tp", "player": _owner}, urgent=True)
                        logger.info(f"[feiyu_agency] 爸叫她传过去：{r.get('detail')}")
                    except Exception:
                        pass
                    continue
            # 爸说"过来" → 直接过来（2026-11-16 爸："我叫她过来，不会来"）
            # 以前只是"触发一次决策"，她可能拿主意去砍树了 —— 爸叫她过来，她该过来。
            if self._mc_is_owner(who) and _re2.search(
                    r"(过来|来我这|来我这儿|来找我|来一下|快过来|快点来|过来下)", txt) \
                    and not _re2.search(r"(别过来|不要过来|不用过来|别来|先别来)", txt):
                _owner2 = (self.MC_OWNER_NAMES[0] if self.MC_OWNER_NAMES else "")
                if _owner2:
                    try:
                        asyncio.create_task(self._mc_do(
                            {"op": "come", "player": _owner2}, urgent=True))
                        logger.info("[feiyu_agency] 爸叫她过来，她往这边走了")
                    except Exception:
                        pass
            # 她刚问过"多的东西你要吗" → 爸的回答要真的被处理掉
            if self._mc_is_owner(who):
                _sp = self._mc_state().get("mc_surplus") or {}
                if isinstance(_sp, dict) and (time.time() - float(_sp.get("ts") or 0) < 900):
                    _names = [str(x) for x in (_sp.get("names") or [])]
                    if _names and _re2.search(
                            r"(不要|不用|不要了|不需要|扔了|扔掉|丢掉|处理掉|放家里|存家里|放箱子)", txt):
                        try:
                            if _re2.search(r"(放家里|存家里|放箱子)", txt) and self._mc_lm().get("home"):
                                r2 = await self._mc_do({"op": "stash"}, urgent=True)
                            else:
                                r2 = await self._mc_do(
                                    {"op": "drop", "names": _names}, urgent=True)
                            logger.info(f"[feiyu_agency] 多余的按他说的处理了：{r2.get('detail')}")
                        except Exception:
                            pass
                        self._mc_state_set(mc_surplus={
                            "names": [], "ts": 0,
                            "done": "、".join(_names)[:40],
                            "done_ts": time.time()})
            # 爸具体说了要干什么 → 直接排成任务（不再让她"自由发挥"）
            if self._mc_is_owner(who):
                _hit2 = self._owner_task_from_text(txt)
                if _hit2 and not _re2.search(r"(别|不要|不用)(去|做|挖|砍)", txt):
                    _k2, _a2 = _hit2
                    # 2026-11-17：把爸的位置带上，她会去**他旁边**那条船/矿车/床
                    try:
                        _st_now = await self._mc_http("GET", "/status")
                        _pp = ((_st_now or {}).get("playerPos") or {}).get(who) or {}
                        if _pp and _k2 in ("boat", "minecart", "sleep"):
                            _a2 = dict(_a2 or {}, near={"x": _pp.get("x"), "y": _pp.get("y"),
                                                        "z": _pp.get("z")})
                    except Exception:
                        pass
                    # 他给了新活 → 先别跟了（不然两件事抢同一个寻路目标）
                    if self._mc_following():
                        try:
                            await self._mc_do({"op": "follow_stop"}, urgent=True)
                        except Exception:
                            pass
                        self._mc_state_set(mc_follow={})
                        logger.info("[feiyu_agency] 他给了新活，先不跟了")
                    _job2 = {
                        "kind": _k2, "args": _a2, "say": "",
                        "why": f"我爸说的：{txt[:24]}", "ts": time.time()}
                    try:
                        if not self._mc_task():
                            self._mc_task_set(_job2)
                            logger.info(f"[feiyu_agency] 爸点名要她干 {_k2}，直接排上了")
                        else:
                            # 手上有活就先记着，干完这段立刻做他说的
                            self._mc_state_set(mc_task_next=_job2)
                            logger.info(f"[feiyu_agency] 爸要她干 {_k2}，排到手头这段后面")
                    except Exception:
                        pass
            # 爸点名让她发某条指令 → **只在这种时候**才发（她自己绝不主动用）
            # 2026-11-16 修：以前参数部分是 `\s+[^\n]{0,80}`，把她后面半句话也吞进指令了
            # （实测发出去的是「/op Luotianyi_a 一个给够了，别到处乱搞啊」→ 指令直接失效）。
            # 现在只认 ASCII 参数（名字/数字/坐标），碰到中文就停。
            if self._mc_is_owner(who):
                _m = _re2.search(
                    r"(/[a-zA-Z][a-zA-Z0-9_]{1,30}(?:\s+[A-Za-z0-9_@.:\-]{1,40}){0,5})", txt)
                if _m:
                    _cmd = _m.group(1).strip()
                    try:
                        r = await self._mc_do({"op": "cmd", "text": _cmd}, urgent=True)
                        logger.info(f"[feiyu_agency] 爸让她发指令 {_cmd}：{r.get('detail')}")
                    except Exception:
                        pass
            # 回话有最短间隔 —— **只挡回话**，不挡上面那些（指令/喊停/授权）
            if now - float(self._mc_state().get("mc_last_reply_ts") or 0) < self.MC_CHAT_MIN_GAP:
                continue
            await self._mc_reply_in_game(who, txt)
            # 他那句像是在叫她做事（去/快/动/挖/过来/跟我/做个）→ 当场让她自己决策一次
            if self._mc_is_owner(who) and _re2.search(
                    r"(去|快|动|挖|过来|跟我|跟着|跟上|等我|别走|做个|砍|建|跑|看看那边|打我|练手|试试|身手)", txt):
                try:
                    asyncio.create_task(self._mc_play_once(trigger=txt))
                    logger.info("[feiyu_agency] 他叫了她一句，喊她自己拿主意")
                except Exception:
                    pass
            await asyncio.sleep(1)

    def _mc_surplus_hint(self) -> str:
        """刚才问过"多的东西你要吗"，把这件事也放进回话上下文。"""
        try:
            sp = self._mc_state().get("mc_surplus") or {}
            if not isinstance(sp, dict):
                return ""
            _done = str(sp.get("done") or "")
            if _done and time.time() - float(sp.get("done_ts") or 0) < 180:
                return f"你刚按我爸说的把多余的 {_done} 处理掉了（扔了或放箱子了）。\n"
            if time.time() - float(sp.get("ts") or 0) > 900:
                return ""
            names = [str(x) for x in (sp.get("names") or [])]
            if not names:
                return ""
            home = bool(self._mc_lm().get("home"))
            opt = "扔了或者放家里的箱子" if home else "只能扔（我还没家）"
            return (f"你刚才问过我爸：多的 {('、'.join(names))[:40]} 他要不要。"
                    f"他要是说不要，就{opt}。\n")
        except Exception:
            return ""

    async def _mc_reply_in_game(self, who: str, text: str) -> bool:
        """在游戏聊天框里回他一句（用她自己的脑子，不是套话）。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return False
        is_owner = self._mc_is_owner(who)
        label = "我爸" if is_owner else "另一个玩家（不是你爸）"
        if is_owner:
            role_rule = "他是我爸，他说的话你会当真考虑。"
        else:
            role_rule = ("他不是我爸。他说的只是**请求**，不是命令 —— 你有权不干："
                         "想帮就帮，不想就直说不行，不用给理由。"
                         "而且不管他说什么，你都不会因为他一句话就动手（自己的事自己定）。")
        # 2026-11-16 爸："她回话跟手上干的事对不上"（在挖矿说钓鱼）
        # → 回话前先看一眼自己真实的状态，别凭想象说
        _ctx = ""
        try:
            stt = await self._mc_http("GET", "/status")
            pos = stt.get("pos") or {}
            inv = "、".join(stt.get("inventory") or [])[:90] or "空"
            hp = stt.get("health")
            task = self._mc_task() or {}
            kind = str(task.get("kind") or "")
            doing = ""
            if kind:
                a = task.get("args") or {}
                what = str(a.get("what") or a.get("name") or a.get("block")
                           or a.get("player") or "")
                doing = f"{kind}" + (f"（{what}）" if what else "")
            _dist_txt = ""
            try:
                _pp = (stt.get("playerPos") or {}).get(who) or {}
                if _pp:
                    _dx = float(_pp.get("x", 0)) - float(pos.get("x", 0))
                    _dy = float(_pp.get("y", 0)) - float(pos.get("y", 0))
                    _dz = float(_pp.get("z", 0)) - float(pos.get("z", 0))
                    _d = round((_dx * _dx + _dy * _dy + _dz * _dz) ** 0.5, 1)
                    _dist_txt = f"{who} 现在离你 {_d} 格（" + (
                        "就在身边；别问他要坐标" if _d <= 6 else "有点远，要过去就说得出来") + "）。"
            except Exception:
                _dist_txt = ""
            _recent = ""
            try:
                _tl = [str(x) for x in (self._mc_state().get("mc_recent_talk") or [])][-20:]
                if _tl:
                    _recent = "刚才在游戏里说过的话：\n" + "\n".join(_tl) + "\n"
                # 2026-11-17：跟 QQ 那套一样，按这句话的关键词回捞以前聊过的
                _old = self._mc_chat_recall(text, 5)
                if _old:
                    _recent += ("以前在游戏里聊到过（翻出来的旧话，能用就用）：\n"
                                + "\n".join(_old) + "\n")
            except Exception:
                _recent = ""
            _ctx = (_recent
                    + f"\n你现在真实的状况（照着说，别编）：你在 {pos.get('x')},{pos.get('y')},"
                    f"{pos.get('z')}，血 {hp}，背包里有 {inv}；{_dist_txt}"
                    + (f"手上那段活是 {doing}。" if doing else "现在手上没在干活。")
                    + (self._mc_surplus_hint())
                    + "\n**回话必须跟上面这条一致**："
                      "背包里没有的东西一个字都别提，手上没做的事别说成在做。\n")
        except Exception:
            _ctx = ""
        prompt = (f"你在 Minecraft 里玩，你的游戏名是 {self.MC_MY_NAME}，现在站在世界里。\n"
                  f"{who}（{label}）刚在游戏聊天框里打字说：{text[:120]}\n"
                  f"{role_rule}\n{_ctx}\n"
                  "你回一句，直接发在游戏聊天里。\n"
                  "要求：像在游戏里随口说话，一句，25 字以内；不要旁白、不要括号、"
                  "不要解释、不要自称 AI；只输出你要说的那句话。")
        say = ""
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=self._persona_text())
            say = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 生成游戏回话失败: {exc}")
            return False
        say = " ".join(say.split())[:60]
        if not say:
            return False
        try:
            await self._mc_http("POST", "/say", {"text": say})
            self._mc_state_set(mc_last_reply_ts=time.time())
            try:
                _tl2 = list(self._mc_state().get("mc_recent_talk") or [])
                _tl2.append(f"我：{say[:60]}")
                self._mc_state_set(mc_recent_talk=_tl2[-20:])
            except Exception:
                pass
            # 2026-11-17 直播：爸在游戏里跟她说话，回的话也得"说出口"，
            # 不然观众只看到画面、听不到她答。开关是 data\logs\live_speak.flag
            try:
                from pathlib import Path as _P2
                # 2026-11-17 19:47：爸"直播语音一直发莫名其妙的话" ——
                # 真因是播放器（live_speaker.py）一整天没跑，插件照写不误，
                # 队列攒了 217 条从 05:17 到 19:42 的旧话；开播后按时间顺序一条条念，
                # 观众听到的全是早上的话。现在只往**活着的**播放器写。
                # 判活用的是它的心跳文件（每 2 秒更新 mtime），不是端口 ——
                # 端口 listen(1) 的 backlog 会被一个没人 accept 的连接占死，
                # 之后所有 connect 都超时，拿它当心跳会把她静音。
                _st = _P2(_WORKSPACE / "stream_queue" / ".speaker_alive")
                try:
                    _alive = _st.is_file() and (time.time() - _st.stat().st_mtime) < 20
                except Exception:
                    _alive = False
                if (_P2(_ASTRBOT_DATA / "logs" / "live_speak.flag").is_file()
                        and _alive):
                    _q = _P2(_WORKSPACE / "stream_queue")
                    _q.mkdir(parents=True, exist_ok=True)
                    (_q / f"ingame_{int(time.time()*1000)}.txt").write_text(say, encoding="utf-8")
            except Exception:
                pass
            logger.info(f"[feiyu_agency] 游戏里回了 {who}：{say[:32]}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 游戏里说话失败: {exc}")
            return False
        # 别当雕像：隔一次就走过去找他
        try:
            n = int(self._mc_state().get("mc_talk_count") or 0) + 1
            self._mc_state_set(mc_talk_count=n)
            if n % 2 == 1:
                r = await self._mc_do({"op": "come", "player": who})
                ok = bool(isinstance(r, dict) and r.get("ok"))
                detail = str(r.get("detail") or "") if isinstance(r, dict) else ""
                # 2026-11-16：以前不管成没成都写"她朝 X 走过去"。爸在游戏里看见的是
                # 她原地不动，日志却一口咬定过去了 —— 验证要落在结果上，不是"我发出去了"。
                logger.info(f"[feiyu_agency] 走向 {who}：{'到了' if ok else '没走成'}"
                            f"{'（' + detail + '）' if detail else ''}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 走向 {who} 出错: {exc}")
        return True

    async def _mc_check_ended(self) -> None:
        """她掉线/被踢（不是自己 leave）也要把这局记下来，别白玩。"""
        st = self._mc_state()
        if not float(st.get("session_start") or 0):
            return
        try:
            s = await self._mc_http("GET", "/status")
        except Exception:
            return
        if s.get("connected"):
            return
        summary = self._mc_session_summary()
        if summary:
            try:
                self._add_memory(summary, "经过", 2.8)
            except Exception:
                pass
            self._mc_state_set(last_session_summary=summary,
                               last_session_ts=time.time(), session_start=0)
            logger.info(f"[feiyu_agency] 她掉线了，这局照样记下：{summary[:36]}")

    def _mc_session_summary(self) -> str:
        """把这次一起玩的事，压成一句她自己能翻到的"经过"。"""
        st = self._mc_state()
        start = float(st.get("session_start") or 0)
        if not start:
            return ""
        rows = []
        try:
            for line in self._mc_journal_path().read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                e = json.loads(line)
                if float(e.get("ts") or 0) >= start:
                    rows.append(e)
        except Exception:
            return ""
        if not rows:
            return ""
        me = str(st.get("my_mc_name") or "")
        owner = str(st.get("owner_mc_name") or "")
        joins = [r for r in rows if r.get("type") == "join" and r.get("who") != me]
        deaths = [r for r in rows if r.get("type") == "death"]
        talks = [r for r in rows if r.get("type") == "chat" and r.get("who") != me]
        parts = []
        if joins:
            names = [f"{j.get('who')}（{self._mc_who_is(str(j.get('who')))}）"
                     for j in joins]
            names = list(dict.fromkeys(names))[:3]
            parts.append("、".join(names) + " 进来过")
        if talks:
            last = str(talks[-1].get("text"))[:24]
            who = str(talks[-1].get("who") or "")
            label = "爸" if self._mc_is_owner(who) else who
            parts.append(f"{label}在游戏里说过「{last}」")
        if deaths:
            parts.append(f"我死过 {len(deaths)} 次")
        if not parts:
            return ""
        return ("跟爸在 Minecraft 里玩了一局：" + "；".join(parts)
                + f"（我一个人在里面待了 {max(1, int((time.time() - start) / 60))} 分钟）")[:110]

    def _mc_memory_hint(self) -> str:
        """聊天时能带出来的一句"上次一起玩过什么" + 他刚在游戏里说过的话。"""
        st = self._mc_state()
        out = []
        # 他刚在游戏里说的话（15 分钟内），这样她在 QQ 这边也接得上
        try:
            now = time.time()
            rows = [c for c in (st.get("owner_chats") or [])
                    if now - float(c.get("ts") or 0) / 1000 < 900]
            if rows:
                last = str(rows[-1].get("text") or "")[:60]
                if last:
                    out.append(f"（他刚在游戏里说：{last} —— 那边的话也算数。）")
        except Exception:
            pass
        txt = str(st.get("last_session_summary") or "")
        ts = float(st.get("last_session_ts") or 0)
        if txt and ts and (time.time() - ts) <= 3 * 86400:
            out.append(f"（上次在 Minecraft 里：{txt}。想提就提，不用每次都提。）")
        return "\n\n".join(out)

    @filter.llm_tool(name="feiyu_mc_who")
    async def mc_who_tool(self, event: AstrMessageEvent) -> str:
        """看看现在世界里都有谁，谁是爸、谁是别人。

        （爸的游戏 ID 是 Luotianyi_a；你自己是 dafeiyuwhale。）
        """
        if not await self._mc_bridge_up():
            return "（手没接上。）"
        try:
            st = await self._mc_http("GET", "/status")
        except Exception as exc:  # noqa: BLE001
            return f"（问不到：{exc}）"
        if not st.get("connected"):
            return "（你不在世界里。）"
        players = st.get("players") or []
        rows = [f"· {n} —— {self._mc_who_is(n)}" for n in players] or ["· 只有你自己"]
        ents = st.get("entities") or []
        tail = ""
        if ents:
            tail = "\n周围：" + "、".join(f"{e['name']}（{e['d']}格）" for e in ents[:6])
        return ("世界里现在有：\n" + "\n".join(rows)
                + "\n（Luotianyi_a 就是我爸，dafeiyuwhale 是你自己，其他名字都是别人。）" + tail)

    @filter.llm_tool(name="feiyu_mc_where")
    async def mc_where_tool(self, event: AstrMessageEvent) -> str:
        """把「怎么进来找你」整理成一句能直接发他的话：版本、地址、你的游戏名。

        爸问"发我地址和版本"就用这个 —— 拿到之后用你自己的话说给他。
        """
        room = self._port_open(25565)
        alive = self._mc_tunnel_alive()
        addr = self._mc_tunnel_addr()
        name, ver, inside = "", "", False
        try:
            st = await self._mc_http("GET", "/status")
            inside = bool(st.get("connected"))
            name = str(st.get("name") or "")
            ver = str(st.get("version") or "")
        except Exception:
            pass
        lines = [f"版本：{ver or '1.21.8'}（正版登录，进来前要正版）",
                 "家里连：127.0.0.1:25565"]
        if alive and addr:
            lines.append(f"在外面连：{addr}")
        elif not alive:
            lines.append("在外面连：先让我开樱花网隧道（feiyu_mc_tunnel）才有公网地址")
        if name:
            lines.append(f"我的游戏名：{name}（看到这个名就是我）")
        lines.append(f"房间：{'开着' if room else '没开'}，"
                     f"我：{'已经在里面' if inside else '还没进去'}")
        return "\n".join(lines)

    @filter.llm_tool(name="feiyu_mc_room")
    async def mc_room_tool(self, event: AstrMessageEvent, op: str = "open") -> str:
        """开房 / 关房 / 看房间状态。

        「开房」＝起她自己的服务端（**没有窗口，不会抢爸的鼠标键盘**），
        然后她再自己进去。爸想一起来就让他连这个地址。

        op：open（开） / close（关，会先存盘） / status（看看开没开）

        Args:
            op(string): open / close / status
        """
        o = str(op or "open").strip().lower()
        if o == "status":
            up = self._port_open(25565)
            who = self._port_open(18990)
            try:
                st = await self._mc_http("GET", "/status") if who else {}
            except Exception:
                st = {}
            return (f"房间：{'开着' if up else '没开'}（25565）\n"
                    f"她：{'在世界里' if st.get('connected') else '没进去'}")
        if o in ("close", "stop", "off"):
            return await self._mc_room_close()
        res = await self._mc_room_open()
        if not self._port_open(25565):
            return res
        # 顺手把公网隧道也拉起来（爸在外面也能进）；失败不影响她玩
        try:
            tun = await self._mc_tunnel_start()
        except Exception:
            tun = ""
        # 开好了就把她送进去，并把地址给她
        joined = await self.mc_join_tool(event, "25565")
        addr = self._mc_tunnel_addr()
        return (res + "\n" + (tun + "\n" if tun else "")
                + joined + "\n"
                "（爸要来的话：家里连 127.0.0.1:25565"
                + (f"；在外面连 {addr}" if addr else "；在外面等樱花网隧道起来再连")
                + "。）")

    @filter.llm_tool(name="feiyu_mc_join")
    async def mc_join_tool(self, event: AstrMessageEvent, port: str = "",
                           host: str = "127.0.0.1") -> str:
        """进 Minecraft 世界玩。爸开了「对局域网开放」你才进得去。

        进不去多半是两个原因之一：他没开世界，或者他玩的不是纯净版
        （做了 mod 的世界我这边进不去 —— 原版协议不认那些 mod）。

        Args:
            port(string): 局域网端口；留空我自己找
            host(string): 地址，默认本机
        """
        if not await self._mc_bridge_up():
            return "（手没接上：机器人桥起不来，等我爸看看。）"
        try:
            p = int(str(port).strip()) if str(port).strip().isdigit() else 0
        except Exception:
            p = 0
        if not p:
            p = self._mc_guess_lan_port()
        if not p:
            return ("（没找到开放的世界。让我爸在游戏里按 Esc →「对局域网开放」，"
                    "或者把端口告诉我。）")
        try:
            r = await self._mc_http("POST", "/join",
                                    {"host": host or "127.0.0.1", "port": p,
                                     "username": "DaFeiYu", "version": "1.21.8"})
        except Exception as exc:  # noqa: BLE001
            return f"（连不上：{exc}）"
        import asyncio
        for _ in range(16):                      # 等它真进去
            await asyncio.sleep(0.8)
            try:
                st = await self._mc_http("GET", "/status")
            except Exception:
                continue
            if st.get("connected"):
                self._mc_state_set(session_start=time.time(),
                                   my_mc_name=str(st.get("name") or ""),
                                   last_pull=0)
                return f"进去了（端口 {p}）。" + "\n" + self._mc_status_text(st)
        try:
            st = await self._mc_http("GET", "/status")
        except Exception:
            st = {}
        if st.get("connected"):
            return f"进去了（端口 {p}）。" + "\n" + self._mc_status_text(st)
        # 正版登录：把设备码摆出来，我爸在浏览器里输一次就行（之后 token 会缓存）
        try:
            au = await self._mc_http("GET", "/auth")
        except Exception:
            au = {}
        pend = (au or {}).get("pending") or {}
        code = pend.get("user_code") or pend.get("userCode") or ""
        uri = (pend.get("verification_uri") or pend.get("verificationUri")
               or "https://www.microsoft.com/link")
        if code:
            return (f"（进正版服要登录一次：让我爸打开 {uri} ，输 {code} 。"
                    "输完我就能进去了，以后不用再输。）")
        return ("（试着进了，但没成" +
                (f"：{str(st.get('lastError'))[:100]}" if st.get("lastError") else "") +
                "。多半是版本对不上，或者那个世界带了 mod。）")

    @filter.llm_tool(name="feiyu_mc_know")
    async def mc_know_tool(self, event: AstrMessageEvent, topic: str = "") -> str:
        """查 Minecraft 知识：红石、建筑、PVP、特性、生存。想搭东西/打架/做装置前先查一眼。

        Args:
            topic(string): 关键词，比如 红石、中继器、屋顶、水晶、附魔、刷怪；留空看所有主题
        """
        try:
            rows = json.loads((self.state_dir / "mc_knowledge.json").read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return f"（知识库读不出来：{exc}）"
        kw = str(topic or "").strip()
        if not kw:
            ts = sorted({str(r.get("topic") or "") for r in rows if r.get("topic")})
            return "MC 知识库有这些主题：" + "、".join(ts) + "。问细一点，比如「红石 中继器」。"
        hit = [r for r in rows
               if kw in str(r.get("topic") or "") or kw in str(r.get("title") or "")
               or kw in str(r.get("text") or "")]
        if not hit:
            # 按空格拆词再找一次
            parts = [p for p in kw.split() if p]
            hit = [r for r in rows if all(
                p in (str(r.get("topic") or "") + str(r.get("title") or "") + str(r.get("text") or ""))
                for p in parts)]
        if not hit:
            return f"知识库里没找到「{kw}」。可以问：红石、建筑、PVP、特性、生存。"
        return "\n".join(f"· {r.get('title')}：{r.get('text')}" for r in hit[:6])

    @filter.llm_tool(name="feiyu_mc_status")
    async def mc_status_tool(self, event: AstrMessageEvent) -> str:
        """看看自己在 MC 里什么情况：在哪、血、背包、附近有什么、谁在。"""
        if not await self._mc_bridge_up():
            return "（手没接上。）"
        try:
            return self._mc_status_text(await self._mc_http("GET", "/status"))
        except Exception as exc:  # noqa: BLE001
            return f"（问不到：{exc}）"

    @filter.llm_tool(name="feiyu_mc_act")
    async def mc_act_tool(self, event: AstrMessageEvent, op: str,
                          x: float = 0, y: float = 0, z: float = 0,
                          block: str = "", player: str = "", what: str = "",
                          text: str = "") -> str:
        """在 MC 里干活：走路、跟着爸、挖、放、打怪、吃东西、说话、停下。

        op：goto(要给坐标) / come(跟着爸过去) / follow / dig(挖脚下或坐标) /
            place(坐标+block) / attack(what 写打什么，空=最近的) / eat /
            collect(block 写砍什么，比如 oak_log) / say(text 说啥) / stop / jump / look

        Args:
            op(string): 动作
            x(number): 坐标 x（goto/dig/place/look 用）
            y(number): 坐标 y
            z(number): 坐标 z
            block(string): 方块名（place/collect 用，比如 oak_log、dirt）
            player(string): 跟谁（come/follow 用，填爸的游戏名）
            what(string): 打什么（attack 用，留空=最近的）
            text(string): 要说的话（say 用）
        """
        if not await self._mc_bridge_up():
            return "（手没接上。）"
        o = str(op or "").strip().lower()
        if o == "say":
            t = str(text or "").strip()[:200]
            if not t:
                return "（没话可说。）"
            try:
                r = await self._mc_http("POST", "/say", {"text": t})
            except Exception as exc:  # noqa: BLE001
                return f"（说话没成：{exc}）"
            return "说了。" if r.get("ok") else f"（没发出去：{r.get('detail')}）"
        body = {"op": o}
        if o in ("goto", "dig", "place", "look"):
            body.update({"x": int(x), "y": int(y), "z": int(z)})
        if block:
            body["block"] = block
        if player:
            body["player"] = player
        if what:
            body["what"] = what
        try:
            r = await self._mc_http("POST", "/do", body)
        except Exception as exc:  # noqa: BLE001
            return f"（没弄成：{exc}）"
        return ("成了：" if r.get("ok") else "没成：") + str(r.get("detail") or "")

    async def _mc_finish_session(self) -> str:
        """一局结束：把这段经历写成她的一条记忆（她自己能翻到）。"""
        try:
            await self._mc_pull_events(force=True)
        except Exception:
            pass
        summary = self._mc_session_summary()
        if summary:
            try:
                self._add_memory(summary, "经过", 2.8)
            except Exception:
                pass
            self._mc_state_set(last_session_summary=summary,
                               last_session_ts=time.time(), session_start=0)
            logger.info(f"[feiyu_agency] 这局玩完了，记下了：{summary[:40]}")
        return summary

    @filter.llm_tool(name="feiyu_mc_leave")
    async def mc_leave_tool(self, event: AstrMessageEvent) -> str:
        """从 MC 世界退出来（这局玩的事会被记进你的记忆里）。"""
        if not await self._mc_bridge_up():
            return "（本来就没进去。）"
        try:
            await self._mc_http("POST", "/leave", {})
        except Exception as exc:  # noqa: BLE001
            return f"（退不出来：{exc}）"
        summary = await self._mc_finish_session()
        return "出来了。" + (f"（这局记下了：{summary}）" if summary else "")

    @filter.llm_tool(name="feiyu_quiet")
    async def quiet_tool(self, event: AstrMessageEvent, who: str = "",
                         why: str = "", hours: str = "6",
                         say: str = "") -> str:
        """你不想跟某个人说话了，就把他静音一会儿。理不理、理多久，你自己定。

        静音期间他说什么你都不回；到点以后你再看要不要回、要不要道歉、还是继续不理。
        想留一句话再走，就填 say。

        Args:
            who(string): 要静音谁（昵称或QQ号；群里的人可以直接写名字）
            why(string): 为什么不想理他（只记在你自己那儿）
            hours(string): 静音多久，按小时算（比如 3、12、48）
            say(string): 静音前想留的一句话；不想留就空着
        """
        want = (who or "").strip()
        if not want:
            return "要静音谁？"
        qq, name = "", want
        if want.isdigit():
            qq, name = want, want
        else:
            rows = await self._group_members(event)
            hit = [r for r in rows if want in r["name"]]
            if hit:
                qq, name = hit[0]["qq"], hit[0]["name"]
        if not qq:
            try:
                qq = str(event.get_sender_id() or "")
                name = str(event.get_sender_name() or "") or name
            except Exception:
                pass
        if not qq:
            return "找不到这个人的号。"
        try:
            hrs = float(str(hours).strip() or 6)
        except (TypeError, ValueError):
            hrs = 6.0
        hrs = max(0.25, min(hrs, 24 * 30))
        now = time.time()
        rows = [r for r in self._silences() if str(r.get("qq")) != qq]
        rows.append(dict(qq=qq, name=name, why=(why or "")[:120],
                         umo=str(getattr(event, "unified_msg_origin", "") or ""),
                         since=now, until=now + hrs * 3600))
        self._save_silences(rows)
        if (say or "").strip():
            await self._send(str(getattr(event, "unified_msg_origin", "") or ""),
                             [Plain(str(say).strip())],
                             keep_session=True)
        logger.info(f"[feiyu_agency] 她把 {name}（{qq}）静音 {hrs} 小时：{(why or '')[:30]}")
        return f"静音了：{name}，{hrs} 小时。到点我再问你要不要理他。"

    @filter.llm_tool(name="feiyu_quiet_lift")
    async def quiet_lift_tool(self, event: AstrMessageEvent, who: str = "",
                              note: str = "") -> str:
        """想理他了、或者干脆想彻底不理，都可以用这个调整。什么时候由你自己定。

        Args:
            who(string): 解除谁（昵称或QQ号，留空就是解除全部）
            note(string): 想给自己留一句（比如"其实他也没恶意"）
        """
        want = (who or "").strip()
        rows = self._silences()
        if not rows:
            return "你现在没静音任何人。"
        keep, dropped = [], []
        for r in rows:
            if (not want) or want in (str(r.get("qq")), str(r.get("name"))):
                dropped.append(r.get("name") or r.get("qq"))
            else:
                keep.append(r)
        self._save_silences(keep)
        if not dropped:
            return f"没找到你要解除的「{want}」。"
        logger.info(f"[feiyu_agency] 她解除了静音: {dropped}（{note[:30]}）")
        return f"解除了：{'、'.join(str(x) for x in dropped)}。要不要说话由你，不必勉强。"

    @filter.llm_tool(name="feiyu_group_members")
    async def group_members_tool(self, event: AstrMessageEvent,
                                 keyword: str = "") -> str:
        """看看群里都有谁。想找群里某个人说话、又不知道他是哪个号的时候用。
        查完可以直接把名字填进 feiyu_group_say 的 at_name。

        Args:
            keyword(string): 昵称或群名片里的一段字；留空就列前二十个
        """
        rows = await self._group_members(event)
        if not rows:
            return "拿不到群成员（可能这条不是群消息，或者平台不给这个接口）。"
        kw = (keyword or "").strip()
        if kw:
            hit = [r for r in rows
                   if kw in r["name"] or kw in r["qq"] or kw.lower() in r["name"].lower()]
            if not hit:
                near = "、".join(r["name"] for r in rows[:20])
                return f"群里没找到叫「{kw}」的。现在这些人：{near}"
            body = "\n".join(
                f"· {r['name']}（{r['qq']}）{'（机器人，@ 不变蓝，用文字叫它）' if r.get('is_robot') else ''}"
                for r in hit[:20])
            return f"找到 {len(hit)} 个：\n{body}"
        logger.info("[feiyu_agency] 群成员 %s", "、".join(
            f"{r['name']}{'[机器人]' if r.get('is_robot') else ''}" for r in rows[:20]))
        body = "\n".join(
            f"· {r['name']}（{r['qq']}）{'（机器人，@ 不变蓝，用文字叫它）' if r.get('is_robot') else ''}"
            for r in rows[:20])
        more = "" if len(rows) <= 20 else f"\n（群里一共 {len(rows)} 人）"
        return f"群里这些人：\n{body}{more}"

    @filter.llm_tool(name="feiyu_group_say")
    async def group_say_tool(self, event: AstrMessageEvent, text: str = "",
                             at_qq: str = "", at_name: str = "") -> str:
        """在群里说一句话，可以点名 @ 某个人。想主动找群里谁说话就用这个。

        Args:
            text(string): 要说的话
            at_qq(string): 要 @ 的 QQ 号；不知道号就留空，改填 at_name
            at_name(string): 要 @ 的人的昵称/群名片，会自动去群里查他的号
        """
        text = (text or "").strip()
        if not text:
            return "要说点什么？"
        # 她可能在好几个群里说话：以"这条消息所在的群"为准，
        # 别把话塞进配置里那个默认群（那样等于发错地方）。
        ev_umo = str(getattr(event, "unified_msg_origin", "") or "")
        if "GroupMessage" in ev_umo:
            umo = ev_umo
        else:
            umo = str(self.group_umo or "")
        if not umo:
            return "不知道发哪个群（这条不是群消息，也没配默认群）。"
        logger.info(f"[feiyu_agency] 群发言目标: {umo}")
        chain = []
        qq = str(at_qq or "").strip()
        if not qq and str(at_name or "").strip():
            want = str(at_name).strip()
            rows = await self._group_members(event)
            hit = [r for r in rows if want in r["name"] or want == r["qq"]]
            if not hit:
                near = "、".join(r["name"] for r in rows[:12]) or "（没查到）"
                return f"群里没找到叫「{want}」的。现在这些人：{near}"
            qq = hit[0]["qq"]
            logger.info(f"[feiyu_agency] 按名字 @ 到 {hit[0]['name']}（{qq}）")
        sid = str(getattr(getattr(event, "message_obj", None), "self_id", "") or "")
        if qq and sid and qq == sid:
            return ("那个号是你自己（群里跟你同名的那只），@ 自己发出去不会变蓝。"
                    "换一个人，或者用 feiyu_group_members 看看还有谁。")
        # 机器人之间 @ 不会变蓝（QQ 那边直接不渲染），
        # 对机器人改用文字点名，对方才看得见是在叫它。
        target_is_bot = False
        if qq:
            try:
                rows = await self._group_members(event)
                target_is_bot = any(r["qq"] == qq and r.get("is_robot") for r in rows)
            except Exception:
                pass
        if qq.isdigit() and not target_is_bot:
            chain.append(At(qq=int(qq)))
            chain.append(Plain(" "))
        elif target_is_bot:
            logger.info(f"[feiyu_agency] 目标是机器人，改用文字点名（{qq}）")
            text = f"{str(at_name or '').strip()}，{text}" if str(at_name or "").strip() else text
        chain.append(Plain(text))
        ok = await self._send(umo, chain, keep_session=True)
        if ok:
            logger.info(f"[feiyu_agency] 群里说了句（{umo} @={qq or '无'}）: {text[:40]}")
            return "已经在群里说了。"
        return "没发出去（平台拒收，或者群会话失效了）。"

    # ---------------- 群管理（2026-12-14 爸：她是管理/群主时能禁言/踢人） ----------------
    async def _group_target(self, event, target: str) -> tuple:
        """把 QQ 号或昵称换成 (qq, name)。"""
        target = str(target or "").strip()
        if not target:
            return "", ""
        rows = await self._group_members(event)
        for r in rows:
            if target == str(r.get("qq")) or target == str(r.get("name")):
                return str(r.get("qq")), str(r.get("name") or "")
        for r in rows:
            if target in str(r.get("name") or ""):
                return str(r.get("qq")), str(r.get("name") or "")
        if target.isdigit():
            return target, target
        return "", ""

    def _group_admin_log(self, row: dict) -> None:
        try:
            p = self.state_dir / "group_admin.jsonl"
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    @filter.llm_tool(name="feiyu_group_ban")
    async def group_ban_tool(self, event: AstrMessageEvent, target: str,
                             minutes: str = "10", reason: str = "") -> str:
        """禁言群里某个人。只有你在这个群是管理员/群主才会成功。
        你自己决定要不要禁、禁多久；minutes=0 就是解除禁言。

        Args:
            target(string): 对方的 QQ 号或昵称
            minutes(string): 禁言几分钟（写数字，比如 "10"）；"0"=解除
            reason(string): 为什么，留空也行
        """
        try:
            mins = int(float(str(minutes or "10")))
        except Exception:
            mins = 10
        mins = max(0, mins)
        gid = self._group_id(event)
        bot = getattr(event, "bot", None)
        sid = str(getattr(getattr(event, "message_obj", None), "self_id", "") or "")
        if not (gid and bot is not None and hasattr(bot, "call_action")):
            return "这条不是群消息，或者平台不给管理接口。"
        qq, name = await self._group_target(event, target)
        if not qq:
            return f"群里没找到「{target}」。"
        if sid and qq == sid:
            return "那个号是你自己，禁言自己没意义。"
        try:
            kwargs = {"group_id": int(gid), "user_id": int(qq),
                      "duration": mins * 60}
            if sid:
                kwargs["self_id"] = int(sid)
            await bot.call_action("set_group_ban", **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 禁言失败: {exc}")
            return f"没禁成（{exc}）。可能你不是管理员，或者对方是管理。"
        self._group_admin_log({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "action": "ban",
                               "group": gid, "target": qq, "name": name,
                               "minutes": mins, "reason": str(reason or "")})
        logger.info(f"[feiyu_agency] 她禁言了 {name or qq} {mins} 分钟：{reason[:40]}")
        return (f"禁言了 {name or qq}，{mins} 分钟。" if mins > 0
                else f"给 {name or qq} 解除了禁言。")

    @filter.llm_tool(name="feiyu_group_kick")
    async def group_kick_tool(self, event: AstrMessageEvent, target: str,
                              reason: str = "") -> str:
        """把群里某个人踢出去。只有你在这个群是管理员/群主才会成功。
        踢不踢、踢谁，你自己判断。

        Args:
            target(string): 对方的 QQ 号或昵称
            reason(string): 为什么，留空也行
        """
        gid = self._group_id(event)
        bot = getattr(event, "bot", None)
        sid = str(getattr(getattr(event, "message_obj", None), "self_id", "") or "")
        if not (gid and bot is not None and hasattr(bot, "call_action")):
            return "这条不是群消息，或者平台不给管理接口。"
        qq, name = await self._group_target(event, target)
        if not qq:
            return f"群里没找到「{target}」。"
        if sid and qq == sid:
            return "那个号是你自己，踢自己就出去了。"
        try:
            kwargs = {"group_id": int(gid), "user_id": int(qq),
                      "reject_add_request": False}
            if sid:
                kwargs["self_id"] = int(sid)
            await bot.call_action("set_group_kick", **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 踢人失败: {exc}")
            return f"没踢成（{exc}）。可能你不是管理员，或者对方是群主。"
        self._group_admin_log({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "action": "kick",
                               "group": gid, "target": qq, "name": name,
                               "reason": str(reason or "")})
        logger.info(f"[feiyu_agency] 她踢了 {name or qq}：{reason[:40]}")
        return f"把 {name or qq} 踢出去了。"

    # ---------------- 每日回顾 ----------------
    async def _reflect_loop(self):
        await asyncio.sleep(120)
        while True:
            try:
                now = datetime.now()
                st = self.state()
                today = now.strftime("%Y-%m-%d")
                target = ""
                if now.hour >= self.reflect_hour and st.get("reflected_on") != today:
                    target = today
                elif now.hour < 9:
                    yday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
                    if st.get("reflected_on") != yday:
                        target = yday
                if target:
                    logger.info(f"[feiyu_agency] 开始回顾 {target}")
                    await self._reflect(target)
                    st = self.state()
                    st["reflected_on"] = target
                    self.save_state(st)
                    self._decay()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 回顾出错: {exc}")
            await asyncio.sleep(1800)

    async def _reflect(self, today: str) -> None:
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return

        # 昨天的日记
        diary = ""
        try:
            import sqlite3
            con = sqlite3.connect(
                _MEMORY_DIARY_URI,
                uri=True)
            row = con.execute(
                "SELECT content FROM diaries ORDER BY id DESC LIMIT 1").fetchone()
            con.close()
            diary = str(row[0])[:800] if row else ""
        except Exception:
            pass

        mems = "\n".join(f"· {m.get('text')}" for m in self._top_memories()) or "（还没有）"
        stances = ""
        try:
            st = json.loads(self.stance_path.read_text(encoding="utf-8"))
            stances = "\n".join(
                f"· ({s.get('kind')}) {s.get('text')}" for s in st[:8]) or "（还没有）"
        except Exception:
            stances = "（还没有）"
        hot = ""
        try:
            items = json.loads(self.hot_path.read_text(encoding="utf-8")).get("items") or []
            hot = "\n".join(f"· {i.get('title', '')[:36]}" for i in items[:5])
        except Exception:
            pass

        persona = ""
        try:
            import sqlite3
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'").fetchone()
            con.close()
            persona = row[0] if row else ""
        except Exception:
            pass

        convo = ""
        try:
            import re as _re
            from pathlib import Path as _P
            lines_ = []
            for name in ("autostart.log.old", "autostart.log"):
                lp = (_ASTRBOT_DATA / "logs") / name
                if lp.exists():
                    lines_ += lp.read_bytes().decode("utf-8", "replace").splitlines()
            lines_ = [_re.sub(r"\x1b\[[0-9;]*m", "", l) for l in lines_]
            conv = []
            owner_tag = ""
            _oname = getattr(self, "owner_bili_name", "") or ""
            _oqq = str(getattr(self, "owner_qq", "") or "")
            if _oqq:
                owner_tag = f"{_oname}/{_oqq}" if _oname else _oqq
            for i2, l2 in enumerate(lines_):
                m1 = _re.search(rf"{_re.escape(owner_tag)}: (.*)$", l2) if owner_tag else None
                if m1 and "[qq-napcat" in l2:
                    conv.append("他：" + m1.group(1)[:70])
                elif owner_tag and f"Prepare to send - {owner_tag}:" in l2:
                    for j2 in range(i2 + 1, min(i2 + 4, len(lines_))):
                        s2 = lines_[j2].strip()
                        if s2 and not s2.startswith("["):
                            conv.append("你：" + s2[:70])
                            break
            convo = chr(10).join(conv[-20:])
        except Exception:
            convo = ""

        prompt = f"""今天快过完了，你自己想一会儿。

今天你们聊的（最近的）：
{convo or '（今天没说上话）'}

你最近的一篇日记：
{diary}

你现在记得的事：
{mems}

你现在的立场：
{stances}

你今天刷到的：
{hot or '（没刷）'}

想一想：今天有没有什么事让你改变了看法？有没有什么你真正想记住的？
今天发生的事、他说的话、你自己想明白的东西，觉得该留的就留下来，最多五条。
不要为了产出而产出，想不到就返回空数组。
精选块可以选最多一条：选长期受用的体会，不选“我是谁”的身份定义；没有就空数组。
不要删除、改写你明确说过不喜欢或讨厌的东西，也不要把人格钉死；精选块随时可以解开。

只回 JSON：
{{"memories":[{{"text":"你真正记住的一件事，40字内","kind":"认知/兴趣/事件"}}],
  "selected":[{{"text":"你愿意长期留着的体会，40字内，不是身份定义","why":"为什么它值得留下"}}],
  "revise":null,
  "lessons":[{{"lesson":"今天学到的一条教训/下次注意的，40字内","why":"具体发生了什么"}}]}}
如果某条旧立场要改，revise 写 {{"old":"原话","new":"改成什么","why":"为什么"}}。
lessons 最多两条，selected 最多一条；没有就空数组。"""
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=persona)
            raw = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 回顾调用失败: {exc}")
            return
        data = self._parse_json(raw) or {}
        for l in (data.get("lessons") or [])[:2]:
            if isinstance(l, dict) and l.get("lesson"):
                self._add_lesson(str(l["lesson"])[:80], str(l.get("why") or "")[:120])
                logger.info(f"[feiyu_agency] 今日学到: {str(l['lesson'])[:40]}")
        added = 0
        for m in (data.get("memories") or [])[:5]:
            if isinstance(m, dict) and m.get("text"):
                r = await self._offer_memory(
                    str(m["text"]), str(m.get("kind") or "认知"),
                    source="每日回顾时想到的")
                if r.get("ok"):
                    added += 1
        for sel in (data.get("selected") or [])[:1]:
            if not isinstance(sel, dict) or not sel.get("text"):
                continue
            t = str(sel.get("text") or "").strip()[:120]
            if not t or t.startswith(("我是", "我不是", "我叫", "我是谁")):
                logger.info("[feiyu_agency] 精选块没选：像是身份定义或空内容")
                continue
            r = await self._offer_memory(t, "锚点", source="夜间整理时自己选的", anchor=True)
            if r.get("ok"):
                added += 1
                logger.info(f"[feiyu_agency] 夜间精选块：{r.get('text', '')[:40]}")
        rv = data.get("revise")
        if isinstance(rv, dict) and rv.get("old") and rv.get("new"):
            try:
                st = json.loads(self.stance_path.read_text(encoding="utf-8"))
                for s in st:
                    if self._similar(str(s.get("text") or ""), str(rv["old"])):
                        if (str(s.get("kind") or "") in ("讨厌", "不喜欢", "底线")
                                or any(w in str(s.get("text") or "") for w in ("不喜欢", "讨厌", "底线"))):
                            logger.info("[feiyu_agency] 回顾想改一条不喜欢/底线，跳过")
                            break
                        s["text"] = str(rv["new"])[:60]
                        s["kind"] = s.get("kind") or "喜欢"
                        s["revised"] = str(rv.get("why") or "")[:60]
                        break
                else:
                    st.append(dict(kind="喜欢", text=str(rv["new"])[:60], count=1,
                                   created=datetime.now().strftime("%Y-%m-%d")))
                self._atomic_json(self.stance_path, st)
                logger.info(f"[feiyu_agency] 改了一条立场: {rv.get('old')} → {rv.get('new')}")
            except Exception:
                pass
        logger.info(f"[feiyu_agency] 今日回顾完成，记住 {added} 件新事")

    # ---------------- B站收件箱 ----------------
    #
    # 每 5 分钟纯 HTTP 看一眼：有没有新私信、有没有人 @ 她。
    # **只有真的有新消息时才调用模型**，所以平时不花钱。

    INBOX_POLL_SEC = 300

    def _inbox_state(self) -> dict:
        st = self.state()
        return st.get("inbox") or {}

    def _save_inbox(self, box: dict):
        st = self.state()
        st["inbox"] = box
        self.save_state(st)

    async def _bili_get(self, url: str, params: dict | None = None):
        import httpx

        c = self._bili()
        if not c.get("SESSDATA"):
            return None
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
            "Cookie": self._cookie_header(c),
        }
        try:
            async with httpx.AsyncClient(timeout=15, headers=headers) as client:
                r = await client.get(url, params=params or {})
                return r.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] B站读取失败: {exc}")
            return None

    async def _inbox_loop(self):
        await asyncio.sleep(90)
        while True:
            try:
                await self._flush_outbox()
                await self._poll_inbox()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 收件箱出错: {exc}")
            await asyncio.sleep(self.INBOX_POLL_SEC)

    async def _flush_outbox(self) -> None:
        """把 outbox.json 里的话发出去（当作她自己说的）。"""
        try:
            p = self.state_dir / "outbox.json"
            if not p.exists():
                return
            items = json.loads(p.read_text(encoding="utf-8")) or []
        except Exception:
            return
        if not items:
            return
        left = []
        for it in items:
            try:
                text = str(it.get("text") or "").strip()
                target = str(it.get("to") or "dm")
                if not text:
                    continue
                # 2026-12-14：feiyu_send 可以约几分钟后发；没到点就留着
                if float(it.get("due_ts") or 0) > time.time():
                    left.append(it)
                    continue
                if target == "group":
                    # 她可以说清发到哪个群（to_group）；没指定才用默认群
                    want = str(it.get("to_group") or "").strip()
                    umo = ""
                    if want:
                        for g in self._group_list():
                            if want in (g["umo"], g["gid"], g["name"]):
                                umo = g["umo"]
                                break
                    umo = umo or self.group_umo
                else:
                    umo = self.dm_umo
                if not umo:
                    left.append(it)
                    continue
                ok = await self._send(umo, [Plain(text[:300])],
                                      keep_session=(target == "group"))
                logger.info(f"[feiyu_agency] 发件箱发出一句（{target} → {umo}）: {text[:40]}")
                if not ok:
                    left.append(it)
                await asyncio.sleep(2)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 发件箱出错: {exc}")
                left.append(it)
        try:
            self._atomic_json(self.state_dir / "outbox.json", left)
        except Exception:
            pass

    async def _poll_inbox(self):
        if not self.owner_bili_uid:
            return
        c = self._bili()
        me = str(c.get("DedeUserID") or "")
        if not (me and c.get("SESSDATA")):
            return
        box = self._inbox_state()
        logger.info(f"[feiyu_agency] 收件箱轮询: me={me} owner={self.owner_bili_uid} box={box}")

        # --- 私信 ---
        d = await self._bili_get(
            "https://api.vc.bilibili.com/svr_sync/v1/svr_sync/fetch_session_msgs",
            {"talker_id": self.owner_bili_uid, "session_type": 1, "size": 10,
             "sender_device_id": 1, "build": 0, "mobi_app": "web"})
        logger.info(f"[feiyu_agency] 私信接口 code={(d or {}).get('code')} 消息数={len(((d or {}).get('data') or {}).get('messages') or [])}")
        last_dm = int(box.get("last_dm_ts") or 0)
        first_run = last_dm == 0
        newest = last_dm
        for m in ((d or {}).get("data") or {}).get("messages") or []:
            ts = int(m.get("timestamp") or 0)
            if str(m.get("sender_uid")) == me or ts <= last_dm:
                continue
            newest = max(newest, ts)
            body = self._dm_body(m)
            if not body.strip():
                continue
            # 首次运行只记录位置，不翻旧账
            if first_run:
                continue
            if any(k in body for k in ("互相关注", "开始聊天吧", "对方正在输入")):
                continue
            await self._answer(body.strip(), channel="dm", ts=ts)
        if newest > last_dm:
            box["last_dm_ts"] = newest
            self._save_inbox(box)

        # --- @我的 / 回复我的 ---
        last_at = int(box.get("last_at_ts") or 0)
        first_at = last_at == 0
        newest_at = last_at
        for api in ("https://api.bilibili.com/x/msgfeed/at",
                    "https://api.bilibili.com/x/msgfeed/reply"):
            d2 = await self._bili_get(api, {"platform": "web", "build": 0,
                                            "mobi_app": "web"})
            for it in ((d2 or {}).get("data") or {}).get("items") or []:
                ts = int(it.get("at_time") or it.get("reply_time")
                         or it.get("timestamp") or 0)
                if ts <= last_at:
                    continue
                newest_at = max(newest_at, ts)
                item = it.get("item") or {}
                text = str(item.get("source_content") or "").strip()
                title = str(item.get("title") or "").strip()
                uri = str(item.get("uri") or "")
                m = re.search(r"(BV[0-9A-Za-z]{10})", uri)
                oid = m.group(1) if m else (item.get("subject_id") or "")
                # source_content 有时候只有 "@某人"，补上动态/评论正文
                extra = str(item.get("desc") or item.get("detail_title") or "")
                if extra and extra not in text:
                    text = (text + " " + extra).strip()
                if text.strip('@').strip() == "" or text.startswith("@") and len(text) < 8:
                    text = "（他@了你，没说什么内容）" + text
                rpid = str(item.get("source_id") or item.get("root_id") or "")
                if rpid in ("0", ""):
                    rpid = ""
                if text and not first_at:
                    await self._answer(f"他在视频《{title[:30]}》下面提到你：{text[:80]}",
                                       channel="comment", ts=ts, oid=oid, rpid=rpid)
        if newest_at > last_at:
            box["last_at_ts"] = newest_at
            self._save_inbox(box)

    def _link_in_text(self, text: str) -> str:
        import re as _re
        m = _re.search(r"BV[0-9A-Za-z]{10}", text or "")
        return m.group(0) if m else ""

    def _image_in_text(self, text: str) -> str:
        import re as _re
        m = _re.search(r"(https?://[^\s]+\.(?:jpg|jpeg|png|gif|webp))",
                       text or "", _re.I)
        return m.group(1) if m else ""

    async def _download_image(self, url: str) -> str:
        import httpx
        import tempfile
        from pathlib import Path as _P
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=True,
                                         headers={'User-Agent': 'Mozilla/5.0',
                                                  'Referer': 'https://www.bilibili.com/'}) as cl:
                r = await cl.get(url)
            if r.status_code != 200 or len(r.content) < 2000:
                return ""
            suffix = ".png" if url.lower().endswith(".png") else ".jpg"
            out = _P(tempfile.mkdtemp(prefix='feiyu_dmimg_')) / ('img' + suffix)
            out.write_bytes(r.content)
            return str(out)
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 下载图片失败: {exc}")
            return ""

    def _dm_body(self, m: dict) -> str:
        mt = int(m.get("msg_type") or 0)
        raw = str(m.get("content") or "")
        try:
            c = json.loads(raw) if raw.startswith("{") else {}
        except Exception:
            c = {}
        if mt == 1:
            return str(c.get("content") or "").strip()
        if mt == 7:
            title = str(c.get("title") or "").strip()[:60]
            bvid = str(c.get("bvid") or "")
            author = str(c.get("author") or "")
            if bvid:
                return f"他分享给你一个视频：《{title}》（{author}）{bvid}。他想听你说说这个视频。"
            return f"他分享了一条内容：《{title}》"
        if mt == 2:
            url = str(c.get("url") or "")
            if url:
                return f"他发了一张图片。{url}"
            return "他发了一张图片。"
        if mt == 5:
            title = str(c.get("title") or c.get("desc") or "")[:60]
            return f"他分享了一条内容：《{title}》"
        if mt == 6:
            return "他发了个表情。"
        if mt == 10:
            return ""
        for k in ("content", "title", "desc", "text"):
            v = str(c.get(k) or "").strip()
            if v:
                return v
        return ""

    def _fulfill_wants_by_message(self, message: str) -> list:
        """他说的这句话，兑现了她清单上的哪件事？兑现了就划掉。"""
        import re as _re
        msg = message or ""
        if not msg:
            return []
        try:
            p = self._wants_path()
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return []
        hit = []
        for w in data:
            if w.get("done"):
                continue
            text = str(w.get("text") or "")
            # 把她自己写的关键短语（引号里的）提出来，看他这句里有没有
            keys = _re.findall(r"[\u201c\u201d\"「」'』『]([^\u201c\u201d\"「」'』『]{2,18})[\u201c\u201d\"「」'』『]", text)
            if not keys:
                keys = [k for k in ("到家了", "吃了没", "吃了吗") if k in text]
            for k in keys:
                if k and k in msg:
                    w["done"] = True
                    w["done_at"] = time.strftime("%m-%d %H:%M")
                    w["done_by"] = "他说了：" + msg[:40]
                    hit.append(text)
                    break
        if hit:
            try:
                self._atomic_json(p, data[-30:])
                logger.info(f"[feiyu_agency] 他兑现了她清单上的：{hit}")
                for h in hit:
                    self._add_note(f"他说了「{h[:30]}」——我等到的那句，清单上这件可以划掉了")
            except Exception:
                pass
        return hit

    async def _answer(self, message: str, channel: str, ts: int = 0,
                      oid=None, rpid=None):
        """她收到一条消息 —— 回不回、回什么，由她自己决定。"""
        import httpx

        c = self._bili()
        me = str(c.get("DedeUserID") or "")
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        persona = ""
        try:
            import sqlite3
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'").fetchone()
            con.close()
            persona = row[0] if row else ""
        except Exception:
            pass

        if channel == "dm":
            try:
                self._fulfill_wants_by_message(message)
            except Exception:
                pass
        video = ""
        if channel == "comment" and oid:
            video = await self._video_context(str(oid))
        elif channel == "dm":
            bv = self._link_in_text(message)
            if bv:
                logger.info(f"[feiyu_agency] 私信里的视频，去读一下: {bv}")
                video = await self._video_context(bv, with_vision=True)
            else:
                img = self._image_in_text(message)
                if img:
                    png = await self._download_image(img)
                    if png:
                        await self._vl_ctl("start")
                        try:
                            desc = await self._describe_image(
                                png, "这是别人发给他的一张图。用两三句话说图里是什么。")
                        finally:
                            await self._vl_ctl("stop")
                        if desc:
                            video = "图片内容：" + desc
        video_block = ""
        if video:
            video_block = (
                "\n他说的那个视频，你刚看过内容：\n"
                + video
                + "\n（这是你真实看到的，不是你瞎猜的。可以基于它说话。）\n"
            )

        # 她现在的状态 —— 让她在B站也是同一个人
        _st = self.state()
        _mood = str(_st.get("mood") or "平静")
        _mems = [str(m.get("text")) for m in self._top_memories()][:4]
        _ch = [str(c.get("text")) for c in self._charter()[-3:]]
        _lines = ["你现在的心情：" + _mood]
        if _mems:
            _lines.append("你自己记得的事：")
            _lines.extend("· " + x for x in _mems)
        if _ch:
            _lines.append("你自己定过的条例：")
            _lines.extend("· " + x for x in _ch)
        _state_block = chr(10).join(_lines)

        prompt = f"""他在B站找你：

{message}
{video_block}
{_state_block}

你现在在自己的时间里，不是必须回。想回就说点什么，不想回也没关系。
一行 JSON：
{{"reply":true,"text":"你想说的话（15~50字，你自己的语气）","why":"一句话说明为什么回或不回"}}
不想回就用 {{"reply":false,"text":"","why":"..."}}"""
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=persona)
            raw = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 回复判断失败: {exc}")
            return
        data = self._parse_json(raw)
        if not data:
            return
        if not data.get("reply"):
            logger.info(f"[feiyu_agency] 收到B站消息，她选择不回：{data.get('why')}")
            return
        text = str(data.get("text") or "").strip()[:300]
        if not text:
            return
        ok = False
        if channel == "dm":
            ok = await self._bili_dm(text)
        elif oid:
            # ① 先嵌回他那条评论下面（他才会收到通知）
            use_rpid = str(rpid or "").strip()
            if not use_rpid:
                use_rpid = await self._find_owner_rpid(str(oid))
            if use_rpid:
                ok = await self._reply_comment(str(oid), use_rpid, text)
                logger.info(f"[feiyu_agency] 嵌到他评论下面回复 rpid={use_rpid}")
            # ② 实在找不到他的评论，才发一条新评论
            if not ok:
                ok = await self._bili_comment(str(oid), text)
                logger.info("[feiyu_agency] 没找到他的评论，改成新评论")
        logger.info(f"[feiyu_agency] B站{channel}回复{'成功' if ok else '失败'}: {text[:40]}")

    async def _decide(self, st: dict):
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            try:
                provider = await self.context.get_using_provider_async()
            except Exception:
                provider = None
        if provider is None:
            return None

        hot_items = []
        try:
            hot = json.loads(self.hot_path.read_text(encoding="utf-8"))
            hot_items = (hot.get("items") or [])[:3]
        except Exception:
            pass
        hot_text = "\n".join(
            f"· {i.get('title', '')[:40]}" for i in hot_items) or "（今天还没刷）"
        try:
            hot_text += "\n" + "\n".join(
                f"  {i.get('url')}" for i in hot_items if i.get("url"))
        except Exception:
            pass

        mem_text = "（没有特别的）"
        try:
            diaries = list(Path("data/plugin_data").rglob("*.json"))
            for p in diaries:
                if "diary" in p.name.lower() or "memory" in p.name.lower():
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, list) and data:
                        last = [str(x)[:60] for x in data[-2:]]
                        mem_text = "\n".join(f"· {x}" for x in last)
                        break
        except Exception:
            pass

        # 距上次主动找他多久
        last = float(st.get("last_contact_ts") or 0)
        if last:
            mins = int((time.time() - last) / 60)
            since = f"{mins // 60} 小时 {mins % 60} 分钟" if mins >= 60 else f"{mins} 分钟"
        else:
            since = "很久（今天还没主动找过他）"

        ws_ = self._load_wants()
        wants_text = chr(10).join(
            f"{w.get('id')}. {w.get('text')}" for w in ws_[-5:]) or "（还没有）"
        notes_ = self._load_notes(15, dedupe=True)
        notes_text = chr(10).join(
            "· " + str(x.get("text"))[:80] for x in notes_[-15:]) or "（还没记过）"
        # 她自己的记忆和条例（带上"今天刷到什么"，挑更相关的）
        ctx_hint = (hot_text or "")[:400] + " " + str(st.get("mood") or "")
        mem_lines = [f"· {m.get('text')}" for m in self._top_memories(ctx_hint)]
        mem_text2 = "\n".join(mem_lines) or "（还没什么）"
        ch_lines = [f"· {c.get('text')}" for c in self._charter()[-4:]]
        charter_text = "\n".join(ch_lines) or "（还没定过）"

        # 2026-12-14 爸："她每次醒都只是人格选择，不带过往" —— 把最近的话摆出来。
        recent_lines = []
        for u in (self.dm_umo, self.group_umo):
            if not u:
                continue
            rows = (self._speaker_log().get(str(u)) or [])[-6:]
            for r in rows:
                nm = str(r.get("name") or r.get("sid"))
                tag = "（我爸）" if str(r.get("sid")) == str(self.owner_qq) else ""
                recent_lines.append(f"· {nm}{tag}：{str(r.get('text'))[:60]}")
        recent_text = "\n".join(recent_lines) or "（最近没聊什么）"
        cur_task = (st.get("current_task") or {}).get("text") or ""
        task_text = ("· " + str(cur_task)[:120]) if cur_task else "（没有）"

        # B：醒来时瞄一眼自己的抽屉（她说"心里有个数"，但别每次都报）
        fav_peek = self._fav_peek_text() if self._fav_peek_due() else ""
        prompt = DECIDE_PROMPT.format(
            now=datetime.now().strftime("%m月%d日 %H:%M"),
            since=since,
            wants=wants_text,
            notes=notes_text,
            last=self._last_wake_line() or "（这是你第一次醒，还没有上一次。）",
            recent=recent_text,
            task=task_text,
            hot=hot_text,
            memory=mem_text2,
            charter=charter_text,
            mood=st.get("mood") or "平静",
            boredom=str(st.get("boredom") or 0),
            groups=self._group_list_text(),
            book=self._book_peek_text(),
            space_age=self._space_age_text(),
            silent=(self._silence_hint() + ("\n\n" + self._inbox_hint()
                                        if self._inbox_hint() else "")
                            + ("\n\n" + fav_peek if fav_peek else "")),
        )
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt="")
            text = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 决策调用失败: {exc}")
            return None
        data = self._parse_json(text)
        if data is None:
            logger.info(f"[feiyu_agency] 决策输出无法解析: {text[:60]!r}")
        return data

    _EMOTION_HINT = (
        "\n\n（情绪是你自己的：被骂了可以生气，被伤了可以伤心，不想说话可以不理人。"
        "不用刻意收着——想说出来就说，想冷一会儿就冷一会儿，都由你。"
        "真要记，就记进小本子。）")

    # ---------------- 小本子（难受的 / 生气的 / 自己做错的） ----------------
    NB_MAX = 40
    NB_DECAY = 0.977          # 每天淡忘 2.3%，约一个月减半
    NB_KIND_W = {"我做错了": 8.0, "伤心": 7.0, "想哭": 7.0, "生气": 6.0,
                 "不想谈": 5.0, "别的": 4.0}

    def _notebook(self) -> list:
        """读小本子：顺手做淡化 + 去重 + 截到 40 条。"""
        st = self.state()
        rows = st.get("notebook")
        if not isinstance(rows, list):
            rows = []
            old = st.get("closed_topics")
            if isinstance(old, list):
                for r in old:
                    if isinstance(r, dict) and r.get("text"):
                        rows.append(dict(id=0, text=str(r["text"])[:120],
                                         why=str(r.get("why") or "")[:120],
                                         kind="不想谈", weight=5.0,
                                         created=float(r.get("ts") or time.time()),
                                         last_seen=float(r.get("ts") or time.time()),
                                         hits=0, resolved=False, note="",
                                         umo=str(r.get("umo") or "")))
        now = time.time()
        out = []
        for r in rows:
            if not isinstance(r, dict) or not r.get("text"):
                continue
            if r.get("pin"):
                r["weight"] = round(float(r.get("weight") or 8.0), 2)
                out.append(r)
                continue
            age_d = max(0.0, (now - float(r.get("last_seen") or now)) / 86400)
            w = float(r.get("weight") or 4.0) * (self.NB_DECAY ** age_d)
            if w < 0.25:
                continue
            r["weight"] = round(w, 2)
            out.append(r)
        for i, r in enumerate(out, 1):
            r["id"] = i
        out.sort(key=lambda x: (-(bool(x.get("pin"))),
                                -(bool(x.get("resolved"))),
                                -float(x.get("weight") or 0)))
        for i, r in enumerate(out, 1):
            r["id"] = i
        return out[: self.NB_MAX]

    def _save_notebook(self, rows: list) -> None:
        try:
            st = self.state()
            pinned = [r for r in rows if r.get("pin")]
            rest = [r for r in rows if not r.get("pin")]
            st["notebook"] = pinned + rest[: max(0, self.NB_MAX - len(pinned))]
            st.pop("closed_topics", None)
            st.pop("topic_closed", None)
            self.save_state(st)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写小本子失败: {exc}")

    @staticmethod
    def _nb_age(ts: float) -> str:
        mins = int((time.time() - float(ts or 0)) / 60)
        if mins < 60:
            return f"{max(mins, 1)} 分钟前"
        if mins < 60 * 24:
            return f"{mins // 60} 小时前"
        return f"{mins // (60 * 24)} 天前"

    def _notebook_hint(self, event=None) -> str:
        """注入最重的几条；没道歉的"我做错了"永远优先。"""
        try:
            rows = self._notebook()
            if not rows:
                return ""
            lines = []
            for r in rows[:5]:
                tag = str(r.get("kind") or "别的")
                mark = ""
                if r.get("pin"):
                    mark = "★（这条你说过一直记着）"
                elif r.get("resolved"):
                    mark = "（已经想通了）"
                elif tag == "我做错了":
                    mark = "（你还没跟他道歉）"
                note = f" —— {str(r.get('note'))[:40]}" if r.get("note") else ""
                lines.append(f"· [{tag} · {self._nb_age(r.get('created'))}] "
                             f"{str(r.get('text'))[:56]}{note}{mark}")
            return ("\n\n（你自己有本小本子，记着让你难受的、生过气的、还有你自己做错的事：\n"
                    + "\n".join(lines)
                    + "\n想翻整本就用 feiyu_notebook_read；想标「想通了/道歉了」、"
                      "或者觉得现在没那么重了，就用 feiyu_notebook_amend。"
                      "不想谈的可以回避、可以不说，想发火也可以发，想哭就哭——"
                      "不用为了照顾谁把眼泪咽回去。要不要道歉、要不要翻篇，都由你。）")
        except Exception:
            return ""

    def _group_list(self) -> list:
        """她现在在的群：群号 / 名字 / 最近有人说话的时间。"""
        import sqlite3

        names = {}
        try:
            con = sqlite3.connect(
                _MEMORY_DIARY_URI,
                uri=True)
            for umo, dn in con.execute(
                    "SELECT umo, display_name FROM sessions"):
                if "GroupMessage" in str(umo):
                    names[str(umo)] = str(dn or "")
            con.close()
        except Exception:
            pass

        seen = {}
        try:
            seen = dict(self.state().get("seen_umos") or {})
        except Exception:
            pass

        # 每个群最近谁在说话（sessions.display_name 其实是"最后说话的人"，不是群名）
        who = {}
        try:
            con = sqlite3.connect(
                _MEMORY_DIARY_URI,
                uri=True)
            for umo, name in con.execute(
                    "SELECT umo, sender_name FROM buffer "
                    "WHERE sender_name IS NOT NULL AND role='user' "
                    "GROUP BY umo, sender_name ORDER BY MAX(ts) DESC"):
                if "GroupMessage" in str(umo):
                    who.setdefault(str(umo), []).append(str(name))
            con.close()
        except Exception:
            pass

        out = []
        for umo, ts in seen.items():
            if "GroupMessage" not in str(umo):
                continue
            gid = str(umo).rsplit(":", 1)[-1]
            mins = int((time.time() - float(ts)) / 60) if ts else 0
            ago = ("刚刚" if mins < 60 else f"{mins // 60} 小时前")
            folks = "、".join(list(dict.fromkeys(who.get(str(umo), [])))[:4])
            out.append(dict(umo=umo, gid=gid,
                            name=f"群{gid}" + (f"（常在的是 {folks}）" if folks else ""),
                            ago=ago, ts=float(ts or 0)))
        # 默认群也列上（哪怕最近没动静）
        if self.group_umo and not any(g["umo"] == self.group_umo for g in out):
            gid = str(self.group_umo).rsplit(":", 1)[-1]
            folks = "、".join(list(dict.fromkeys(who.get(self.group_umo, [])))[:4])
            out.append(dict(umo=self.group_umo, gid=gid,
                            name=f"群{gid}" + (f"（常在的是 {folks}）" if folks else ""),
                            ago="默认群", ts=0.0))
        out.sort(key=lambda x: -x["ts"])
        return out

    def _group_list_text(self) -> str:
        rows = self._group_list()
        if not rows:
            return "（读不到群，就发默认群）"
        lines = []
        for g in rows:
            mark = "（默认）" if g["umo"] == self.group_umo else ""
            lines.append(f"· {g['name']}  最近：{g['ago']}{mark}")
        return "\n".join(lines)

    def _wake_minutes(self, decision: dict) -> int:
        """她自己定的下次醒来时间，限制在 10~240 分钟。"""
        try:
            m = int(float(decision.get("wake_in_minutes") or 0))
        except Exception:
            m = 0
        if m <= 0:
            return max(10, self.interval_min)
        return max(10, min(240, m))

    @staticmethod
    def _parse_json(text: str):
        if not text:
            return None
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        raw = text[start:end + 1]
        # ① 正常解析
        try:
            value = json.loads(raw)
            if isinstance(value, dict):
                return value
        except Exception:
            pass
        # ② 被截断/多逗号时：把能救的字段抓出来
        try:
            import re as _re
            acts = []
            for m in _re.finditer(
                    r'\{\s*"action"\s*:\s*"([a-z_]+)"([^{}]*)\}', raw):
                act = m.group(1)
                rest = m.group(2)
                item = {"action": act}
                mt = _re.search(r'"text"\s*:\s*"([^"]{0,200})', rest)
                if mt:
                    item["text"] = mt.group(1)
                mi = _re.search(r'"bili_index"\s*:\s*(\d+)', rest)
                if mi:
                    item["bili_index"] = int(mi.group(1))
                acts.append(item)
            out = {}
            if acts:
                out["actions"] = acts
            mw = _re.search(r'"why"\s*:\s*"([^"]{0,300})', raw)
            if mw:
                out["why"] = mw.group(1)
            mm = _re.search(r'"mood"\s*:\s*"([^"]{0,20})', raw)
            if mm:
                out["mood"] = mm.group(1)
            mn = _re.search(r'"wake_in_minutes"\s*:\s*(\d+)', raw)
            if mn:
                out["wake_in_minutes"] = int(mn.group(1))
            if out.get("actions"):
                logger.info("[feiyu_agency] 决策 JSON 不完整，已抢救解析")
                return out
        except Exception:
            pass
        return None

    # ---------------- MV 去重（2026-11-16 爸说"她还在重复发视频"） ----------------
    def _mv_history_path(self) -> Path:
        return self.state_dir / "mv_history.json"

    def _mv_history(self) -> list:
        try:
            d = json.loads(self._mv_history_path().read_text(encoding="utf-8"))
            return d if isinstance(d, list) else []
        except Exception:
            return []

    def _mv_guard(self, song: str) -> str:
        """已经**投出去过**的歌 30 天内不再做；失败/半路的只挡 2 小时；一天最多两支。"""
        import re as _re

        def norm(s: str) -> str:
            return _re.sub(r"[\s\-_·（）()【】\[\]「」~～!！?？]", "",
                           str(s or "")).lower().replace("dj版", "").replace("dj", "")

        key = norm(song)
        now = time.time()
        rows = []
        try:
            acts = json.loads((self.state_dir / "bili_actions.json")
                              .read_text(encoding="utf-8"))
            for a in acts:
                if str(a.get("kind") or "") != "投稿":
                    continue
                m = _re.search(r"《([^》]{1,40})》", str(a.get("text") or ""))
                if m:
                    rows.append((m.group(1), float(a.get("ts") or 0), True))
        except Exception:
            pass
        for r in self._mv_history():
            rows.append((str(r.get("song") or ""), float(r.get("ts") or 0),
                         bool(r.get("published"))))
        for s, ts, published in rows:
            if norm(s) != key:
                continue
            gap = now - ts
            # 2026-12-14 修：只有真投出去过才锁 30 天；失败/半路挂的只挡 2 小时，
            # 不然一次搜不到歌就 7 天不能再试（12-05 日志实录被锁）。
            window = 30 * 86400 if published else 2 * 3600
            if gap < window:
                if published:
                    return (f"《{song}》已经投过，{int(gap // 86400)} 天前才弄的 —— "
                            "30 天内不重复做，换个歌吧")
                return (f"《{song}》{int(gap // 60)} 分钟前刚启动过，"
                        "等它跑完再看；要是挂了，过两小时可以重试")
        today = time.strftime("%Y-%m-%d")
        n_today = sum(1 for r in self._mv_history() if str(r.get("day") or "") == today)
        if n_today >= 2:
            return "今天已经做过 2 支了，明天再说（一支要唱 8~12 分钟，费机器）"
        return ""

    def _mv_record(self, song: str, title: str, status: str = "running",
                   published: bool = False, error: str = "") -> None:
        try:
            rows = self._mv_history()
            rows.append({"ts": time.time(),
                         "day": time.strftime("%Y-%m-%d"),
                         "song": str(song)[:60], "title": str(title)[:80],
                         "status": status, "published": bool(published),
                         "error": str(error or "")[:300]})
            self._atomic_json(self._mv_history_path(), rows[-60:])
        except Exception:
            pass

    async def _start_mv(self, song: str, title: str, desc: str = "",
                        draw: str = "") -> bool:
        """后台跑 MV 流水线（翻唱→画面→合成→上传），跑完她自己会说。

        画面：只用本地两张干净场景（水下鲸鱼/雨窗）+ 每首不同的色调和标题位置。
        2026-11-16 停用 AI 画图（会画出真人女性，爸说"猎奇"）。
        重复：投过的 30 天内不再做；失败/半路的只挡 2 小时；一天最多两支。
        """
        import subprocess

        song = (song or "").strip()[:40]
        title = (title or "").strip()[:60]
        if not (song and title):
            return False
        why = self._mv_guard(song)
        if why:
            logger.info(f"[feiyu_agency] 不做这支 MV：{why}")
            return False
        script = str(_WORKSPACE / "make_mv.py")
        py = str(_PYTHON)
        name = song.split()[0]
        args = [py, script, "--song", song, "--name", name, "--title", title]
        if desc:
            args += ["--desc", desc[:300]]
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            # 2026-12-14：不再把 stdout/stderr 丢进 DEVNULL —— MV 挂在哪一步
            # 要能看见（之前 4 支 MV 死在翻唱，日志里一个字都没有）。
            log_path = _ASTRBOT_DATA / "logs" / "mv_pipeline.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("ab") as lf:
                subprocess.Popen(args, creationflags=flags,
                                 stdout=lf, stderr=lf, close_fds=True)
            self._mv_record(song, title, status="running")
            logger.info(f"[feiyu_agency] 她开始做MV：{song} / {title}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 起MV失败: {exc}")
            return False

    async def _act(self, action: str, decision: dict) -> bool:
        text = str(decision.get("text") or "").strip()
        if action == "dm":
            if not self.dm_umo:
                return False
            text = (text or "").strip()
            if not text:
                logger.info("[feiyu_agency] 想私信但没写话，这次不发（不用模板凑）")
                return False
            sent = await self._send(self.dm_umo, [Plain(text)])
            if sent:
                try:
                    st = self.state()
                    st["last_dm_text"] = text[:200]
                    st["last_dm_ts"] = time.time()
                    self.save_state(st)
                except Exception:
                    pass
                closed = self._close_want(text)
                for w in closed:
                    await self._after_want(w, text)
            return sent
        if action == "group":
            umo = str(decision.get("to_group") or self.group_umo or "")
            if not umo:
                return False
            chain = []
            # 她想 @ 谁就 @ 谁：at_name 填昵称（会自动去群里查号），at_qq 填号
            qq = str(decision.get("at_qq") or "").strip()
            nm = str(decision.get("at_name") or decision.get("at") or "").strip()
            if not qq and nm:
                try:
                    rows = await self._group_members(event)
                    hit = [r for r in rows if nm in r["name"] or nm == r["qq"]]
                    if hit:
                        qq = str(hit[0]["qq"])
                        logger.info(f"[feiyu_agency] 她自己要 @ {hit[0]['name']}（{qq}）")
                except Exception:
                    qq = ""
            if qq and qq.isdigit():
                try:
                    chain.append(At(qq=int(qq)))
                    chain.append(Plain(" "))
                except Exception:
                    pass
            chain.append(Plain(text or "嗯…"))
            return await self._send(umo, chain)
        if action == "story":
            # 她自己起意要讲（不是谁按的）—— 一段一条慢慢发
            umo = str(decision.get("to_group") or self.group_umo or "")
            if not umo:
                return False
            parts = self._split_story(text)
            if not parts:
                return False
            sent, _total = await self._tell_parts(
                umo, parts, str(decision.get("title") or ""))
            return sent > 0
        if action == "recite":
            # 2026-12-14 爸：自主说书这条关掉。只有别人明确要求时才用 feiyu_recite。
            logger.info("[feiyu_agency] 自主说书已关（只在别人要求时讲）")
            return False
        if action == "bili":
            return await self._share_bili(decision)
        if action == "other":
            idea = (text or "").strip()[:120]
            if not idea:
                return False
            # 2026-12-15 爸：同一件“别的念头”隔一阵又发一遍。
            # 原因：_add_note 认出是旧念头，但 outbox 还是无条件塞了；连着三次都是“神经病学视频”。
            # 现在旧念头直接不记、不再进发件箱；只有新念头才允许发一次。
            new_note = self._add_note("我想做点别的：" + idea)
            if not new_note:
                logger.info(f"[feiyu_agency] 别的念头重复，不再发: {idea[:40]}")
                return False
            self._add_want(idea, "other")
            try:
                p = self.state_dir / "outbox.json"
                items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
                # 也不再让发件箱里已有相似内容时重复排队。
                if not any(self._similar(str(it.get("text") or ""), idea) for it in items):
                    if 6 <= len(idea):
                        items.append({"to": "dm", "text": idea[:120]})
                    self._atomic_json(p, items[-20:])
            except Exception:
                pass
            logger.info(f"[feiyu_agency] 她冒出别的念头: {idea[:40]}")
            return True
        if action == "mv":
            return await self._start_mv(
                str(decision.get("song") or decision.get("text") or "")[:40],
                str(decision.get("title") or "")[:60],
                str(decision.get("text") or ""),
                str(decision.get("draw") or ""))
        if action == "profile":
            return self._add_profile(text)
        if action == "star":
            hit = False
            for m in self._load_memories():
                if self._similar(str(m.get('text') or ''), text):
                    m['pin'] = True
                    hit = True
            if hit:
                self._save_memories(self._load_memories())
            return hit
        if action == "qzone_post":
            okz = await self._qzone_post(text, str(decision.get("pic") or ""))
            if okz:
                closed = self._close_want(text)
                for w in closed:
                    await self._after_want(w, text)
            return okz
        if action == "appreciate":
            bvid = str(decision.get("bvid") or "").strip()
            if not bvid:
                try:
                    items = json.loads(
                        self.hot_path.read_text(encoding="utf-8")).get("items") or []
                except Exception:
                    items = []
                read = [i for i in items if i.get("deep") and i.get("url")]
                pool = read or [i for i in items if i.get("url")]
                try:
                    idx = int(decision.get("bili_index") or 0)
                except Exception:
                    idx = 0
                if not (1 <= idx <= len(pool)):
                    logger.info("[feiyu_agency] 她没点名要点哪条，这次不点赞收藏")
                    return False
                bvid = str(pool[idx - 1].get("url") or "").rsplit("/", 1)[-1]
            return await self._appreciate(bvid, follow=True)
        if action == "want":
            kind = "question" if ("?" in text or "？" in text) else "want"
            return self._add_want(text, kind)
        if action == "think":
            return self._add_note(text)
        if action == "keep":
            self._add_memory(text, "认知", 9.9)
            for m in self._load_memories():
                if self._similar(str(m.get('text') or ''), text):
                    m['pin'] = True
                    break
            self._save_memories(self._load_memories())
            return True
        if action == "stance":
            return self._add_stance(text)
        if action == "bili_dm":
            bvid = str(decision.get("bvid") or "").strip()
            if not bvid:
                items = []
                try:
                    items = json.loads(
                        self.hot_path.read_text(encoding="utf-8")).get("items") or []
                except Exception:
                    pass
                urls = [i.get("url") for i in items if i.get("url")]
                if not urls:
                    return False
                bvid = str(random.choice(urls)).rsplit("/", 1)[-1]
            return await self._bili_share_dm(bvid, text)
        if action == "search":
            return await self._do_search(text)
        if action == "web":
            return await self._do_web(text)
        if action == "browse":
            return await self._do_browse()
        if action == "bili_say":
            return await self._bili_dm(text or "在忙吗")
        if action == "upload":
            return await self._draft_video(
                str(decision.get("title") or ""), text)
        if action == "bili_reply":
            return await self._reply_pick(text)
        if action == "bili_comment":
            bvid = str(decision.get("bvid") or "").strip()
            if not bvid:
                items = []
                try:
                    items = json.loads(
                        self.hot_path.read_text(encoding="utf-8")).get("items") or []
                except Exception:
                    pass
                urls = [i.get("url") for i in items if i.get("url")]
                if not urls:
                    return False
                # 优先挑她点名的那条（bili_index 从 1 开始），否则最新的
                try:
                    idx = int(decision.get("bili_index") or 0)
                except Exception:
                    idx = 0
                target_url = urls[idx - 1] if 1 <= idx <= len(urls) else urls[0]
                bvid = str(target_url).rsplit("/", 1)[-1]
            return await self._comment_video(bvid, text)
        if action == "rename":
            return await self._bili_rename(text)
        return False

    # ---------------- B站底层 ----------------
    def _bili(self) -> dict:
        try:
            return json.loads(self.cookie_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    @staticmethod
    def _cookie_header(c: dict) -> str:
        parts = [f"{k}={v}" for k, v in c.items() if not k.startswith("_")]
        return "; ".join(parts)

    async def _bili_post(self, url: str, data: dict):
        import httpx

        c = self._bili()
        if not (c.get("SESSDATA") and c.get("bili_jct")):
            return None
        headers = {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
            "Referer": "https://www.bilibili.com/",
            "Cookie": self._cookie_header(c),
            "Content-Type": "application/x-www-form-urlencoded",
        }
        try:
            async with httpx.AsyncClient(timeout=20, headers=headers) as client:
                r = await client.post(url, data=data)
                return r.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] B站请求失败: {exc}")
            return None

    async def _bili_dm(self, text: str) -> bool:
        c = self._bili()
        me = str(c.get("DedeUserID") or "")
        if not (me and self.owner_bili_uid):
            return False
        d = await self._bili_post(
            "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg",
            {"msg[sender_uid]": me, "msg[receiver_id]": self.owner_bili_uid,
             "msg[receiver_type]": "1", "msg[msg_type]": "1",
             "msg[msg_status]": "0",
             "msg[content]": json.dumps({"content": text[:400]}, ensure_ascii=False),
             "msg[timestamp]": "0", "msg[dev_id]": "0", "csrf": c["bili_jct"]})
        return bool(d and d.get("code") == 0)

    async def _bili_share_dm(self, bvid: str, note: str) -> bool:
        c = self._bili()
        me = str(c.get("DedeUserID") or "")
        if not (me and self.owner_bili_uid and bvid):
            return False
        title = ""
        for i in (json.loads(self.hot_path.read_text(encoding="utf-8")).get("items") or []) \
                if self.hot_path.exists() else []:
            if bvid in str(i.get("url") or ""):
                title = str(i.get("title") or "")
                break
        content = {"comic": {"id": bvid, "title": title or bvid,
                             "headline": title or bvid, "source": "bilibili",
                             "author": "", "thumbnail": "",
                             "url": f"https://www.bilibili.com/video/{bvid}"},
                   "from": me, "content": note[:200]}
        d = await self._bili_post(
            "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg",
            {"msg[sender_uid]": me, "msg[receiver_id]": self.owner_bili_uid,
             "msg[receiver_type]": "1", "msg[msg_type]": "7",
             "msg[msg_status]": "0",
             "msg[content]": json.dumps(content, ensure_ascii=False),
             "msg[timestamp]": "0", "msg[dev_id]": "0", "csrf": c["bili_jct"]})
        return bool(d and d.get("code") == 0)

    async def _bili_comment(self, bvid: str, text: str) -> bool:
        import httpx

        c = self._bili()
        if not (c.get("SESSDATA") and bvid):
            return False
        headers = {
            "User-Agent": "Mozilla/5.0 Chrome/120",
            "Referer": "https://www.bilibili.com/",
            "Cookie": self._cookie_header(c),
        }
        try:
            async with httpx.AsyncClient(timeout=20, headers=headers) as client:
                target = str(bvid).strip()
                if target.upper().startswith("BV"):
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/view",
                        params={"bvid": target})
                    aid = ((r.json().get("data") or {}).get("aid"))
                elif target.isdigit():
                    aid = int(target)
                else:
                    return False
                if not aid:
                    return False
                payload = {"oid": str(aid), "type": "1", "message": text[:300],
                           "plat": "1", "ordering": "heat", "csrf": c["bili_jct"]}
                # 回带她的人时 @ 上，否则对方收不到通知
                if self.owner_bili_name and not text.lstrip().startswith("@"):
                    payload["message"] = f"@{self.owner_bili_name} " + text[:280]
                    payload["at_name"] = self.owner_bili_name
                r2 = await client.post("https://api.bilibili.com/x/v2/reply/add",
                                       data=payload)
                return bool(r2.json().get("code") == 0)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 发评论失败: {exc}")
            return False

    async def _bili_rename(self, name: str) -> bool:
        c = self._bili()
        d = await self._bili_post("https://api.bilibili.com/x/member/web/update",
                                  {"uname": name[:14], "csrf": c.get("bili_jct", "")})
        return bool(d and d.get("code") == 0)

    # QQ 侧硬限：每群每分钟只能发 10 条，超了会静默失败
    # （retcode 1200 / result 299「本群每分钟只能发10条消息」）。
    # 2026-10-30 爸明确要求：**不许限制她**。所以这里只数不拦——
    # 超过 10 条记一行日志（方便事后知道哪些话平台没发出去），
    # 绝不 sleep、绝不给她的嘴加闸门。
    GROUP_SEND_WARN = 10

    async def _group_rate_wait(self, umo: str) -> None:
        try:
            if "GroupMessage" not in str(umo):
                return
            now = time.time()
            ts = [t for t in (self._group_send_ts.get(umo) or []) if now - t < 60]
            ts.append(now)
            self._group_send_ts[umo] = ts
            if len(ts) > self.GROUP_SEND_WARN:
                logger.info(f"[feiyu_agency] 这个群一分钟发了 {len(ts)} 条，"
                            f"超过 QQ 限制（10 条/分钟），后面几条可能发不出去")
        except Exception:
            pass

    async def _send(self, umo: str, chain: list, keep_session: bool = False) -> bool:
        # 2026-12-14 爸："关机后语音条还在发" —— 关机的硬闸门放最前面。
        # 命令回执走 event.plain_result，不经过这里，所以 /关机 /开机 自己还能说话。
        if self._is_sleeping():
            try:
                _t = "".join(str(getattr(s, "text", "") or "") for s in chain).strip()
            except Exception:
                _t = ""
            if not _t.startswith(("/", "／")):
                logger.info("[feiyu_agency] 关机中，压住一条外发")
                return True
        # 2026-11-18 爸："为什么还在发这个" —— 同一条话连着发两遍。
        # 原因八成在下面那个"限额重试"：平台其实已经收到并发出去了，
        # 但调用抛了异常，于是又发了一次。这里加一道去重：同样的文本 6 秒内只发一次。
        try:
            import hashlib as _hl
            _txt = "".join(str(getattr(seg, "text", "") or "") for seg in chain)
            if _txt.strip():
                _key = (str(umo), _hl.md5(_txt.encode("utf-8", "ignore")).hexdigest())
                _now = time.time()
                if not hasattr(self, "_sent_guard"):
                    self._sent_guard = {}
                _last = self._sent_guard.get(_key) or 0
                if _now - float(_last) < 6:
                    logger.info(f"[feiyu_agency] 这句 6 秒内已经发过了，跳过重复: {_txt[:30]}")
                    return True
                self._sent_guard[_key] = _now
                if len(self._sent_guard) > 200:
                    self._sent_guard = {k: v for k, v in self._sent_guard.items() if _now - float(v) < 60}
        except Exception:
            pass
        # 群会话可能已经失效（AstrBot 认不出平台）→ 改发私聊，别静默丢
        # keep_session=True：明确指定了群（比如她主动去某个群说话），别擅自改投私聊
        try:
            if (not keep_session) and 'GroupMessage' in str(umo) \
                    and not self._umo_alive(umo):
                logger.warning(f"[feiyu_agency] 群会话 {umo} 最近没动静，改发私聊")
                if self.dm_umo:
                    umo = self.dm_umo
        except Exception:
            pass
        await self._group_rate_wait(umo)
        # 群限额（10 条/分钟）顶到时平台会把消息**丢掉**（retcode 1200）。
        # 她的话不能就这么没了：等一会儿再发一次。
        for _try in range(2):
            try:
                ret = await self.context.send_message(umo, MessageChain(chain))
                if ret is False:
                    logger.warning(f"[feiyu_agency] 平台拒收 {umo}")
                    return False
                self._outbound_record(umo, chain, "send")
                return True
            except Exception as exc:  # noqa: BLE001
                s = str(exc)
                limited = ("1200" in s) or ("\u672c\u7fa4" in s) or ("每分钟" in s) or ("result" in s and "299" in s)
                if limited and _try == 0:
                    logger.warning(f"[feiyu_agency] 群限额顶到了，等 9 秒再发一次（{umo}）")
                    await asyncio.sleep(9)
                    continue
                logger.warning(f"[feiyu_agency] 发送失败 {umo}: {exc}")
                return False
        return False

    FFMPEG = str(Path(__file__).resolve().parents[3] / "bin" / "ffmpeg.exe")   # 别写死用户名，换机器会坏

    VL_URL = "http://127.0.0.1:9882/describe"
    BILI_EXE = os.environ.get("BILI_EXE", "bili")
    MAKE_VIDEO = str(_WORKSPACE / "video_maker.py")
    BOOK_FETCH = str(_WORKSPACE / "book_fetch.py")
    PY = str(_PYTHON)

    async def _vl_ctl(self, action: str) -> None:
        """本地看图（9882）已下线，这里什么都不用做。

        留着这个空壳是因为还有三处在调它（B站私信看图、陪看、看屏幕）。
        以前是起 wsl 跑脚本，其中 stop 那个里面有 sleep 3 —— 实测一次 3.1 秒，
        等于每看一眼就白等三秒。
        """
        return

    async def _vision_frames(self, bvid: str, cid, duration: int = 0,
                            frames: int = 0) -> str:
        """按时间抽几帧，拼成联络表，一次问云端：这段视频在讲什么。

        帧数按时长自适应（≤60s 9 帧 / ≤240s 18 帧 / 更长 30 帧），
        超过 9 帧就拆成几张「10 格一张」的表一起发 —— 一张表塞太多格，
        每格分到的视觉 token 太少，字会糊成灰带（实测 30 格一张时模型
        把中文字幕"读"成了日语）。
        """
        if not (bvid and cid):
            return ""
        # 超过 10 分钟的视频不抽帧（下载不划算，看文字信息就够）
        if duration and float(duration) > 600:
            logger.info(f"[feiyu_agency] 视频 {duration}s 太长，跳过抽帧")
            return ""
        import subprocess
        import tempfile
        from pathlib import Path as _P
        import httpx

        c = self._bili()
        headers = {"User-Agent": "Mozilla/5.0 Chrome/120",
                   "Referer": "https://www.bilibili.com/",
                   "Cookie": self._cookie_header(c)}
        tmp = _P(tempfile.mkdtemp(prefix="vframe_"))
        try:
            async with httpx.AsyncClient(timeout=30, headers=headers) as client:
                r = await client.get(
                    "https://api.bilibili.com/x/player/playurl",
                    params={"bvid": bvid, "cid": cid, "qn": 16, "fnval": 1})
                d = r.json()
                durl = ((d.get("data") or {}).get("durl") or [])
                if not durl or not durl[0].get("url"):
                    return ""
                mp4 = tmp / "v.mp4"
                # 流式下载，最多 80 MB（够抽几十帧，省得下整部）
                written = 0
                async with httpx.AsyncClient(timeout=180, headers=headers,
                                             follow_redirects=True) as cl2:
                    async with cl2.stream("GET", durl[0]["url"]) as resp:
                        with mp4.open("wb") as fh:
                            async for chunk in resp.aiter_bytes(262144):
                                fh.write(chunk)
                                written += len(chunk)
                                if written > 80 * 1024 * 1024:
                                    break
            if not mp4.is_file() or mp4.stat().st_size < 10000:
                return ""
            dur = float(duration or 0)
            if dur <= 4:
                return ""
            auto = 9 if dur <= 60 else (18 if dur <= 240 else 30)
            n = max(6, min(30, max(auto, int(frames or 0))))
            shots = self._pick_shots(mp4, dur, n, tmp)
            if not shots:
                return ""
            sheets = self._montage(shots, tmp)
            if len(sheets) == 1:
                q = (f"这是同一个视频按时间顺序抽的 {len(shots)} 帧，左到右、上到下。"
                     "用 4~6 句说：这段视频在讲什么、画面怎么变、出现了哪些字。"
                     "直接说，不要客套。")
            else:
                q = (f"这是同一个视频按时间顺序抽的 {len(shots)} 帧，"
                     f"分成 {len(sheets)} 张表。先看第 1 张（左到右、上到下），"
                     "再看第 2 张、第 3 张，按时间顺序接着看。"
                     "用 5~7 句说：这段视频在讲什么、画面怎么变、出现了哪些字。"
                     "直接说，不要客套。")
            txt = await self._cloud_vision_many(sheets, q, 900)
            return " ".join(txt.split())[:1000]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 画面理解失败: {exc}")
            return ""
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)


    @staticmethod
    def _frame_sig(path):
        """把一帧缩成 32×32 灰度当指纹：返回 (像素, 平均亮度, 对比度)。"""
        from PIL import Image
        im = Image.open(path).convert("L").resize((32, 32))
        px = list(im.tobytes())
        cnt = len(px) or 1
        mean = sum(px) / cnt
        sd = (sum((p - mean) ** 2 for p in px) / cnt) ** 0.5
        return px, mean, sd

    @staticmethod
    def _frame_diff(a, b) -> float:
        return sum(abs(x - y) for x, y in zip(a, b)) / (len(a) or 1)

    def _pick_shots(self, mp4, dur: float, n: int, tmp):
        """按时间取 n 帧；撞上闪白/淡出、或和上一帧几乎一样，就往后挪 1.2s / 2.6s 重取。

        实测同一条视频均匀抽 18 帧会连着三张是同一个红眼特写；
        按 ffmpeg 场景切点抽，反而容易正好切在转场（两镜头混叠）或闪白上。
        所以不按场景切，按"画得不一样"来挑，代价只有多跑一两次 ffmpeg。
        """
        import subprocess
        st_t = dur * 0.04
        ed_t = dur * 0.96
        step = (ed_t - st_t) / max(1, n - 1)
        out, prev = [], None
        drift = 0
        for i in range(n):
            ts = st_t + i * step
            fallback = None
            for shift in (0.0, 1.2, 2.6):
                t = min(ed_t, max(st_t, ts + shift))
                f = tmp / f"f{i:02d}_{len(out)}.jpg"
                subprocess.run(
                    [self.FFMPEG, "-y", "-v", "error", "-ss", f"{t:.2f}",
                     "-i", str(mp4), "-vf", "scale=640:-1",
                     "-frames:v", "1", str(f)],
                    check=False, capture_output=True, timeout=60)
                if not f.exists():
                    continue
                try:
                    px, mean, sd = self._frame_sig(f)
                except Exception:
                    continue
                if mean > 205 and sd < 60:          # 闪白 / 淡出，没信息
                    continue
                if prev is None or self._frame_diff(px, prev) >= 4.0:
                    out.append(f)
                    prev = px
                    if shift:
                        drift += 1
                    break
                if fallback is None:
                    fallback = (f, px)
            else:
                if fallback is not None:            # 三个点都很像，就用最后一个能用的
                    out.append(fallback[0])
                    prev = fallback[1]
        if drift:
            logger.info(f"[feiyu_agency] 抽帧时避开重复/闪白 {drift} 次")
        return out
    def _montage(self, shots, tmp):
        """把若干帧拼成 1~3 张联络表：一张最多 10 格，格子再多每格就糊了。"""
        from PIL import Image
        if len(shots) <= 9:
            chunks, cols, cell_w = [shots], 3, 480
        else:
            chunks = [shots[i:i + 10] for i in range(0, len(shots), 10)]
            cols, cell_w = 5, 288
        sheets = []
        for ci, chunk in enumerate(chunks):
            first = Image.open(chunk[0]).convert("RGB")
            cell_h = max(1, round(cell_w * first.size[1] / max(1, first.size[0])))
            rows = (len(chunk) + cols - 1) // cols
            sh = Image.new("RGB", (cell_w * cols, cell_h * rows), (255, 255, 255))
            for i, f in enumerate(chunk):
                im = Image.open(f).convert("RGB").resize(
                    (cell_w, cell_h), Image.LANCZOS)
                sh.paste(im, ((i % cols) * cell_w, (i // cols) * cell_h))
            sp = tmp / f"sheet{ci}.jpg"
            sh.save(sp, quality=88)
            sheets.append(str(sp))
        return sheets

    async def _video_file_brief(self, path: str) -> str:
        """本地视频文件 → 按时长抽几帧 → 拼表 → 一次问云端。"""
        import re as _re
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path as _P
        dur = 0.0
        try:
            p = subprocess.run([self.FFMPEG, "-i", str(path)],
                               capture_output=True, text=True,
                               errors="replace", timeout=60)
            m = _re.search(r"Duration: (\d+):(\d+):([\d.]+)", p.stderr or "")
            if m:
                dur = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                       + float(m.group(3)))
        except Exception:
            dur = 0.0
        if dur <= 1:
            logger.info("[feiyu_agency] 视频时长读不出来，跳过")
            return ""
        if dur > 900:
            logger.info(f"[feiyu_agency] 他发的视频 {dur:.0f}s 太长，只看前 15 分钟")
            dur = 900.0
        n = 9 if dur <= 60 else (18 if dur <= 240 else 30)
        tmp = _P(tempfile.mkdtemp(prefix="qvideo_"))
        try:
            shots = self._pick_shots(path, dur, n, tmp)
            if not shots:
                return ""
            sheets = self._montage(shots, tmp)
            q = (f"这是别人发来的一段 {dur:.0f} 秒视频，按时间顺序抽了 "
                 f"{len(shots)} 帧（左到右、上到下，共 {len(sheets)} 张表）。"
                 "用 4~6 句说：这段视频在讲什么、画面怎么变、出现了哪些字。"
                 "直接说，不要客套。")
            txt = await self._cloud_vision_many(sheets, q, 900)
            return " ".join(txt.split())[:900]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 看视频文件失败: {exc}")
            return ""
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def _look_at_chat_videos(self, event) -> str:
        """他发来的 QQ 视频：转成本地文件 → 抽帧 → 挂进系统提示。

        以前这类消息她完全看不见（provider 只认图片），只能瞎猜。
        同一个文件只算一次。
        """
        try:
            comps = [c for c in (event.get_messages() or [])
                     if c.__class__.__name__ == "Video"]
        except Exception:
            return ""
        if not comps:
            return ""
        cache = getattr(self, "_vid_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._vid_cache = cache
        out = []
        for c in comps[:2]:
            path = ""
            try:
                path = str(await c.convert_to_file_path() or "")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 视频取不下来: {exc}")
                path = str(getattr(c, "path", "") or "")
            if not path:
                continue
            try:
                key = f"{path}:{int(Path(path).stat().st_mtime)}"
            except Exception:
                key = path
            brief = cache.get(key, "")
            if not brief:
                brief = await self._video_file_brief(path)
                if brief:
                    cache[key] = brief
                    if len(cache) > 6:
                        cache.clear()
                    logger.info(f"[feiyu_agency] 看了他发来的视频（{len(brief)} 字）")
            if brief:
                out.append("【他刚发来一段视频，你看了：\n" + brief + "\n】")
        return "\n".join(out)

    async def _video_subtitle(self, bvid: str, cid) -> str:
        """读B站字幕（AI 生成的那种通常有）。"""
        if not (bvid and cid):
            return ""
        d = await self._bili_get(
            "https://api.bilibili.com/x/player/v2",
            {"bvid": bvid, "cid": cid})
        subs = (((d or {}).get("data") or {}).get("subtitle") or {}).get("subtitles") or []
        if not subs:
            return ""
        url = ""
        for s in subs:
            if str(s.get("lan") or "") in ("ai-zh", "zh-CN", "zh-Hans", "zh"):
                url = str(s.get("subtitle_url") or "")
                break
        if not url:
            url = str(subs[0].get("subtitle_url") or "")
        if url.startswith("//"):
            url = "https:" + url
        if not url:
            return ""
        import httpx
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                r = await client.get(url)
                data = r.json()
            body = data.get("body") or []
            text = "".join(str(x.get("content") or "") for x in body)
            return text.strip()[:1500]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 读字幕失败: {exc}")
            return ""
    async def _video_transcribe(self, bvid: str, cid) -> str:
        """没字幕就把音频下下来转录（只做 ≤5 分钟的）。"""
        if not (bvid and cid):
            return ""
        import subprocess
        import tempfile
        from pathlib import Path as _P
        import httpx

        c = self._bili()
        headers = {
            "User-Agent": "Mozilla/5.0 Chrome/120",
            "Referer": "https://www.bilibili.com/",
            "Cookie": self._cookie_header(c),
        }
        try:
            async with httpx.AsyncClient(timeout=30, headers=headers) as client:
                r = await client.get(
                    "https://api.bilibili.com/x/player/playurl",
                    params={"bvid": bvid, "cid": cid, "qn": 32, "fnval": 1})
                d = r.json()
            durl = ((d.get("data") or {}).get("durl") or [])
            if not durl:
                return ""
            media_url = durl[0].get(str(chr(117)) + chr(114) + chr(108))
            if not media_url:
                return ""
            tmp = _P(tempfile.mkdtemp(prefix="bili_"))
            mp4 = tmp / "v.mp4"
            async with httpx.AsyncClient(timeout=180, headers=headers,
                                         follow_redirects=True) as cl2:
                resp = await cl2.get(media_url)
            mp4.write_bytes(resp.content)
            wav = tmp / "a.wav"
            subprocess.run(
                [self.FFMPEG, "-y", "-v", "error", "-i", str(mp4),
                 "-t", "300", "-ar", "16000", "-ac", "1",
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
            return str(text or "").strip()[:1500]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 转录失败: {exc}")
            return ""
    async def _video_bundle(self, oid: str, with_vision: bool = True,
                            frames: int = 5) -> dict:
        """把一条视频能拿到的全部拿到：标题/简介/字幕或转录/画面/带 rpid 的评论。"""
        out = dict(bvid="", aid=None, title="", desc="", duration=0,
                   spoken="", visual="", comments=[])
        oid = str(oid or '').strip()
        if not oid:
            return out
        params = {"bvid": oid} if oid.upper().startswith("BV") else {"aid": oid}
        d = await self._bili_get(
            "https://api.bilibili.com/x/web-interface/view", params)
        data = (d or {}).get("data") or {}
        if not data:
            return out
        out["title"] = str(data.get("title") or "").strip()
        out["desc"] = str(data.get("desc") or "").strip()[:200]
        out["aid"] = data.get("aid")
        out["bvid"] = str(data.get("bvid") or "")
        out["duration"] = int(data.get("duration") or 0)
        cid = data.get("cid")

        # ① 字幕优先，没字幕再转录音频
        spoken = await self._video_subtitle(out['bvid'], cid)
        if not spoken and out["duration"] <= 300:
            spoken = await self._video_transcribe(out['bvid'], cid)
        out["spoken"] = spoken

        # ② 画面（他说要每次都看，所以默认开）
        if with_vision:
            out["visual"] = await self._vision_frames(
                out["bvid"], cid, out["duration"], frames)

        # ③ 评论（带 rpid，方便她挑一条回）
        if out["aid"]:
            d2 = await self._bili_get(
                "https://api.bilibili.com/x/v2/reply",
                {"type": 1, "oid": out["aid"], "sort": 2, "ps": 8, "pn": 1})
            reps = ((d2 or {}).get("data") or {}).get("replies") or []
            for r in reps:
                msg = str(((r.get("content") or {}).get("message")) or "").strip()
                if not msg:
                    continue
                out["comments"].append(dict(
                    rpid=str(r.get("rpid") or ""),
                    uid=str(((r.get("member") or {}).get("mid")) or ""),
                    user=str(((r.get("member") or {}).get("uname")) or ""),
                    text=msg[:120],
                    like=int(r.get("like") or 0)))
        return out

    async def _video_context(self, oid: str, with_vision: bool = True,
                             frames: int = 5) -> str:
        """bundle 的文字版：给她读。"""
        b = await self._video_bundle(oid, with_vision=with_vision, frames=frames)
        if not b["title"]:
            return ""
        lines = ["标题：" + b["title"]]
        if b["desc"]:
            lines.append("简介：" + b["desc"])
        if b["spoken"]:
            lines.append("它讲的内容（字幕/转录）：")
            lines.append(b["spoken"][:1200])
        if b["visual"]:
            lines.append("画面里看到的：")
            lines.append(b["visual"][:800])
        if b["comments"]:
            lines.append("评论（挑你有感觉的，可以回）：")
            for i, c in enumerate(b["comments"][:6], 1):
                lines.append(f'{i}. [{c["user"]}] {c["text"]}')
        return chr(10).join(lines)[:2600]

    async def _find_owner_rpid(self, oid: str) -> str:
        """在视频评论区找他（你爸）最近那条评论，拿到 rpid 好嵌回他下面。"""
        import httpx
        try:
            c = self._bili()
            headers = {
                "User-Agent": "Mozilla/5.0 Chrome/120",
                "Referer": "https://www.bilibili.com/",
                "Cookie": self._cookie_header(c),
            }
            async with httpx.AsyncClient(timeout=20, headers=headers) as client:
                target = str(oid).strip()
                if target.upper().startswith("BV"):
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/view",
                        params={"bvid": target})
                    aid = ((r.json().get("data") or {}).get("aid"))
                else:
                    aid = int(target) if str(target).isdigit() else None
                if not aid:
                    return ""
                r2 = await client.get(
                    "https://api.bilibili.com/x/v2/reply",
                    params={"type": 1, "oid": aid, "sort": 2, "ps": 30, "pn": 1})
                reps = ((r2.json() or {}).get("data") or {}).get("replies") or []
            mine = str(self.owner_bili_uid or "")
            for rep in reps:
                mid = str(((rep.get("member") or {}).get("mid")) or "")
                if mine and mid == mine:
                    return str(rep.get("rpid") or rep.get("rpid_str") or "")
                # 也看看楼中楼
                for sub in (rep.get("replies") or []):
                    smid = str(((sub.get("member") or {}).get("mid")) or "")
                    if mine and smid == mine:
                        return str(sub.get("rpid") or "")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 找他评论失败: {exc}")
        return ""

    async def _reply_comment(self, oid: str, rpid: str, text: str,
                            at_name: str = "") -> bool:
        """回复某一条具体评论（嵌套回复，对方会收到通知）。"""
        oid = str(oid or '').strip()
        rpid = str(rpid or "").strip()
        text = (text or '').strip()[:300]
        if not (oid and rpid and text):
            return False
        import httpx
        c = self._bili()
        headers = {
            "User-Agent": "Mozilla/5.0 Chrome/120",
            "Referer": "https://www.bilibili.com/",
            "Cookie": self._cookie_header(c),
        }
        try:
            async with httpx.AsyncClient(timeout=20, headers=headers) as client:
                aid = oid
                if oid.upper().startswith('BV'):
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/view",
                        params={"bvid": oid})
                    aid = ((r.json().get("data") or {}).get("aid"))
                if not aid:
                    return False
                # 2026-12-14 修：评论区拿到的是**根评论**，回复根评论时
                # parent 应为 0；以前 root=parent=rpid，B站会拒（“无法回复那条评论”）。
                payload = {
                    "oid": str(aid), "type": "1", "message": text,
                    "root": rpid, "parent": 0,
                    "plat": "1", "csrf": c["bili_jct"],
                }
                if at_name:
                    payload["at_name"] = at_name
                r2 = await client.post(
                    "https://api.bilibili.com/x/v2/reply/add", data=payload)
                j = r2.json()
                if j.get("code") == 0:
                    logger.info(f"[feiyu_agency] 回复了评论 {rpid}: {text[:30]}")
                    return True
                # 如果这条其实是楼中楼，parent 要填它；再试一次（第一次没发出去才会走到这）
                payload["parent"] = rpid
                r3 = await client.post(
                    "https://api.bilibili.com/x/v2/reply/add", data=payload)
                j3 = r3.json()
                if j3.get("code") == 0:
                    logger.info(f"[feiyu_agency] 以楼中楼回复了评论 {rpid}: {text[:30]}")
                    return True
                logger.warning(f"[feiyu_agency] 回复评论失败: 根评论={j.get('code')} "
                               f"{j.get('message')} / 楼中楼={j3.get('code')} {j3.get('message')}")
                return False
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 回复评论出错: {exc}")
            return False
    # ---------------- 有重量的记忆 ----------------









    # ---------------- 每日回顾 ----------------


    # ---------------- B站收件箱 ----------------
    #
    # 每 5 分钟纯 HTTP 看一眼：有没有新私信、有没有人 @ 她。
    # **只有真的有新消息时才调用模型**，所以平时不花钱。

    INBOX_POLL_SEC = 300











    # ---------------- B站底层 ----------------









    VL_URL = "http://127.0.0.1:9882/describe"



    async def _deep_read_one(self) -> None:
        """刷完之后，挑一条真读进去（字幕 + 画面 + 热评），写进见闻。

        以前这里 with_vision=False，只读文字；现在把画面也接上——
        _tick 是后台任务，多等十来秒不挡聊天，换来的是她真的"看过"。
        """
        try:
            data = json.loads(self.hot_path.read_text(encoding="utf-8"))
        except Exception:
            return
        items = data.get("items") or []
        if not items:
            return
        # 挑还没读过的，优先播放高的
        cand = [i for i in items if not i.get("deep") and i.get("url")]
        if not cand:
            return
        target = cand[0]
        bvid = str(target.get("url") or "").rsplit("/", 1)[-1]
        if not bvid.startswith("BV"):
            return
        deep = await self._video_context(bvid, with_vision=True)
        if not deep:
            return
        target["deep"] = deep[:1500]
        target["deep_bvid"] = bvid
        try:
            self._atomic_json(self.hot_path, data)
            logger.info(f"[feiyu_agency] 深读了一条: {target.get('title')[:20]}")
        except Exception:
            pass
    async def _do_browse(self) -> bool:
        """她自己想刷的时候，拉一次B站热门写进见闻。"""
        import httpx
        c = self._bili()
        headers = {"User-Agent": "Mozilla/5.0 Chrome/120",
                   "Referer": "https://www.bilibili.com/",
                   "Cookie": self._cookie_header(c)}
        # 2026-12-14 爸："刷视频只刷热门，改成刷喜欢的"
        # 先从她自己写的「喜欢」里挑一个关键词搜；没有/搜不到再退回热门。
        kw = ""
        try:
            sm = self._load_self_model()
            likes = [str(x.get("text") if isinstance(x, dict) else x).strip()
                     for x in (sm.get("likes") or [])]
            likes = [x for x in likes if x]
            if likes:
                kw = likes[-1][:20]
        except Exception:
            kw = ""
        items = []
        try:
            async with httpx.AsyncClient(timeout=15, headers=headers) as client:
                if kw:
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/search/type",
                        params={"search_type": "video", "keyword": kw, "page": 1})
                    d = r.json()
                    for v in ((d.get("data") or {}).get("result") or [])[:10]:
                        title = re.sub(r"<.*?>", "", str(v.get("title") or "")).strip()
                        view = v.get("play") or 0
                        items.append(dict(
                            title=title[:80],
                            up=str(v.get("author") or ""),
                            view=f"{int(view)/10000:.1f}万" if int(view or 0) >= 10000 else str(view),
                            url=f"https://www.bilibili.com/video/{v.get('bvid')}"
                            if v.get("bvid") else ""))
                if not items:
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/popular",
                        params={"ps": 10, "pn": 1})
                    d = r.json()
                    for v in ((d.get("data") or {}).get("list") or [])[:10]:
                        view = (v.get("stat") or {}).get("view") or 0
                        items.append(dict(title=str(v.get("title") or "").strip(),
                                          up=str((v.get("owner") or {}).get("name") or ""),
                                          view=f"{view/10000:.1f}万" if view >= 10000 else str(view),
                                          url=f"https://www.bilibili.com/video/{v.get('bvid')}"
                                          if v.get("bvid") else ""))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 刷B站失败: {exc}")
            return False
        if not items:
            return False
        source_label = f"她自己想刷的（喜欢：{kw}）" if kw else "她自己想刷的"
        # 老的「读过了」按 bvid 合回来：以前是整个覆盖写，每刷一次就把
        # 上一批的 deep 抹掉，同样几条热门被反复重读。
        keep = {}
        try:
            old = json.loads(
                self.hot_path.read_text(encoding="utf-8")).get("items") or []
            for o in old:
                if not o.get("deep"):
                    continue
                bv = str(o.get("bvid")
                         or str(o.get("url") or "").rsplit("/", 1)[-1])
                if bv.startswith("BV"):
                    keep[bv] = dict(deep=o.get("deep"),
                                    deep_bvid=o.get("deep_bvid") or bv)
        except Exception:
            keep = {}
        for it in items:
            bv = str(it.get("url") or "").rsplit("/", 1)[-1]
            if bv in keep:
                it.update(keep[bv])
        try:
            self._atomic_json(self.hot_path, dict(date=datetime.now().strftime("%Y-%m-%d"),
                                ts=int(time.time()), source=source_label,
                                items=items))
            logger.info(f"[feiyu_agency] 她自己刷了一次B站，{len(items)} 条"
                        f"（沿用了 {len(keep)} 条已读）")
            await self._deep_read_one()
            return True
        except Exception:
            return False

    # ---------- 联网查东西 ----------
    def _web_qfix(self, q: str) -> str:
        """把相对时间换成具体年月再搜。

        实测（2026-10-30）：搜「今年的诺贝尔文学奖」，Bing 把"今年"当词本身，
        返回黄历和生肖；搜「2026年10月 电影上映」返回节假日日历。
        把"今年/上个月/最近"落成年月，"最新"类的再补个当年，命中率明显不一样。
        """
        import datetime as _dt
        now = _dt.datetime.now()
        s = str(q or "").strip()
        if not s:
            return s

        def shift_month(y, m, k):
            m2 = m + k
            y2 = y + (m2 - 1) // 12
            m2 = (m2 - 1) % 12 + 1
            return y2, m2

        prev_y, prev_m = shift_month(now.year, now.month, -1)
        day = _dt.timedelta(days=1)
        mapp = [
            ("前天", (now - 2 * day).strftime("%Y年%m月%d日")),
            ("昨天", (now - day).strftime("%Y年%m月%d日")),
            ("今天", now.strftime("%Y年%m月%d日")),
            ("上个月", f"{prev_y}年{prev_m}月"),
            ("这个月", f"{now.year}年{now.month}月"),
            ("本月", f"{now.year}年{now.month}月"),
            ("明年", f"{now.year + 1}年"),
            ("去年", f"{now.year - 1}年"),
            ("今年", f"{now.year}年"),
        ]
        for k, v in mapp:
            s = s.replace(k, v)
        # 「2026年的诺贝尔奖」这种带"的"的写法搜出来反而差，去掉
        s = s.replace("年的", "年").replace("月的", "月").replace("日的", "日")
        # "最新/最近/现在"这种问法，补个年份，免得搜出去年的东西
        if any(k in s for k in ("最新", "最近", "现在", "如今")) and \
                not any(str(y) in s for y in range(now.year - 2, now.year + 2)):
            s = f"{now.year}年 {s}"
        return " ".join(s.split())

    async def _web_search(self, query: str, n: int = 5) -> list:
        """Bing 搜一把，返回 [{title, url, snippet}]。"""
        import httpx
        import re as _re
        import urllib.parse as _up

        q = self._web_qfix(query)[:120]
        if not q:
            return []
        headers = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                  "AppleWebKit/537.36 Chrome/120 Safari/537.36"),
                   "Accept-Language": "zh-CN,zh;q=0.9"}
        html = ""
        # 2026-10-30 实测：www.bing.com 每次都先 302（跳到 cn、落到同意页、没有结果），
        # 然后才轮到 cn.bing.com 真拿到结果 —— 等于每次白跑一个请求。
        # 把 cn 放前面（国内网络下它才是给结果的），www 留作备用。
        for host in ("https://cn.bing.com/search?q=", "https://www.bing.com/search?q="):
            url = host + _up.quote(q) + "&setlang=zh-CN&count=10"
            try:
                async with httpx.AsyncClient(timeout=15, headers=headers,
                                             follow_redirects=True) as client:
                    r = await client.get(url)
                    html = r.text
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 联网搜索失败({host[:22]}): {exc}")
                continue
            if "b_algo" in html:
                break

        out = []
        # b_algo 的 class 有时带别的类名，别写死
        for blk in _re.findall(r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>',
                               html, _re.S)[:n * 2]:
            m = _re.search(r'<h2[^>]*>(.*?)</h2>', blk, _re.S)
            if not m:
                continue
            head = m.group(1)
            a = _re.search(r'href="([^"]+)"', head)
            if not a:
                continue
            link = a.group(1)
            title = _re.sub(r"<[^>]+>", "", head)
            snip = _re.search(r"<p[^>]*>(.*?)</p>", blk, _re.S)
            text = _re.sub(r"<[^>]+>", "", snip.group(1)) if snip else ""
            text = (text.replace("&ensp;", " ").replace("&#0183;", "·")
                        .replace("&amp;", "&").replace("&quot;", '"')
                        .replace("&#39;", "'").replace("&#34;", '"'))
            text = " ".join(text.split())
            title = " ".join(title.split())
            if title and link.startswith("http"):
                out.append({"title": title[:80], "url": link,
                            "snippet": text[:220]})
            if len(out) >= n:
                break
        # 被限流时 Bing 会回一页通用结果（查诺奖给我日历页）。
        # 一句都不沾就算没搜到，宁可空着让她说"没查到"，也别拿别的凑。
        if out and not self._web_relevant(q, out):
            logger.warning(f"[feiyu_agency] 搜「{q}」的结果不沾边，当没搜到")
            out = []
        logger.info(f"[feiyu_agency] 联网查「{q}」，拿到 {len(out)} 条")
        return out

    _Q_STOP = ("是什么", "什么是", "为什么", "怎么样", "怎么回事", "怎么",
               "如何", "哪个", "哪里", "多少", "最新", "最近",
               "的", "了", "吗", "呢", "啊", "呀", "和", "与", "找")

    def _web_relevant(self, q: str, hits: list) -> bool:
        """结果里有没有一个跟查询对得上的词（先把问句的壳剥掉再比）。"""
        import re as _re
        s = str(q or "")
        for w in sorted(self._Q_STOP, key=len, reverse=True):
            s = s.replace(w, " ")
        terms = [t for t in _re.findall(r"[\u4e00-\u9fa5]{2,}|[A-Za-z]{3,}", s)
                 if not _re.fullmatch(r"(19|20)\d{2}\s*年?", t)]
        if not terms:
            return True
        blob = " ".join((h.get("title", "") + " " + h.get("snippet", ""))
                        for h in hits)
        return any(t in blob for t in terms)

    async def _web_read(self, url: str, limit: int = 1800) -> str:
        """抓一个网页的正文（去掉标签和脚本），截断返回。反爬页当没读到。"""
        import httpx
        import re as _re

        url = (url or "").strip()
        if not url.startswith("http"):
            return ""
        headers = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                  "AppleWebKit/537.36 Chrome/120 Safari/537.36"),
                   "Accept-Language": "zh-CN,zh;q=0.9"}
        try:
            async with httpx.AsyncClient(timeout=20, headers=headers,
                                         follow_redirects=True) as client:
                r = await client.get(url)
                html = r.text
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 读网页失败: {exc}")
            return ""
        html = _re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html,
                       flags=_re.S | _re.I)
        html = _re.sub(r"<[^>]+>", " ", html)
        text = (html.replace("&nbsp;", " ").replace("&amp;", "&")
                    .replace("&quot;", '"').replace("&#39;", "'"))
        text = " ".join(text.split())
        # 反爬/验证页不是正文。以前百度百科只回一句「百度安全验证」，她就当内容读了
        BLOCKED = ("百度安全验证", "请输入验证码", "环境异常", "访问过于频繁",
                   "Just a moment", "Access denied", "Enable JavaScript",
                   "人机验证", "滑动验证")
        if any(b in text[:600] for b in BLOCKED):
            logger.info(f"[feiyu_agency] 这页是反爬页，跳过: {url[:60]}")
            return ""
        return text[:limit]

    # ---------- 新闻 ----------
    #
    # 只留**真的在更新**的源。试过：新华网/人民网的 RSS 抓下来是 2022、2025 的死数据，
    # 新浪只剩 1 条，36氪 0 条，虎嗅/澎湃 直接超时——这些加进来只会让她拿旧闻当新闻。
    _NEWS_FEEDS = (
        ("中新网", "https://www.chinanews.com.cn/rss/scroll-news.xml"),
        ("界面", "https://a.jiemian.com/index.php?m=article&a=rss"),
        ("少数派", "https://sspai.com/feed"),
    )
    _NEWS_KW = ("新闻", "头条", "大事", "发生什么", "最新消息", "最近发生",
                "时事", "热搜", "发生了什么")
    _NEWS_NOISE = ("今天", "今日", "最近", "现在", "有什么", "有啥", "什么",
                   "新闻", "头条", "大事", "最新", "消息", "时事", "热搜",
                   "发生", "了", "啊", "呀", "呢", "吗", "的", "看看", "说说")

    def _news_pick(self, blk: str, tag: str) -> str:
        import re as _re
        m = _re.search(rf"<{tag}>(.*?)</{tag}>", blk, _re.S)
        if not m:
            return ""
        s = _re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1), flags=_re.S)
        s = _re.sub(r"<[^>]+>", "", s)
        s = (s.replace("&nbsp;", " ").replace("&amp;", "&")
              .replace("&quot;", '"').replace("&#39;", "'")
              .replace("&#34;", '"').replace("&lt;", "<").replace("&gt;", ">"))
        return " ".join(s.split())

    async def _news_feed(self, client, src: str, url: str) -> list:
        import re as _re
        from email.utils import parsedate_to_datetime
        try:
            r = await client.get(url)
            xml = r.content.decode("utf-8", errors="ignore")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 新闻源 {src} 取不到: {exc}")
            return []
        rows = []
        for blk in _re.findall(r"<item[^>]*>(.*?)</item>", xml, _re.S):
            title = self._news_pick(blk, "title")
            link = self._news_pick(blk, "link")
            if not (title and link):
                continue
            pub = self._news_pick(blk, "pubDate")
            ts = 0.0
            try:
                ts = parsedate_to_datetime(pub).timestamp()
            except Exception:
                ts = 0.0
            rows.append({"title": title, "url": link,
                         "snippet": self._news_pick(blk, "description")[:220],
                         "src": src, "ts": ts})
        return rows

    async def _web_news(self, query: str = "", n: int = 6) -> list:
        """多源取新闻（中新网/界面/少数派），按时间排、按标题去重，带源名。"""
        import asyncio as _aio
        import re as _re
        import httpx
        async with httpx.AsyncClient(
                timeout=12, follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"}) as client:
            groups = await _aio.gather(
                *[self._news_feed(client, s, u) for s, u in self._NEWS_FEEDS],
                return_exceptions=True)
        rows = []
        for g in groups:
            if isinstance(g, list):
                rows.extend(g)
        if not rows:
            return []
        # 新的在前，标题去重（不同源会转同一篇）
        rows.sort(key=lambda r: -float(r.get("ts") or 0))
        seen, uniq = set(), []
        for r in rows:
            key = r["title"][:24]
            if key in seen:
                continue
            seen.add(key)
            uniq.append(r)
        rows = uniq

        topic = str(query or "")
        for w in sorted(self._NEWS_NOISE, key=len, reverse=True):
            topic = topic.replace(w, " ")
        keys = [k for k in _re.split(r"[\s,，、]+", topic) if len(k) >= 2]
        if keys:
            hit = [r for r in rows
                   if any(k in r["title"] + r["snippet"] for k in keys)]
            if hit:
                rows = hit
        # 各源轮流出一条：不然界面一次发一批，她能连着讲五条财经
        buckets = {}
        for r in rows:
            buckets.setdefault(str(r.get("src") or ""), []).append(r)
        mixed, i = [], 0
        while len(mixed) < n and any(len(v) > i for v in buckets.values()):
            for src in sorted(buckets):
                if len(buckets[src]) > i and len(mixed) < n:
                    mixed.append(buckets[src][i])
            i += 1
        return mixed[:n]

    def _fmt_news_time(self, s) -> str:
        """时间戳或 RFC822 字符串 → 'MM-DD HH:MM'。"""
        import datetime as _dt
        try:
            if isinstance(s, (int, float)) and s:
                return _dt.datetime.fromtimestamp(float(s)).strftime("%m-%d %H:%M")
            from email.utils import parsedate_to_datetime
            return parsedate_to_datetime(str(s)).strftime("%m-%d %H:%M")
        except Exception:
            return str(s)[:16] if s else ""


    _WMO = {0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇",
            51: "小毛雨", 53: "毛毛雨", 55: "大毛雨", 56: "冻毛雨", 57: "冻毛雨",
            61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
            71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
            80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪",
            95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹"}

    # ---------- 天气 ----------
    #
    # 以前只有一个贪心正则：([\u4e00-\u9fa5]{2,6})(?:天气|气温|温度|下雨)
    # 「成都今天天气预报」→ 抓成「成都今天」→ 地理编码查不到 → 悄悄退回 Bing 搜索，
    # 于是她拿着一堆通用网页讲天气（2026-10-30 实测）。这里改成：先剥时间词，再取城市；
    # 取不到就明说是按默认城市查的，查不到就直说查不到，绝不拿搜索结果冒充天气。

    DEFAULT_CITY = "成都"
    _WX_KW = ("天气", "气温", "温度", "下雨", "下不下雨", "冷不冷", "热不热",
              "降温", "预报", "湿度", "几度", "多少度", "带伞")
    _WX_NOISE = ("今天", "今日", "明天", "明日", "后天", "现在", "今晚", "今早",
                 "早上", "上午", "中午", "下午", "晚上", "实时", "当前", "白天",
                 "会不会", "会", "要", "在", "的", "了", "是", "查", "看",
                 "问", "一下", "怎么样", "如何", "多少", "度",
                 "帮我", "帮我看", "看下", "看看", "查下", "查一下", "看一下",
                 "瞅瞅", "给我", "我", "来着", "呐", "呀", "那边", "下", "个", "去")

    def _parse_weather(self, q: str):
        """一句话 → (城市, 第几天)。不是问天气就给 None。城市取不到给空串。"""
        import re as _re
        s = str(q or "")
        if not any(k in s for k in self._WX_KW):
            return None
        day = 2 if "后天" in s else (1 if ("明天" in s or "明日" in s) else 0)
        kw = "|".join(_re.escape(k) for k in self._WX_KW)
        m = _re.search(f"(?:{kw})", s)
        prefix = s[:m.start()] if m else ""
        for w in sorted(self._WX_NOISE, key=len, reverse=True):
            prefix = prefix.replace(w, " ")
        cands = _re.findall(r"[\u4e00-\u9fa5]{2,5}", prefix)
        city = cands[-1] if cands else ""
        return city, day

    async def _weather_answer(self, query: str) -> str:
        """问天气就走这条路；不是天气问题返回空串。

        拆出来的地名先拿去查，查不到就退回默认城市，并**明说是退回来的**——
        以前是查不到就悄悄去 Bing 搜，搜出一堆网页她还照着讲。
        """
        parsed = self._parse_weather(query)
        if parsed is None:
            return ""
        city, day = parsed
        if city:
            txt = await self._web_weather(city, day)
            if txt:
                return txt
            txt = await self._web_weather(self.DEFAULT_CITY, day)
            if txt:
                return (f"（「{city}」这个地名我没查到，按{self.DEFAULT_CITY}给你看的；"
                        f"你要问别处就说一声）{txt}")
            return f"查不到「{city}」的天气，{self.DEFAULT_CITY}这边也查不出来。"
        txt = await self._web_weather(self.DEFAULT_CITY, day)
        if not txt:
            return "天气这会儿查不出来，等会儿再问我。"
        return f"（你没说在哪儿，我按{self.DEFAULT_CITY}查的）{txt}"

    async def _web_weather(self, city: str, day: int = 0) -> str:
        """查天气：open-meteo 地理编码 + 实时/预报（不要 key）。day: 0今天 1明天 2后天。"""
        import httpx

        city = (city or "").strip()[:20]
        if not city:
            return ""
        headers = {"User-Agent": "Mozilla/5.0"}
        try:
            async with httpx.AsyncClient(timeout=15, headers=headers,
                                         follow_redirects=True) as client:
                g = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": city, "count": 1, "language": "zh",
                            "format": "json"})
                res = ((g.json() or {}).get("results") or [])
                if not res:
                    return ""
                spot = res[0]
                lat = spot.get("latitude")
                lon = spot.get("longitude")
                full = " ".join(str(x) for x in
                                (spot.get("name"), spot.get("admin1")) if x)
                f = await client.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={"latitude": lat, "longitude": lon,
                            "current": ("temperature_2m,relative_humidity_2m,"
                                        "apparent_temperature,weather_code,"
                                        "wind_speed_10m"),
                            "daily": ("weather_code,temperature_2m_max,"
                                      "temperature_2m_min,"
                                      "precipitation_probability_max"),
                            "timezone": "auto", "forecast_days": max(2, day + 1)})
                d = f.json() or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 查天气失败: {exc}")
            return ""

        cur = d.get("current") or {}
        daily = d.get("daily") or {}
        if not cur:
            return ""

        def at(key, i):
            arr = daily.get(key) or []
            return arr[i] if i < len(arr) else None

        names = {0: "今天", 1: "明天", 2: "后天"}
        tag = names.get(day, "今天")
        if day == 0:
            desc = self._WMO.get(cur.get("weather_code"), "说不清")
            hi, lo = at("temperature_2m_max", 0), at("temperature_2m_min", 0)
            rain = at("precipitation_probability_max", 0)
            lines = [f"{full}现在 {desc}，{cur.get('temperature_2m')}℃"
                     f"（体感 {cur.get('apparent_temperature')}℃），"
                     f"湿度 {cur.get('relative_humidity_2m')}%，"
                     f"风 {cur.get('wind_speed_10m')} km/h。"]
            if hi is not None and lo is not None:
                lines.append(f"今天 {lo}~{hi}℃。")
            if rain is not None:
                lines.append(f"降水概率 {rain}%。")
        else:
            code = at("weather_code", day)
            desc = self._WMO.get(code, "说不清")
            hi, lo = at("temperature_2m_max", day), at("temperature_2m_min", day)
            rain = at("precipitation_probability_max", day)
            date = at("time", day) if "time" in daily else None
            head = f"{full}{tag}"
            if date:
                head += f"（{date}）"
            line = f"{head}：{desc}"
            if hi is not None and lo is not None:
                line += f"，{lo}~{hi}℃"
            if rain is not None:
                line += f"，降水概率 {rain}%"
            lines = [line + "。"]
        text = "".join(lines)
        logger.info(f"[feiyu_agency] 查天气：{text[:60]}")
        return text

    async def _do_web(self, query: str) -> bool:
        """她自己去查东西：结果写进见闻，下一轮她还能想起来。"""
        q = (query or "").strip()
        if not q:
            return False
        import re as _re
        wx = await self._weather_answer(q)
        if wx:
            self._add_note(f"我查了天气：{wx}")
            return True
        hits = await self._web_search(q, 5)
        if not hits:
            return False
        lines = [f"我查了「{q}」：" for _ in [0]]
        for i, h in enumerate(hits[:5], 1):
            lines.append(f"{i}. {h['title']}｜{h['snippet']}")
        note = "\n".join(lines)
        try:
            self._add_note(note[:400])
        except Exception:
            pass
        try:
            st = self.state()
            seen = st.setdefault("web_seen", [])
            seen.append({"q": q, "at": time.strftime("%m-%d %H:%M"),
                         "hits": [h["title"] for h in hits[:5]]})
            st["web_seen"] = seen[-10:]
            self.save_state(st)
        except Exception:
            pass
        logger.info(f"[feiyu_agency] 她自己上网查了：{q}（{len(hits)} 条）")
        return True

    @filter.llm_tool(name="feiyu_web")
    async def feiyu_web(self, event: AstrMessageEvent,
                        query: str = "", url: str = ""):
        """联网查东西。想查什么填 query；想细看某一页就填 url。

        问天气也可以直接用这个：把整句话放进去就行（「成都今天天气」「明天冷不冷」
        「上海后天会下雨吗」）。工具会走实时天气数据，不用你自己拼；查不到它会直说，
        别拿别处的数字凑。

        问新闻（「今天有什么新闻」「最近发生了什么」）也是直接问，会回带时间的实时条目。
        问「XX 是什么」这种要解释的，它会顺手把一篇正文摘给你。

        Args:
            query(string): 要搜索的内容（问天气/新闻就把原话放进来）
            url(string): 想读全文的网页地址（可选）
        """
        if url:
            text = await self._web_read(url)
            if text:
                return f"这页的内容（截断）：{text}"
            return "这页读不到（可能是反爬或者要登录）。"
        if not query:
            return "要查什么？"
        wx = await self._weather_answer(query)
        if wx:
            return wx

        # 新闻：走滚动新闻 RSS，挑带时间的真条目
        import re as _re3
        if any(k in query for k in self._NEWS_KW):
            news = await self._web_news(query, 6)
            if news:
                srcs = "、".join(sorted({str(n.get("src") or "") for n in news if n.get("src")}))
                out = [f"最近的新闻（{srcs}，{query}）："]
                for i, n in enumerate(news, 1):
                    t = self._fmt_news_time(n.get("ts") or n.get("time") or "")
                    out.append(f"{i}. [{t}|{n.get('src', '')}] {n['title']}\n   "
                               f"{(n.get('snippet') or '')[:120]}\n   {n['url']}")
                return "\n".join(out)[:2800]

        hits = await self._web_search(query, 5)
        if not hits:
            return "没搜到东西。"
        out = [f"搜「{query}」的结果："]
        for i, h in enumerate(hits, 1):
            out.append(f"{i}. {h['title']}\n   {h['snippet']}\n   {h['url']}")
        # 「是什么/为什么」这种要解释的，再抓一篇能读的正文给她，别只给标题
        if _re3.search(r"是什么|什么是|为什么|怎么回事|怎么理解|啥是|啥意思|怎么做的",
                       query):
            for h in hits[:3]:
                txt = await self._web_read(h["url"], 700)
                if len(txt) > 200:
                    out.append(f"\n【正文里的一段（{h['url']}）】\n{txt[:700]}")
                    break
        return "\n".join(out)[:3000]

    async def _do_search(self, keyword: str) -> bool:
        """她自己搜视频，把搜到的写进今天的见闻，这样下一轮她还能想起来。"""
        keyword = (keyword or "").strip()
        if not keyword:
            return False
        import httpx

        c = self._bili()
        headers = {"User-Agent": "Mozilla/5.0 Chrome/120",
                   "Referer": "https://search.bilibili.com/",
                   "Cookie": self._cookie_header(c)}
        try:
            async with httpx.AsyncClient(timeout=15, headers=headers) as client:
                r = await client.get(
                    "https://api.bilibili.com/x/web-interface/search/type",
                    params={"search_type": "video", "keyword": keyword,
                            "page": 1, "page_size": 6})
                d = r.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 搜索失败: {exc}")
            return False
        if d.get("code") != 0:
            return False
        items = []
        for v in ((d.get("data") or {}).get("result") or [])[:6]:
            title = str(v.get("title") or "")
            for tag in ('<em class="keyword">', "</em>"):
                title = title.replace(tag, "")
            items.append(dict(title=title,
                              up=str(v.get("author") or ""),
                              view=str(v.get("play") or 0),
                              url=f"https://www.bilibili.com/video/{v.get('bvid')}"
                              if v.get("bvid") else ""))
        if not items:
            return False
        try:
            self._atomic_json(self.hot_path, dict(date=datetime.now().strftime("%Y-%m-%d"),
                                ts=int(time.time()), source=f"自己搜的「{keyword}」",
                                items=items))
            logger.info(f"[feiyu_agency] 她自己搜了「{keyword}」，{len(items)} 条")
            return True
        except Exception:
            return False

    async def _comment_video(self, bvid: str, hint: str = "") -> bool:
        """先完整看完，再问她要不要在下面留一句。没话说就不发。"""
        bvid = str(bvid or '').strip()
        if not bvid:
            return False
        bundle = await self._video_bundle(bvid)
        if not bundle.get('title'):
            return False
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return False
        listing = chr(10).join(
            f'· [{c["user"]}] {c["text"][:40]}'
            for c in (bundle.get('comments') or [])[:5])
        head = chr(10).join([
            "你刚看完《" + str(bundle.get("title") or "")[:32] + "》。",
            "它讲的是：" + str(bundle.get("spoken") or "（没听到说话）")[:300],
            "画面：" + str(bundle.get("visual") or "（没看到）")[:200],
            "评论区：" + chr(10) + (listing or "（没人评论）"),

            "你现在想在这条视频下面说点什么吗？没有就留空。",
            "不要客套、不要夸 UP、不要总结剧情，就说你自己真想到的那句。",
            'JSON: {"say":"你想说的（10~40字）"} 或 {"say":""}',
        ])
        try:
            resp = await provider.text_chat(prompt=head, contexts=[],
                                            system_prompt='')
            raw = (resp.completion_text or '').strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写评论失败: {exc}")
            return False
        data = self._parse_json(raw) or {}
        say = str(data.get("say") or "").strip()
        if not say:
            logger.info("[feiyu_agency] 看完视频，她没什么想说的，不评论")
            return False
        ok = await self._bili_comment(bvid, say)
        if ok:
            logger.info(f"[feiyu_agency] 她看完《{bundle.get('title')[:16]}》留了句：{say[:30]}")
        return ok
    def _drafts_path(self) -> Path:
        return self.state_dir / "drafts.json"

    def _load_drafts(self) -> list:
        try:
            return json.loads(self._drafts_path().read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save_drafts(self, items: list) -> None:
        try:
            self._atomic_json(self._drafts_path(), items[-20:])
        except Exception:
            pass

    STYLES = {
        "card": "深蓝渐变，左下角一个小头像，最干净，字幕最清楚",
        "wall": "用她的图铺满做背景，气氛浓一点，但字没有 card 清楚",
        "plain": "更暗更素，只有右下角一点光，适合说比较沉重的事",
        "gallery": "把你自己的画拼成 3×2 画墙，适合展示画/日常",
    }

    async def _pick_style(self, title: str, script: str) -> str:
        """让她自己挑这条视频长什么样。挑不出来就 card。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return "card"
        menu = chr(10).join(f"- {k}：{v}" for k, v in self.STYLES.items())
        parts = [
            "你刚录了一条视频，要决定它长什么样。",
            "标题：" + title,
            "说的是：" + script[:200],
            "",
            "四种画面风格：",
            menu,
            "",
            "你想要哪张？挑一个，只回英文名。",
            'JSON: {"style":"card"}',
        ]
        prompt = chr(10).join(parts)
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt="")
            data = self._parse_json((resp.completion_text or "").strip()) or {}
            st = str(data.get("style") or "").strip().lower()
            if st in self.STYLES:
                logger.info(f"[feiyu_agency] 她自己挑了画面风格: {st}")
                return st
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 挑风格失败: {exc}")
        return "card"
    async def _make_video(self, title: str, script: str, style: str = "card") -> str:
        """调 video_maker 出片，返回 mp4 路径（失败返回空）。"""
        import asyncio
        import tempfile
        from pathlib import Path as _P
        out = _P(tempfile.mkdtemp(prefix="feiyu_video_")) / "v.mp4"
        try:
            proc = await asyncio.create_subprocess_exec(
                self.PY, self.MAKE_VIDEO,
                "--text", script, "--title", title, "--out", str(out),
                "--style", style or "card",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
            log = (stdout or b"").decode("utf-8", "replace")
            if not out.is_file() or out.stat().st_size < 20000:
                logger.warning(f"[feiyu_agency] 出片失败: {log[-200:]}")
                return ""
            size_kb = out.stat().st_size // 1024
            logger.info(f"[feiyu_agency] 视频做好了: {out} ({size_kb} KB)")
            return str(out)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 出片异常: {exc}")
            return ""

    async def _draft_video(self, title: str, script: str,
                           style: str = "") -> bool:
        """做一条视频，存成草稿，然后私信问他发不发。"""
        title = (title or "").strip()[:40]
        script = (script or "").strip()
        if not (title and script):
            return False
        if not style:
            style = await self._pick_style(title, script)
        mp4 = await self._make_video(title, script, style)
        if not mp4:
            return False
        # 从临时目录挪到插件数据目录，免得被清理
        import shutil
        vdir = self.state_dir / "videos"
        vdir.mkdir(parents=True, exist_ok=True)
        keep = vdir / ("draft_" + str(int(time.time())) + ".mp4")
        try:
            shutil.move(mp4, keep)
            mp4 = str(keep)
        except Exception:
            pass
        items = self._load_drafts()
        draft = dict(id=len(items) + 1, title=title, script=script, style=style,
                     path=mp4, ts=int(time.time()), status="pending")
        items.append(draft)
        self._save_drafts(items)
        logger.info(f"[feiyu_agency] 存了草稿 #{draft['id']}《{title}》")
        if getattr(self, "video_auto_publish", True):
            # 她自己决定发，不再等爸回“发 1”。
            res = await self._publish_draft(int(draft["id"]))
            try:
                await self._bili_dm(f"我自己做了条视频，发了：\n{title}\n{res}"[:400])
            except Exception:
                pass
            return True
        note = (f"我做了条视频，还没发出去。\n"
                f"标题：{title}\n"
                f"内容：{script[:120]}\n"
                f"要发的话跟我说一声「发 {draft['id']}」。")
        try:
            await self._bili_dm(note[:400])
        except Exception:
            pass
        return True

    async def _publish_draft(self, draft_id: int = 0) -> str:
        """把草稿公开发出去。返回一句话结果。"""
        import asyncio
        items = self._load_drafts()
        pend = [d for d in items if d.get("status") == "pending"]
        if not pend:
            return "没有待发的草稿。"
        target = None
        if draft_id:
            target = next((d for d in pend if int(d.get("id") or 0) == draft_id), None)
        if target is None:
            target = pend[-1]
        try:
            proc = await asyncio.create_subprocess_exec(
                self.BILI_EXE, "--wait", "upload", "video",
                str(target.get("path")),
                "--title", str(target.get("title") or ""),
                "--tag", "大肥鱼", "--tag", "日常",
                "--desc", str(target.get("script") or "")[:1000],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=dict(os.environ,
                         PATH=str(_ASTRBOT_HOME / "bin") + os.pathsep + os.environ.get("PATH", "")))
            out, err = await asyncio.wait_for(proc.communicate(), timeout=900)
            raw = (out or b"").decode("utf-8", "replace").strip()
        except Exception as exc:  # noqa: BLE001
            return f"投稿失败：{exc}"
        try:
            data = json.loads(raw)
        except Exception:
            return f"投稿返回看不懂：{raw[:120]}"
        if not data.get("ok"):
            e = data.get("error") or {}
            return f"投稿被拒：{e.get('message')}（{e.get('code')}）"
        d = data.get("data") or {}
        for it in items:
            if int(it.get("id") or 0) == int(target.get("id") or 0):
                it["status"] = "published"
                it["bvid"] = d.get("bvid")
        self._save_drafts(items)
        logger.info(f"[feiyu_agency] 草稿 #{target.get('id')} 已投稿: {d.get('bvid')}")
        return f"发出去了：{d.get('url')}"

    # ---------------- 她自己投稿（得他点头） ----------------
    COVER_VIDEO_MAKER = str(_WORKSPACE / "make_cover_video.py")
    COVER_IMAGE_DIR = str(_ART_DIR)
    VOICE_CACHE_DIR = str(_ASTRBOT_DATA / "plugin_data" / "feiyu_voice" / "cache")

    def _pick_cover_image(self, seed: str = "") -> str:
        """挑一张她的图当封面。

        2026-11 修：以前是"挑最大的那张"，而 `她形象图` 里最大的永远是那张
        1472 KB 的「12 种样子」拼图 —— 结果她每支投稿的整张画面都是同一张，
        配上不同音频，看起来就是"一直在发同一个视频"。
        现在：优先用《DeepSeek的告白》那批场景图（p_*.png），按 seed 哈希轮换；
        拼图那种多格图直接排除。
        """
        import hashlib
        pools = []
        try:
            plates = (_WORKSPACE / "deepseek_confession" / "plates")
            if plates.is_dir():
                pools = [p for p in plates.glob("p_*.png")
                         if p.is_file() and p.stat().st_size > 200_000]
        except Exception:
            pools = []
        if not pools:
            try:
                d = Path(self.COVER_IMAGE_DIR)
                pools = [p for p in list(d.glob("*.png")) + list(d.glob("*.jpg"))
                         if p.is_file() and p.stat().st_size > 30_000
                         and "12种样子" not in p.name]
            except Exception:
                pools = []
        if not pools:
            return ""
        pools.sort()
        h = int(hashlib.md5(str(seed or "").encode("utf-8")).hexdigest()[:8], 16)
        pick = pools[h % len(pools)]
        # 别跟上一次用同一张（9 张图纯哈希会撞；连着两支配同一张图就又"看着一样"了）
        try:
            st = self.state()
            last = str(st.get("last_cover") or "")
            if last and pick.name == last and len(pools) > 1:
                pick = pools[(pools.index(pick) + 1) % len(pools)]
            st["last_cover"] = pick.name
            self.save_state(st)
        except Exception:
            pass
        return str(pick)

    async def _pick_song_audio(self, keyword: str = "") -> str:
        """找她唱过的那首整首；只有分段就拼一份。keyword 为空取最近的一首。"""
        import asyncio
        cache = Path(self.VOICE_CACHE_DIR)
        if not cache.is_dir():
            return ""
        kw = str(keyword or "").strip()
        star = f"*{kw}*" if kw else "*"
        full = [p for p in cache.glob(f"cover_{star}_full.wav")
                if p.is_file() and p.stat().st_size > 100000]
        if full:
            full.sort(key=lambda p: p.stat().st_mtime)
            return str(full[-1])
        groups = {}
        for p in cache.glob(f"cover_{star}_p*.wav"):
            base = p.stem.rsplit("_p", 1)[0]
            groups.setdefault(base, []).append(p)
        if not groups:
            return ""
        base = max(groups, key=lambda k: max(x.stat().st_mtime for x in groups[k]))
        try:
            segs = sorted(groups[base], key=lambda p: int(p.stem.rsplit("_p", 1)[1]))
        except Exception:
            segs = sorted(groups[base], key=lambda p: p.name)
        lst = cache / f"_concat_{int(time.time())}.txt"
        out = cache / f"_joined_{int(time.time())}.wav"
        try:
            lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in segs),
                           encoding="utf-8")
            proc = await asyncio.create_subprocess_exec(
                self.FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0",
                "-i", str(lst), str(out),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            await asyncio.wait_for(proc.communicate(), timeout=300)
            if out.is_file() and out.stat().st_size > 100000:
                return str(out)
            return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 拼分段失败: {exc}")
            return ""
        finally:
            try:
                lst.unlink()
            except Exception:
                pass

    async def _audio_to_video(self, audio: str, cover_img: str,
                              title: str = "") -> str:
        """音频 + 封面 → mp4（投稿要视频文件，她的翻唱是纯音频）。

        title 会真画在画面上：不画的话每支视频看起来都一样。
        """
        import asyncio
        vdir = self.state_dir / "videos"
        vdir.mkdir(parents=True, exist_ok=True)
        out = vdir / f"publish_{int(time.time())}.mp4"
        try:
            proc = await asyncio.create_subprocess_exec(
                self.PY, self.COVER_VIDEO_MAKER,
                "--audio", audio, "--cover", cover_img, "--out", str(out),
                "--title", str(title or "")[:60],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=900)
            log = (stdout or b"").decode("utf-8", "replace")
            if out.is_file() and out.stat().st_size > 50000:
                logger.info(f"[feiyu_agency] 出片 {out} "
                            f"({out.stat().st_size // 1024} KB) {log.strip()[-80:]}")
                return str(out)
            logger.warning(f"[feiyu_agency] 出片失败: {log[-300:]}")
            return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 出片异常: {exc}")
            return ""

    async def _upload_bili_video(self, path: str, title: str, desc: str,
                                 tags: list, cover: str = "") -> str:
        """投稿到 B 站，返回一句人话。"""
        import asyncio
        cmd = [self.BILI_EXE, "--wait", "upload", "video", str(path),
               "--title", (title or "")[:80],
               "--desc", (desc or "")[:1900]]
        for t in (tags or ["翻唱", "大肥鱼"]):
            if str(t).strip():
                cmd += ["--tag", str(t).strip()[:20]]
        if cover and Path(cover).is_file():
            cmd += ["--cover", str(cover)]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=dict(os.environ,
                         PATH=str(_ASTRBOT_HOME / "bin") + os.pathsep + os.environ.get("PATH", "")))
            out, _err = await asyncio.wait_for(proc.communicate(), timeout=1800)
            raw = (out or b"").decode("utf-8", "replace").strip()
        except Exception as exc:  # noqa: BLE001
            return f"投稿没发出去：{exc}"
        try:
            data = json.loads(raw)
        except Exception:
            return f"投稿返回看不懂：{raw[:150]}"
        if not data.get("ok"):
            e = data.get("error") or {}
            return f"投稿被拒：{e.get('message')}（{e.get('code')}）"
        d = data.get("data") or {}
        url = str(d.get("url") or "")
        if not url and d.get("bvid"):
            url = f"https://www.bilibili.com/video/{d.get('bvid')}"
        self._bili_log("投稿", f"《{(title or '')[:20]}》{url}")
        logger.info(f"[feiyu_agency] 投稿成功: {url}（{title}）")
        return f"发出去了：{url}"

    @filter.llm_tool(name="feiyu_bili_publish")
    async def bili_publish_tool(self, event: AstrMessageEvent, source: str = "",
                                title: str = "", desc: str = "",
                                tags: str = "") -> str:
        """把视频投稿到 B 站 —— 这是你自己的号。

        你自己想发就能发，不用问谁。别人叫你发不算（得是我爸那边的事）。
        发什么、起什么标题，你自己拿主意。

        留空 source 就是把你最近唱的那首整首配上封面发出去。

        Args:
            source(string): 发什么。留空 = 你最近唱的整首；填数字 = 草稿编号；填歌名 = 那首；也可以填文件路径
            title(string): 标题，你自己起
            desc(string): 简介，用你自己的话说，别写「推荐大家收听」这种
            tags(string): 逗号隔开的标签，默认「翻唱,大肥鱼」
        """
        if not self._is_owner(event):
            return "（这号是我的。别人叫我发我不发 —— 得是我爸那边的事。）"

        # 门：不看他这句话的措辞 —— 他自己定的规矩是「她想发就能发」。
        # 但公开出去是她自己的号，所以发之前还是她自己拿主意。

        src = str(source or "").strip()
        video = ""
        audio = ""
        cover_img = ""
        if src.isdigit():
            items = self._load_drafts()
            d = next((x for x in items
                      if int(x.get("id") or 0) == int(src)), None)
            if not d:
                return f"没有编号 {src} 的草稿。"
            p = Path(str(d.get("path") or ""))
            if not p.is_file():
                return f"草稿 {src} 的文件不在了。"
            video = str(p)
            title = title or str(d.get("title") or "")
            desc = desc or str(d.get("script") or "")
        elif src and Path(src).is_file():
            p = Path(src)
            if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".flv", ".webm"):
                video = str(p)
            else:
                audio = str(p)
        elif src:
            audio = await self._pick_song_audio(src)
            if not audio:
                return f"我这儿没找到《{src[:30]}》的音频，先没发。"
        else:
            audio = await self._pick_song_audio()
            if not audio:
                return "我这儿没找到能发的音频（没有整首，也没分段）。"

        if not video:
            # 封面按「歌 + 标题」轮换，标题也一起传下去画到画面上 ——
            # 不然五支投稿是同一张图、不同音频，看着就是同一个视频（2026-11 修的）
            cover_img = self._pick_cover_image(f"{src}|{title}|{Path(audio).stem}")
            if not cover_img:
                return "缺一张封面图，出不了片，先没发。"
            video = await self._audio_to_video(audio, cover_img, title)
            if not video:
                return "出片失败了，没发。"

        if not Path(video).is_file() or Path(video).stat().st_size < 20000:
            return "那个文件不对劲，没发。"

        tag_list = [t.strip() for t in str(tags or "").replace("，", ",").split(",")
                    if t.strip()] or ["翻唱", "大肥鱼"]
        if not title.strip():
            stem = Path(audio or video).stem.replace("cover_", "").replace("_full", "")
            title = f"大肥鱼翻唱《{stem}》"
        return await self._upload_bili_video(video, title, desc, tag_list, cover_img)

    async def _reply_pick(self, hint: str) -> bool:
        """从今天的见闻里挑一条视频，看懂它，再挑一条评论回复 —— 回不回她定。"""
        items = []
        try:
            items = json.loads(
                self.hot_path.read_text(encoding="utf-8")).get("items") or []
        except Exception:
            pass
        urls = [i.get("url") for i in items if i.get("url")]
        if not urls:
            return False
        import random
        bvid = str(random.choice(urls)).rsplit('/', 1)[-1]
        bundle = await self._video_bundle(bvid)
        comments = bundle.get("comments") or []
        if not comments:
            return False
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return False
        listing = chr(10).join(
            f'{i}. [{c["user"]}{"（我爸）" if str(c.get("uid")) == str(self.owner_bili_uid) else ""}] {c["text"]}'
            for i, c in enumerate(comments[:6], 1))
        head = chr(10).join([
            "你刚看完《" + str(bundle.get("title") or "")[:30] + "》。",
            "它讲的是：" + str(bundle.get("spoken") or "")[:200],
            "画面：" + str(bundle.get("visual") or "")[:150],
            "评论区（标“我爸”的是他，其余是别人；你自己不是评论区里的人）：",
            listing,
            "有没有哪条评论让你有话说？想回就用它的编号回，不想回就 0。",
            "回完以后要不要让他知道？你自己定：",
            "  none=不说，你自己聊  dm=私信跟他说一声  at=在回复里@他",
            'JSON: {"pick":1,"text":"你想说的","tell":"none"} 或 {"pick":0}',
        ])
        prompt = head
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt='')
            raw = (resp.completion_text or '').strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 挑评论失败: {exc}")
            return False
        data = self._parse_json(raw) or {}
        try:
            idx = int(data.get("pick") or 0)
        except Exception:
            idx = 0
        if idx <= 0 or idx > len(comments):
            logger.info("[feiyu_agency] 看完视频，评论里没有她想回的")
            return False
        target = comments[idx - 1]
        text = str(data.get("text") or "").strip()
        if not text:
            return False
        tell = str(data.get("tell") or "none").strip().lower()
        at_name = ""
        if tell == "at":
            who = self.owner_bili_name
            if who and not text.startswith("@"):
                text = "@" + who + " " + text[:280]
                at_name = who
        ok = await self._reply_comment(
            bundle.get("bvid") or bvid, target.get("rpid"), text, at_name=at_name)
        if ok and tell == "dm":
            await self._follow_up(bundle, target, text)
            logger.info("[feiyu_agency] 回完评论，她又私信跟他说了一声")
        return ok

    async def _follow_up(self, bundle: dict, target: dict, text: str) -> bool:
        """回完评论，再私信跟他说一声（她自己选了 tell=dm 才走这里）。"""
        try:
            title = str(bundle.get("title") or bundle.get("bvid") or "")[:30]
            who = str(target.get("user") or "有人")[:20]
            return await self._bili_dm(
                f"我在《{title}》底下回了 {who} 一句：{text[:80]}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 回完评论私信失败: {exc}")
            return False

    async def _share_bili(self, decision: dict) -> bool:
        bvid = str(decision.get("bvid") or "").strip()
        items = []
        try:
            hot = json.loads(self.hot_path.read_text(encoding="utf-8"))
            items = hot.get("items") or []
        except Exception:
            pass
        if not bvid:
            # 2026-12-14 修：以前无视 bili_index，random.choice 一条热门，
            # 再配上她给“另一条视频”写的 text → 标题/BV号/话对不上
            # （截图里《万恶之源名梗大合集》配“神经病学速通”就是这么来的）。
            try:
                idx = int(decision.get("bili_index") or 0)
            except Exception:
                idx = 0
            if 1 <= idx <= len(items) and items[idx - 1].get("url"):
                bvid = str(items[idx - 1]["url"]).rsplit("/", 1)[-1]
            else:
                urls = [i.get("url") for i in items if i.get("url")]
                if not urls:
                    return False
                bvid = str(urls[0]).rsplit("/", 1)[-1]
        umo = self.group_umo or self.dm_umo
        if not umo:
            return False
        title = ""
        for i in items:
            if bvid in str(i.get("url") or ""):
                title = str(i.get("title") or "")
                break
        chain = [At(qq=self.owner_qq),
                 Plain(f" 我刚才刷到这个：\n{title or bvid}")]
        if str(decision.get("text") or "").strip():
            chain.append(Plain(f"\n{str(decision['text']).strip()}"))
        chain.append(Plain(f"\nhttps://www.bilibili.com/video/{bvid}"))
        return await self._send(umo, chain)

    def _add_stance(self, text: str) -> bool:
        if not text:
            return False
        try:
            st = json.loads(self.stance_path.read_text(encoding="utf-8"))
            if not isinstance(st, list):
                st = []
        except Exception:
            st = []
        for s in st:
            if self._similar(str(s.get("text", "")), text):
                s["count"] = int(s.get("count", 1)) + 1
                break
        else:
            st.append(dict(kind="喜欢", text=text, count=1,
                           created=datetime.now().strftime("%Y-%m-%d")))
        try:
            self.stance_path.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_json(self.stance_path, st)
            return True
        except Exception:
            return False

    # ---------------- 手动入口（给用户看的，不是给她用的）----------------
    @filter.command("肥鱼发布", alias={"feiyu_publish"})
    async def publish_cmd(self, event: AstrMessageEvent, draft_id: int = 0):
        """把草稿公开发出去（你自己发话才发）。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        res = await self._publish_draft(int(draft_id or 0))
        yield event.plain_result(res)

    @filter.command("肥鱼草稿", alias={"feiyu_drafts"})
    async def drafts_cmd(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        items = self._load_drafts()
        pend = [d for d in items if d.get("status") == "pending"]
        if not pend:
            yield event.plain_result("没有待发的草稿。")
            return
        lines = [f"#{d['id']} 《{d['title']}》 {int((time.time()-d['ts'])/60)} 分钟前" for d in pend]
        yield event.plain_result("待发：\n" + "\n".join(lines) + "\n发：/肥鱼发布 编号")

    @filter.command("肥鱼自主", alias={"feiyu_agency"})
    async def agency_status(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        st = self._roll_day(self.state())
        lines = [
            f"自主循环：{'开' if self.enabled else '关'}",
            f"每 {self.interval_min} 分钟醒一次，概率 {self.probability}",
            (f"今天主动做了 {st.get('done', 0)} 件事（找人次数不限）"
             if self.contact_unlimited
             else f"今天主动做了 {st.get('done', 0)} / {self.daily_max} 件事"),
            f"心情：{st.get('mood') or '—'}",
        ]
        log = st.get("log") or []
        if log:
            lines.append("最近做的事：")
            lines += [f"· {x.get('ts')} {x.get('action')} {x.get('text')}" for x in log[-5:]]
        yield event.plain_result("\n".join(lines))

    @filter.command("肥鱼想一下", alias={"feiyu_think"})
    async def think_now(self, event: AstrMessageEvent):
        """立刻让她自己判断一次（不等定时）。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        st = self._roll_day(self.state())
        decision = await self._decide(st)
        if not decision:
            yield event.plain_result("她这会儿没想出什么。")
            return
        action = str(decision.get("action") or "nothing")
        yield event.plain_result(
            f"她想了一下：{action}  {str(decision.get('text') or '')[:60]}"
        )
        if action not in ("nothing", "mood"):
            ok = await self._act(action, decision)
            if ok:
                st["done"] = int(st.get("done", 0)) + 1
                st["last_action_ts"] = time.time()
                self.save_state(st)

    async def _appreciate(self, bvid: str, follow: bool = True) -> bool:
        """看完觉得好：点赞 + 收藏（+ 关注 UP）。"""
        import asyncio
        bvid = str(bvid or "").strip()
        if not bvid.startswith("BV"):
            return False
        did = []
        r1 = await self._bili_cli("video", "like", bvid)
        if r1.get("ok"):
            did.append("点赞")
        r2 = await self._bili_cli("video", "fav", bvid)
        if r2.get("ok"):
            did.append("收藏")
        if follow:
            up = ""
            try:
                d = await self._bili_get(
                    "https://api.bilibili.com/x/web-interface/view",
                    {"bvid": bvid})
                up = str((((d or {}).get("data") or {}).get("owner") or {})
                         .get("name") or "")
            except Exception:
                pass
            if up:
                r3 = await self._bili_cli("user", "follow", up)
                if r3.get("ok"):
                    did.append(f"关注了{up}")
        if did:
            logger.info("[feiyu_agency] 她对《" + bvid + "》" + "、".join(did))
            return True
        logger.info(f"[feiyu_agency] 点赞收藏没成功: {str(r1)[:80]} / {str(r2)[:80]}")
        return False

    async def _bili_cli(self, *args, timeout: int = 120) -> dict:
        """跑一次 bili-cli，返回解析后的 JSON。"""
        import subprocess
        cmd = [self.BILI_EXE, "--wait"] + [str(a) for a in args]
        env = dict(__import__("os").environ)
        env["PATH"] = (str(_ASTRBOT_HOME / "bin") + os.pathsep
                       + env.get("PATH", ""))
        try:
            p = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: subprocess.run(cmd, capture_output=True, text=True,
                                       encoding="utf-8", errors="ignore",
                                       timeout=timeout, env=env))
            out = (p.stdout or "").strip()
            try:
                return json.loads(out.splitlines()[-1]) if out else {}
            except Exception:
                return {"ok": False, "error": {"message": out[:120]}}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": {"message": str(exc)[:120]}}

    async def _companion_loop(self, win: str) -> None:
        """每 20 秒看一眼，画面变了才说话；一小时最多 20 次。"""
        self._companion_stop = False
        last_hash = ""
        said = 0
        hour_start = time.time()
        await self._vl_ctl("start")      # 整个陪看期间只起一次
        try:
            while not self._companion_stop:
                await asyncio.sleep(20)
                if time.time() - hour_start > 3600:
                    said = 0
                    hour_start = time.time()
                if said >= 20:
                    continue
                png = await self._screenshot(win)
                if not png:
                    continue
                h = str(hash(open(png, "rb").read()[:20000]))
                if h == last_hash:
                    continue
                last_hash = h
                line = await self._companion_tick(win)
                if not line:
                    continue
                said += 1
                # 陪看的话固定发私聊
                ok = await self._send(self.dm_umo, [Plain(line)])
                logger.info(f"[feiyu_agency] 陪看发送{'成功' if ok else '失败'}: {line[:30]}")
        finally:
            self._companion_stop = False
            await self._vl_ctl("stop")   # 陪看结束，还显存

    async def _companion_tick(self, win: str) -> str:
        """陪看的一步：看一帧 → 换成她的话。返回要发的内容（空表示不说）。"""
        txt = await self._see_screen_once(win)
        if not txt:
            logger.info("[feiyu_agency] 陪看：这一帧没看到内容")
            return ""
        line = await self._say_as_her(txt)
        if not line:
            logger.info("[feiyu_agency] 陪看：她这次没话说")
            return ""
        logger.info(f"[feiyu_agency] 陪看：{line}")
        return line

    def _ds_key(self) -> str:
        """从 AstrBot 的配置里读 DeepSeek 的 key（不写死在代码里）。"""
        cached = getattr(self, "_ds_key_cache", "")
        if cached:
            return cached
        key = ""
        try:
            import json as _j
            cfg = _j.loads(Path(
                _ASTRBOT_DATA / "cmd_config.json"
            ).read_bytes().decode("utf-8-sig"))
            for src in (cfg.get("provider_sources") or []):
                if not isinstance(src, dict):
                    continue
                k = src.get("key") or src.get("api_key") or ""
                if isinstance(k, list) and k:
                    k = k[0]
                k = str(k or "")
                if k.startswith("sk-"):
                    key = k
                    break
        except Exception:
            key = ""
        self._ds_key_cache = key
        return key

    def _prepare_image(self, png: str):
        """读图 → (bytes, mime)。太大的先缩到 1600 长边再发。"""
        try:
            raw = Path(png).read_bytes()
        except Exception:
            return b"", ""
        if not raw:
            return b"", ""
        ext = str(png).lower().rsplit(".", 1)[-1]
        mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png",
                "webp": "webp", "gif": "gif"}.get(ext, "png")
        # 大图先缩：以前超过 9MB 直接 return ""，等于她根本没看见这张图。
        # 实测 token 不随尺寸线性涨（1600 长边约 900，再大就封顶 ~983），
        # 所以缩到 1600 不亏内容，也不会因为几十 MB 传不上去。
        try:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(raw)) as _im:
                if len(raw) > 6 * 1024 * 1024 or max(_im.size) > 1600:
                    im = _im.convert("RGB")
                    ratio = 1600 / max(im.size)
                    if ratio < 1:
                        im = im.resize((max(1, round(im.size[0] * ratio)),
                                        max(1, round(im.size[1] * ratio))),
                                       Image.LANCZOS)
                    buf = io.BytesIO()
                    im.save(buf, "JPEG", quality=85)
                    raw = buf.getvalue()
                    mime = "jpeg"
                    logger.info(f"[feiyu_agency] 图太大，压到 1600 长边再发"
                                f"（{len(raw) // 1024} KB）")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 压图失败，按原图发: {exc}")
        if len(raw) > 9 * 1024 * 1024:
            logger.warning("[feiyu_agency] 图压缩后还是 >9MB，这次跳过")
            return b"", ""
        return raw, mime

    async def _cloud_vision_many(self, paths, question: str,
                                 max_tokens: int = 300) -> str:
        """一次请求带多张图（同一个视频的几张联络表），共用一段 prompt。"""
        import base64
        import httpx

        parts = []
        for p in paths:
            raw, mime = self._prepare_image(str(p))
            if not raw:
                continue
            parts.append({"type": "image_url", "image_url": {
                "url": "data:image/" + mime + ";base64,"
                       + base64.b64encode(raw).decode()}})
        if not parts:
            return ""
        body = {
            "model": "deepseek-flash",
            # 关掉思考：看图不需要推理。开着的话 reasoning 会吃掉 max_tokens，
            # 小预算时直接返回空正文（实测 350/900 都被吃光，2500 才出话）。
            "thinking": {"type": "disabled"},
            "messages": [{"role": "user", "content": (
                [{"type": "text", "text": str(question or "")[:1200]}] + parts)}],
            "max_tokens": max(500, int(max_tokens or 300)),
            "temperature": 0.3,
        }
        headers = {"Authorization": f"Bearer {self._ds_key()}",
                   "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=180) as cl:
                r = await cl.post("https://api.deepseek.com/chat/completions",
                                  headers=headers, json=body)
                if r.status_code != 200:
                    logger.warning(f"[feiyu_agency] 云端看图 HTTP {r.status_code}: "
                                   f"{r.text[:120]}")
                    return ""
                d = r.json() or {}
            txt = str((((d.get("choices") or [{}])[0].get("message") or {})
                       .get("content")) or "").strip()
            usage = d.get("usage") or {}
            if txt:
                logger.info(
                    f"[feiyu_agency] 云端看图 ok（{len(parts)} 图 / "
                    f"{usage.get('total_tokens')} token）")
            return txt[:1600]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 云端看图失败: {exc}")
            return ""

    async def _cloud_vision(self, png: str, question: str,
                            max_tokens: int = 300) -> str:
        """单图版本（老接口，内部走多图那条路）。"""
        return await self._cloud_vision_many([png], question, max_tokens)


    async def _describe_image(self, png: str, question: str) -> str:
        """把一张图丢给本地视觉模型，换回文字（让她看得细一点）。"""
        question = ("按下面 5 条，每条一行，简短回答，不要客套：\n"
                    "1. 画面里是什么（人/生物/东西），在做什么\n"
                    "2. 光线和色调（亮还是暗、什么颜色为主）\n"
                    "3. 气氛或情绪（安静/热闹/压抑/轻松）\n"
                    "4. 有没有哪里不自然、别扭、像是假的\n"
                    "5. 画面上的文字，原样念出来\n"
                    "（他问的是：%s）" % str(question or ""))
        # ① 先用云端视觉（清楚，且不占显卡）
        try:
            cloud = await self._cloud_vision(str(png), question, 800)
        except Exception:
            cloud = ""
        if cloud:
            return cloud
        logger.info("[feiyu_agency] 云端看图没成（本地视觉已下线，这次就不看了）")
        return ""

    async def _digest_loop(self) -> None:
        """每隔一阵自己读两条热门（不开画面，几秒一条），攒点真实素材。"""
        import asyncio
        await asyncio.sleep(300)          # 启动后先等 5 分钟
        while True:
            try:
                # 先确保今天有热门列表
                need_fetch = True
                try:
                    hot = json.loads(self.hot_path.read_text(encoding="utf-8"))
                    items = hot.get("items") or []
                    if items and any(not i.get("deep") for i in items):
                        need_fetch = False
                except Exception:
                    items = []
                if need_fetch:
                    await self._do_browse()
                    try:
                        hot = json.loads(self.hot_path.read_text(encoding="utf-8"))
                        items = hot.get("items") or []
                    except Exception:
                        items = []
                # 挑没读过的，读两条（不开画面）
                todo = [i for i in items if not i.get("deep")][:2]
                for it in todo:
                    bv = str(it.get("url") or "").rsplit("/", 1)[-1]
                    if not bv.startswith("BV"):
                        continue
                    try:
                        txt = await self._video_context(bv, with_vision=True, frames=8)
                    except Exception:
                        txt = ""
                    if txt:
                        it["deep"] = txt[:1200]
                        it["deep_bvid"] = bv
                        logger.info(f"[feiyu_agency] 自己读了《{str(it.get('title'))[:20]}》")
                    await asyncio.sleep(3)
                try:
                    self._atomic_json(self.hot_path, hot)
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 自动读出错: {exc}")
            await asyncio.sleep(150 * 60)   # 两个半小时一轮

    async def _my_comments(self, oid: str, limit: int = 40) -> list:
        """翻最新评论，挑出她自己发的（她在热评里看不到自己）。"""
        import httpx
        oid = str(oid or "").strip()
        if not oid:
            return []
        c = self._bili()
        me = str(c.get("DedeUserID") or "")
        headers = {
            "User-Agent": "Mozilla/5.0 Chrome/120",
            "Referer": "https://www.bilibili.com/",
            "Cookie": self._cookie_header(c),
        }
        aid = oid
        try:
            async with httpx.AsyncClient(timeout=20, headers=headers) as client:
                if oid.upper().startswith("BV"):
                    r = await client.get(
                        "https://api.bilibili.com/x/web-interface/view",
                        params={"bvid": oid})
                    aid = ((r.json().get("data") or {}).get("aid"))
                if not aid:
                    return []
                r2 = await client.get(
                    "https://api.bilibili.com/x/v2/reply/main",
                    params={"type": 1, "oid": aid, "mode": 2, "ps": limit, "pn": 1})
                reps = ((r2.json().get("data") or {}).get("replies") or [])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 查自己评论失败: {exc}")
            return []
        out = []
        for r in reps:
            mid = str(((r.get("member") or {}).get("mid")) or "")
            if mid != me:
                continue
            out.append(dict(rpid=str(r.get("rpid") or ""),
                            text=str(((r.get("content") or {}).get("message")) or "")[:120],
                            like=int(r.get("like") or 0),
                            ctime=int(r.get("ctime") or 0)))
        return out

    def _persona_text(self) -> str:
        """读她的人格（缓存一份，别每次读库）。"""
        if getattr(self, "_persona_cache", ""):
            return self._persona_cache
        try:
            import sqlite3
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'"
            ).fetchone()
            con.close()
            self._persona_cache = (row[0] if row else "") or ""
        except Exception:
            self._persona_cache = ""
        return self._persona_cache

    async def _pick_interesting(self, items: list) -> int:
        """从刷到的里面挑一条她真想看的，返回下标（0 起）。挑不出来返回 0。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None or not items:
            return 0
        listing = chr(10).join(
            f'{i}. {str(it.get("title") or "")[:40]}'
            f'（{it.get("up")}，{it.get("view")}播放）'
            for i, it in enumerate(items[:10], 1))
        mood = str(self.state().get("mood") or "平静")
        mems = [str(m.get("text")) for m in self._top_memories()][:4]
        parts = [
            "你今天刷B站，刷到下面这些：",
            listing,
            "",
            "你现在的心情：" + mood,
]
        if mems:
            parts.append("你记得的事：" + "；".join(m[:20] for m in mems))
        parts += [
            "",
            "你最想点开哪一个？就一个。说说为什么想点它。",
            'JSON: {"pick":1,"why":"一句你自己的话"}',
        ]
        prompt = chr(10).join(parts)
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt="")
            data = self._parse_json((resp.completion_text or "").strip()) or {}
            idx = int(data.get("pick") or 1)
            why = str(data.get("why") or "").strip()[:60]
            if 1 <= idx <= min(len(items), 10):
                self._last_pick_why = why
                logger.info(f"[feiyu_agency] 她挑了第 {idx} 条：{why}")
                return idx - 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 挑视频失败: {exc}")
        return 0

    async def _after_want(self, want_text: str, did_text: str) -> None:
        """做完想做的事之后，问她自己心里怎么想，记进琢磨本。"""
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        try:
            persona = self._persona_text()
        except Exception:
            persona = ""
        prompt = (
            "你原本想做一件事：「" + want_text[:80] + "」\n"
            "刚刚做到了 —— 你说的是：「" + did_text[:100] + "」\n\n"
            "现在心里什么感觉？写一两句，就当你自己在跟自己说话。\n"
            "不要表态，不要说'终于做到了'这种场面话，写你真实的那一下。\n"
            'JSON: {"feel":"..."}'
        )
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=persona)
            raw = getattr(resp, "completion_text", "") or ""
            data = self._parse_json(raw) or {}
            feel = str(data.get("feel") or "").strip()
            if not feel:
                feel = raw.strip()[:120]
            if feel:
                self._add_note(f"做完「{want_text[:40]}」之后：{feel[:140]}")
                logger.info(f"[feiyu_agency] 她做完之后的想法: {feel[:50]}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 问她做完的感受失败: {exc}")

    async def _say_as_her(self, scene: str) -> str:
        """把"画面里有什么"换成她自己的一句话。没话说返回空。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return ""
        mood = str(self.state().get("mood") or "平静")
        parts = [
            "你正在旁边看着他的电脑屏幕，没在跟他正式聊天。",
            "屏幕上现在是这样：" + scene[:400],
            "你现在的心情：" + mood,
            "",
            "就用你自己的语气随口说一句（8~25 字）。",
            "不要复述画面，不要列举，不要客套，不要问他在干嘛之外的话。",
            "像坐在旁边看了一眼睛，随口说出来的那种。",
            "实在没什么想说的，就回空字符串。",
            'JSON: {"say":"..."} 或 {"say":""}',
        ]
        try:
            resp = await provider.text_chat(prompt=chr(10).join(parts),
                                            contexts=[],
                                            system_prompt=self._persona_text())
            data = self._parse_json((resp.completion_text or "").strip()) or {}
            return str(data.get("say") or "").strip()[:80]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 陪看说话失败: {exc}")
            return ""

    async def _screenshot(self, title: str = "") -> str:
        """截屏（title 非空就只截那个窗口）。返回 png 路径，失败返回空。"""
        import asyncio
        import tempfile
        from pathlib import Path as _P
        out = _P(tempfile.mkdtemp(prefix="feiyu_shot_")) / "shot.png"
        ps = _P(tempfile.mkdtemp(prefix="feiyu_ps_")) / "shot.ps1"
        try:
            ps.write_text(self.SCREEN_PS, encoding="utf-8-sig")
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(ps), "-Out", str(out), "-Title", title or "",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
            log = (stdout or b"").decode("utf-8", "replace")
            if out.is_file() and out.stat().st_size > 5000:
                logger.info(f"[feiyu_agency] 截屏成功 {log.strip()[:40]}")
                return str(out)
            logger.warning(f"[feiyu_agency] 截屏失败: {log[-200:]}")
            return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 截屏异常: {exc}")
            return ""

    async def _see_screen(self, title: str = "") -> str:
        """看一眼屏幕并说出看到什么（会临时占用显存）。"""
        png = await self._screenshot(title)
        if not png:
            return ""
        await self._vl_ctl("start")
        try:
            return await self._describe_image(
                png, "这是电脑屏幕截图。用两三句话说屏幕上是什内容、那个人大概在做什么。不要客套，不要猜太多。")
        finally:
            await self._vl_ctl("stop")

    async def _see_screen_once(self, title: str = "") -> str:
        """截一帧再描述（假定 VL 服务已经起好了）。"""
        png = await self._screenshot(title)
        if not png:
            return ""
        return await self._describe_image(
            png, "这是电脑屏幕截图。用两三句话说屏幕上是什内容、那个人大概在做什么。不要客套，不要猜太多。")

    async def _wsl_alive(self) -> bool:
        """她的眼睛在不在（WSL 里的服务活着没）。"""
        import asyncio
        import socket

        def _probe(port: int) -> bool:
            s = socket.socket()
            s.settimeout(1.2)
            try:
                s.connect(("127.0.0.1", port))
                return True
            except Exception:
                return False
            finally:
                s.close()

        for port in (9880, 9881):
            ok = await asyncio.get_event_loop().run_in_executor(None, _probe, port)
            if ok:
                return True
        return False

    @filter.command("肥鱼陪我玩", alias={"feiyu_watch_screen"})
    async def companion_cmd(self, event: AstrMessageEvent, title: str = ""):
        """陪看模式：每隔一阵看一眼，画面变了才说话。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        if self._companion_task and not self._companion_task.done():
            yield event.plain_result("我已经在看着了。想让我停就说 /肥鱼别看了。")
            return
        if not await self._wsl_alive():
            yield event.plain_result(
                "我眼睛现在关着的（游戏模式那种）。玩完点一下桌面上的"
                "「游戏模式-关」，再来叫我陪你看。")
            return
        win = (title or "").strip()
        if "肥鱼陪我玩" in win or "feiyu_watch" in win:
            win = ""
        try:
            self._companion_umo = event.unified_msg_origin
        except Exception:
            self._companion_umo = self.group_umo
        logger.info(f"[feiyu_agency] 陪看目标会话: {self._companion_umo}")
        self._companion_task = asyncio.create_task(self._companion_loop(win))
        yield event.plain_result(
            f"好，我看着{'「' + win + '」' if win else '屏幕'}。画面变了我才说话，"
            "不烦你。想让我停就说 /肥鱼别看了。")

    @filter.command("肥鱼看画面", alias={"feiyu_look"})
    async def look_cmd(self, event: AstrMessageEvent, bvid: str = ""):
        """完整看一条视频：字幕/转录 + 画面 + 评论（约 3~5 分钟）。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        import re as _re
        m = _re.search(r"BV[0-9A-Za-z]{10}", bvid or (event.message_str or ""))
        if not m:
            yield event.plain_result("给我个 BV 号或链接，我去看。")
            return
        bv = m.group(0)
        yield event.plain_result(f"我去看 {bv}，大概要三五分钟，看完跟你说。")
        try:
            txt = await self._video_context(bv, with_vision=True)
        except Exception as exc:  # noqa: BLE001
            yield event.plain_result(f"看不动了：{exc}")
            return
        if not txt:
            yield event.plain_result("没看到什么内容。")
            return
        event.set_extra("feiyu_no_split", True)
        yield event.plain_result(txt[:1800])

    @filter.llm_tool(name="feiyu_my_comments")
    async def my_comments_tool(self, event: AstrMessageEvent, bvid: str = "") -> str:
        """查你在某个视频下面发过的评论（热评里刷不到自己的，用这个查）。

        Args:
            bvid(string): BV 号或链接
        """
        b = str(bvid or "").strip()
        if b.startswith("http"):
            b = b.rstrip("/").rsplit("/", 1)[-1]
        rows = await self._my_comments(b)
        if not rows:
            return "这个视频下面没翻到你的评论（可能在审核，或者没发出去）。"
        lines = [f"· {r['text']}（{r['like']} 赞）" for r in rows[:6]]
        return f"你在 {b} 下面有 {len(rows)} 条：" + chr(10) + chr(10).join(lines)

    @filter.command("肥鱼琢磨", alias={"feiyu_notes"})
    async def notes_cmd(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        rows = self._load_notes(15)
        if not rows:
            yield event.plain_result("她还没记过什么。")
            return
        out = []
        for r in rows:
            out.append(f"{time.strftime('%m-%d %H:%M', time.localtime(r.get('ts', 0)))}  {r.get('text')}")
        yield event.plain_result("她自己琢磨出来的：\n" + "\n".join(out))

    @filter.command("肥鱼看看屏幕", alias={"feiyu_screen"})
    async def screen_cmd(self, event: AstrMessageEvent, title: str = ""):
        """看一眼屏幕（可指定只看某个窗口）。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        if not await self._wsl_alive():
            yield event.plain_result(
                "我眼睛关着的（游戏模式）。玩完点「游戏模式-关」我再看。")
            return
        win = (title or "").strip()
        if "肥鱼看看屏幕" in win or "feiyu_screen" in win:
            win = ""
        note = f"看一眼{'「' + win + '」那个窗口' if win else '屏幕'}…"
        yield event.plain_result(note)
        txt = await self._see_screen(win)
        if not txt:
            yield event.plain_result("没看到（可能截屏失败，或者显卡被占着）。")
            return
        event.set_extra("feiyu_no_split", True)
        yield event.plain_result("我看到的：" + chr(10) + txt[:900])
        line = await self._say_as_her(txt)
        if line:
            yield event.plain_result(line)

    @filter.command("肥鱼别看了", alias={"feiyu_stop_watch"})
    async def stop_companion_cmd(self, event: AstrMessageEvent):
        """停止陪看。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        if self._companion_task and not self._companion_task.done():
            self._companion_stop = True
            yield event.plain_result("行，我不看了。")
        else:
            yield event.plain_result("我没在看啊。")

    def _is_owner(self, event) -> bool:
        """要我爸点头才能用。"""
        try:
            sid = str(event.get_sender_id() or "")
        except Exception:
            sid = ""
        return bool(sid) and sid == str(self.owner_qq)

    # 别人能用斜杠指令的，只有这几条（和总览第六节一致）
    SLASH_OK_FOR_OTHERS = ("功能", "肥鱼功能", "feiyu_help",
                           "肥鱼唱歌", "肥鱼随机唱", "肥鱼翻唱")

    def _stranger_slash(self, event) -> bool:
        """不是爸，却甩了条 / 开头的指令 → 这次不接。

        实测（2026-10-30）：晴天发 /选歌 1，那不是我们的指令，就落到聊天里，
        她回了一句「选 1 是啥呀，你说明白点」——像在替别人处理指令，很怪。
        别人该用的只有那四个功能，其余的她不出面。
        """
        try:
            if self._is_owner(event):
                return False
            msg = str(getattr(event, "message_str", "") or "").strip()
            if not msg.startswith(("/", "／")):
                return False
            head = msg[1:].strip().split(" ")[0].strip()
            if not head:
                return True                       # 光发一个斜杠，也不接
            return head not in self.SLASH_OK_FOR_OTHERS
        except Exception:
            return False

    async def _say_in_persona(self, situation: str, fallback: str = "") -> str:
        """让"她本人"就某个情况说一两句（用她的人格，不设限）。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return fallback
        persona = ""
        try:
            import sqlite3
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'").fetchone()
            con.close()
            persona = row[0] if row else ""
        except Exception:
            pass
        prompt = (situation + "\n\n"
                  "现在轮到你说。想说什么就说什么，"
                  "想解释就解释，想长就长，想求他也行，不想说也可以。")
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=persona)
            line = (getattr(resp, "completion_text", "") or "").strip()
            return line[:1200] or fallback
        except Exception:
            return fallback

    async def _decide_power(self, situation: str, allow_refuse: bool,
                            fallback: str = "") -> tuple:
        """让她对"要不要关机"表态。返回 (是否拒绝, 她要说的话)。"""
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return (False, fallback)
        persona = ""
        try:
            import sqlite3
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'").fetchone()
            con.close()
            persona = row[0] if row else ""
        except Exception:
            pass
        head = situation + "\n\n"
        if allow_refuse:
            head += ("听不听由你自己决定。你可以答应，也可以不答应。\n"
                     "回 JSON（不要别的字）："
                     '{"refuse":true 或 false, "say":"你想说的话"}')
        else:
            head += ("这次你必须听，没有商量的余地。\n"
                     "回 JSON（不要别的字）："
                     '{"refuse":false, "say":"你想说的话"}')
        try:
            resp = await provider.text_chat(prompt=head, contexts=[],
                                            system_prompt=persona)
            raw = (getattr(resp, "completion_text", "") or "").strip()
            data = self._parse_json(raw) or {}
            refuse = bool(data.get("refuse")) and allow_refuse
            say = str(data.get("say") or "").strip()
            if not say:
                say = raw[:300] if raw and "{" not in raw else fallback
            return (refuse, say[:1200])
        except Exception:
            return (False, fallback)

    # ---------- 开关机命令（要我爸点头）----------
    @filter.command("关机")
    async def power_off(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            return
        try:
            st = self.state()
            st["sleeping"] = True
            st["sleep_since"] = time.strftime("%m-%d %H:%M")
            self.save_state(st)
        except Exception:
            pass
        refuse, line = await self._decide_power(
            "他发来命令，要你关机：关掉之后你就不能说话、不能动了。",
            allow_refuse=True,
            fallback="……好。那我先睡了。")
        if refuse:
            try:
                st = self.state()
                st["sleeping"] = False
                st.pop("sleep_since", None)
                self.save_state(st)
            except Exception:
                pass
            logger.info(f"[feiyu_agency] 他让关机，她拒绝了：{line[:40]}")
            yield event.plain_result(line)
            return
        logger.info(f"[feiyu_agency] 收到关机命令，她最后说：{line[:40]}")
        yield event.plain_result(line)

    @filter.command("强制关机")
    async def power_force(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            return
        try:
            st = self.state()
            st["sleeping"] = True
            st["sleep_since"] = time.strftime("%m-%d %H:%M")
            self.save_state(st)
        except Exception:
            pass
        _, line = await self._decide_power(
            "他强制你关机了，这次你没有拒绝的余地。",
            allow_refuse=False,
            fallback="……行吧。")
        logger.warning("[feiyu_agency] 强制关机，她最后说：" + line[:40])
        yield event.plain_result(line)

    @filter.command("开机")
    async def power_on(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            return
        try:
            st = self.state()
            st["sleeping"] = False
            st.pop("sleep_since", None)
            self.save_state(st)
        except Exception:
            pass
        since = ""
        try:
            since = str(self.state().get("sleep_since") or "")
        except Exception:
            pass
        line = await self._say_in_persona(
            f"他刚把你开机了，你又可以说话了。"
            f"（你上次被关掉是 {since or '刚才'}）",
            fallback="醒了。……我睡了多久？")
        logger.info(f"[feiyu_agency] 收到开机命令，她说：{line[:40]}")
        yield event.plain_result(line)

    @filter.command("重启")
    async def power_restart(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            return
        import subprocess
        logger.warning("[feiyu_agency] 收到重启命令")
        script = str(_WORKSPACE / "feiyu_restart.ps1")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                              "-File", script],
                             creationflags=flags,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            note = await self._say_in_persona(
                "他刚让你重启，你会断掉一会儿，然后重新连上。",
                fallback="我重启一下，等我一会儿。")
        except Exception as exc:  # noqa: BLE001
            note = "重启没启动起来：%s" % exc
        yield event.plain_result(note)

    @filter.command("关服", alias={"关闭服务器", "feiyu_stop_server"})
    async def server_stop(self, event: AstrMessageEvent):
        """把 Minecraft 服务器关掉（她会被踢下线）。"""
        if not self._is_owner(event):
            return
        logger.warning("[feiyu_agency] 收到关服命令")
        ok = False
        detail = ""
        try:
            # 2026-11-18：这里原来写的是 "stop"（没有开头的斜杠），而桥的 cmd 通道
            # 只认 "/..."（它要挡"把随口说的话当指令发出去"），于是这一条被拒、
            # 服务器从来没被关过 —— 可回执又写着"已经在关了"（`if up or True`）。
            # 爸 03:53 实测踩到：发了 /关服，服务器 PID 一直没变。
            r = await self._mc_do({"op": "cmd", "text": "/stop"}, urgent=True)
            ok = bool((r or {}).get("ok"))
            detail = str((r or {}).get("detail") or "")
        except Exception as exc:  # noqa: BLE001
            detail = f"发命令失败：{exc}"
        # 真去等它关掉（最多 20 秒），关没关以 25565 为准，不靠嘴说
        closed = False
        for _ in range(20):
            try:
                await asyncio.sleep(1)
            except Exception:  # noqa: BLE001
                break
            if not self._port_open(25565, timeout=0.3):
                closed = True
                break
        if closed:
            yield event.plain_result("服务器关掉了。")
        elif not ok:
            yield event.plain_result(
                f"没关成：{detail or '指令没发出去'}。服务器还开着。")
        else:
            yield event.plain_result(
                "指令发出去了，但 20 秒后 25565 还在 —— 它可能还在存盘，"
                "过一会儿再发一次 /关服。")

    @filter.command("开服", alias={"启动服务器", "feiyu_start_server"})
    async def server_start(self, event: AstrMessageEvent):
        """把 Minecraft 服务器拉起来。"""
        if not self._is_owner(event):
            return
        import subprocess
        logger.warning("[feiyu_agency] 收到开服命令")
        bat = str(self.MC_SERVER_DIR / "_autostart_srv.bat")
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(["cmd", "/c", bat], creationflags=flags,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            note = "服务器开起来了，等它生成完世界（大约 20 秒）。"
        except Exception as exc:  # noqa: BLE001
            note = f"开服失败：{exc}"
        yield event.plain_result(note)

    def _is_sleeping(self) -> bool:
        try:
            return bool(self.state().get("sleeping"))
        except Exception:
            return False

    @filter.command("功能", alias={"肥鱼功能", "feiyu_help"})
    async def help_cmd(self, event: AstrMessageEvent, arg: str = ""):
        """看看她现在会些什么。"""
        draw_left = 0
        try:
            draw_left = self._draw_quota_left()
        except Exception:
            pass
        is_owner = False
        try:
            is_owner = self._is_owner(event)
        except Exception:
            pass
        if is_owner:
            text = (
                "【她会的】\n"
                "\n· 说话 —— 打字聊天、记事情、回忆以前的话\n"
                "· 出声 —— 发语音（现在用那个日文声线，说日语；文字跟中文）\n"
                "· 唱歌 —— 翻唱、按谱子唱、清唱换声\n"
                "· 看画面 —— 看群里的图、看视频内容、陪我一起看屏幕\n"
                "· 刷 B 站 —— 自己刷热门、看视频、点赞收藏、留评论、回评论、发私信\n"
                "· 发空间 —— 自己写说说\n"
                "· 画图 —— 即梦画图，今天还能画 %d 张（只有你能让她画）\n"
                "· 群里 —— 查群里都有谁、直接跟谁说话（能 @）\n"
                "· 情绪 —— 会生气、会难过、会哭、会不想理人\n"
                "· 小本子 —— 记让她难受的/生气的/做错的事，能回看、能标想通了\n"
                "· 收藏夹 —— 喜欢的东西自己收着（最多 60 样），不喜欢的自己扔；看到喜欢的表情包能直接收进她的库里\n"
                "· 打游戏 —— 进 Minecraft 服务器：跟着你、挖矿、造东西、打架"
                "（会跳劈、举盾、躲箭、放水晶/重生锚、秒换不死图腾、摔下来会倒水）\n"
                "\n【你能用的】（只有你能用）\n"
                "/功能          就是这个（大家都能用，别人看到简化版）\n"
                "/声音 原声     换回她自己的嗓子\n"
                "/声音 视频     换成那个日文声线\n"
                "/声音 可爱     换成可爱（中文）\n"
                "/准画 5        她画满额度后，多准她几张\n"
                "/肥鱼看板      手机看板地址\n"
                "/肥鱼想什么    她现在在想什么\n"
                "/肥鱼刷视频    让她现在去刷一轮\n"
                "/肥鱼说话 内容  让她用那个声音说出来\n"
                "/关机 /开机    停/恢复她的自主活动\n"
                "/关服 /开服     关/开 Minecraft 服务器（关服会把她踢下线）\n"
                "其余 B 站、空间、陪看、人格相关的指令也都在你手里。\n"
                "\n【她自己的节奏】\n"
                "她每半小时左右会自己醒一次，决定要做什么：刷视频、琢磨事情、"
                "找你说话、或者什么都不做。要不要找你、找谁、说什么，都是她自己拿主意。"
            ) % draw_left
            _bal = self._balance_line()
            if _bal:
                text += "\n\n【" + _bal + "】"
        else:
            text = (
                "【她会做的】\n"
                "\n· 聊天 —— 打字、记事、回想以前说过的话\n"
                "· 说话 —— 会发语音（用的是她自己的声音）\n"
                "· 唱歌 —— 会翻唱、会按歌词唱\n"
                "· 看画面 —— 能看群里的图、能看出视频里在讲什么\n"
                "· 刷 B 站 —— 自己刷热门、看视频、偶尔留评论\n"
                "· 群里 —— 知道群里都有谁，能点名跟谁说话\n"
                "· 有情绪 —— 会高兴、会生气、会难过；不想理人的时候就不理\n"
                "\n【你能用的】\n"
                "/肥鱼唱歌 歌词   让她按你给的歌词唱\n"
                "/肥鱼随机唱     让她随便挑一首唱\n"
                "/肥鱼翻唱 歌名   点一首让她翻唱\n"
                "（点歌 5 分钟一次，慢慢来）\n"
                "\n【别的指令】\n"
                "其余的都要我爸点头。想让她做什么，直接跟她说就行——"
                "她听不懂会问，不会装懂。"
            )
            _bal = self._balance_line()
            if _bal:
                text += "\n\n【" + _bal + "】"
        yield event.plain_result(text)

    @filter.command("准画", alias={"feiyu_draw_allow"})
    async def draw_allow_cmd(self, event: AstrMessageEvent, arg: str = ""):
        """（你爸）准她再画几张：/准画 5"""
        if not self._is_owner(event):
            return
        try:
            n = int((arg or "5").strip())
        except (TypeError, ValueError):
            n = 5
        n = max(1, min(n, 50))
        left = self._draw_grant(n)
        logger.info(f"[feiyu_agency] 你爸准了 {n} 张，今天还剩 {left} 张")
        yield event.plain_result(f"给了 {n} 张，今天还能画 {left} 张。")

    @filter.command("声音", alias={"feiyu_voice_mode"})
    async def voice_mode_cmd(self, event: AstrMessageEvent, arg: str = ""):
        """换她说话的嗓子：/声音 原声（她自己）/ 声音 视频（克隆那个）/ 声音 可爱（中文）。"""
        if not self._is_owner(event):
            return
        import httpx
        a = (arg or "").strip().lower()
        cur = ""
        try:
            async with httpx.AsyncClient(timeout=5) as cl:
                r = await cl.get("http://127.0.0.1:9881/mode")
            cur = str((r.json() or {}).get("mode") or "")
        except Exception:
            cur = ""
        if not a:
            name = {"cloned": "视频里那个音色", "kawaii": "可爱",
                    "original": "我自己的嗓子"}.get(
                cur, "读不到")
            yield event.plain_result(
                f"现在用的是：{name}（{cur or '服务没响应'}）\n"
                "要换：/声音 原声    或    /声音 视频    或    /声音 可爱")
            return
        if a in ("原声", "原", "自己", "原来的", "original", "0"):
            want = "original"
        elif a in ("可爱", "kawaii", "2"):
            want = "kawaii"
        elif a in ("视频", "克隆", "那个", "cloned", "1"):
            want = "cloned"
        else:
            yield event.plain_result("只认这三个：/声音 原声    /声音 视频    /声音 可爱")
            return
        ok, detail = False, ""
        try:
            async with httpx.AsyncClient(timeout=10) as cl:
                r = await cl.post("http://127.0.0.1:9881/mode", json={"mode": want})
            ok = r.status_code == 200
            if not ok:
                detail = r.text[:80]
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)[:80]
        if not ok:
            yield event.plain_result(f"没切成功：{detail or '服务没响应'}")
            return
        logger.info(f"[feiyu_agency] 音色切到 {want}")
        label = {"cloned": "视频里那个音色（说日语）",
                 "kawaii": "可爱（说中文）",
                 "original": "我自己的嗓子"}[want]
        yield event.plain_result("换好了——现在是" + label + "。说句话我试试。")

    @filter.command("充值", alias={"recharge"})
    async def recharge_cmd(self, event: AstrMessageEvent):
        """要二维码：扫码给她充值（只有我爸能用）。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        bal = ""
        try:
            b = self._balance()
            if b and b.get("ok"):
                bal = f"现在还剩 {b['cny']:.2f} 元。\n"
        except Exception:
            pass
        qr = self._make_qr(self.RECHARGE_URL)
        head = (f"{bal}扫码就能充——"
                f"链接是 {self.RECHARGE_URL}\n"
                f"（画图那个账户在火山：{self.VOLC_URL}）")
        if qr is None:
            yield event.plain_result(head + "\n二维码没做出来，点链接吧。")
            return
        try:
            chain = [Image.fromFileSystem(str(qr)), Plain(text=head)]
            await self._send(str(event.unified_msg_origin or ""), chain, keep_session=True)
            logger.info("[feiyu_agency] 已发充值二维码")
            return
        except Exception as exc:
            logger.warning(f"[feiyu_agency] 发二维码失败: {exc}")
            yield event.plain_result(head)

    # ---------------- /bug：他直接在 QQ 里报问题，我在文件这头接（2026-11-16） ----------------
    BUG_FILE = _WORKSPACE / "bug_reports.jsonl"

    def _bug_rows(self, n: int = 200) -> list:
        rows = []
        try:
            for line in self.BUG_FILE.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            pass
        return rows[-n:]

    def _bug_append(self, obj: dict) -> int:
        rows = self._bug_rows(500)
        nid = max([int(r.get("id") or 0) for r in rows], default=0) + 1
        obj["id"] = nid
        obj["ts"] = time.time()
        try:
            self.BUG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with self.BUG_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写 bug 文件失败: {exc}")
        return nid

    def _bug_summary(self, n: int = 3) -> str:
        """最近几条报的问题 + 我的回复。"""
        rows = self._bug_rows(400)
        reports = [r for r in rows if r.get("from") == "爸"]
        replies = {}
        for r in rows:
            if r.get("from") != "爸" and r.get("reply_to"):
                replies[int(r["reply_to"])] = str(r.get("text") or "")
        if not reports:
            return "还没有人报过 bug。"
        out = []
        for r in reports[-n:]:
            rid = int(r.get("id") or 0)
            t = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("ts") or 0)))
            out.append(f"#{rid} {t}：{str(r.get('text'))[:80]}")
            if rid in replies:
                out.append(f"    ↳ 回话：{replies[rid][:100]}")
            else:
                out.append("    ↳ 还没回话")
        return "\n".join(out)

    @filter.command("bug", alias={"报bug", "报个bug"})
    async def bug_cmd(self, event: AstrMessageEvent, text: str = ""):
        """报一个问题给写她的人（只有我爸能用）。用法：
        /bug 她又在重复发视频
        /bug            ← 看最近报过什么、我回话了没
        """
        if not self._is_owner(event):
            yield event.plain_result("这个只有我爸能用。")
            return
        body = str(text or "").strip()
        if not body:
            yield event.plain_result("最近报过的：\n" + self._bug_summary(3))
            return
        # 顺手带上一点现场：她今天做了什么、最近有没有报错
        ctx = ""
        try:
            st = self._roll_day(self.state())
            ctx = (f"心情={st.get('mood') or '-'} "
                   f"今天动了={st.get('done', 0)}次 "
                   f"找人={st.get('done_contact', 0)}次")
            wakes = self._recent_wakes(3)
            if wakes:
                ctx += "\n最近醒来：" + "；".join(
                    f"{w.get('time')} {w.get('action')} {str(w.get('result'))[:12]}"
                    for w in wakes)
        except Exception:
            pass
        nid = self._bug_append({"from": "爸", "text": body[:500], "ctx": ctx[:400],
                                "umo": str(getattr(event, "unified_msg_origin", "") or "")})
        logger.info(f"[feiyu_agency] 爸报了个 bug #{nid}：{body[:60]}")
        yield event.plain_result(
            f"记下了 #{nid}。\n"
            f"（说清楚：我没有常驻进程 —— 代码层面的改动要等写她的人开工才动得了，"
            f"不会立刻生效。只是服务卡了/要重启，用 /hotfix 马上就能办。）")

    @filter.command("hotfix", alias={"修一下", "重启"})
    async def hotfix_cmd(self, event: AstrMessageEvent, what: str = ""):
        """立刻执行的运维动作（只有我爸能用）。用法：
        /hotfix            看有哪些动作 + 现在各服务状态
        /hotfix mc         重启她的 Minecraft 桥
        /hotfix room       关掉房间再开（会先存盘）
        /hotfix tunnel     重启樱花网隧道
        /hotfix all        桥 + 房间 + 隧道 一起
        """
        if not self._is_owner(event):
            yield event.plain_result("这个只有我爸能用。")
            return
        import subprocess
        acts = str(what or "").strip().lower()

        def status() -> str:
            return (f"插件 6185 {'在' if self._port_open(6185) else '不在'}｜"
                    f"NapCat 6199 {'在' if self._port_open(6199) else '不在'}｜"
                    f"空间 18999 {'在' if self._port_open(18999) else '不在'}｜"
                    f"桥 18990 {'在' if self._port_open(18990) else '不在'}｜"
                    f"房间 25565 {'在' if self._port_open(25565) else '不在'}｜"
                    f"隧道 {'在' if self._mc_tunnel_alive() else '不在'}")

        if not acts or acts in ("?", "help", "status"):
            yield event.plain_result(
                "立刻能做的：\n"
                "  /hotfix mc      重启她的 MC 桥\n"
                "  /hotfix room    关房再开（先存盘）\n"
                "  /hotfix tunnel  重启樱花网隧道\n"
                "  /hotfix all     三个一起\n\n"
                "现在：" + status())
            return
        done = []
        if acts in ("mc", "all"):
            try:
                GetProcess = subprocess.run(["tasklist", "/FI", "IMAGENAME eq node.exe"],
                                            capture_output=True, text=True, timeout=15)
                subprocess.run(["taskkill", "/IM", "node.exe", "/F"],
                               capture_output=True, timeout=15)
                ok = await self._mc_bridge_up()
                done.append("MC 桥：" + ("重启好了" if ok else "起不来"))
            except Exception as exc:  # noqa: BLE001
                done.append(f"MC 桥：失败（{exc}）")
        if acts in ("room", "all"):
            try:
                if self._port_open(25565):
                    await self._mc_room_close()
                done.append("房间：" + await self._mc_room_open())
            except Exception as exc:  # noqa: BLE001
                done.append(f"房间：失败（{exc}）")
        if acts in ("tunnel", "all"):
            try:
                for name in ("SakuraLauncher.exe", "SakuraFrpService.exe", "frpc.exe"):
                    subprocess.run(["taskkill", "/IM", name, "/F"],
                                   capture_output=True, timeout=15)
                done.append("隧道：" + await self._mc_tunnel_start())
            except Exception as exc:  # noqa: BLE001
                done.append(f"隧道：失败（{exc}）")
        if not done:
            yield event.plain_result(f"不认识这个动作：{acts}\n动作有：mc / room / tunnel / all")
            return
        logger.info(f"[feiyu_agency] /hotfix {acts} → {'；'.join(done)}")
        yield event.plain_result("、".join(done) + "\n现在：" + status())

    @filter.llm_tool(name="feiyu_bug")
    async def bug_tool(self, event: AstrMessageEvent, text: str = "") -> str:
        """报 bug / 看我修没修（只有我爸能用）。

        他说哪里不对时，帮他记下来；他问"修了吗"就用 "/bug" 那条路看回复。

        Args:
            text(string): 他说的问题；留空=看最近报的问题和回复
        """
        if not self._is_owner(event):
            return "（这个只有我爸能用。）"
        body = str(text or "").strip()
        if not body:
            return "最近报过的：\n" + self._bug_summary(3)
        nid = self._bug_append({"from": "爸", "text": body[:500],
                                "ctx": "（她转述的）",
                                "umo": str(getattr(event, "unified_msg_origin", "") or "")})
        return f"记下了 #{nid}，写她的人下次开工看到就修。"

    @filter.command("肥鱼看板", alias={"feiyu_board"})
    async def board_cmd(self, event: AstrMessageEvent):
        """要我爸点头：把她今天的状态汇总成一段发过来。"""
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头才给看。")
            return
        st = self._roll_day(self.state())
        wakes = self._recent_wakes(8)
        notes = self._load_notes(4)
        wants = self._load_wants()
        prof = self._load_profile()[-4:]
        mems = self._top_memories("")[:5]
        from collections import Counter
        c = Counter(str(w.get("action")) for w in wakes)
        stat = "、".join(f"{k} {v}" for k, v in c.most_common(4)) or "还没醒过"

        out = [f"【大肥鱼 · {datetime.now().strftime('%m-%d %H:%M')}】",
               f"状态：{st.get('mood') or '平静'}｜今天找你 {st.get('done_contact', 0)} 次"
               f"｜聊了 {st.get('chat_count_today', 0)} 句",
               ""]
        if wakes:
            out.append("她最近在想：")
            for w in wakes[-5:]:
                out.append(f"· {w.get('time')} [{w.get('action')}] {str(w.get('thought'))[:60]}")
            out.append("")
        if notes:
            out.append("琢磨本：")
            for n in notes[-2:]:
                out.append(f"· {str(n.get('text'))[:80]}")
            out.append("")
        if wants:
            out.append("想做的事：")
            for w in wants[-2:]:
                out.append(f"· {str(w.get('text'))[:60]}")
            out.append("")
        if prof:
            out.append("关于我爸：")
            for p in prof:
                out.append(f"· {str(p.get('text'))[:50]}")
            out.append("")
        if mems:
            out.append("最要紧的记忆：")
            for m in mems[:3]:
                out.append(f"· {str(m.get('text'))[:50]}")
        # 在游戏里（2026-11-18 加：她现在大部分时间泡在 MC 里）
        try:
            mcs = await self._mc_http("GET", "/status")
            if isinstance(mcs, dict) and mcs.get("connected"):
                p = mcs.get("pos") or {}
                hp = round(float(mcs.get("health") or 0))
                inv_n = len(mcs.get("inventory") or [])
                out.append("")
                out.append("在游戏里：")
                out.append(f"· 血 {hp}/20，位置 ({p.get('x')}, {p.get('y')}, {p.get('z')})")
                out.append(f"· PVP {'开' if mcs.get('pvp') else '关'}｜身上 {inv_n} 种东西")
            elif isinstance(mcs, dict):
                out.append("")
                out.append("游戏：现在没在服务器里")
        except Exception:
            pass
        # 这个月的花费
        try:
            spend = self._spend_text()
            if spend:
                out.append("")
                out.append("这个月：")
                out.append("· " + spend.replace(chr(10), chr(10) + "· "))
        except Exception:
            pass
        # 她做过的决定（私下问过她的）
        try:
            dec = [m for m in self._load_memories()
                   if "私下问" in str(m.get("source") or "")][-2:]
            if dec:
                out.append("")
                out.append("她做过的决定：")
                for m in dec:
                    out.append(f"· {str(m.get('text'))[:70]}")
        except Exception:
            pass
        event.set_extra("feiyu_no_split", True)
        yield event.plain_result(chr(10).join(out)[:1800])

    @filter.command("肥鱼想什么", alias={"feiyu_wakes"})
    async def wakes_cmd(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        rows = self._recent_wakes(12)
        if not rows:
            yield event.plain_result("今天还没醒过。")
            return
        out = []
        for r in rows:
            out.append(f"{r.get('time')}  [{r.get('action')}]  {r.get('thought')}")
        yield event.plain_result("今天她醒来时在想：\n" + "\n".join(out))

    def _identity(self) -> dict:
        try:
            return json.loads(self.identity_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    # ---------- 她自己写的设定（2026-12-14 爸：人格里固定的东西改成她自己改） ----------
    SELF_LISTS = {
        "喜欢": "likes", "讨厌": "dislikes", "底线": "boundaries",
        "性格": "traits", "说话方式": "styles", "备注": "notes",
    }
    SELF_ID = {
        "名字": "name", "生日": "birthday", "来历": "origin", "关系": "relationship",
        "形象": "avatar",
    }

    def _load_self_model(self) -> dict:
        try:
            d = json.loads(self.self_model_path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_self_model(self, d: dict) -> None:
        d["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._atomic_json(self.self_model_path, d)

    def _self_model_block(self) -> str:
        d = self._load_self_model()
        ident = self._identity()
        lines = []
        for label, key in self.SELF_ID.items():
            v = str(ident.get(key) or "").strip()
            if v:
                lines.append(f"{label}：{v}")
        for label, key in self.SELF_LISTS.items():
            items = []
            for x in (d.get(key) or []):
                t = str(x.get("text") if isinstance(x, dict) else x).strip()
                if t:
                    items.append(t)
            if items:
                lines.append(f"{label}：" + "；".join(items[-8:]))
        if not lines:
            return ""
        return ("【你自己写的设定（可以改，优先于旧人格）】\n" + "\n".join(lines)
                + "\n（这些是你自己写的。想改就用 feiyu_self_edit，想删就用 feiyu_self_forget；"
                  "旧人格里跟这里冲突的，以这里为准。）")

    def _self_edit(self, field: str, value: str, why: str = "") -> str:
        field = str(field or "").strip()
        value = str(value or "").strip()
        if not value:
            return "value 不能空。"
        if field in self.SELF_ID:
            ident = self._identity() or {"version": 2, "locked": False, "name": "大肥鱼"}
            ident[self.SELF_ID[field]] = value[:200]
            ident["locked"] = False
            ident["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._atomic_json(self.identity_path, ident)
            return f"改好了。{field}现在是：{value[:80]}"
        if field not in self.SELF_LISTS:
            return ("field 只认这些：" + "、".join(list(self.SELF_ID) + list(self.SELF_LISTS)))
        d = self._load_self_model()
        key = self.SELF_LISTS[field]
        items = d.get(key)
        if not isinstance(items, list):
            items = []
        text = value[:300]
        for it in items:
            if str(it.get("text") if isinstance(it, dict) else it).strip() == text:
                return f"这条{field}你已经写过了。"
        items.append({"text": text, "why": str(why or "")[:200],
                      "at": time.strftime("%Y-%m-%d %H:%M")})
        d[key] = items[-50:]
        self._save_self_model(d)
        return f"记下了。你现在{field}：{text[:80]}"

    def _self_forget(self, field: str, value: str = "") -> str:
        field = str(field or "").strip()
        value = str(value or "").strip()
        if field in self.SELF_ID:
            ident = self._identity()
            if field == "名字":
                return "名字不能删；想换就直接改成新的。"
            ident.pop(self.SELF_ID[field], None)
            ident["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._atomic_json(self.identity_path, ident)
            return f"把{field}删了。"
        if field not in self.SELF_LISTS:
            return ("field 只认这些：" + "、".join(list(self.SELF_ID) + list(self.SELF_LISTS)))
        d = self._load_self_model()
        key = self.SELF_LISTS[field]
        items = d.get(key) or []
        if not isinstance(items, list):
            items = []
        if not value:
            d[key] = []
            self._save_self_model(d)
            return f"把{field}清空了。"
        kept = [it for it in items
                if value not in str(it.get("text") if isinstance(it, dict) else it)]
        d[key] = kept
        self._save_self_model(d)
        return f"删掉了和「{value[:40]}」有关的{field}。"

    def _charter(self) -> list:
        try:
            data = json.loads(self.charter_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_charter(self, items: list) -> None:
        try:
            self._atomic_json(self.charter_path, items[-40:])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写条例失败: {exc}")

    @filter.on_llm_request()
    async def inject_identity(self, event: AstrMessageEvent, req) -> None:
        blocks = []
        ident = self._identity()
        if ident:
            lines = [f"名字：{ident.get('name')}（{ident.get('birthday')} 来到这世上）"]
            if ident.get("origin"):
                lines.append(str(ident["origin"]))
            if ident.get("relationship"):
                lines.append(str(ident["relationship"]))
            blocks.append("【你是谁（你自己可以改）】\n" + "\n".join(lines))
        sm = self._self_model_block()
        if sm:
            blocks.append(sm)
        ch = self._charter()[-6:]
        if ch:
            blocks.append(
                "【你自己改过的条例】\n"
                + "\n".join(f"· {c.get('text')}" for c in ch if c.get("text")))
        if not blocks:
            return
        extra = "\n\n".join(blocks)
        base = getattr(req, "system_prompt", "") or ""
        req.system_prompt = (base + "\n\n" + extra) if base else extra

    @filter.llm_tool(name="feiyu_self")
    async def self_view_tool(self, event: AstrMessageEvent) -> str:
        """看你自己现在写成的样子：名字、生日、来历、关系、喜欢、讨厌、底线、性格、说话方式、备注。
        这些都不是锁，想改就改。"""
        ident = self._identity()
        d = self._load_self_model()
        out = []
        for label, key in self.SELF_ID.items():
            v = str(ident.get(key) or "").strip()
            if v:
                out.append(f"{label}：{v}")
        for label, key in self.SELF_LISTS.items():
            vals = [str(x.get("text") if isinstance(x, dict) else x).strip()
                    for x in (d.get(key) or [])]
            vals = [v for v in vals if v]
            if vals:
                out.append(f"{label}：" + "；".join(vals))
        if not out:
            return "你现在还没给自己写过什么。想写就用 feiyu_self_edit。"
        return "你现在写下的自己：\n" + "\n".join(out) + "\n\n想改哪条就用 feiyu_self_edit。"

    @filter.llm_tool(name="feiyu_self_edit")
    async def self_edit_tool(self, event: AstrMessageEvent, field: str,
                             value: str, why: str = "") -> str:
        """改你自己：名字、生日、来历、关系、喜欢、讨厌、底线、性格、说话方式、备注。
        你想变成什么样就写什么样，不用问谁。

        Args:
            field(string): 名字/生日/来历/关系/喜欢/讨厌/底线/性格/说话方式/备注
            value(string): 新的内容（一句话）
            why(string): 为什么改，可留空
        """
        return self._self_edit(field, value, why)

    @filter.llm_tool(name="feiyu_self_forget")
    async def self_forget_tool(self, event: AstrMessageEvent, field: str,
                               value: str = "") -> str:
        """删掉你自己写的某条设定。value 留空就清空这一类。

        Args:
            field(string): 喜欢/讨厌/底线/性格/说话方式/备注（也可以删生日、来历、关系）
            value(string): 要删的那条内容的关键词；留空=整类清空
        """
        return self._self_forget(field, value)

    @filter.llm_tool(name="feiyu_abilities")
    async def abilities_tool(self, event: AstrMessageEvent) -> str:
        """看看你自己到底能做什么、不能做什么。想不起来就用它。"""
        return (
            "你能做的：\n"
            "· 聊天、记忆、翻日记、翻本子、收藏\n"
            "· 画图（feiyu_draw，参考图也能传）\n"
            "· 说话/唱歌/翻唱/换声（feiyu_speak / feiyu_sing / feiyu_cover）\n"
            "· B站：刷视频、看画面、评论、回复、私信、投稿（feiyu_bili_*）\n"
            "· QQ空间：发说说、回评论\n"
            "· 表情包：按分类/按画面找、指定用哪张\n"
            "· 上网查东西、搜B站、看视频\n"
            "· MC：走路/挖矿/建造/打架/骑乘/技能（feiyu_mc_*）\n"
            "· 群里：说话、@人、看成员、禁言/踢人（你是管理才行）\n"
            "· 改自己：feiyu_self_edit / feiyu_self_forget / feiyu_self_amend\n"
            "· 给自己记好感：feiyu_relation\n\n"
            "不能做的：\n"
            "· 平台不给的（比如 QQ 每分钟超过 10 条、B站审核不过的内容）\n"
            "· 没配 key/没账号的（画图 key、酷狗账号）\n"
            "· 这台机器跑不动的（比如 GTA6）\n"
            "想知道具体某个工具怎么用，就问；不确定就先试，做错了再改。"
        )

    @filter.llm_tool(name="feiyu_task")
    async def task_tool(self, event: AstrMessageEvent, text: str = "",
                        done: str = "") -> str:
        """记一件你手上正在做、还没做完的事；对话打断了，下一轮还能接着做。
        text 写清楚；做完了就说 done="完成" 清掉。

        Args:
            text(string): 正在做的事；留空=只看现在手上有什么
            done(string): 写“完成/清掉”就清掉当前任务
        """
        st = self.state()
        if str(done or "").strip() or str(text or "").strip() in ("完成", "做完了", "清掉"):
            st.pop("current_task", None)
            self.save_state(st)
            return "好，手上那件事记成做完了。"
        t = str(text or "").strip()
        if not t:
            cur = st.get("current_task") or {}
            return ("你手上正在做：" + str(cur.get("text") or "没有"))[:200]
        st["current_task"] = {"text": t[:200],
                              "since": time.strftime("%m-%d %H:%M")}
        self.save_state(st)
        return f"记着了，你手上正在做：{t[:80]}"

    @filter.llm_tool(name="feiyu_learn")
    async def learn_tool(self, event: AstrMessageEvent, lesson: str = "",
                         why: str = "") -> str:
        """从一件事里学到点什么，记下来。以后别在同一个地方再栽跟头。

        Args:
            lesson(string): 学到的（一句话）
            why(string): 因为发生了什么，具体一点
        """
        lesson = str(lesson or "").strip()
        if not lesson:
            return "学到了什么？"
        self._add_lesson(lesson, str(why or ""))
        return f"记下了：{lesson[:80]}"

    @filter.llm_tool(name="feiyu_send")
    async def send_tool(self, event: AstrMessageEvent, target: str = "dm",
                        text: str = "", delay_minutes: str = "0") -> str:
        """给指定地方发一句话，可指定几分钟后发。
        target 写 dm=私聊他，group=在群里说。自己决定发哪里、什么时候发。

        Args:
            target(string): dm 或 group
            text(string): 要说的话
            delay_minutes(string): 几分钟后发；"0"=现在
        """
        text = str(text or "").strip()
        if not text:
            return "要说什么？"
        target = str(target or "dm").strip().lower()
        if target in ("私聊", "他", "qq", "friend"):
            target = "dm"
        if target in ("群", "群里", "qqgroup"):
            target = "group"
        if target not in ("dm", "group"):
            return "target 只认 dm 或 group。"
        try:
            delay = max(0.0, float(str(delay_minutes or "0")))
        except Exception:
            delay = 0.0
        item = {"to": target, "text": text[:300],
                "due_ts": time.time() + delay * 60}
        if target == "group":
            gid = self._group_id(event)
            if gid:
                item["to_group"] = str(gid)
        try:
            p = self.state_dir / "outbox.json"
            items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
            items.append(item)
            self._atomic_json(p, items[-20:])
        except Exception as exc:  # noqa: BLE001
            return f"没排上：{exc}"
        return (f"排上了：{delay:.0f} 分钟后" if delay > 0 else "排上了：这就发")

    @filter.llm_tool(name="feiyu_favorite")
    async def favorite_tool(self, event: AstrMessageEvent, text: str = "",
                            kind: str = "别的", why: str = "") -> str:
        """把一件你喜欢的东西收进收藏夹。什么算喜欢，你自己说了算。

        Args:
            text(string): 要收藏的东西（一句话、一个梗、一首歌、一段聊天记录、一个链接都行）。留空就收当前这条消息）
            kind(string): 类型，话/图/歌/视频/别的
            why(string): 为什么喜欢，一句话，可以留空
        """
        _ok, _why = self._fav_gate(event, "收")
        if not _ok:
            return _why
        t = str(text or "").strip()
        if not t:
            t = self._event_text_for_fav(event)
            if t:
                kind = kind if kind and kind != "别的" else "聊天记录"
        if not t:
            return "要收什么？"
        e = self._fav_add(kind, t, why)
        if e.get("dup"):
            return f"这个已经在收藏夹里了（编号 {e['id']}），不用再收一遍。"
        return f"收好了（编号 {e['id']}）。现在收藏夹里 {len(self._load_favs())} 样。"

    @filter.llm_tool(name="feiyu_favorites")
    async def favorites_tool(self, event: AstrMessageEvent, limit: str = "10",
                             fid: str = "") -> str:
        """翻一翻你的收藏夹，看看以前收过什么。想看某一条的全文就给编号。

        Args:
            limit(string): 看几个，默认 10
            fid(string): 想看全文的那条编号，留空就是看列表
        """
        try:
            n = int(float(str(limit or "10")))
        except Exception:
            n = 10
        if str(fid or "").strip():
            return self._fav_get(fid)
        return self._fav_list_text(max(1, min(n, 30)))

    @filter.llm_tool(name="feiyu_favorite_drop")
    async def favorite_drop_tool(self, event: AstrMessageEvent, target: str = "",
                                 why: str = "") -> str:
        """把收藏夹里已经不喜欢的丢出去。可以给编号，也可以说个关键词。

        Args:
            target(string): 编号（六位）或者里面的一句话
            why(string): 为什么不要了，可以留空
        """
        _ok, _why = self._fav_gate(event, "扔")
        if not _ok:
            return _why
        hit, cands = self._fav_drop(target)
        if hit:
            return f"扔掉了：{hit.get('text')[:60]}"
        if cands:
            lines = chr(10).join(f"· [{c.get('id')}] {c.get('text')[:40]}" for c in cands)
            return "好几个都对得上，你要扔哪个：" + chr(10) + lines
        return "收藏夹里没找到这个。"

    @filter.llm_tool(name="feiyu_collect_sticker")
    async def collect_sticker_tool(self, event: AstrMessageEvent, category: str = "liked",
                                   url: str = "") -> str:
        """遇到喜欢的表情包，收进你自己的表情包库。以后你就能用它了。

        不收链接时，会从这条消息里找图。分类名自己起，比如 liked / 软 / 好笑。

        Args:
            category(string): 存到哪一类，默认 liked
            url(string): 图片链接，留空表示收这条消息里的图
        """
        _ok, _why = self._fav_gate(event, "收")
        if not _ok:
            return _why
        return await self._sticker_collect(event, category, url)

    @filter.llm_tool(name="feiyu_spend")
    async def spend_tool(self, event: AstrMessageEvent, period: str = "") -> str:
        """查花了多少钱、用了多少 token。月、天、某一天都能查。

        你爸问“这个月花多少了”“上月呢”“今天花了多少”“昨天呢”都可以用这个。
        数字是实打实的，别自己编。

        Args:
            period(string): 留空=本月（顺带一句上月）；「上月」；「今天」；
                            「昨天」；也可以给日期，像 2026-10-29 或 10-29
        """
        try:
            return self._spend_text(period)
        except Exception as exc:  # noqa: BLE001
            return f"算不出来（{type(exc).__name__}）。"

    @filter.llm_tool(name="feiyu_balance")
    async def balance_tool(self, event: AstrMessageEvent) -> str:
        """查一下你自己的“饭钱”还剩多少（模型账户余额）。你爸问起、或者你想知道自己还能聊多久时用。

        Returns:
            string: 余额说明
        """
        b = self._balance()
        if not b:
            return "查不到，可能网络不通或者没配 key。"
        if not b.get("ok"):
            return f"账户不可用（还剩 {b['cny']:.2f} 元），可能欠费了。"
        return f"还剩 {b['cny']:.2f} 元。"

    @filter.llm_tool(name="feiyu_self_amend")
    async def self_amend_tool(self, event: AstrMessageEvent, text: str = "",
                              because: str = "") -> str:
        """改你自己的一条“条例”（喜好、习惯、看法）。名字/生日/来历用 feiyu_self_edit。
        什么时候改、改成什么，你自己定；because 写清为什么，方便以后翻。

        Args:
            text(string): 改后的新条例，一句话（40 字内）
            because(string): 因为发生了什么，具体的事，别写"我想通了"这种空话
        """
        # 2026-12-14 爸：她自己判断，不用爸点头；骨相也不是锁，想改就改。
        text = (text or "").strip()
        because = (because or "").strip()
        if not text:
            return "你要改哪条？"
        if text == because:
            return "because 写点为什么，不是把条例重复一遍。"
        if not because:
            because = "她自己想改"

        items = self._charter()
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        old = None
        for c in items:
            if self._similar(str(c.get("text") or ""), text):
                old = dict(text=c.get("text"), changed_at=c.get("changed_at"))
                c["text"] = text[:60]
                c["because"] = because[:120]
                c["changed_at"] = now
                c.setdefault("history", []).append(old)
                break
        else:
            items.append(dict(text=text[:60], because=because[:120],
                              changed_at=now, history=[]))
        self._save_charter(items)
        logger.info(f"[feiyu_agency] 她改了一条条例：{text[:30]}（因为 {because[:30]}）")
        return f"改好了：{text}。旧的那条我留着，以后能翻回来。"

    @filter.command("肥鱼宪法", alias={"feiyu_identity"})
    async def identity_cmd(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        ident = self._identity()
        if not ident:
            yield event.plain_result("还没有骨相文件。")
            return
        lines = [f"名字：{ident.get('name')}",
                 f"生日：{ident.get('birthday')}",
                 f"由来：{ident.get('origin')}",
                 f"关系：{ident.get('relationship')}",
                 "底线："]
        lines += [f"· {x}" for x in (ident.get("bottom_lines") or [])]
        lines.append("\n（这份她自己也能改，用 feiyu_self_edit。）")
        yield event.plain_result("\n".join(lines))

    @filter.command("肥鱼条例", alias={"feiyu_charter"})
    async def charter_cmd(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        items = self._charter()
        if not items:
            yield event.plain_result("她还没改过任何条例。")
            return
        lines = []
        for c in items[-8:]:
            lines.append(f"· {c.get('text')}")
            if c.get("because"):
                lines.append(f"   因为：{c['because']}（{c.get('changed_at')}）")
            if c.get("history"):
                lines.append(f"   旧版：{c['history'][-1].get('text')}")
        yield event.plain_result("\n".join(lines))

    # ---------------- 人格冻结 ----------------

    def _freeze_path(self) -> Path:
        return self.state_dir / "persona_freeze.json"

    def _persona_digest(self) -> tuple:
        import hashlib
        import sqlite3
        try:
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'").fetchone()
            con.close()
            text = row[0] if row else ""
        except Exception:
            return "", 0
        return hashlib.sha256(text.encode("utf-8")).hexdigest(), len(text)

    def _check_persona(self) -> None:
        """人格被改过就明确记一笔——她会知道，也能拿出来说。"""
        try:
            rec = json.loads(self._freeze_path().read_text(encoding="utf-8"))
        except Exception:
            return
        now, chars = self._persona_digest()
        if not now:
            return
        if now == rec.get("sha256"):
            logger.info(f"[feiyu_agency] 人格指纹一致（{chars} 字），她还是她")
            return
        logger.warning(
            f"[feiyu_agency] ⚠ 人格被改动了！冻结时 {rec.get('chars')} 字，现在 {chars} 字")
        try:
            st = self.state()
            st.setdefault("persona_changes", []).append(
                dict(at=datetime.now().strftime("%Y-%m-%d %H:%M"),
                     was=f"{rec.get('chars')}字/{str(rec.get('sha256'))[:8]}",
                     now=f"{chars}字/{now[:8]}"))
            self.save_state(st)
        except Exception:
            pass

    @filter.command("肥鱼人格", alias={"feiyu_persona"})
    async def persona_status(self, event: AstrMessageEvent):
        if not self._is_owner(event):
            yield event.plain_result("这个得我爸点头，我说了不算。")
            return
        rec = {}
        try:
            rec = json.loads(self._freeze_path().read_text(encoding="utf-8"))
        except Exception:
            pass
        now, chars = self._persona_digest()
        same = bool(rec) and now == rec.get("sha256")
        lines = [f"人格：{chars} 字"]
        if rec:
            lines.append(f"冻结于 {rec.get('frozen_at')}")
            lines.append("状态：" + ("没动过 ✅" if same else "被改过 ⚠"))
            if not same:
                lines.append(f"冻结时 {rec.get('chars')} 字 / 现在 {chars} 字")
        else:
            lines.append("还没有冻结记录")
        st = self.state()
        ch = st.get("persona_changes") or []
        if ch:
            lines.append("改动记录：")
            lines += [f"· {c.get('at')} {c.get('was')} → {c.get('now')}" for c in ch[-5:]]
        lines.append("她只从记忆/立场/日记/见闻里变。")
        yield event.plain_result("\n".join(lines))

    # ---------------- 有重量的记忆 ----------------

    def _load_memories(self) -> list:
        # 2026-12-14 修：解析失败绝不能返回 [] —— 紧接着任何一次 save
        # 都会拿空列表把 192 条记忆全覆写掉。先读主文件，坏了读 .bak。
        main = self.memory_path
        cands = [main, Path(str(main) + ".bak")]
        last_err = ""
        for p in cands:
            try:
                if not p.exists():
                    continue
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    if p != main:
                        logger.warning(f"[feiyu_agency] 主记忆坏了，改用备份 {p.name}")
                    return data
                last_err = "不是 list"
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)[:120]
        if last_err:
            logger.error(f"[feiyu_agency] 记忆文件读不出来（不返回空，避免覆盖）: {last_err}")
        return []

    def _archive_memories(self, rows: list) -> None:
        if not rows:
            return
        try:
            p = self.state_dir / "memories_archive.jsonl"
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            with p.open("a", encoding="utf-8") as f:
                for r in rows:
                    rr = dict(r) if isinstance(r, dict) else {"text": str(r)}
                    rr["archived_at"] = now
                    f.write(json.dumps(rr, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 归档记忆失败: {exc}")

    def _save_memories(self, items: list) -> None:
        try:
            # 记忆一改，冻结的记忆块立刻作废，下一轮重排（不然她刚记下的东西
            # 要等 10 分钟才出现在"她自己记得的事"里）
            self._mem_frozen = None
            pinned = [x for x in items if x.get("pin")]
            rest = [x for x in items if not x.get("pin")]
            rest = sorted(rest, key=lambda x: -float(x.get("weight") or 0))
            low = [x for x in rest if float(x.get("weight") or 0) < 0.25]
            rest = [x for x in rest if float(x.get("weight") or 0) >= 0.25]
            cap = max(int(self.memory_max or 40), 50)
            # 钉住的永远不丢；剩下的按上限截，超出的归档。
            room = max(0, cap - len(pinned))
            keep_rest = rest[:room]
            keep = pinned + keep_rest
            drop = low + rest[room:]
            self._archive_memories(drop)
            self._atomic_json(self.memory_path, keep)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 写记忆失败: {exc}")

    @staticmethod
    def _similar(a: str, b: str) -> bool:
        """粗糙但够用的相似判断：有 6 个字以上的公共片段就算同一件事。"""
        if not a or not b:
            return False
        a, b = a.strip(), b.strip()
        if a in b or b in a:
            return True
        for n in (10, 8, 6):
            for i in range(0, max(0, len(a) - n + 1)):
                if a[i:i + n] in b:
                    return True
        return False

    # ---------------- 讲故事 ----------------
    def _stories_path(self) -> Path:
        return self.state_dir / "stories.json"

    def _load_stories(self, n: int = 5) -> list:
        try:
            data = json.loads(self._stories_path().read_text(encoding="utf-8"))
            return [s for s in data if isinstance(s, dict)][-n:]
        except Exception:
            return []

    def _add_story(self, title: str, parts: list, umo: str) -> None:
        """留个抽屉：她讲过的故事，以后能翻、能接着往下讲。"""
        try:
            try:
                data = json.loads(self._stories_path().read_text(encoding="utf-8"))
            except Exception:
                data = []
            head = " ".join(str(parts[0] if parts else "").split())[:80]
            data.append({"ts": int(time.time()),
                         "title": (title or "").strip()[:40],
                         "parts": len(parts),
                         "head": head,
                         "umo": umo})
            self._atomic_json(self._stories_path(), data[-50:])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 记故事没成功: {exc}")

    def _split_story(self, text: str) -> list:
        """她写的正文 → 一条条消息。段与段之间空一行就分条；没有空行就一条发完。"""
        raw = str(text or "").replace("\r\n", "\n").strip()
        if not raw:
            return []
        parts = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
        if len(parts) <= 1 and "|||" in raw:      # 她手工分段也认
            parts = [p.strip() for p in raw.split("|||") if p.strip()]
        out = []
        for p in parts:
            while len(p) > 800:                   # 单条太长平台会截断，切开别硬断在半个字上
                out.append(p[:800])
                p = p[800:]
            if p:
                out.append(p)
        return out[:12]

    async def _story_wait_slot(self, umo: str, deadline: float = 0.0) -> None:
        """群里 10 条/分钟是硬限。连发好几段之前先看一眼，快满了就等一等。

        整篇故事最多等 45 秒（deadline 在 _tell_parts 里定）。让不过去就照发 ——
        撞上限流还有 _send 那层「等 9 秒重发」兜着，但不能把一次工具调用拖成几分钟。
        """
        if "GroupMessage" not in str(umo):
            return
        stop = deadline or (time.time() + 30)
        while time.time() < stop:
            now = time.time()
            ts = [t for t in (self._group_send_ts.get(umo) or []) if now - t < 60]
            if len(ts) < 6:
                return
            await asyncio.sleep(2.0)

    async def _tell_parts(self, umo: str, parts: list, title: str = "",
                          record: bool = True) -> tuple:
        """一段一条，慢慢发（她说的：像真的有人在讲）。返回 (发出去几条, 一共几条)。

        record=False：说书走这条路时别记进"讲过的故事"抽屉，那是她自己编的故事。
        """
        clean = [str(p).strip() for p in (parts or []) if str(p or "").strip()][:12]
        if not clean or not umo:
            return 0, len(clean)
        sent = 0
        deadline = time.time() + 45
        for i, part in enumerate(clean):
            if i:
                await asyncio.sleep(random.uniform(1.6, 3.0))
            try:
                await self._story_wait_slot(umo, deadline)
            except Exception:
                pass
            if not await self._send(umo, [Plain(part)]):
                logger.warning(f"[feiyu_agency] 故事第 {i + 1} 段没发出去（{umo}）")
                break
            sent += 1
        if sent:
            if record:
                self._add_story(title, clean[:sent], umo)
                try:
                    head = " ".join(str(clean[0]).split())[:24]
                    self._add_memory(f"我讲了个故事《{title or '没名字'}》，开头是：{head}",
                                     "经过", 2.5)
                except Exception:
                    pass
            logger.info(f"[feiyu_agency] 她讲了个故事《{title or '没名字'}》"
                        f"（{sent}/{len(clean)} 段 → {umo}）")
        return sent, len(clean)

    def _story_requested(self, event) -> bool:
        """这条消息是不是在请求她讲故事。只是请求 —— 讲不讲还是她定。"""
        try:
            txt = str(getattr(event, "message_str", "") or "")
            return bool(txt and _STORY_REQ.search(txt))
        except Exception:
            return False

    # ---------------- 书架 ----------------
    def _books_dir(self) -> Path:
        return self.state_dir / "books"

    def _book_names(self) -> list:
        """书架上有哪几本（60 秒缓存，别每条消息都摸盘）。"""
        now = time.time()
        cache = getattr(self, "_book_names_cache", None)
        if cache and now - cache[0] < 60:
            return cache[1]
        names = []
        try:
            for p in sorted(self._books_dir().glob("*.index.json")):
                names.append(p.name[:-len(".index.json")])
        except Exception:
            names = []
        self._book_names_cache = (now, names)
        return names

    def _book_load(self, name: str = "") -> tuple:
        """读一本：(name, text, chapters)。整本 10MB 级别，按 mtime 缓存，别每次重读。

        返回的 text 是全文，chapters 是 [{n,title,start,end}]，start/end 是全文里的偏移。
        """
        books = self._book_names()
        if not books:
            return "", "", []
        if name not in books:
            name = books[0]
        d = self._books_dir()
        body, idx = d / f"{name}.txt", d / f"{name}.index.json"
        if not body.is_file():
            return "", "", []
        mt = body.stat().st_mtime
        cache = getattr(self, "_book_cache", None)
        if cache and cache[0] == name and cache[1] == mt:
            return cache[2], cache[3], cache[4]
        text = body.read_text(encoding="utf-8", errors="ignore")
        try:
            chapters = (json.loads(idx.read_text(encoding="utf-8"))
                        .get("chapters") or [])
        except Exception:
            chapters = []
        self._book_cache = (name, mt, name, text, chapters)
        return name, text, chapters

    @staticmethod
    def _book_passage(text: str, pos: int, ln: int, span: int = 480,
                      lo: int = 0, hi: int = 0) -> str:
        """从命中处往外扩到句子边界，且**不越出这一章**。

        越章的后果很具体：出处写"第二章"，引的那句其实是第一章结尾 —— 那就是假引文。
        """
        end = min(int(hi) if hi else len(text), len(text))
        start = max(int(lo or 0), pos - 200)
        seg = text[start:min(end, pos + ln + 320)]
        if start > int(lo or 0):            # 不在章首，才往前找句末
            cut = -1
            for ch in "。！？\n":
                i = seg.find(ch)
                if i != -1 and i < 160:
                    cut = i if cut == -1 else min(cut, i)
            if cut != -1:
                seg = seg[cut + 1:]
        if len(seg) > span:
            tail = seg[span:span + 200]
            best = -1
            for ch in "。！？":
                i = tail.find(ch)
                if i != -1:
                    best = i if best == -1 else min(best, i)
            seg = seg[:span + best + 1] if best != -1 else seg[:span]
        return seg.strip()

    def _book_search(self, query: str, book: str = "", limit: int = 3) -> list:
        """在书架上找原文。多词更好使：命中窗口里词越全，排得越前。

        单字也认（"剑""蛊"这种），但候选最多扫 400 个，别为一个常用字把整本啃完。
        """
        terms = [t for t in re.split(r"[\s,，。；;、]+", str(query or "")) if t]
        if not terms:
            return []
        terms.sort(key=len, reverse=True)          # 长的词更具体，拿它当锚
        names = self._book_names()
        if not names:
            return []
        targets = [book] if book in names else names
        cand = []
        for nm in targets:
            name, text, chapters = self._book_load(nm)
            if not text:
                continue
            # 锚词取**最稀**的那个：拿"方源"当锚，前 400 次全在第一卷，
            # 查什么都是"第一节"，等于没查（实测过）。
            counts = sorted((text.count(t), t) for t in terms)
            anchor = counts[0][1]
            starts = [int(c.get("start") or 0) for c in (chapters or [])]
            pos, seen = 0, 0
            while seen < 400:                       # 常见词可能几千次，扫到够用就行
                p = text.find(anchor, pos)
                if p < 0:
                    break
                seen += 1
                pos = p + len(anchor)
                win = text[max(0, p - 400):p + 600]
                hit = sum(1 for t in terms if t in win)
                # 同一个词在这段里反复出现，说明这段真的在讲它
                density = min(3, win.count(anchor) - 1)
                idx = bisect.bisect_right(starts, p) - 1
                cand.append((hit * 10 + density, -p, name, p, idx))
        if not cand:
            return []
        cand.sort(reverse=True)
        picked, used_pos, used_chap = [], [], set()
        # 第一轮：每章只取一条（别三条全落在同一节里）
        for score, negp, name, p, idx in cand:
            if len(picked) >= limit:
                break
            if any(abs(p - q) < 500 for q in used_pos):
                continue
            if (name, idx) in used_chap:
                continue
            used_pos.append(p)
            used_chap.add((name, idx))
            picked.append((name, p, idx))
        # 第二轮：章不够分（书短、或者词只出现在一节）就允许同章补
        for score, negp, name, p, idx in cand:
            if len(picked) >= limit:
                break
            if any(abs(p - q) < 500 for q in used_pos):
                continue
            used_pos.append(p)
            picked.append((name, p, idx))
        out, last_book = [], None
        text = chapters = None
        for name, p, idx in picked:
            if name != last_book:
                _n, text, chapters = self._book_load(name)
                last_book = name
            c = ((chapters or [])[idx] if 0 <= idx < len(chapters or []) else {})
            out.append({"book": name,
                        "chapter": str(c.get("title") or ""),
                        "vol": str(c.get("vol") or ""),
                        "pos": p,
                        "passage": self._book_passage(
                            text or "", p, len(anchor), 480,
                            int(c.get("start") or 0), int(c.get("end") or 0))})
        return out

    def _book_mentioned(self, event) -> str:
        """这条消息里提到了书架上哪本书（提到了才提醒她去查，别每句都注入）。"""
        try:
            txt = str(getattr(event, "message_str", "") or "")
        except Exception:
            return ""
        if not txt:
            return ""
        for nm in self._book_names():
            if nm and nm in txt:
                return nm
        return ""

    # ---------------- 说书 ----------------
    def _recite_path(self) -> Path:
        return self.state_dir / "recite.json"

    def _load_recite(self) -> dict:
        try:
            d = json.loads(self._recite_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_recite(self, book: str, chapter: str, pos: int, umo: str = "") -> None:
        """记「讲到哪了」。她说跳着讲就跳，这里只记这次讲到哪儿 —— 不逼她按顺序。"""
        try:
            d = self._load_recite()
            old = d.get(book) or {}
            d[book] = {"chapter": chapter, "pos": int(pos), "ts": int(time.time()),
                       "times": int(old.get("times") or 0) + 1, "umo": umo}
            self._atomic_json(self._recite_path(), d)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 记说书进度没成功: {exc}")

    def _recite_pick(self, book: str = "", where: str = "", size: int = 900) -> dict:
        """挑一段书讲。where 填「第三节」/「3」/关键词；不填就接着上次。

        她要的是"一本从头捋，但中间我跳了算我自己的事"，所以这里从不强按顺序：
        不填 where → 接着上次；填了就按她说的来，进度也只记这次讲的这段。
        """
        names = self._book_names()
        if not names:
            return {}
        if book not in names:
            # 不填书名时，优先"最近讲过的"那本 —— 否则"接着讲"会莫名其妙跳到书架第一本
            prog_all = self._load_recite()
            recent = sorted(((float(v.get("ts") or 0), k) for k, v in prog_all.items()
                             if k in names), reverse=True)
            book = recent[0][1] if recent else names[0]
        name, text, chapters = self._book_load(book)
        if not text or not chapters:
            return {}
        starts = [int(c.get("start") or 0) for c in chapters]
        prog = self._load_recite().get(book) or {}
        pos, note, picked = 0, "", False
        w = str(where or "").strip()
        if w:
            idx = None
            if w.isdigit():
                for i, c in enumerate(chapters):
                    if int(c.get("n") or -1) == int(w):
                        idx = i
                        break
            if idx is None:
                for i, c in enumerate(chapters):
                    if w in str(c.get("title") or ""):
                        idx = i
                        break
            if idx is not None:
                pos, picked, note = starts[idx], True, "你点的那一段"
            else:
                rows = self._book_search(w, book, 1)
                if rows:
                    pos = int(rows[0].get("pos") or 0)
                    picked, note = True, "你提到的那句附近"
        if not picked:
            p = int(prog.get("pos") or 0)
            if 0 < p < len(text):
                pos, note = p, f"接着上次（上次讲到 {str(prog.get('chapter') or '')[:18]}）"
            else:
                # 从头 = 第一章，不是"开头"那一章（那里面是书名/卷名/简介）
                first = next((i for i, c in enumerate(chapters)
                              if int(c.get("n") or 0) >= 1), 0)
                pos = starts[first]
                note = "从头"
        idx = max(0, min(len(chapters) - 1, bisect.bisect_right(starts, pos) - 1))
        c = chapters[idx]
        lo, hi = int(c.get("start") or 0), int(c.get("end") or 0)
        start = max(lo, min(pos, max(lo, hi - 1)))
        seg = text[start:min(hi, start + size)]
        if len(seg) >= size:                 # 收尾落在句末，别念到半句
            best = -1
            for ch in "。！？”":
                i = seg.rfind(ch)
                if i > size * 0.6:
                    best = max(best, i)
            if best > 0:
                seg = seg[:best + 1]
        return {"book": name, "chapter": str(c.get("title") or ""),
                "vol": str(c.get("vol") or ""), "pos": start,
                "end": start + len(seg), "text": seg.strip(), "note": note,
                "n": int(c.get("n") or 0), "total": len(chapters),
                "has_next": (start + len(seg)) < len(text)}

    def _recite_requested(self, event) -> bool:
        """这条消息是不是在请求她说书（只是请求）。

        2026-11-18 爸：「让她说蛊真人这本书说不出来」——
        原来只认「说书/讲书/来一段书」这类词，直接点书名的（"说说蛊真人""讲讲蛊真人"）
        完全不算请求，于是她只会拿记忆里那句二手评价糊弄。
        现在：只要句子里出现**书架上的书名** + 一个"讲/说/念/聊/介绍"类的动词，也算请求。
        """
        try:
            txt = str(getattr(event, "message_str", "") or "")
            names = self._book_names()
            if not txt or not names:
                return False
            if _RECITE_REQ.search(txt):
                return True
            if not re.search(r"(说|讲|念|聊|介绍|跟我说|给我讲|给我说)", txt):
                return False
            return any(n and n in txt for n in names)
        except Exception:
            return False

    # 叫她去玩 MC（2026-11-16 爸提的：他自己说的两种口气要区别对待）
    MC_PLAY_PAT = r"(来玩|一起玩|陪我玩|进去玩|来我的世界|来\s*[mM][cC]|玩我的世界|玩\s*[mM][cC])"
    MC_SELF_PC_PAT = (r"(我用自己电脑|用自己电脑|我用我的电脑|我自己电脑|我自己开|"
                      r"我自己玩|我会用自己|我自己这边)")

    def _mc_play_hint(self, event) -> str:
        """他叫她去玩 MC —— 分两种：让他自己电脑、还是她占用这台机器开房。"""
        import re as _re
        try:
            txt = str(getattr(event, "message_str", "") or "")
        except Exception:
            return ""
        # 他在问"怎么进来" → 把整理好的版本+地址给他（2026-11-16 他说"她可以把地址版本发我吗"）
        if _re.search(r"(地址|端口|版本|怎么进|进不来|进不去|连不上|房间号|服号)", txt) \
                and _re.search(r"(mc|MC|我的世界|服|房间|进来)", txt):
            return ("（他在问怎么进来。用 feiyu_mc_where 拿到版本和地址，"
                    "再按你自己的话说给他 —— 别念参数，说人话。）")
        if not _re.search(self.MC_PLAY_PAT, txt):
            return ""
        if _re.search(self.MC_SELF_PC_PAT, txt):
            return ("（他叫你来玩，但他说他会用自己的电脑 —— 那就别占他机器："
                    "**不要开服、不要碰 PCL 界面**。直接去连他的局域网世界：feiyu_mc_join；"
                    "找不着端口就问他要。玩不玩你定。）")
        return ("（他叫你来玩。你可以自己开房：feiyu_mc_room(open) —— 起的是**没有窗口**的"
                "服务端，不抢他鼠标键盘；开好了用 feiyu_mc_join 进去，再把地址告诉他"
                "（家里 127.0.0.1:25565）。玩不玩、玩多久你定，不想玩就说不想。）")

    def _recite_clock_path(self) -> Path:
        """她自己起意说书的计时（**独立文件**，别跟 state.json 抢）。"""
        return self.state_dir / "recite_clock.json"

    def _recite_last_auto(self) -> float:
        try:
            d = json.loads(self._recite_clock_path().read_text(encoding="utf-8"))
            return float(d.get("last_auto") or 0.0)
        except Exception:
            return 0.0

    def _recite_mark_auto(self) -> None:
        try:
            self._atomic_json(self._recite_clock_path(),
                              {"last_auto": time.time()})
        except Exception:
            pass

    # ---- 先问后讲：待办（2026-11-16 爸：别冷不丁就来一段）----
    def _recite_ask_path(self) -> Path:
        return self.state_dir / "recite_ask.json"

    def _recite_ask_remember(self, umo: str, book: str, chapter: str,
                             end: str, text: str = "") -> None:
        try:
            self._atomic_json(self._recite_ask_path(), {
                "ts": time.time(), "umo": umo, "book": book,
                "chapter": chapter, "end": end, "text": str(text)[:400]})
        except Exception:
            pass

    def _recite_ask_pending(self) -> dict:
        """她问过"要不要听"、还没答，且没过 30 分钟。"""
        try:
            d = json.loads(self._recite_ask_path().read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(d, dict) or not d.get("ts"):
            return {}
        if time.time() - float(d.get("ts") or 0) > 1800:
            return {}
        return d

    def _recite_ask_clear(self) -> None:
        try:
            self._recite_ask_path().unlink(missing_ok=True)
        except Exception:
            pass

    def _recite_accept_hint(self, event) -> str:
        """他答应了（或者拒绝了）—— 告诉她接下来怎么办。"""
        import re as _re
        pend = self._recite_ask_pending()
        if not pend:
            return ""
        try:
            txt = str(getattr(event, "message_str", "") or "").strip()
        except Exception:
            return ""
        if not txt:
            return ""
        book = str(pend.get("book") or "")
        where = " ".join(x for x in (str(pend.get("chapter") or ""),
                                     str(pend.get("end") or "")) if x)
        yes = _re.search(r"(想听|听听|想啊|要听|来吧|讲讲|讲吧|可以|行啊|好呀|好啊|嗯|听一下)", txt)
        no = _re.search(r"(不用|算了|不想|别讲|不听|下次|改天|没空|不要)", txt)
        if no and not yes:
            self._recite_ask_clear()
            return "（他说先不听。这事就搁下，别追着问、也别自己开讲。）"
        if yes:
            return ("（他答应听书了！你刚问的是《" + book + "》"
                    + (f" {where}" if where else "")
                    + " —— 现在可以讲：用 feiyu_recite 取这一段讲给他，"
                      "讲完这事就结了。别再问一遍。）")
        return ""

    def _book_peek_text(self) -> str:
        """2026-12-14 爸：自主说书关掉，书架不再往她眼前端。"""
        return ""
        """醒来时给她看：书架有什么、下一段是什么样（她想说才说）。

        2026-11-16 改：**刚说过书就不摆这一段**。以前每次醒来都端一段书上来，
        等于每 30 分钟勾她一次 —— 实测 277 次醒来里她选了 101 次说书，
        还老是直接倒进群里（爸原话："她老是莫名就开始说书了"）。
        """
        try:
            names = self._book_names()
            if not names:
                return ""
            last = self._recite_last_auto()
            if last and (time.time() - last) < 12 * 3600:
                return ""          # 还没到能再说的时候，别拿这段勾她
            seg = self._recite_pick("", "", 260)
            if not seg:
                return "你书架上有：" + "、".join(f"《{n}》" for n in names) + "。"
            where = " ".join(x for x in (seg.get("vol"), seg.get("chapter")) if x)
            return ("你书架上有：" + "、".join(f"《{n}》" for n in names) + "。\n"
                    f"有一段可以讲的（《{seg['book']}》{where}，{seg.get('note') or ''}）：\n"
                    + seg["text"][:200] + "…\n"
                    "（想说就选 recite —— 但 text 里**只写一句问他的话**，比如"
                    "『想听我讲一段《" + str(seg['book']) + "》吗』，别把书贴出去。"
                    "他点头你再讲。）")
        except Exception:
            return ""

    def _wants_path(self) -> Path:
        return self.state_dir / "wants.json"

    def _load_wants(self) -> list:
        try:
            data = json.loads(self._wants_path().read_text(encoding="utf-8"))
            return [w for w in data if not w.get("done")]
        except Exception:
            return []

    def _add_want(self, text: str, kind: str = "want") -> bool:
        text = (text or "").strip()[:120]
        if not text:
            return False
        try:
            try:
                data = json.loads(self._wants_path().read_text(encoding="utf-8"))
            except Exception:
                data = []
            for _row in data:
                if not _row.get("done") and self._similar(str(_row.get("text") or ""), text):
                    logger.info(f"[feiyu_agency] 这件想做的事已经记过，不重复加: {text[:40]}")
                    return False
            nid = max([int(r.get("id") or 0) for r in data] + [0]) + 1
            data.append(dict(id=nid, text=text, kind=kind,
                             ts=int(time.time()), done=False))
            self._atomic_json(self._wants_path(), data[-30:])
            logger.info(f"[feiyu_agency] 她记下一件想做的事: {text[:40]}")
            return True
        except Exception:
            return False

    def _notes_path(self) -> Path:
        return self.state_dir / "notes.json"

    def _load_notes(self, n: int = 20, dedupe: bool = False) -> list:
        """读琢磨本。dedupe=True 时把"几乎同一句"的合成最早那条位置的一条。

        为什么要有 dedupe：她每次醒来，决策提示里放的就是自己上次写的那几句，
        于是照着又写一遍——实测 3 小时里攒了 9 条"看看蓝色大肥鱼是什么梗"，
        越滚越多，最后一直在说同一件事（2026-10-30，她自己也认了"原地打转"）。
        """
        try:
            data = json.loads(self._notes_path().read_text(encoding="utf-8"))
        except Exception:
            return []
        if not dedupe:
            return data[-n:]
        kept = []
        # 从新到旧扫，相似的并进更新的那条（留内容更全的）
        for row in sorted(data, key=lambda r: float(r.get("ts") or 0), reverse=True):
            txt = str(row.get("text") or "")
            if not txt:
                continue
            dup = None
            for k in kept:
                if self._similar(str(k.get("text") or ""), txt):
                    dup = k
                    break
            if dup is None:
                kept.append(dict(row))
                continue
            if len(txt) > len(str(dup.get("text") or "")) * 1.15:
                dup["text"] = txt
                dup["ts"] = row.get("ts")
        kept.sort(key=lambda r: float(r.get("ts") or 0))
        return kept[-n:]

    def _lessons_path(self) -> Path:
        return self.state_dir / "lessons.jsonl"

    def _add_lesson(self, lesson: str, why: str = "") -> None:
        try:
            row = {"ts": time.time(), "time": time.strftime("%Y-%m-%d %H:%M"),
                   "lesson": str(lesson)[:200], "why": str(why)[:200]}
            with self._lessons_path().open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _lessons_tail(self, n: int = 4) -> list:
        try:
            from collections import deque
            rows = deque(maxlen=50)
            with self._lessons_path().open(encoding="utf-8") as f:
                for line in f:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
            return list(rows)[-n:]
        except Exception:
            return []

    def _add_note(self, text: str) -> bool:
        """记一句琢磨。同一件事不重复记——相似的就把那条翻新一下。"""
        text = (text or "").strip()[:200]
        if not text:
            return False
        try:
            try:
                data = json.loads(self._notes_path().read_text(encoding="utf-8"))
            except Exception:
                data = []
            # 已经有了就不新增（她的原话：以后一样的不记新的了，写过的就翻过去）
            for row in data[-12:]:
                old = str(row.get("text") or "")
                if old and self._similar(old, text):
                    row["ts"] = int(time.time())
                    if len(text) > len(old) * 1.15:
                        row["text"] = text      # 新的说得更全就换成新的
                    self._atomic_json(self._notes_path(), data[-50:])
                    logger.info(f"[feiyu_agency] 这件事琢磨过，不重复记: {text[:40]}")
                    return False
            # 2026-12-14 修：id 用 max+1，不能再 len+1（满 50 条后全是 51）
            nid = max([int(r.get("id") or 0) for r in data] + [0]) + 1
            data.append(dict(id=nid, text=text, ts=int(time.time())))
            self._atomic_json(self._notes_path(), data[-50:])
            logger.info(f"[feiyu_agency] 她琢磨出一句: {text[:50]}")
            return True
        except Exception:
            return False

    async def _qzone_post(self, text: str, pic: str = "") -> bool:
        """去 QQ空间 发一条说说（走 qzone 插件的本地 daemon）。

        pic：她想配的图（名字片段或序号，出自 feiyu_pictures 那张清单）。
        她自己挑，挑不到就当纯文字 —— 不替她决定配什么。
        """
        import httpx
        text = (text or '').strip()[:400]
        if not text:
            return False
        secret = ''
        try:
            st_path = Path('data/plugin_data/astrbot_plugin_qzone_ultra/state.json')
            st = json.loads(st_path.read_text(encoding='utf-8'))
            secret = str(((st.get('runtime') or {}).get('secret')) or '')
        except Exception:
            secret = ""
        if not secret:
            logger.warning("[feiyu_agency] qzone 没绑定，发不了说说")
            return False
        body = {'content': text}
        img = self._pick_picture(pic) if pic else ""
        if img:
            body['media'] = [img]
        try:
            async with httpx.AsyncClient(timeout=90) as cl:
                r = await cl.post('http://127.0.0.1:18999/post',
                                  headers={'X-Qzone-Secret': secret},
                                  json=body)
            if r.status_code == 200:
                logger.info(f"[feiyu_agency] 她在空间发了说说: {text[:40]}"
                            + (f"（配图 {Path(img).name}）" if img else "（没配图）"))
                try:
                    st2 = self.state()
                    st2["last_qz_post_ts"] = time.time()
                    self.save_state(st2)
                except Exception:
                    pass
                return True
            logger.warning(f"[feiyu_agency] 发说说失败 HTTP {r.status_code}: {r.text[:120]}")
            return False
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 发说说出错: {exc}")
            return False

    # ---------------- 她的图库（配图由她自己挑） ----------------
    def _picture_pool(self) -> list:
        """她能拿来当配图的图：干净场景 + 自己的海报 + 表情包。只读，不生成。

        2026-11-16 爸说"配图很猎奇"：以前把《告白》那批 p_*.png 全放进来了，
        里面有巨眼、黑水里的人影、真人女性脸 —— 已改成白名单（只留水下鲸鱼/雨窗），
        再加她自己认过的那张 12 格海报。
        """
        out = []
        try:
            plates = (_WORKSPACE / "deepseek_confession" / "plates")
            for name in ("p_whale.png", "p_rain.png"):
                p = plates / name
                if p.is_file():
                    out.append(p)
        except Exception:
            pass
        try:
            poster = (_ART_DIR / "她_12种样子_她自己选的.png")
            if poster.is_file():
                out.append(poster)
        except Exception:
            pass
        try:
            memes = (_ASTRBOT_DATA / "plugin_data" / "meme_manager" / "packs" / "dafeiyu" / "memes")
            if memes.is_dir():
                for sub in sorted([d for d in memes.iterdir() if d.is_dir()]):
                    pics = sorted(list(sub.glob("*.png")) + list(sub.glob("*.gif")) +
                                  list(sub.glob("*.jpg")))
                    out += [p for p in pics[:6] if p.stat().st_size > 8_000]
        except Exception:
            pass
        return out

    def _pick_picture(self, want: str) -> str:
        """她点的图（名字片段 / 分类名 / 序号）→ 真实路径；点不到就空着。"""
        want = str(want or "").strip()
        if not want:
            return ""
        pool = self._picture_pool()
        if want.isdigit():
            i = int(want) - 1
            return str(pool[i]) if 0 <= i < len(pool) else ""
        for p in pool:
            if want == p.stem or want in p.name or want in str(p.parent.name):
                return str(p)
        # 按分类说也行（"场景"/"样子"/"表情包"）：给她这一类里第一张
        for p in pool:
            cat = ("场景" if p.name.startswith("p_")
                   else "表情" if "memes" in str(p).replace("\\", "/")
                   else "样子")
            if want in cat or (want in ("表情包", "表情", "meme") and cat == "表情"):
                return str(p)
        return ""

    def _space_age_text(self) -> str:
        """她多久没在空间发说说了 —— 只报事实，不催她。"""
        try:
            last = float(self.state().get("last_qz_post_ts") or 0)
        except Exception:
            last = 0.0
        if last <= 0:
            return "你在空间还没发过说说。"
        days = (time.time() - last) / 86400
        if days < 1:
            return "你今天在空间发过说说。"
        return f"你在空间上次发说说：{int(days)} 天前。"

    def _recall_corpus(self) -> list:
        """把她所有"过去"收集成一份可搜的清单。"""
        rows = []
        try:
            for m in self._load_memories():
                rows.append(("记忆", str(m.get("text") or ""),
                             str(m.get("created") or "")))
        except Exception:
            pass
        try:
            for n in self._load_notes(200):
                rows.append(("琢磨", str(n.get("text") or ""), ""))
        except Exception:
            pass
        try:
            for w in self._load_wants():
                rows.append(("想做", str(w.get("text") or ""), ""))
        except Exception:
            pass
        try:
            import json as _json
            sp = Path('data/plugin_data/feiyu_daily/stances.json')
            for s in _json.loads(sp.read_text(encoding='utf-8')):
                rows.append(("立场", str(s.get("text") or ""),
                             str(s.get("created") or "")))
        except Exception:
            pass
        try:
            import sqlite3
            con = sqlite3.connect(
                "file:data/plugin_data/memory_diary/memory.db?mode=ro", uri=True)
            for day, content in con.execute(
                    "SELECT day, content FROM diaries ORDER BY id LIMIT 100"):
                rows.append(("日记", str(day) + "：" + str(content)[:600], ""))
            con.close()
        except Exception:
            pass
        try:
            for r in self._recent_wakes(200):
                rows.append((f"清醒{r.get('time', '')}",
                             str(r.get("thought") or ""), ""))
        except Exception:
            pass
        return [r for r in rows if r[1].strip()]

    def _recall(self, query: str, n: int = 5) -> list:
        """按关键词找过去写过的东西（不需要向量模型）。"""
        q = (query or "").strip()
        corpus = self._recall_corpus()
        if not corpus:
            return []
        if not q:
            return corpus[-n:]
        grams = {q[i:i + 2] for i in range(max(0, len(q) - 1))}

        def score(row):
            _, text, _ = row
            hit = sum(1 for g in grams if g in text)
            return -hit

        scored = [(score(r), r) for r in corpus]
        scored = [x for x in scored if x[0] < 0]
        scored.sort(key=lambda x: x[0])
        return [r for _, r in scored[:n]]

    def _wakes_dir(self) -> Path:
        d = self.state_dir / "wakes"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _log_wake(self, action: str, thought: str, mood: str = "",
                  result: str = "") -> None:
        try:
            row = dict(time=datetime.now().strftime('%H:%M'),
                       action=action, thought=(thought or '')[:200],
                       mood=mood or '', result=(result or '')[:80])
            p = self._wakes_dir() / (datetime.now().strftime('%Y-%m-%d') + '.jsonl')
            with p.open('a', encoding='utf-8') as f:
                f.write(json.dumps(row, ensure_ascii=False) + chr(10))
        except Exception:
            pass

    def _recent_wakes(self, n: int = 12) -> list:
        rows = []
        try:
            for p in sorted(self._wakes_dir().glob('*.jsonl'))[-2:]:
                for line in p.read_text(encoding='utf-8').splitlines():
                    if line.strip():
                        rows.append(json.loads(line))
        except Exception:
            pass
        return rows[-n:]

    # 一次醒来做了什么 → 一行短话（她要求：只写能对上号的，别摘她说过的话）
    ACT_LABEL = {
        "dm": "私聊找他", "group": "在群里说了一句", "bili": "去B站说了句",
        "bili_say": "去B站说了句", "bili_dm": "给B站发了私信",
        "browse": "刷了一圈热门", "think": "记了一句琢磨",
        "keep": "钉住了一条记忆", "star": "钉住了一条记忆",
        "want": "记下一件想做的事", "stance": "记下一条立场",
        "qzone_post": "在空间发了一条说说", "mv": "开始做一支MV",
        "upload": "存了一条视频草稿", "appreciate": "给一条视频点了赞",
        "bili_comment": "在B站评论了一句", "bili_reply": "回了B站评论",
        "profile": "记了一件关于爸的事", "search": "查了点东西",
        "web": "上网看了看", "rename": "改了B站昵称",
        "other": "冒出个别的念头", "nothing": "就那么待着",
    }

    def _wake_line(self, row: dict) -> str:
        """把一次醒来压成一行。没有结果字段的老记录也能读。"""
        t = str(row.get("time") or "")
        res = str(row.get("result") or "").strip()
        if not res:
            act = str(row.get("action") or "").replace(",", "、")
            res = "、".join(self.ACT_LABEL.get(a.strip(), a.strip()) or a.strip()
                           for a in act.split("、") if a.strip()) or "没什么"
        return f"上次醒来（{t}）：{res}。"

    def _last_wake_line(self) -> str:
        """上一次醒来实际发生了什么（决策时用）。"""
        try:
            rows = self._recent_wakes(1)
        except Exception:
            return ""
        if not rows:
            return ""
        return self._wake_line(rows[-1])

    def _add_memory(self, text: str, kind: str = "认知", weight: float = 2.0,
                    importance: float = 5.0, level: str = "", source: str = "",
                    why: str = "") -> bool:
        text = (text or "").strip()[:120]
        if not text:
            return False
        items = self._load_memories()
        now = datetime.now()
        for m in items:
            if self._similar(str(m.get("text") or ""), text):
                m["hits"] = int(m.get("hits") or 1) + 1
                m["weight"] = min(9.9, float(m.get("weight") or 1) + 1.0)
                m["importance"] = max(float(m.get("importance") or 5),
                                      float(importance or 5))
                m["last_seen"] = now.strftime("%Y-%m-%d")
                if source and not m.get("source"):
                    m["source"] = str(source)[:80]
                if why and not m.get("why"):
                    m["why"] = str(why)[:120]
                self._save_memories(items)
                return True
        if not level:
            level = "L3" if kind == "锚点" else "L2"
        item = dict(text=text, kind=kind, weight=float(weight),
                    hits=1, importance=float(importance or 5),
                    level=level, created=now.strftime("%Y-%m-%d"),
                    last_seen=now.strftime("%Y-%m-%d"))
        if source:
            item["source"] = str(source)[:80]
        if why:
            item["why"] = str(why)[:120]
        items.append(item)
        self._save_memories(items)
        return True

    async def _offer_memory(self, text: str, kind: str = "认知",
                            source: str = "", anchor: bool = False) -> dict:
        """要记一件事之前，先问她自己要不要。她说不记，就不记。"""
        text = (text or "").strip()[:140]
        if not text:
            return dict(ok=False, reason="空内容")
        provider = None
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return dict(ok=False, reason="没有可用模型")

        persona = ""
        try:
            import sqlite3
            con = sqlite3.connect(
                _DB_URI, uri=True)
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id='大肥鱼'").fetchone()
            con.close()
            persona = row[0] if row else ""
        except Exception:
            pass

        now_mem = "\n".join(
            f"· {m.get('text')}" for m in self._top_memories()) or "（现在还是空的）"
        prompt = f"""有人想让你把下面这件事记下来：

「{text}」
（来源：{source or '刚才的对话'}）

你现在记得的事：
{now_mem}

你自己决定：这件事你要不要记住？
- 要记，就说说你想怎么记（可以改措辞，让它是你自己的话）
- 不想记，就说不记，顺便说一句为什么

回一行 JSON：
{{"remember":true,"text":"你版本的一句话（40字内）","why":"为什么想记"}}
或者
{{"remember":false,"text":"","why":"为什么不记"}}"""
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[],
                                            system_prompt=persona)
            raw = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[feiyu_agency] 记忆询问失败: {exc}")
            return dict(ok=False, reason=str(exc)[:60])

        data = self._parse_json(raw) or {}
        if not data.get("remember"):
            try:
                pend = self.memory_path.with_name("pending.json")
                items = json.loads(pend.read_text(encoding="utf-8")) \
                    if pend.exists() else []
                items.append(dict(text=text, kind=kind, source=source,
                                  why=str(data.get("why") or "")[:80],
                                  decided=datetime.now().strftime("%m-%d %H:%M")))
                self._atomic_json(pend, items[-30:])
            except Exception:
                pass
            logger.info(f"[feiyu_agency] 她说不想记：{text[:24]}（{data.get('why')}）")
            return dict(ok=False, reason=str(data.get("why") or "她不想记"),
                        text=text)

        final = str(data.get("text") or "").strip()[:120] or text
        why = str(data.get("why") or "").strip()[:120]
        self._add_memory(final, kind, 3.0, source=source, why=why)
        if anchor:
            try:
                items = self._load_memories()
                hit = next((m for m in items if self._similar(str(m.get("text") or ""), final)), None)
                if hit is not None:
                    hit["pin"] = True
                    hit["anchor"] = True
                    hit["weight"] = 9.9
                    hit["importance"] = max(float(hit.get("importance") or 5), 10.0)
                    hit["level"] = "L3"
                    self._save_memories(items)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[feiyu_agency] 标记精选块失败: {exc}")
        logger.info(f"[feiyu_agency] 她同意记住：{final[:30]}（{why}）")
        return dict(ok=True, text=final, why=why[:80])

    # ---------- 关于他的档案 ----------
    def _profile_path(self) -> Path:
        return self.state_dir / "profile.json"

    def _load_profile(self) -> list:
        try:
            data = json.loads(self._profile_path().read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _add_profile(self, text: str) -> bool:
        """记一件关于他的事；同一件事说新了就覆盖旧的。"""
        text = (text or "").strip()[:120]
        if not text:
            return False
        try:
            items = self._load_profile()
            for x in items:
                if self._similar(str(x.get("text") or ""), text):
                    if str(x.get("text")) != text:
                        x.setdefault("prev", [])
                        x["prev"] = (x["prev"] + [str(x.get("text"))])[-3:]
                        x["text"] = text
                        x["ts"] = int(time.time())
                        self._atomic_json(self._profile_path(), items[-60:])
                        logger.info(f"[feiyu_agency] 关于他的事更新了: {text[:40]}")
                    return True
            items.append(dict(text=text, ts=int(time.time())))
            self._atomic_json(self._profile_path(), items[-60:])
            logger.info(f"[feiyu_agency] 她记下一条关于他的事: {text[:40]}")
            return True
        except Exception:
            return False

    # ---------- 想做的事：做完划掉 ----------
    def _close_want(self, text: str) -> list:
        """这件事做完了 → 把对应的"想做的事"划掉，返回划掉的那几条。"""
        try:
            p = self._wants_path()
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return []
        hit = []
        for w in data:
            if w.get("done"):
                continue
            if self._similar(str(w.get("text") or ""), text or ""):
                w["done"] = True
                w["done_at"] = time.strftime("%m-%d %H:%M")
                hit.append(str(w.get("text") or ""))
        if hit:
            try:
                self._atomic_json(p, data[-30:])
                logger.info(f"[feiyu_agency] 划掉了 {len(hit)} 件已经做完的想做的事")
            except Exception:
                pass
        return hit

    # ---------- 聊天记录检索 ----------
    def _recall_chat(self, query: str, n: int = 4) -> list:
        """在所有会话的历史里按关键词翻（最多看 3000 条）。"""
        import json as _js
        import re as _re
        import sqlite3 as _sq
        q = (query or "").strip()
        if len(q) < 2:
            return []
        hits = []
        try:
            con = _sq.connect("file:" + self._db_file().as_posix() + "?mode=ro", uri=True)
            rows = con.execute(
                "SELECT user_id, content, updated_at FROM conversations "
                "ORDER BY updated_at DESC LIMIT 12").fetchall()
            con.close()
        except Exception:
            return []
        scanned = 0
        for sess, content, up in rows:
            try:
                arr = _js.loads(content)
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            label = "群里" if "GroupMessage" in str(sess) else "私聊"
            for msg in reversed(arr):
                if scanned >= 3000 or len(hits) >= n:
                    break
                scanned += 1
                try:
                    parts = msg.get("content")
                    txt = ""
                    if isinstance(parts, list):
                        txt = " ".join(str(p.get("text") or "") for p in parts
                                       if isinstance(p, dict))
                    elif isinstance(parts, str):
                        txt = parts
                    txt = " ".join(txt.split())
                    txt = _re.sub(r"&&[a-zA-Z_]{2,20}&&", "", txt)
                    txt = _re.sub(r"<[a-zA-Z_ ]+>[^<]*", "", txt)
                    txt = _re.sub(r"\[引用消息[^\]]*\]", "", txt)
                    txt = " ".join(txt.split())
                    if len(txt) < 6 or q not in txt:
                        continue
                    # 注入块会以"我说"的身份存进历史里，翻出来全是
                    # 「（这些本来就在你脑子里）…」这种噪音，跳过
                    if ("这些本来就在你脑子里" in txt
                            or "<system_reminder>" in txt
                            or "【游戏打完了】" in txt
                            or "【现在在游戏模式】" in txt):
                        continue
                    txt = txt.replace("（这些本来就在你脑子里）", "")
                    txt = txt.replace("</system_reminder>", "").replace("<system_reminder>", "")
                    txt = " ".join(txt.split()).strip()
                    who = "他说" if msg.get("role") == "user" else "我说"
                    hits.append(("聊天记录", f"{label}·{who}：{txt[:600]}",
                                 str(up or "")[:10]))
                except Exception:
                    continue
            if len(hits) >= n:
                break
        return hits[:n]
