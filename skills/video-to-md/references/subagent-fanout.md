# 多视频并行转录：Subagent 派发、续跑与响应交付规范

当需要批量处理多个教学录像或分集视频时，主协调 Agent 应通过 `invoke_subagent` 采用 **Fan-Out（扇出并发）** 模式，每个子代理负责一个独立视频（或某个中断视频的剩余切片）。

---

## 1. 并行协同架构

```mermaid
sequenceDiagram
    autonumber
    actor User as 用户
    participant Coord as 主协调 Agent
    participant Sub1 as Subagent 1 (视频 A)
    participant Sub2 as Subagent 2 (视频 B)

    User->>Coord: 批量转写多个视频
    Note over Coord: 预检体积与时长；大文件/长视频先按 10 分钟预切片 (-reset_timestamps 1)
    Coord->>Sub1: invoke_subagent(TypeName="self", Workspace="inherit", ...)
    Coord->>Sub2: invoke_subagent(TypeName="self", Workspace="inherit", ...)
    Coord-->>User: 简要列出已派发任务，主会话停止调用工具进入休眠

    par 并发执行与增量落盘
        Sub1->>Sub1: 单步读一段 -> 下轮双文件写盘 -> 校验首尾
        Sub1-->>Coord: send_message("完成报告")
    and
        Sub2->>Sub2: 单步读一段 -> 下轮双文件写盘 -> 校验首尾
        Sub2-->>Coord: send_message("完成报告")
    end

    Note over Coord: 系统 Reactive Wakeup 自动唤醒
    Coord->>Coord: 校验全部输出文件体积、行数、首尾与衔接处
    Coord-->>User: 表格汇总交付 (含 file:// 链接与覆盖说明)
```

---

## 2. 主协调 Agent 派发前准备

1. **批量预检**：用 `ls -lh` 与 `ffprobe` 一次获取所有目标视频的体积与总时长。
2. **统一预切片（推荐）**：对所有 **`>= 30 MB`、多窗长视频或非 `.mp4`/`.webm` 容器**的视频，先在主会话用 `ffmpeg -c copy -f segment -segment_time 600 -reset_timestamps 1` 切到 `<artifact_dir>/scratch/<video_id>/seg_%02d.mp4`（参考 [SKILL.md](../SKILL.md) 第 5.2 节），把每段路径、体积和 `EndTime`（毫秒）直接写进对应子代理的 Prompt 中。
   - 好处：避免子代理各自重跑 `ffmpeg`，杜绝整片重复挂载导致的 `omitted: unavailable` 与 `400 INVALID_ARGUMENT`，并发更稳。
3. **小批次控制**：长教学视频建议每批并发 **3～5 个**子代理，便于排查单集截断或异常。

---

## 3. `invoke_subagent` 参数规范

| 参数 | 推荐值 | 说明 |
| :--- | :--- | :--- |
| `TypeName` | `"self"` | **必须**。具备完整工具权限（`write_file`、`edit_file`、`run_command`）。`research` 为只读沙箱，不可用于落盘。 |
| `Model` | `"inherit"`（或用户指定的轻量多模态模型） | 默认 `"inherit"`；大批量视频并发转写时，如用户指定提速省配额模型（如轻量多模态版本），按用户要求传入。 |
| `Workspace` | `"inherit"` | **必须**。确保子代理可直接将 Markdown 写入目标工作区目录。 |
| `Role` | `Video Transcriber <ID>` | 简洁区分各兄弟子代理，例如 `Video Transcriber V01`、`Video Transcriber V02b`。 |

---

## 4. 标准派发 Prompt 模板（新视频）

```text
请执行 video-to-md 任务，处理视频：<video_id>（<video_title>，总时长约 <MM:SS>）
- 目标逐字稿：<abs_output_transcript.md>
- 目标视频内文档：<abs_output_docs.md>
- 可选防漏段参考草稿（仅作防漏与断句参考，务必以原生音画为准纠偏）：<abs_draft_txt_or_none>

待处理片段清单（已按 10 分钟无损切片，start_time 均已归零）：
- seg_00.mp4（<size>，<duration>s）：<abs_scratch_dir>/seg_00.mp4 -> StartTime=0, EndTime=<ms>
- seg_01.mp4（<size>，<duration>s）：<abs_scratch_dir>/seg_01.mp4 -> StartTime=0, EndTime=<ms>
...
（若为小文件无需切片，则在此处列出原片路径与按 600000 ms 递增的窗口区间。）
（若仅需转写部分时段，在此注明截断时间与跳过说明。）

严格遵循以下规范与步骤：
1. 【红线禁令】严禁安装或调用任何本地 ASR/OCR 工具（禁止 whisper、faster-whisper、torch、pytesseract 等），仅用内置 `read_file` 的 `VideoOptions` 读取原生音视频流。
2. 【参考体例（如已有同系列样板）】先快速查看 `<optional_sample.md>` 前 40 行保持排版一致。
3. 【单步串行读取 + 立刻双文件落盘】依次处理每一段/每一窗：
   - 每轮**仅调用一次** `read_file`（勿并行读其他文件或草稿 `.txt`），且必须传齐全部 `VideoOptions` 参数（缺一不可，禁止只传 `["audio"]` 或省略 `FPS`）：
     `{"StartTime": ..., "EndTime": ..., "FPS": 0.2, "MediaResolution": "medium", "ContentLayers": ["frames", "audio"]}`
   - 紧接着下一轮**立刻**同时调用 `write_file` 落盘：第 1 段用 `Overwrite=true`，后续段用 `Append=true`，同步写入逐字稿和画面文档（跨段去重）。
   - 历史轮次附件显示 `omitted: unavailable` 属正常内存回收；但若**当前返回当轮**就显示 `omitted: unavailable` 或报 `400`，立即停止重试并如实汇报已完成段与卡住段（切勿编造画面内容）。
4. 【内容质量】
   - 逐字稿：无时间戳自然段落，100% 忠实听写讲师原话（严禁后半段概括、跳段），结合画面校准专业术语、缩写、型号与标准 LaTeX 公式（`$...$` / `$$...$$`）。
   - 视频内文档：顶部注明来源视频、总时长（或截取范围）、主讲/课程信息；按 `#`/`##`/`###` 还原全部 PPT/板书/代码/GFM 表格/公式与示意图要点（跨段去重）。
5. 【完成校验与汇报】用 `ls -lh`、`wc -l`、`head`/`tail` 确认两份文件完整覆盖至片尾结束语（或指定截断点），并修复分段拼接处可能出现的断行；向主 Agent 汇报文件大小、行数、内容概要及是否存在回退至草稿的片段。
```

---

## 5. 中断续跑 Prompt 模板（应对 `400` / 长会话 `omitted: unavailable`）

当某个子代理在后半段报错停止或某段返回当轮 `omitted: unavailable` 时，**不要在原长会话中反复重试**，直接新开一个干净子代理接力追加：

```text
请续跑 <video_id> 剩余部分（`<start_time>–<end_time>`）的 video-to-md 转写任务，**追加**写入已有文件（切勿覆盖已完成内容！）：
- 已有逐字稿（已完成前段）：<abs_output_transcript.md>
- 已有视频内文档（已完成前段）：<abs_output_docs.md>

待续跑的 10 分钟无损切片（start_time 均已归零）：
1. <abs_scratch_dir>/seg_XX.mp4 -> StartTime=0, EndTime=<ms>
2. <abs_scratch_dir>/seg_YY.mp4 -> StartTime=0, EndTime=<ms>
...

步骤：
1. 严禁安装或调用任何本地 ASR/OCR 工具。
2. 先用 `read_file` 查看两份已有文件的最后 20 行确认衔接位置，避免重复标题或段落。
3. 每轮**仅调用一次** `read_file` 读取当前切片，传齐 `{"StartTime": 0, "EndTime": <ms>, "FPS": 0.2, "MediaResolution": "medium", "ContentLayers": ["frames", "audio"]}`；紧接着下一轮**立刻**同时调用 `write_file(Append=true)` 追加逐字稿与画面文档（保持自然段落与标准 LaTeX）。
4. 若有指定截断点，在截断处收尾并加一句跳过说明。
5. 完成后校验文件大小、行数与末尾内容，向主 Agent 汇报衔接情况与完整性。
```

---

## 6. 响应交付：零轮询唤醒与汇总核验

1. **零轮询休眠**：主 Agent 完成派发后，立即向用户输出一张简明派发清单（任务编号、源视频、目标输出、特殊处理），然后**停止调用工具让出轮次**。严禁循环 `sleep` 或频繁调用 `manage_subagents` 轮询。
2. **事件驱动唤醒（Reactive Wakeup）**：
   - 任意子代理完成或报错时，系统会自动唤醒主 Agent。
   - 若仍有其他子代理运行中，向用户简洁同步已完成项（或异常处置动作）后继续让出轮次等待。
   - 若某子代理中途报 `BLOCKED` / `omitted: unavailable` / `400`：先核查其实际已完成写入的部分与具体报错步骤，切好（或复用）10 分钟无损切片后按第 5 节续跑。
3. **最终聚合校验与交付**：
   - 全部子代理结束后，在主会话一次性运行校验命令：
     ```bash
     ls -lh <output_files...> && wc -l <output_files...>
     ```
     并抽查各文件首尾与续跑衔接处是否有重复或断行。
   - 以 Markdown 表格汇总交付，包含** clickable `file://` 超链接**、文件体积、行数、覆盖范围，以及**任何已知瑕疵的透明披露**（例如哪些片段因工具限制参考了外部草稿、哪些片段按计划截断跳过）。
   - 顺手说明剩余未处理批次（如有），由用户决定继续派发或进入下一阶段。
