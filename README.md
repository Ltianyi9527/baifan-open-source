# 可开源项目 · 整理包

这是白饭相关四个项目的公开整理：MV 工程、AstrBot 本地小插件、自动 MV 工具，以及 AstrBot 自主行为插件快照。

- B站成片：【开源】白饭使用说明书｜她不是客服，她叫白饭 — https://www.bilibili.com/video/BV1DWmQzeEmS
- 开源仓库：https://github.com/Ltianyi9527/baifan-open-source

| 目录 | 内容 | 许可 | 状态 |
| --- | --- | --- | --- |
| [baifan-mv](baifan-mv) | 《白饭使用说明书》MV 工程：口播、配乐、画面、封面、成片和素材 | 代码 MIT；立绘/AI 声音见仓库内 NOTICE | 脚本可运行；已抽帧、混音、编译检查；第三方美术/AI 声音授权见 NOTICE |
| [astrbot-local-plugins](astrbot-local-plugins) | 7 个本地 AstrBot 小插件（上下文图片瘦身、内部标记清理、好友提醒、任务通知、统计、记忆日记、B站日常） | MIT | 已去掉 QQ 号/私有路径/密钥默认值；全部编译/导入通过；部分插件需配置后使用 |
| [auto-mv](auto-mv) | 通用“音频 + 背景 + 标题 → MV”合成工具；不含翻唱、TTS、B站上传 | MIT | 已自测生成视频与封面 |
| [astrbot-feiyu-agency](astrbot-feiyu-agency) | 约 1.48 万行的 AstrBot 自主时间插件快照 | MIT | 已替换个人路径、QQ 号、B站房间号和主人昵称；导入/编译通过；**仍是个人化快照，提示词与外部依赖说明见该目录 README**；2026-12-17 同步语音引导和精选块记忆 |

## 最近同步（2026-12-17）

这次更新了 [astrbot-feiyu-agency](astrbot-feiyu-agency) 里两个已有能力，其他目录没动：

- 语音引导：允许用顿号、省略号、叠词和句尾语气词来带语气，不堆声音标签。
- 记忆：记忆可以带“为什么/来源”；钉住的精选块固定注入在记忆最前（最多 8 条，可用 feiyu_anchor 解开）；夜间回顾最多选一条精选块，跳过身份定义式内容；明确说过的不喜欢、讨厌、底线不会被自动改写，self_model 仍可编辑。

## 已做的检查

- 四个目录所有 `.py` 已做编译检查（`py_compile`）。
- 所有 `.json` 通过 JSON 解析；8 个 AstrBot `metadata.yaml` 通过 YAML 解析。
- AstrBot 插件（本地小插件 7 个 + agency 1 个）在 AstrBot 环境下的导入测试通过。
- `baifan-mv`：在开源副本里重新渲了一张静帧，并用自带口播 wav 重新混出 `audio/mix.wav`；工作正常。
- `auto-mv`：用 6 秒测试音频 + 图片背景合成 mp4 并抽取封面，解码通过，中文标题渲染正常。
- 已扫描常见隐私项：原 QQ 号、B站直播间号、个人 Windows 路径、用户名、`sk-` 形式的 key 均未出现在整理后的文件里（LICENSE 与元数据中的作者名 Seuur 除外；需要的话可改）。
- 2026-12-17 同步后复核：16 个 Python 文件编译通过、agency 导入通过、7 个 JSON / 8 个 YAML 解析通过；新增行隐私扫描通过。

## 授权与使用注意

1. **第三方美术/声音**：`baifan-mv` 里的 2D 白饭立绘、表情图（含表情包/梗图素材）、TTS 口播声音，以及成片/封面中对应画面，不是 MIT 代码许可可以覆盖的；见 `baifan-mv/NOTICE.md`。如果不确定授权，最稳妥是只公开代码/脚本，把 `assets/`、`audio/voice/`、`out/` 从公开仓库里排除。
2. **agency 的个人化内容**：它仍然包含大量“爸 / 大肥鱼 / 白饭”语气提示词、某些特定功能（MC、直播、空间、B站、语音服务、本地脚本）和硬编码的人格 id；请通读一遍 `main.py`，必要时改成人格/配置驱动。部分功能依赖没有放进仓库的外部脚本或服务。
3. **版权名字**：LICENSE 目前写的是 `Copyright (c) 2026 Seuur`，改成你想要的署名即可。
4. **不要把配置/数据发上去**：外部 API Key、B站 SESSDATA/bili_jct、Cookie、`data_v4.db`、`plugin_data/` 下的记忆/日记/会话数据都不在这些目录里，但以后跑起来也不要提交。
5. 这些目录彼此独立；本仓库把它们放在同一个仓库里，也可以按需拆成四个独立仓库。

## 目录彼此关系

- `baifan-mv` 是最终成片工程；
- `auto-mv` 是从同类 MV 流水线里抽出来的通用合成工具；
- `astrbot-local-plugins` 是通用小工具合集；
- `astrbot-feiyu-agency` 是最大、最个人化的插件本体，和上面三个不是同一个项目，可单独按节奏公开。
