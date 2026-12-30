---
name: md-to-pdf
description: Convert Markdown documents (including CJK/Chinese text, local relative-path images, LaTeX math formulas, GFM tables, and Mermaid flowcharts) to clean, print-ready PDF files via a lightweight Pandoc + Typst pipeline with automated layout QA and visual self-check. Use whenever the user asks to convert Markdown (.md) to PDF, export notes/handouts/assignments/reports with images or formulas as PDF, or batch render Markdown files to PDF.
allowed-tools: Bash Read
argument-hint: "[input.md ...] [output.pdf]"
arguments: [input_md]
---

# Markdown 转 PDF 规范（Pandoc + Typst 轻量管线）

将带图片、LaTeX 数学公式、表格与 Mermaid 流程图的 Markdown 文档快速转换为排版清晰、无裁切、中文友好的 PDF 文件。

相比动辄数 GB 的 TeX Live 或依赖 Headless Chrome 的方案，本技能采用 **`pandoc` + `typst`（Python wheel via `uv run`）+ `pymupdf`** 管线：
- **无需安装 LaTeX 宏包或浏览器**，单文件编译通常在 1–2 秒内完成；
- **原生支持 LaTeX 公式**（`$...$` 与 `$$...$$` 经 Pandoc 转为 Typst 数学排版，并配置中文字体回退防止 `\text{中文}` 变方框）；
- **自动修复 Pandoc/Typst 常见坑点**：
  - **图片**：解除 `#box(width: 742pt, image(...))` 固定像素宽度导致的溢出，按宽高比约束尺寸；
  - **表格**：默认关闭表格内两端对齐防窄列中文拉宽、设置 `breakable: false` 禁止单行跨页截断、自动用 `table.header(...)` 实现跨页重复表头、未指定对齐（`| --- |`）默认左对齐，并按内容密度与最长不可断词动态分配列宽且对 `>= 5` 列宽表自动降字号防撞字；
  - **语法**：修复引用块内紧接列表与表格内 `<br>` 换行；
- **多套内置主题**：支持 `modern`（默认蓝灰笔记风）、`bw`（纯黑白打印/作业风：全黑字、去标题蓝色块、白底黑线表、黑白 Mermaid）、`academic`（学术三线表风），并支持 `--table-style`、`--margin` 与 `--extra-typ` 定制；
- **内置零依赖 Mermaid 矢量渲染**：自动将 `flowchart LR/RL/TD/TB` 转为本机中文字体矢量 SVG 嵌入（复杂图若装有 `mmdc` 则自动调用）；
- **自动 QA 校验**：使用 PyMuPDF 校验图片/文本/矢量绘图越界（`overflows`）、同行文本跨列撞字（`text_overlaps`）、缺字乱码（`bad_chars`），在 `--theme bw` 下额外校验零非黑文字与零彩色像素，并支持输出关键页/含表格页/全页预览 PNG。

---

## 1. 快速执行

> **路径。** 以下示例均写 `$HOME/.agents/skills/md-to-pdf/`。任意安装位置均可使用——换成 `$HOME/.claude/skills/md-to-pdf/`、`$HOME/.gemini/config/skills/md-to-pdf/`、`$HOME/.codebuddy/skills/md-to-pdf/` 或相对本 SKILL.md 的路径即可，只需存在其一。

> **Python。** `uv run` 会自动安装脚本 `# /// script` 块中声明的依赖（`typst`、`pymupdf`）。若未安装 uv，请使用虚拟环境，切勿向系统 Python 装包：`python3 -m venv ~/.venvs/md-to-pdf && ~/.venvs/md-to-pdf/bin/pip install typst pymupdf`，随后将下列命令中的 `PYTHONUNBUFFERED=1 uv run` 替换为 `~/.venvs/md-to-pdf/bin/python -u`。

```bash
# 基本转换（默认 modern 主题，在同目录生成 <原文件名>.pdf）
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py input.md

# 纯黑白作业 / 打印风（全黑字、无标题色块、白底黑线表）+ 预览抽检
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  homework.md homework.pdf \
  --theme bw \
  --preview-dir /tmp/md2pdf_preview

# 学术三线表风 + 自定义页边距
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  report.md report.pdf \
  --theme academic --margin 2.0cm,1.6cm \
  --preview-dir /tmp/md2pdf_preview

# 原生多文件批量转换（单次进程完成；预览图自动分目录写入 <dir>/<stem>/page_XX.png）
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  note/ch1.md note/ch2.md note/ch3.md \
  -o note/pdf \
  --theme bw \
  --preview-dir /tmp/md2pdf_batch_preview

# 直接复用编译 + QA/预览管线重编译手工微调后的 .typ 文件
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  --from-typ /tmp/debug.typ output.pdf \
  --theme bw --preview-dir /tmp/md2pdf_preview
```

### 常用可选参数

| 参数 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `inputs` | 一个或多个输入 `.md` 文件（单文件支持 `input.md output.pdf`，多文件自动进入批量模式） | 必填（使用 `--from-typ` 时除外） |
| `-o`, `--output <path>` | 输出 PDF 路径（单文件模式）或输出目录（批量模式） | 各输入文件同目录同名 `.pdf` |
| `--from-typ <file.typ>` | 直接编译已有 `.typ` 文件并复用统一 QA 与预览管线 | 关闭 |
| `--theme modern\|bw\|academic` | 视觉主题：`modern`（蓝灰笔记）、`bw`（纯黑白打印/作业）、`academic`（学术三线表） | `modern` |
| `--table-style auto\|striped\|grid\|three-line` | 表格样式（`auto`：`modern`→`striped`，`bw`→`grid`，`academic`→`three-line`） | `auto` |
| `--margin <len>` | 页边距：单值 `1.8cm`、双值 `2.0cm,1.5cm`（上下,左右）或四值 `上,右,下,左` | `2.0cm,1.8cm` |
| `--extra-typ <file.typ>` | 在生成 preamble 末尾追加自定义 Typst `#set/#show` 覆盖规则 | 不追加 |
| `--title "..."` | 自定义文档标题与第 2 页起页眉（单文件模式） | 自动提取 frontmatter `title` 或首个 `# H1` |
| `--paper a4\|us-letter` | 纸张尺寸 | `a4` |
| `--font-size 10` | 正文字号（pt） | `10.0` |
| `--cjk-font "..."` | 指定优先使用的中文字体名 | 自动经 `fc-list` 探测（优先 `Noto Sans CJK SC`） |
| `--max-img-height 8.2` | 单张位图最大高度（cm），防占满整页 | `8.2` |
| `--no-header` | 关闭第 2 页及以后的页眉 | 开启 |
| `--preview-dir <dir>` | 渲染预览 PNG（`<= 6` 页自动全页输出；长文档自动含首页、次页、末页、含图页、含表页及告警页；批量模式按 `<dir>/<stem>/page_XX.png` 分目录） | 不输出 |
| `--preview-all` | 强制将所有页渲染至 `--preview-dir` | 关闭 |
| `--keep-typ <path>` | 保存中间 Typst 源码到文件（单文件）或目录（批量模式） | 不保存 |

---

## 2. 环境前提与检查

- **必需**：系统已安装 `pandoc`（建议 `>= 3.1`，支持 `-t typst`）与 `uv`（或装有 `typst` 与 `pymupdf` 的独立虚拟环境）。缺失 `pandoc` 时按系统包管理器安装（如 `sudo apt install pandoc`）。
- **字体**：Linux/WSL 环境下建议至少安装一种中文字体（`Noto Sans CJK SC`、`Microsoft YaHei`、`WenQuanYi Micro Hei` 等，如 `fonts-noto-cjk`）。脚本会自动通过 `fc-list` 检测并回退。
- **复杂 Mermaid 图**：简单的 `flowchart LR / TD / TB / RL` 由内置矢量引擎直接渲染（`--theme bw` 下自动输出纯黑白矢量图）；复杂图（`sequenceDiagram`、`stateDiagram` 等）在装有 `mmdc` 时自动调用，否则降级为代码块并在 stderr 提示。

---

## 3. 转换后的必做验收（视觉自检）

每份文件转换完成后会打印一行摘要，例如：
`OK: .../homework3.pdf | 3 pages | 196.4 KiB | raster_images=0/0 | mermaid_svg=0 | overflows=0 | text_overlaps=0 | bad_chars=0 | non_black_spans=0 | colored_pixels=0`

1. **检查计数与退出码**：确认以 `OK:` 开头（`overflows=0`、`text_overlaps=0`、`bad_chars=0`；`--theme bw` 时还需 `non_black_spans=0`、`colored_pixels=0`），`raster_images` 与源图数一致，stderr 无缺图或远程图告警。任一校验不通过时脚本输出 `WARN:` 并以退出码 `1` 结束。
2. **视觉抽检（重要）**：通过 `--preview-dir`（指向临时目录或 scratch 目录，切勿放进用户项目目录）输出 PNG 并用 `read_file` 查验（`<= 6` 页短文档逐页核对；长文档重点看首页、含表格/公式页、含图/流程图页及告警页），核对：
   - 中文、数学公式中文下标及状态符号无方框乱码；
   - 多列宽表列宽均衡、无跨列撞字、无单行跨页拦腰截断；
   - 图片与 Mermaid 流程图居中清晰、无裁切。
3. **仅在工作区保留最终 PDF**：切勿把中间 `.typ`、`.svg` 或预览 PNG 残留在用户项目目录中。

---

## 4. 常见问题排查

- **Pandoc 报错 `Unknown writer: typst`**：本机 `pandoc` 版本低于 3.0.1，需升级 pandoc（建议 `>= 3.1`）。
- **Typst 编译报语法错误**：传入 `--keep-typ /tmp/debug.typ` 检查对应行号，常见原因为源 Markdown 中含自定义 LaTeX 宏（`\newcommand`）或未闭合的 `$` 符号。修复 `/tmp/debug.typ` 后可直接用 `--from-typ /tmp/debug.typ output.pdf` 重编译并走统一 QA。
- **多列超宽表仍报 `text_overlaps > 0`**：先尝试收窄左右边距（如 `--margin 1.8cm,1.2cm`）、微调字号（如 `--font-size 9.5`）、用 `--extra-typ` 局部覆写样式，或拆分超长无连字符英文词。注意纯文字多表文档中 `overflows=0` 并不代表无撞字，务必确认 `text_overlaps=0` 并视觉抽检表格页。
- **远程图片（`http://` / `https://`）被跳过**：Typst 不直接联网拉图，需先下载到本地再转换。
- **单张长图显得偏小**：调大 `--max-img-height`（例如 `--max-img-height 12`）。
