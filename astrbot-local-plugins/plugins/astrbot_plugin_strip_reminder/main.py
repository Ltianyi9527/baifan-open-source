"""兜底插件：把不该出现在正文里的内部标记从发送内容中剥离。

背景（2026-10-26）：burst 插件会在合并消息里插 <system_reminder>，
模型看到正文带标签就学着往外吐，导致回复里出现
  <system_reminder>Current datetime: ...</system_reminder>
burst 已修（不再重复插），但历史里已污染，模型会照着自己旧输出学。
所以这里在发送前统一剥一层。
"""
import re

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.message.components import Plain

# 需要从正文里剥掉的内部标记
PATTERNS = [
    # <system_reminder>...</system_reminder>
    re.compile(r"<system_reminder>.*?</system_reminder>", re.S | re.I),
    # 半截的
    re.compile(r"</?system_reminder>", re.I),
    # 引用块标签（AstrBot 自己会处理引用，正文里不该有）
    re.compile(r"</?Quoted Message>", re.I),
    # 工具调用痕迹
    re.compile(r"<tool_use>.*?</tool_use>", re.S | re.I),
    re.compile(r"<function_call>.*?</function_call>", re.S | re.I),
    # 裸露的表情分类标记（meme_manager 会自己摘，兜一层）
    re.compile(r"&&[a-z_]{2,20}&&"),
    # 兜底：任何以 {"id": "call_ 开头的 JSON 对象（工具调用回显）
    re.compile(r'\{\s*"id"\s*:\s*"call_[^\n]*?\}\s*(?=\{|$)', re.S),
]


def strip_call_json(text: str) -> str:
    """按大括号配平剥掉以 {"id": "call_ 开头的 JSON 对象（正则可能不够）。"""
    out = []
    i = 0
    n = len(text)
    marker = '{"id": "call_'
    marker2 = '{"id":"call_'
    while i < n:
        j = text.find(marker, i)
        k = text.find(marker2, i)
        if j < 0 or (0 <= k < j):
            j = k
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j])
        depth = 0
        in_str = False
        esc = False
        pos = j
        while pos < n:
            ch = text[pos]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        pos += 1
                        break
            pos += 1
        i = pos
    return "".join(out)


class Main(star.Star):
    def __init__(self, context, config=None):
        super().__init__(context, config)

    @filter.on_decorating_result()
    async def strip_internal_markers(self, event: AstrMessageEvent):
        result = event.get_result()
        if not result or not result.chain:
            return
        changed = 0
        for comp in result.chain:
            if not isinstance(comp, Plain):
                continue
            text = getattr(comp, "text", "") or ""
            new = text
            for pat in PATTERNS:
                new = pat.sub("", new)
            # 大括号配平剥工具调用 JSON（正则处理不了嵌套）
            if '"call_' in new:
                new = strip_call_json(new)
            new = re.sub(r"\n{3,}", "\n\n", new).strip()
            if new != text:
                comp.text = new
                changed += 1
        # 全被剥空就把这条结果丢掉，别发空气泡
        if changed:
            alive = [
                c for c in result.chain
                if not (isinstance(c, Plain) and not (getattr(c, "text", "") or "").strip())
            ]
            if not alive:
                result.chain = []
