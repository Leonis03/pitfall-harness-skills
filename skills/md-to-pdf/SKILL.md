---
name: md-to-pdf
description: Convert Markdown documents (including CJK/Chinese text, local relative-path images, LaTeX math formulas, GFM tables, and Mermaid flowcharts) to clean, print-ready PDF files via a lightweight Pandoc + Typst pipeline with automated layout QA and visual self-check. Use whenever the user asks to convert Markdown (.md) to PDF, export notes/handouts/assignments/reports with images or formulas as PDF, or batch render Markdown files to PDF.
allowed-tools: Bash Read
argument-hint: "[input.md ...] [output.pdf]"
arguments: [input_md]
---

# Markdown to PDF Conversion (Lightweight Pandoc + Typst Pipeline)

Convert Markdown documents containing local images, LaTeX math formulas, GFM tables, and Mermaid flowcharts into crisp, print-ready, CJK-friendly PDF files.

Instead of a multi-GB TeX Live distribution or Headless Chrome, this skill uses **`pandoc` + `typst` (Python wheel via `uv run`) + `pymupdf`**:
- **Zero LaTeX packages or browser needed**: single-file compilation typically finishes in 1-2 seconds.
- **Native LaTeX math support**: `$...$` and `$$...$$` are converted to Typst math by Pandoc, with automatic CJK font fallback so `\text{Chinese}` never renders as missing-glyph tofu.
- **Automatic fixes for common Pandoc/Typst pitfalls**:
  - **Images**: strips Pandoc's fixed pixel width (`#box(width: 742pt, image(...))`) that overflows page margins and constrains raster images by aspect ratio.
  - **Tables**: disables justification inside tables to prevent stretched narrow CJK columns, sets `breakable: false` on cells so rows are never sliced across pages, wraps the first row in `table.header(...)` for automatic header repetition on page breaks, maps unspecified `| --- |` alignment from `auto` to `left`, and dynamically weights column widths while scaling font/inset down on wide tables (`>= 5` columns) to prevent long ASCII tokens from colliding across columns.
  - **Markdown quirks**: repairs blockquote list items lacking a blank `>` separator and `<br>` line breaks inside table cells.
- **Built-in visual themes**: `modern` (blue-accent notes, default), `bw` (pure black-and-white print/assignment theme with pure `#000000` text, no colored heading bars, white-background black-grid tables, and monochrome Mermaid diagrams), and `academic` (neutral booktabs three-line tables), plus `--table-style`, `--margin`, and `--extra-typ`.
- **Zero-dependency Mermaid rendering**: built-in vector renderer converts `flowchart LR/RL/TD/TB` into crisp CJK SVG (falls back to `mmdc` for complex diagrams when installed).
- **Automated layout QA**: PyMuPDF verifies image/text/drawing margin bounds (`overflows`), same-line cross-column text collisions (`text_overlaps`), missing glyphs (`bad_chars`), and pure monochrome integrity (`non_black_spans`, `colored_pixels` under `--theme bw`), and renders preview PNGs for visual inspection.

---

## 1. Fast Execution

> **Paths.** Commands below use `$HOME/.agents/skills/md-to-pdf/`. Any installed copy works -- use `$HOME/.claude/skills/md-to-pdf/`, `$HOME/.gemini/config/skills/md-to-pdf/`, `$HOME/.codebuddy/skills/md-to-pdf/`, or a path relative to this SKILL.md instead; only one needs to exist.

> **Python.** `uv run` installs the packages declared in the script's `# /// script` block (`typst`, `pymupdf`). Without uv, create a virtual environment instead of installing into the system Python: `python3 -m venv ~/.venvs/md-to-pdf && ~/.venvs/md-to-pdf/bin/pip install typst pymupdf`, then run each command below with `~/.venvs/md-to-pdf/bin/python -u` in place of `PYTHONUNBUFFERED=1 uv run`.

```bash
# Basic conversion (default modern theme; writes <stem>.pdf next to input.md)
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py input.md

# Pure black-and-white assignment/print style + preview PNGs in a temp dir
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  homework.md homework.pdf \
  --theme bw \
  --preview-dir /tmp/md2pdf_preview

# Academic three-line table style + custom margins
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  report.md report.pdf \
  --theme academic --margin 2.0cm,1.6cm \
  --preview-dir /tmp/md2pdf_preview

# Native batch conversion (single Python process; previews split into <dir>/<stem>/page_XX.png)
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  note/ch1.md note/ch2.md note/ch3.md \
  -o note/pdf \
  --theme bw \
  --preview-dir /tmp/md2pdf_batch_preview

# Recompile a hand-edited intermediate .typ file through the same Typst + QA/preview pipeline
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/md-to-pdf/scripts/md_to_pdf.py \
  --from-typ /tmp/debug.typ output.pdf \
  --theme bw --preview-dir /tmp/md2pdf_preview
```

### Common Options

| Option | Description | Default |
| :--- | :--- | :--- |
| `inputs` | One or more input `.md` files (supports `input.md output.pdf` for single file, or multiple `.md` files for batch mode) | Required (unless `--from-typ`) |
| `-o`, `--output <path>` | Output PDF path (single file) or output directory (batch mode) | `<stem>.pdf` next to each input |
| `--from-typ <file.typ>` | Compile an existing `.typ` file directly with the shared QA and preview pipeline | Disabled |
| `--theme modern\|bw\|academic` | Visual theme: `modern` (blue-accent notes), `bw` (pure black-and-white print), `academic` (neutral three-line tables) | `modern` |
| `--table-style auto\|striped\|grid\|three-line` | Table style (`auto` resolves to `striped` for `modern`, `grid` for `bw`, `three-line` for `academic`) | `auto` |
| `--margin <len>` | Page margins: single `1.8cm`, pair `2.0cm,1.5cm` (y,x), or four `top,right,bottom,left` | `2.0cm,1.8cm` |
| `--extra-typ <file.typ>` | Append a Typst snippet file to the end of the preamble for local `#set`/`#show` overrides | None |
| `--title "..."` | Override PDF document title and page 2+ running header (single-file mode) | Frontmatter `title` or first `# H1` |
| `--paper a4\|us-letter` | Paper size | `a4` |
| `--font-size 10` | Base body font size in pt | `10.0` |
| `--cjk-font "..."` | Preferred CJK font family name | Auto-detected via `fc-list` (prefers `Noto Sans CJK SC`) |
| `--max-img-height 8.2` | Max raster image height in cm | `8.2` |
| `--no-header` | Disable page 2+ running header | Enabled |
| `--preview-dir <dir>` | Render preview PNGs (`<= 6` pages render all pages; longer docs sample first, second, last, image, table, and warning pages; batch mode writes `<dir>/<stem>/page_XX.png`) | Disabled |
| `--preview-all` | Render every page into `--preview-dir` regardless of page count | Disabled |
| `--keep-typ <path>` | Save intermediate Typst source to a file (single file) or directory (batch mode) | Disabled |

---

## 2. Prerequisites

- **Required**: `pandoc` (version `>= 3.1` with `-t typst` support) and `uv` (or a Python virtual environment with `typst` and `pymupdf`). If `pandoc` is missing, install it with the OS package manager (for example `sudo apt install pandoc`).
- **Fonts**: On Linux/WSL, install at least one CJK font (`Noto Sans CJK SC`, `Microsoft YaHei`, `WenQuanYi Micro Hei`, etc., e.g. `fonts-noto-cjk`). The script discovers available fonts via `fc-list` automatically.
- **Complex Mermaid diagrams**: Simple `flowchart LR / TD / TB / RL` graphs are rendered directly to vector SVG by the built-in renderer (monochrome under `--theme bw`). Complex diagrams (`sequenceDiagram`, `stateDiagram`, etc.) invoke `mmdc` if installed, or fall back to a code block with a stderr warning.

---

## 3. Post-Conversion Verification (Visual Self-Check)

Each converted file prints a summary line, for example:
`OK: .../homework3.pdf | 3 pages | 196.4 KiB | raster_images=0/0 | mermaid_svg=0 | overflows=0 | text_overlaps=0 | bad_chars=0 | non_black_spans=0 | colored_pixels=0`

1. **Check counters and exit code**: verify the line begins with `OK:` (`overflows=0`, `text_overlaps=0`, `bad_chars=0`; under `--theme bw` also `non_black_spans=0` and `colored_pixels=0`), `raster_images` matches source images, and stderr has no missing-image or remote-URL warnings. The script prints `WARN:` and exits with code `1` whenever any QA issue is found.
2. **Visual inspection**: pass `--preview-dir` (pointing to a temp or scratch directory, never the user's project directory) and inspect rendered PNGs with `read_file` (check every page on short `<= 6` page docs; on long docs check the cover, table/formula pages, image/flowchart pages, and any warning pages):
   - Chinese text, math Chinese subscripts, and status symbols render without tofu boxes;
   - Wide tables have balanced column widths, no cross-column text collision, and no mid-row page slicing;
   - Images and Mermaid diagrams are centered, crisp, and unclipped.
3. **Keep the workspace clean**: leave only the final `.pdf` file(s) in the user's directory; keep temporary `.typ`, `.svg`, and preview PNG files outside it.

---

## 4. Troubleshooting

- **`Unknown writer: typst` from Pandoc**: upgrade `pandoc` to `>= 3.0.1` (`>= 3.1` recommended).
- **Typst syntax error**: run with `--keep-typ /tmp/debug.typ` and inspect the reported line. Common causes are custom LaTeX macros (`\newcommand`) or unclosed `$` delimiters in the source Markdown. After fixing `/tmp/debug.typ`, you can recompile and re-run QA directly with `--from-typ /tmp/debug.typ output.pdf`.
- **Wide multi-column table still reports `text_overlaps > 0`**: tighten horizontal margins (e.g. `--margin 1.8cm,1.2cm`), lower `--font-size` slightly (e.g. `9.5`), inject targeted table rules via `--extra-typ`, or break very long unhyphenated ASCII identifiers. Note that `overflows=0` alone is not sufficient on text-heavy table documents -- always check `text_overlaps=0` and inspect the table preview page.
- **Remote images (`http://` / `https://`) skipped**: Typst does not fetch remote URLs; download images locally first.
- **Tall single image looks too small**: increase `--max-img-height` (for example `--max-img-height 12`).
