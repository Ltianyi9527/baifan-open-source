# auto-mv

把一个音频文件 + 标题 + 一张背景图（或一段循环视频）合成一条简单的 MV。  
原先是“翻唱 → 配画面 → 合成 → 上传”个人流水线的最后一段；这里只保留通用、无账号依赖的部分：

- ✅ 音频 + 图片/循环视频背景 + 标题/副标题叠加
- ✅ 背景图片缓慢推近（Ken Burns）
- ✅ 输出 mp4（H.264 + AAC）
- ✅ 可选截一张封面
- ❌ 不做翻唱 / 语音合成 / 音色转换
- ❌ 不上传 B站，不写个人发件箱，不带任何 Cookie

## 环境

- Python 3.10+
- ffmpeg（需要 `libx264`、`aac`、`drawtext`、`zoompan` 滤镜；用系统包管理或 release 装即可）
- 一个能显示中文的字体文件（Windows 会自动找 `msyh.ttc`，其它系统用 `--font` 指定）

## 用法

```bash
python automv.py \
  --audio song.wav \
  --bg background.png \
  --title "标题" \
  --subtitle "副标题" \
  --out out/mv.mp4 \
  --cover-out out/cover.png
```

更多参数：

```bash
python automv.py --help

# 1920×1080 / 30fps / 不用带缩放的背景
python automv.py --audio song.mp3 --bg bg.jpg --title "标题" --out out/1080p.mp4 \
  --width 1920 --height 1080 --fps 30 --no-motion

# 不提供背景时使用纯深色底
python automv.py --audio song.wav --title "标题" --out out/mv.mp4
```

`--bg` 可以是图片（png/jpg/webp/svg 等 ffmpeg 能读的格式）或视频（mp4/webm/mov...，会循环播放）。  
`--font` 可指定字体路径；不填则自动在常见路径里找中文字体。  
如果 ffmpeg 不在 PATH 里，设置环境变量 `FFMPEG` 指向它。

## 许可

MIT，见 [LICENSE](LICENSE)。

它来自一个个人 MV 项目的最终合成步骤；TTS、RVC 和 B站上传部分没有包含在本仓库。
