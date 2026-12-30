---
name: video-to-md
description: Two-track extraction from lecture, talk and tutorial video files (.mp4, .mov, .mkv, ...) -- the speaker's verbatim transcript, and the documents shown on screen (slides, Word, code, formulas). Emits a clean timestamp-free transcript Markdown plus a structured document Markdown, both named after the source video.
allowed-tools: Bash Read Write
argument-hint: "[video_file.mp4]"
arguments: [video_file]
---

# 视频转逐字稿与视频内文档提取规范 (Video to Transcript & Document)

教学录像、学术报告、技术演示类视频通常包含两个互补维度：**音频口播轨**（讲师原话、推导逻辑、补充举例）与**视频画面轨**（PPT、文档、板书、代码与图表）。本技能通过系统内置多模态 `read_file` 工具同步提取双轨内容，输出两份纯净 Markdown。

> [!CAUTION]
> **严禁在本地安装或调用任何语音识别或第三方 OCR 模型**：禁止 `whisper`、`faster-whisper`、`torch`、`pytesseract` 等（避免拉取数 GB PyTorch/CUDA 依赖或缺失系统二进制依赖）。音视频解析必须完全由内置 `read_file(Path, VideoOptions)` 完成。

---

## 1. 输出命名规范

对任意输入视频 `<video_path>`（输出目录与 `<video_name>` 按任务约定）：

| 文件 | 目标路径 | 核心规范 |
| :--- | :--- | :--- |
| **作者逐字稿** | `<out_dir>/<video_name>.md` | 口播原话直录，**默认无时间戳**，自然分段，禁止后半段概括或跳段；数学变量与公式用标准 LaTeX（`$...$` / `$$...$$`）。 |
| **视频内文档** | `<out_dir>/<video_name>_docs.md` | 按 `#`/`##`/`###` 结构化还原画面课件/板书/代码，跨窗去重；精准还原 LaTeX 公式、GFM 表格、围栏代码块与示意图物理要点。 |

---

## 2. 通用提取流程

```mermaid
flowchart TD
    Video["输入视频"] --> Probe["ls -lh & ffprobe 探测体积、容器与总时长"]
    Probe --> Check{"体积较大 / 非 mp4,webm / 需多窗读取?"}
    Check -- "否 (小文件)" --> ReadWin["单步调用 read_file(Path, VideoOptions)"]
    Check -- "是 (大文件/长视频)" --> Slice["见第 5 节: ffmpeg -c copy 10 分钟无损切片 (-reset_timestamps 1)"]
    Slice --> ReadWin
    ReadWin --> Flush["紧接着下一轮立即同时 write_file 双文件落盘 (防跨轮媒体回收)"]
    Flush --> Next{"还有下一窗/切片?"}
    Next -- "是" --> ReadWin
    Next -- "否" --> Verify["校验文件字节数、行数与首尾覆盖"]
```

### 2.1 前置预检（必做）

```bash
ls -lh "<video_path>" && ffprobe -v error -show_entries format=duration,start_time -of default=noprint_wrappers=1 "<video_path>"
```

若视频体积较大（硬上限 `100 MB`，实测 **`>= 30–35 MB` 或需多窗反复读取**时整片也易出问题）或为 `.mkv`/`.mov` 容器，**先按第 5 节无损预切片**再进入循环读取。

### 2.2 标准 `VideoOptions` 分窗与单步双写循环

- **禁止裸调 `read_file(Path)`**：默认窗口仅 `60` 帧（`FPS=1` 下只会返回开头 `00:00–01:00`）。
- **固定完整参数配方**（每窗 `<= 600000 ms`、`FPS: 0.2` 即每 5 秒 1 帧 = 120 帧/窗，远低于 600 帧上限；极小字号代码录屏可将 `MediaResolution` 升至 `"high"`）：
  ```json
  {
    "Path": "/abs/path/to/video_or_seg.mp4",
    "VideoOptions": {
      "StartTime": 0,
      "EndTime": 600000,
      "FPS": 0.2,
      "MediaResolution": "medium",
      "ContentLayers": ["frames", "audio"]
    }
  }
  ```
  - **缺一不可**：务必显式传齐 `StartTime`、`EndTime`、`FPS`、`MediaResolution` 与 `ContentLayers: ["frames", "audio"]`；实测省略 `FPS` 或仅传 `["audio"]` 可能触发 `400 INVALID_ARGUMENT`。
  - **每轮只读一个视频窗口**：不要在读取视频的同一轮并行调用其他 `read_file`（如草稿 `.txt`）。
- **读一窗 → 当轮立即写盘（防跨轮 `omitted: unavailable` 媒体回收）**：
  - 历史轮次中的二进制视频附件会在进入下一轮后被系统自动释放（显示 `omitted: unavailable` 属正常内存回收，切勿误判为读取失败去跑抽帧/拆音频）。
  - 第 1 窗对两个目标文件均使用 `write_file(Overwrite=true)`；后续窗口均使用 `write_file(Append=true)`。**严禁连读多窗攒到最后才写。**
- **外部字幕草稿（可选锚点）**：若同目录已有平台粗糙 `.srt`/`.txt`，可在开始读取视频前先读一次仅作防漏与断句骨架参考，最终术语与公式必须以原生音画为准纠偏；若某段未能拿到原生音画而回退至草稿，**必须在文档与汇报中如实披露**。

### 2.3 完成校验

```bash
ls -lh "<out_dir>/<video_name>.md" "<out_dir>/<video_name>_docs.md" && \
wc -l "<out_dir>/<video_name>.md" "<out_dir>/<video_name>_docs.md" && \
tail -n 10 "<out_dir>/<video_name>.md"
```

---

## 3. 内容还原规范与边界场景

- **逐字稿**：保持原话、设问、举例与衔接语气；边听边对照画面校准专业术语、英文缩写、型号、年份与 LaTeX 公式（如 `$x$`、`$\lambda_{\mathrm{ex}}$`、`$$A = kbc$$`）。
- **视频内文档**：顶部记录来源视频、总时长（或截取范围）、主讲/课程信息；画面中的对比表转 GFM 表格，代码转带语言标识的围栏代码块，流程图可用 Mermaid 还原，图表/光路图/结构图提取图题、坐标/编号部件表、流向与结论。

> 工具名按 agy 实测为 `read_file`；若当前 harness 只提供 `view_file`，用法相同，换名即可。

| 场景 | 处理方式 |
| :--- | :--- |
| 纯口播无课件 | 正常生成 `<video_name>.md`；在 `_docs.md` 注明“纯口播无板书文档”并附要点大纲。 |
| 无声录屏/纯演示 | 正常生成 `<video_name>_docs.md`；在 `.md` 注明“本视频无语音讲解音轨”。 |
| 低清/模糊公式 | 结合口播读音与画面上下文互校，补全标准 LaTeX 公式。 |
| PPT 来回跳转 | 在 `_docs.md` 中按逻辑去重合并，保持章节结构完整。 |
| 局部时间范围截取 | 如需跳过片头/片尾演示，在截断处收尾并在两份文件末尾加一句跳过说明。 |

---

## 4. 常见坑点速查

1. **`uv run -c` 报错**：正确写法为 `PYTHONUNBUFFERED=1 uv run python -c "..."`；纯标准库脚本直接 `python3 -u`。
2. **禁止伪造内容**：如果 `read_file` **在当前返回当轮**就显示 `omitted: unavailable`，先检查是否因整片过大（转第 5 节预切片），切勿编造未见画面。
3. **可选后处理脚本**：常规原生分窗流程已直出无时间戳段落，无需运行脚本；仅清洗外部 `.srt`/ASR 文本时使用：
   ```bash
   PYTHONUNBUFFERED=1 python3 -u scripts/clean_transcript.py -i -p input_transcript.md
   ```
   （路径相对于本技能目录；`-i` 就地修改，`-p` 按句末标点合并自然段，`-o <out>` 指定输出文件。）

---

## 5. 大文件与长视频处理方式（无损预切片配方）

### 5.1 何时必须预切片

满足以下任一条件时，**不要反复对原片分窗调用 `read_file`**，应先做零重编码无损切片：
- 单文件 **`> 100 MB`**（触发 `read_file` 硬上限报错）；
- 容器为 **`.mkv` / `.mov`** 等非原生 `.mp4`/`.webm` 格式；
- **多窗长视频（实测即使 `75–90 MB` 整片或 `36 MB` 的 20 分钟切片）**：`read_file` 底层会将**整份源视频**复制进 `.tempmediaStorage/`，在同一文件上跨多窗重复挂载时，极易触发 `omitted: unavailable` 或 `INVALID_ARGUMENT (400)`。

### 5.2 标准 10 分钟零重编码切片命令（耗时 `< 1 秒`）

切至会话 `scratch/` 目录，每片约 `10` 分钟（通常仅 `15–25 MB`），**务必加 `-reset_timestamps 1`** 使每段 `start_time` 归零为 `0.000s`：

```bash
SCRATCH_DIR="<session_scratch_dir>/<video_id>"
mkdir -p "$SCRATCH_DIR"

# 全片切分为 10 分钟 (600s) 无损片段
ffmpeg -y -v error -i "<video_path>" \
  -c copy -map 0:v:0 -map 0:a:0 \
  -f segment -segment_time 600 -reset_timestamps 1 \
  "$SCRATCH_DIR/seg_%02d.mp4"

# 若仅需截取局部时间段 (示例: 从 1200s 开始截取 3000s):
# ffmpeg -y -v error -ss 1200 -t 3000 -i "<video_path>" \
#   -c copy -map 0:v:0 -map 0:a:0 \
#   -f segment -segment_time 600 -reset_timestamps 1 \
#   "$SCRATCH_DIR/seg_%02d.mp4"

# 校验每段体积、start_time 与精确时长（注意末尾切片通常不足 600s）
for s in "$SCRATCH_DIR"/seg_*.mp4; do
  echo "$(basename "$s"): $(ls -lh "$s" | awk '{print $5}') $(ffprobe -v error -show_entries format=start_time,duration -of default=noprint_wrappers=1 "$s" | tr '\n' ' ')"
done
```

> **提示**：`-c copy` 仅在关键帧处切分，段长可能与 `600s` 有零点几秒偏差，末尾段常较短。调用 `read_file` 时每段均传 `StartTime: 0`，`EndTime` 取 `min(600000, ceil(duration * 1000))`。若不加 `-reset_timestamps 1`，第 2 段起 PTS 会停在 `600s`/`1200s` 偏移处，容易引发窗口错位或报错。

### 5.3 长会话异常恢复

- 若单段仍偶发 `omitted: unavailable` 或 `400 INVALID_ARGUMENT`（通常发生在连续调用多次视频流的长会话后半段），不要原地反复试探：**新开一个干净的续跑子代理**，仅传剩余未完成切片列表与已有文件末尾衔接点，按 `Append=true` 继续落盘即可。

---

## 6. 多视频并行转写（渐进式披露）

批量处理多个视频、需要派发并发子代理（Fan-Out）、续跑中断任务或汇总交付时，**请先阅读**：
- [references/subagent-fanout.md](references/subagent-fanout.md)（包含 `invoke_subagent` 参数规范、标准派发 Prompt 模板、中断续跑 Prompt 模板、零轮询响应式唤醒与结果汇总交付格式）
