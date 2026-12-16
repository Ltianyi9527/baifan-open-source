# AstrBot 本地小插件

从个人 AstrBot 部署里抽出来的 7 个本地插件。所有插件共享 AstrBot 的插件 API，代码用 MIT 许可（见 [LICENSE](LICENSE)）。

> 这些插件原本是围绕一个个人助手（白饭/大肥鱼）写的，去掉的是账号、私有路径和密钥；部分命名和提示词仍带有原来的角色语气。想通用化的话，改 `metadata.yaml`、`@register` 和提示词即可。

## 插件列表

| 目录 | 作用 | 额外依赖 |
| --- | --- | --- |
| [astrbot_plugin_ctx_trim](plugins/astrbot_plugin_ctx_trim) | 把上下文历史里的图片缩到 256px / JPEG q40，当前消息的图不动；减轻上传图片拖慢每轮请求的问题。 | Pillow |
| [astrbot_plugin_strip_reminder](plugins/astrbot_plugin_strip_reminder) | 发送前剥掉 `<system_reminder>`、`<Quoted Message>`、工具调用残留、裸露的 `&&分类&&` 等内部标记；剥空就丢弃消息。 | — |
| [astrbot_plugin_social_watch](plugins/astrbot_plugin_social_watch) | 好友申请转给管理员、等管理员回复同意/拒绝；可选把“有趣”的私聊转发给管理员，并支持退群/删好友命令。 | httpx |
| [astrbot_plugin_task_notify](plugins/astrbot_plugin_task_notify) | 监视指定目录里新出现的文件（默认 `*.glb`），通过 AstrBot 会话通知 owner。 | — |
| [astrbot_plugin_bot_stats](plugins/astrbot_plugin_bot_stats) | 管理员命令“统计 / 数据 / 状态”输出消息量、Token、余额、模型用量、运行状态和插件数，生成一张统计图。 | httpx、Pillow、psutil |
| [astrbot_plugin_memory_diary](plugins/astrbot_plugin_memory_diary) | 按会话缓冲聊天素材，每天整理成一篇第一人称日记；带 WebUI，可授权跨会话读取，并提供 `read_diary` 工具。 | httpx、quart |
| [astrbot_plugin_feiyu_daily](plugins/astrbot_plugin_feiyu_daily) | 每天抓 B站热门并缓存；给 LLM 工具刷热门/看详情/看评论/记立场；可选配 B站登录态发评论。 | httpx |

## 安装

1. 把需要的插件目录复制到 `AstrBot/data/plugins/` 下。
2. 重启 AstrBot，或在 WebUI 插件管理里重载。
3. 在 AstrBot 的插件配置里填写各插件需要的值（见下面）；**不要把填好的配置文件提交到公开仓库**。
4. 部分插件用到了 AstrBot 的内部 API（如 `on_llm_request`、`on_decorating_result`、`register_web_api`、`llm_tool`），请使用和你的 AstrBot 版本匹配的代码；建议至少 AstrBot 4.14。

## 配置

### social_watch

在 AstrBot 插件配置里设置（或使用环境变量）：

- `admin_uin`：管理员 QQ 号（必填）
- `bot_uin`：机器人自己的 QQ 号（可不填，用于避免把机器人私聊转给管理员）
- `forward_dms`：是否开启“有趣私聊转发”
- `bot_name`：通知里显示的机器人名字
- `forward_model`：判断私聊是否值得转发用的 DeepSeek 模型

API Key 从 AstrBot 的 `cmd_config.json` 中取 DeepSeek provider；也支持环境变量 `DEEPSEEK_API_KEY`。不配置 API Key 时只做好友申请提醒，不做私聊筛选。

### task_notify

- `watch_dir`：要监视的目录
- `owner_umo`：接收通知的会话 UMO（如 `qq-napcat:FriendMessage:123456`）
- `pattern`：文件通配符，默认 `*.glb`
- `label`：通知文案里的称呼，默认“文件”

### feiyu_daily

- `owner_qq`：主人 QQ（留空也可以运行；@ / 识别主人相关功能会跳过）
- `owner_bili_uid` / `owner_bili_name`：主人在 B站的身份（可选）
- `bili_sessdata` / `bili_jct`：可选的 B站登录态；**这是敏感信息，只放本地配置**
- 刷 B站公开数据不需要登录；视频音频转写需要本机 `ffmpeg`（或设置 `FFMPEG` 环境变量）和 AstrBot 配置好的 STT provider。

### 其他

- `ctx_trim`、`strip_reminder`：无需配置。
- `bot_stats`：自动读 AstrBot 自己的数据库和配置；DeepSeek 余额接口需要 AstrBot 里配置了 DeepSeek Key。
- `memory_diary`：用 AstrBot 配置的聊天模型生成日记；WebUI 路径由插件 `register_web_api` 注册。

## 许可与说明

- 本仓库的插件代码：**MIT**。
- AstrBot 的插件 API、内部组件和它自带的页面框架属于 AstrBot 项目，按其自身许可使用；本仓库不包含 AstrBot 本体。
- 这些插件是从个人环境整理的，接口行为会随 AstrBot 版本变化；不在所有 AstrBot 版本上验证。使用前先备份数据。
- 没有包含任何 Cookie、API Key、QQ 号、私有路径、聊天记录或用户数据库。
