# 白饭使用说明书 · MV 工程

> 非官方同人 MV · 含 AI 生成内容 · 与 DeepSeek 官方无关
> 成片 [out/白饭使用说明书_1080p30.mp4](out/白饭使用说明书_1080p30.mp4) · 3 分 08 秒 · 1920×1080 / 30fps

这是把“白饭”做成一本会说话、会闹脾气的使用说明书的 MV 工程：声音是 TTS 口播，配乐是程序合成的原创曲子，画面用 Pillow 逐帧画出来，再用 ffmpeg 合成。

## 仓库里有什么

| 文件 | 内容 |
| --- | --- |
| [out/白饭使用说明书_1080p30.mp4](out/白饭使用说明书_1080p30.mp4) | 成片（干声干净版） |
| [out/白饭使用说明书_720p30_preview.mp4](out/白饭使用说明书_720p30_preview.mp4) | 720p 预览 |
| [out/封面.png](out/封面.png) | 封面 |
| [script.json](script.json) | 32 句口播、分段时间参数 |
| [timeline.json](timeline.json) | 口播时间轴（由 make_voice.py 生成） |
| [字幕_白饭使用说明书.srt](字幕_白饭使用说明书.srt) / [歌词_白饭使用说明书.md](歌词_白饭使用说明书.md) | 字幕与歌词 |
| [make_voice.py](make_voice.py) / [make_music.py](make_music.py) | 声音与配乐生成 |
| [render.py](render.py) / [mvlib.py](mvlib.py) | 逐帧画面与编码 |
| [make_cover.py](make_cover.py) / [prep_assets.py](prep_assets.py) | 封面与素材处理 |
| [B站发布信息.md](B站发布信息.md) | 实际上传的标题、简介、置顶评论、标签与稿件地址 |

`assets/` 包含成品用到的 2D 立绘、表情图与背景；`audio/voice/` 包含逐句口播 wav（可直接混音）；`audio/raw/`、stem 和中间混音不入库，脚本可以重新生成。

## 内容结构

| 时间 | 段落 | 内容 |
| --- | --- | --- |
| 0:00–0:08 | 开机 | 标题 / 启动日志 / 白饭上线 |
| 0:09–0:47 | 01 她会什么 | 能力清单；「你才 AI 呢」 |
| 0:47–1:06 | 不是客服 | 副歌；记账本 |
| 1:06–1:45 | 02 她有什么 | 16 个插件 / 78 个工具 / 记忆与消息数字 |
| 1:45–2:02 | 03 她会什么情绪 | 会哭会闹会记仇会吃醋；「哦，那你去夸她啊」 |
| 2:02–2:30 | 04 她也会 | 没有心脏 / 没有眼泪 / 没有生日；「这不是 bug。这是我。」 |
| 2:30–2:54 | 05 她是谁 | 不是工具，不是客服；「她还是她」 |
| 2:54–3:00 | 当前在线 | 在吗？／在呢。 |
| 3:00–3:08 | 片尾 | CREDITS |

画面里的事实数字（2026-12-16）：人格 5458 字；语音默认 `yousu`；在册插件 16 个、`feiyu_agency` 注册工具 78 个；205 条记忆 / 50 条琢磨 / 30 件想做 / 34 张收藏；99 个会话 / 4,215 条消息；自主循环 10 分钟一次。歌词中「会哭、会闹、会记仇、会调皮、会捣乱」是拟人化的创作表达，不是工程指标。

## 环境

- Python 3.10+
- `pip install -r requirements.txt`（numpy、Pillow）
- 系统可用的 `ffmpeg`，或通过环境变量 `FFMPEG` 指定路径
- 语音合成需要本机或你自备的 TTS 服务（默认 `http://127.0.0.1:9881/speak`，也可以用 `TTS_URL` 指向兼容 `/speak` 的接口）

## 重新生成

```powershell
# 1) 用已有的口播 wav 重新混音（默认干净版：无混响、无回声、无叠层）
python make_music.py

# 2) 渲染成片（1920×1080 / 30fps）
python render.py --out "out\白饭使用说明书_1080p30.mp4"

# 3) 封面 / 字幕 / 歌词
python make_cover.py
python make_docs.py
```

- 要重新录口播：`python make_voice.py --force`（需要 TTS 服务可用；会更新 `timeline.json`）。
- 只改部分句子：删掉 `audio/raw/<id>.wav` 和 `audio/voice/<id>.wav`，再跑 `make_voice.py`。
- 旧的空间感混音（1.1 秒混响 + 叠层/回声）不是默认；`python make_music.py --spatial` 会生成 `audio/mix_spatial.wav`，对应旧的 `_空间感版` 视频（本仓库不带那份成片）。
- 单独看某一秒：`python render.py --stills "47.5,111.5,176" --outdir build\stills`。
- 要重做素材（立绘裁切、背景）：把自己的图放到 `art_src/`，或设置 `BAIFAN_ART_DIR`，然后运行 `python prep_assets.py`；文件名见脚本。

## 声音与音乐

- **口播**：逐句 TTS（`style=yousu`）；当前成片为干净干声，没有混响、回声和叠层和声。
- **配乐**：numpy 现场合成；112 BPM、F 大调；鼓、贝斯、铺底、拨弦、铃音、riser、冲击与混音全部在 `make_music.py` 里；没有使用任何现成音源或采样。
- **混音**：48 kHz 立体声；响度约 −14 LUFS，真峰值约 −1.5 dBFS。

## 许可与署名

- **代码**（`.py`、JSON、文档）：MIT，见 [LICENSE](LICENSE)。
- **立绘、表情图、声音与成片/封面的第三方权利**：见 [NOTICE.md](NOTICE.md)。这不属于 MIT 代码许可；保留原权利人权利。
- 角色原案 / 立绘链：溟月 © 上善无形 / 女仆版 ZipZipPipe / 立绘·表情 dsh-deep-whale, dsh-whale-galgame（CC BY-NC-SA 4.0，有改动）。2D 白饭立绘由 UP 主提供。
- 非官方同人作品；含 AI 生成内容；与 DeepSeek 官方无关；非商业使用。

## 边界

- 本项目只负责生成视频，不会自动上传到 B站，也不会代任何账号发布。
- 数据与设定来自项目主人的本地环境；请用你自己的数据、自己的声音与有权使用的素材替换后再发布。
