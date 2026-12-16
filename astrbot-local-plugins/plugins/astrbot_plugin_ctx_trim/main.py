"""把历史上下文里的图片压小（而不是剥掉），既保留她的视觉记忆又不拖慢速度。

背景：实测图片进历史后请求慢 10 倍以上（输入 15k token → 17s），
根因是每次请求要上传 ~9.7MB 的 base64 图片。原先的版本直接剥成 [图]，
速度对了但她也就不记得你发的是什么了。

现在改成：历史图片缩到最长边 256px、JPEG q40 再塞回去。
视觉上够她认出来，体积从 ~200KB 降到 ~5KB。
当前这条消息的图不动，按原样给她看。
"""
import base64
import io

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from PIL import Image

IMG_TYPES = {"image_url", "input_image"}
AUDIO_TYPES = {"audio_url", "input_audio"}
MAX_SIDE = 256
QUALITY = 40


def _shrink_data_url(url: str):
    """把 data:image/...;base64,... 缩小，返回 (新url, 原字节, 新字节)；失败返回 None。"""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    try:
        header, _, b64 = url.partition(",")
        if "base64" not in header:
            return None
        raw = base64.b64decode(b64)
        im = Image.open(io.BytesIO(raw))
        try:
            im.seek(0)
        except Exception:
            pass
        im = im.convert("RGB")
        w, h = im.size
        if max(w, h) <= MAX_SIDE:
            return None  # 本来就小，不动
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=QUALITY, optimize=True)
        new_b64 = base64.b64encode(buf.getvalue()).decode()
        return (f"data:image/jpeg;base64,{new_b64}", len(raw), len(buf.getvalue()))
    except Exception:
        return None


def _walk_image_parts(content, stats):
    """就地压缩 content 里的图片段。stats = [张数, 原字节, 新字节, 剥掉数]。"""
    if not isinstance(content, list):
        return content
    out = []
    for part in content:
        if not isinstance(part, dict):
            out.append(part)
            continue
        ptype = str(part.get("type") or "")
        if ptype in AUDIO_TYPES:
            stats[3] += 1
            out.append({"type": "text", "text": "[语音]"})
            continue
        if ptype not in IMG_TYPES:
            out.append(part)
            continue
        holder = part.get("image_url")
        url = holder.get("url") if isinstance(holder, dict) else holder
        shrunk = _shrink_data_url(url)
        if shrunk:
            new_url, old_sz, new_sz = shrunk
            stats[0] += 1
            stats[1] += old_sz
            stats[2] += new_sz
            if isinstance(holder, dict):
                out.append({**part, "image_url": {**holder, "url": new_url}})
            else:
                out.append({**part, "image_url": {"url": new_url}})
        else:
            # 不是 data URL（本地路径 / http）或压不动 → 保留原样，别删记忆
            out.append(part)
    # 合并相邻的占位文本
    merged = []
    for part in out:
        if (
            isinstance(part, dict)
            and part.get("type") == "text"
            and part.get("text") in ("[语音]",)
            and merged
            and isinstance(merged[-1], dict)
            and merged[-1].get("type") == "text"
            and merged[-1].get("text") == part.get("text")
        ):
            continue
        merged.append(part)
    return merged


class Main(star.Star):
    def __init__(self, context, config=None):
        super().__init__(context, config)

    @filter.on_llm_request()
    async def shrink_history_images(self, event: AstrMessageEvent, req) -> None:
        contexts = getattr(req, "contexts", None)
        if not contexts:
            return
        stats = [0, 0, 0, 0]  # 张数, 原字节, 新字节, 剥掉的语音/异常
        new_ctx = []
        for msg in contexts:
            if not isinstance(msg, dict):
                new_ctx.append(msg)
                continue
            before = msg.get("content")
            after = _walk_image_parts(before, stats)
            if after is not before:
                msg = {**msg, "content": after}
            new_ctx.append(msg)
        if stats[0]:
            req.contexts = new_ctx
            logger.info(
                "[ctx_trim] 压缩历史图 %d 张：%.1f MB → %.1f KB"
                "（当前消息的 %d 张不动）",
                stats[0],
                stats[1] / 1048576,
                stats[2] / 1024,
                len(getattr(req, "image_urls", None) or []),
            )
        elif stats[3]:
            req.contexts = new_ctx
            logger.info("[ctx_trim] 历史里剥掉 %d 条语音", stats[3])
