---
name: pptx-to-md
description: Convert PowerPoint presentations (.pptx and legacy .ppt) to pure standard Markdown with GROUP coordinate transform recovery, dynamic reading-order clustering, GFM tables with sub/superscript preservation, SmartArt extraction, PUA symbol recovery, multimedia/OLE reporting, relative image extraction, speaker notes, and optional LibreOffice visual previews with QA audit.
allowed-tools: Bash Read
argument-hint: "[presentation.pptx|presentation.ppt] [output.md]"
arguments: [input_file]
---

# PPT / PPTX to Markdown Conversion with Dual-Track Visual Grounding

Converting PowerPoint decks (`.pptx` and legacy `.ppt`) to clean Markdown often fails on:
1. **Scientific Value Corruption**: Dropping `baseline` superscripts/subscripts turns `10⁶/ml` into `106/ml`, `CO₂` into `CO2`, and `A₁`/`B₂` into `A1`/`B2`.
2. **Scrambled Diagrams & Groups**: Unpacking `GROUP` shapes without affine coordinate transformation resets children to local coordinates (`top=1916`), sorting mid-slide diagrams above the slide title. Hard grid bucketing (`top // 400000`) splits near-aligned columns across rows.
3. **Rotated Shapes & Misused Title Placeholders**: Vertical/rotated pill shapes produce negative unrotated `top` bounds, and `TITLE` placeholders dragged to the bottom as image captions hijack the slide heading.
4. **Silent Media, SmartArt & Link Loss**: SmartArt hierarchies (`ppt/diagrams/data*.xml`), `.webp` images, embedded videos, OLE objects, shape-level external hyperlinks, and unmapped PUA symbols (`\uf07e` -> `～`, `\uf066` -> `φ`, `\uf025` -> `%`) vanish silently, while internal `slideN.xml` links become dead relative paths.
5. **Legacy `.ppt` Decks & Template Noise**: Binary `.ppt` files need LibreOffice pre-conversion, and legacy decks often emit blank RGBA spacers, 90x90 gradient-fill PNGs, repeating small navigation icons, and standalone `返 回` buttons.

This skill provides a **Dual-Track Pipeline**:
- **Track 1 (Zero-Token Fast OOXML Extraction)**: Auto-converts `.ppt` -> `.pptx` if needed, then extracts structured pure Markdown with affine-corrected reading order, sub/superscripts, GFM tables, SmartArt hierarchies, deduplicated relative images (converting `.emf`/`.wmf`/`.tiff` to `.png` and recovering `.webp`), multimedia/OLE notes, speaker notes, and a QA audit summary.
- **Track 2 (Visual Grounding Previews)**: Renders profile-isolated LibreOffice PDF + PyMuPDF PNGs for targeted visual review of flagged slides (diagrams, connectors, arrows, charts, rotated shapes, SmartArt, videos).

---

## 1. Fast Execution via `uv`

> **Paths.** Commands below use `~/.agents/skills/pptx-to-md/`. Any installed copy works: use `~/.claude/skills/pptx-to-md/`, `~/.gemini/config/skills/pptx-to-md/`, or a path relative to this SKILL.md instead -- only one of the three needs to exist.

> **Python.** `uv run` installs what each script's `# /// script` block lists (`python-pptx` and `pymupdf` for `convert_pptx_to_md.py`; `pymupdf` for `render_slide_previews.py`). Without uv, use a virtual environment, never the system Python: `python3 -m venv ~/.venvs/pptx-to-md && ~/.venvs/pptx-to-md/bin/pip install python-pptx pymupdf`, then run each command below with `~/.venvs/pptx-to-md/bin/python -u` in place of `PYTHONUNBUFFERED=1 uv run`.

### 1.1 Direct `.pptx` / `.ppt` to Markdown Conversion
```bash
# Basic conversion (auto-handles .ppt via headless LibreOffice)
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/pptx-to-md/scripts/convert_pptx_to_md.py input.pptx output.md

# Full options: custom media dir, extract embedded videos/audio, visual previews, QA JSON
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/pptx-to-md/scripts/convert_pptx_to_md.py input.ppt output.md \
    --media-dir figures_deck \
    --extract-av \
    --keep-converted-pptx ./tmp_pptx \
    --render-previews --dpi 150 \
    --qa-json output_qa.json
```

### 1.2 Standalone Slide Preview Rendering (`.pptx` or `.ppt`)
```bash
PYTHONUNBUFFERED=1 uv run $HOME/.agents/skills/pptx-to-md/scripts/render_slide_previews.py input.pptx \
    --out-dir previews_deck --dpi 150
```
Note: `render_slide_previews.py` checks `fc-list :lang=zh` and warns if common Windows PPT fonts (`SimSun`, `SimHei`, `Microsoft YaHei`) are missing on Linux, as font fallback metrics can cause slight overlap or clipping in LibreOffice renders.

---

## 2. Guarantees & Built-in QA Audit

- **Pure Standard Markdown**: Zero HTML tags (`<p>`, `<br>`, `<table>`, `<sup>`, `<sub>`).
- **Sub/Superscript Preservation**: Reads `a:rPr/@baseline` in both body runs and GFM table cells, converting to Unicode superscripts/subscripts (`⁰¹²³⁴⁵⁶⁷⁸⁹`, `₀₁₂₃₄₅₆₇₈₉`), `™`/`℠`/`®`, digit-adjacent `°`, or `$^{...}$` / `$_{...}$` fallback.
- **Exact Group & Rotated Geometry**: Composes `grpSpPr/xfrm` `(off, ext, chOff, chExt)` transforms and rotated axis-aligned bounding boxes before dynamic row-overlap clustering.
- **Clean Typography & Hyperlinks**: Merges adjacent runs sharing identical `(bold, italic, link)` styling (including bold+italic nesting), keeps boundary spaces outside `**`/`*`, strips bold-only punctuation (`**。**`), normalizes NBSP/tabs/`\x0b`, normalizes minimum list indent per text frame, drops dead internal `slideN.xml` links and pure nav text boxes (`返回`, `首页`, `目录`, `上一页`, `下一页`), and recovers shape-level external `hlinkClick` URLs.
- **SmartArt & Modern Media Recovery**: Extracts SmartArt hierarchies from `ppt/diagrams/data*.xml`, recovers `.webp` images via rels fallback, converts `.emf`/`.wmf`/`.tiff` to `.png` via LibreOffice, skips uniform blank RGBA images and small AutoShape gradient-fill bitmaps, and filters repeating small template navigation icons (`<= 0.7 in` across `>= max(4, 15%)` slides).
- **Multimedia & OLE Awareness**: Reports embedded videos/audio (with file size; extracts and links them when `--extract-av` is set) and OLE object counts per slide.
- **Expanded PUA Map**: Covers common MathType/Symbol/Wingdings glyphs (including `\uf07e` -> `～`, `\uf066` -> `φ`, `\uf025` -> `%`, `\u318d` -> `·`), fullwidth/en/em-dash scripts, and reports any remaining unmapped `U+E000–U+F8FF` characters in the QA summary.
- **Targeted Visual Review**: Prints (and optionally saves via `--qa-json`) flagged slides containing connectors, arrow shapes, charts, rotated shapes, SmartArt, embedded AV, OLE objects, stripped internal links, or unmapped PUA characters.
