# Codex Media Lite

**让 Codex 按需读长录音和视频。** 把本地文件路径交给 Codex，先用 FFmpeg 和 faster-whisper 在电脑上做转写与抽帧，再让 Codex 分页看文字、按时间核对画面。

适用于 `audio_too_large`、视频太大无法直接输入、几十个分段文件一起分析等场景。项目提供一个可安装的 **Codex Skill** 和一组可独立使用的命令行脚本。

## 从一个例子开始

在 Codex 中输入：

> 用 $local-media-reader 看一下这份课堂录像。先告诉我老师说的考试范围，再核对最后一张幻灯片上的题目。

把示例中的录像换成电脑上的完整路径。若原附件在客户端就上传失败，直接粘贴路径即可。Codex 所在的环境需要能访问这个文件。

| 步骤 | 默认行为 | 目的 |
| --- | --- | --- |
| 语音 | 每 8 分钟处理一块，相邻块留上下文，用词的时间中点分配归属 | 长音轨分块处理，保留原片时间 |
| 画面 | 一次任务共保留最多 36 张代表帧，每张联系表最多含 12 张缩略图 | 文件夹里的视频共用额度，优先浏览缩略图 |
| 文字 | 每次预览最多 5,000 个字符，包含页码和翻页提示 | 全文保存在本机，按页读取 |
| 复核 | 限定开始时间与时长，再对目标片段加密采样 | 可以放大查看板书、代码和图表 |

这里限制的是每次读取的字符数与所选画面数。字符数和模型 token 数不同。技能无法修改 Codex 的上传限制、拦截已提交的附件，或保证任意长的对话都不会触及上下文上限。

## 安装到 Codex

需要 **Python 3.10+**（建议 3.12，含 `venv` 和 `pip`）、[FFmpeg 与 ffprobe](https://ffmpeg.org/download.html)。确保终端能找到这两个程序。CPU 可用，NVIDIA 加速的运行库要求参见 [faster-whisper](https://github.com/SYSTRAN/faster-whisper#gpu)。

从仓库根目录运行：

```bash
python install.py --download-model
```

- 安装至 `$CODEX_HOME/skills/local-media-reader`，未设置时使用 `~/.codex/skills/local-media-reader`。安装器创建独立的 Python 环境，遇到同名目录会停止，不覆盖原有技能。
- 安装依赖需访问 PyPI。`--download-model` 另外从 Hugging Face 下载约 484 MB 的多语言 [Whisper small](https://huggingface.co/Systran/faster-whisper-small)。只看画面或已有本地模型时可省略此参数。
- 安装完成后新开 Codex 对话。既可以直接说“总结这段录音”，也可以显式指定 `$local-media-reader`。
- 若已安装同名版本，可按下方命令行方式单独试用本仓库。自定义安装位置使用 `python install.py --dest PATH`，该位置需要位于 Codex 能发现的技能目录下才能自动加载。

## 直接使用命令行

在仓库根目录打开独立的 Python 环境。下列命令使用相对路径，Windows 和 Unix 均可使用。

```bash
python -m pip install -r skills/local-media-reader/requirements.txt
python skills/local-media-reader/scripts/prepare_model.py
python skills/local-media-reader/scripts/read_media.py "lecture.mp4"
```

第二步用于首次准备默认模型。已有可用模型时设置 `LOCAL_MEDIA_MODEL`，或在读取命令中用 `--model DIR` 指向包含 `model.bin` 的 **CTranslate2** 目录。也可用 `prepare_model.py large-v3-turbo` 下载更大的多语言模型，再指定其目录。

将命令输出中 `Output` 后的目录填到下方的 `JOB_DIR`。同一次阅读保持 `--chars` 一致。

```bash
python skills/local-media-reader/scripts/preview.py "JOB_DIR" --page 1 --chars 5000
python skills/local-media-reader/scripts/preview.py "JOB_DIR" --page 2 --chars 5000
```

只转录文件夹中的口述内容，或单独复核 02:00 开始的 25 秒画面：

```bash
python skills/local-media-reader/scripts/read_media.py "recordings" --mode speech --language zh
python skills/local-media-reader/scripts/read_media.py "lecture.mp4" --mode frames --start 120 --duration 25 --interval 0.5 --max-frames 12
```

目录输入只读取当前层，按文件名自然排序。多个文件也可作为独立参数传入。每个文件独立计时。若视频数超过画面额度，脚本会分散选择视频并标记未抽帧的文件。需要覆盖某个特定文件时，可单独处理。默认自动检测语言，可选 `--language en`、`--terms "DFA, NFA"`、`--audio-track 1`（第二条音轨）或 `--device cpu`。

## 结果和隐私

每次任务写入新的 `~/codex-media-jobs/<任务目录>/`。可用 `--output PATH` 或 `LOCAL_MEDIA_OUTPUT` 改变父目录。FFmpeg 不在 PATH 时可设置 `LOCAL_MEDIA_FFMPEG` 和 `LOCAL_MEDIA_FFPROBE`。

```text
index.json                文件清单、完成状态、错误和警告
0001/
  transcript.txt          带时间戳的原语言转写（有音轨时）
  contact_001.jpg         标注原片时间的缩略图
  frame_0001.jpg          可单独打开的画面
  detail.json             轨道、识别片段和画面时间
```

读取脚本离线运行，保留源文件。Codex 读取的文字和图片会进入当前模型上下文。索引含本机路径，输出目录可能含隐私内容，分享前请检查。损坏文件会在索引中标明，脚本继续处理其他文件，发生错误时退出码为 2。转写可能听错术语，抽帧可能漏掉短暂变化，重要信息应回到对应时间核对。

## 测试

安装依赖后在仓库根目录运行 `python -m unittest discover -s tests -v`。测试使用生成的素材和模拟数据，无需下载模型。覆盖分段交界、批量画面上限、分页完整性、中文路径、静音、无声视频和损坏文件恢复。
