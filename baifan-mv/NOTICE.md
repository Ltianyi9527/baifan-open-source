# NOTICE / 署名与素材许可

本仓库的 **代码**（`.py` 文件、JSON 配置、时间轴和文档）采用根目录 `LICENSE` 的 MIT 许可。

下列内容**不属于 MIT 代码许可**，保留各自权利人的权利；转载、再发行或商用前请自行确认：

- **2D 白饭立绘 / 表情图 / 12 格图**：由 UP 主提供；`assets/hero.png`、`assets/photo.png`、`assets/chibi_*.png` 以及成片/封面中的相应画面均由这些图裁切/排版而来。
  - 角色原案 / 立绘链：溟月 © 上善无形 / 女仆版 ZipZipPipe / 立绘·表情 dsh-deep-whale, dsh-whale-galgame（CC BY-NC-SA 4.0，有改动）。
  - 12 格图中的部分画面来自网络梗图 / 截图，原始出处与许可未完全核实；如不能确认授权，请从仓库中移除这些图，或换成你有权使用的图。
- **声音**：MV 口播由本机 FeiyuVoice 语音服务（`style=yousu`）生成；相关模型、参考音频和角色声音权利不属于本仓库。发布 AI 生成声音前请按平台要求和所在地区的规则处理。
- **成片 / 封面 / 歌词**：本片是非官方同人作品，含 AI 生成内容，与 DeepSeek 官方无关；基于上述第三方立绘的同人作品建议沿用 CC BY-NC-SA 4.0 的非商业、署名、相同方式共享条件。
- **字体**：Noto Sans SC / Noto Serif SC（SIL Open Font License 1.1）；KaiTi / Consolas 为 Windows 自带字体的引用，不随仓库分发字体文件。
- **本片没有使用任何现成歌曲、采样或其它 MV 的音频素材**；配乐由 `make_music.py` 合成。

如果你只是想开源**代码**，而不是立绘/AI 声音素材，可以在发布前把 `assets/`、`audio/voice/`、`out/` 里的媒体从一个公开分支移除，只保留脚本、`script.json`、`timeline.json` 和文档。
