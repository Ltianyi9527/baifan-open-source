import asyncio
import json
import os
from datetime import datetime
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.star import Context, Star, register


@register("task_notify", "Seuur", "任务完成通知", "0.2.0")
class TaskNotify(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self._task = None
        cfg = config or {}
        watch_dir = str(cfg.get("watch_dir") or os.environ.get("TASK_NOTIFY_WATCH_DIR", "") or "").strip()
        self.watch_dir = Path(watch_dir).expanduser() if watch_dir else None
        self.owner_umo = str(cfg.get("owner_umo") or os.environ.get("TASK_NOTIFY_OWNER_UMO", "") or "").strip()
        self.pattern = str(cfg.get("pattern") or os.environ.get("TASK_NOTIFY_PATTERN", "*.glb") or "*.glb")
        self.label = str(cfg.get("label") or os.environ.get("TASK_NOTIFY_LABEL", "文件") or "文件")
        data_dir = Path(__file__).resolve().parents[2]
        state_dir = data_dir / "plugin_data" / "task_notify"
        self.state_dir = state_dir
        self.flag = state_dir / "notified.flag"
        self.baseline_path = state_dir / "baseline.json"

    async def initialize(self):
        if not self.watch_dir or not self.watch_dir.is_dir():
            logger.warning("[task_notify] watch_dir 未配置或不存在，监视未启动")
            return
        if not self.owner_umo:
            logger.warning("[task_notify] owner_umo 未配置，监视未启动")
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if not self.baseline_path.exists():
            existing = sorted(str(p) for p in self.watch_dir.rglob(self.pattern))
            self.baseline_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        self._task = asyncio.create_task(self._watch())
        logger.info("[task_notify] 已启动，监视 %s（模式 %s）", self.watch_dir, self.pattern)

    async def terminate(self):
        if self._task:
            self._task.cancel()

    async def _watch(self):
        while True:
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                if self.flag.exists():
                    await asyncio.sleep(30)
                    continue
                baseline = set(json.loads(self.baseline_path.read_text(encoding="utf-8")))
                files = sorted(
                    [p for p in self.watch_dir.rglob(self.pattern) if str(p) not in baseline],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if files:
                    p = files[0]
                    size_mb = p.stat().st_size / (1024 * 1024)
                    when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%H:%M:%S")
                    msg = (
                        f"任务好了：新的{self.label}已生成。\n"
                        f"文件：{p.name}\n"
                        f"大小：{size_mb:.1f} MB\n"
                        f"时间：{when}\n"
                        f"目录：{self.watch_dir}"
                    )
                    ok = await self.context.send_message(
                        self.owner_umo, MessageChain().message(msg)
                    )
                    if ok:
                        self.flag.write_text(
                            datetime.now().isoformat() + "\n" + str(p),
                            encoding="utf-8",
                        )
                        logger.info("[task_notify] 已通知：%s", p)
                    else:
                        logger.warning("[task_notify] 发送失败，稍后重试")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[task_notify] 监视异常")
            await asyncio.sleep(15)
