#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "typst>=0.12",
#   "pymupdf>=1.24",
# ]
# ///
"""Convert Markdown files (with CJK text, relative images, LaTeX math, tables, and Mermaid diagrams)
to clean, print-ready PDF via Pandoc + Typst.

Usage:
    PYTHONUNBUFFERED=1 uv run md_to_pdf.py input.md [output.pdf] [options]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path
from urllib.parse import unquote

import pymupdf
import typst

BR_TOKEN = "MD2PDFLINEBREAKTOKEN"
NATIVE_TYPST_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg"}


def text_display_width(text: str) -> float:
    """Estimate visual width in em units for mixed CJK + ASCII labels."""
    width = 0.0
    for ch in text:
        if ord(ch) > 127:
            width += 1.02
        elif ch in "ilI1.,;:!|()[] ":
            width += 0.36
        elif ch in "MWmw":
            width += 0.80
        else:
            width += 0.58
    return width


def detect_fonts(preferred_cjk: str | None = None) -> tuple[list[str], list[str]]:
    """Discover installed CJK body and monospace fonts via fc-list."""
    installed: set[str] = set()
    if shutil.which("fc-list"):
        try:
            out = subprocess.run(
                ["fc-list", ":", "family"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            ).stdout
            for line in out.splitlines():
                for fam in line.split(","):
                    fam = fam.strip()
                    if fam:
                        installed.add(fam)
        except Exception:
            pass

    body_candidates = [
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "PingFang SC",
        "Microsoft YaHei",
        "WenQuanYi Micro Hei",
        "WenQuanYi Zen Hei",
        "DejaVu Sans",
    ]
    mono_candidates = [
        "Noto Sans Mono CJK SC",
        "Sarasa Mono SC",
        "WenQuanYi Micro Hei Mono",
        "DejaVu Sans Mono",
    ]
    if preferred_cjk:
        body_candidates = [preferred_cjk] + [f for f in body_candidates if f != preferred_cjk]

    if installed:
        body = [f for f in body_candidates if f in installed] or body_candidates[:3]
        mono = [f for f in mono_candidates if f in installed] or mono_candidates[:2]
    else:
        body = body_candidates[:4]
        mono = mono_candidates[:2]
    return body, mono


def parse_mermaid_flowchart(mermaid_code: str) -> tuple[str, dict[str, str], list[tuple[str, str]]] | None:
    """Parse simple Mermaid `flowchart LR/TD/TB` (or `graph LR/TD/TB`) blocks."""
    lines = [l.strip() for l in mermaid_code.splitlines() if l.strip() and not l.strip().startswith("%%")]
    if not lines:
        return None
    header = lines[0]
    m_hdr = re.match(r"^(?:flowchart|graph)\s+(LR|RL|TD|TB)\b", header, re.I)
    if not m_hdr:
        return None
    direction = m_hdr.group(1).upper()
    if direction == "TB":
        direction = "TD"

    nodes: dict[str, str] = {}
    edges: list[tuple[str, str]] = []
    # Match node forms: A["label"], A[label], A("label"), A(label), A{"label"}, A{label}, or bare A
    token_re = re.compile(
        r'^([A-Za-z0-9_-]+)(?:\s*(?:\["([^"]+)"\]|\[([^\]]+)\]|\("([^"]+)"\)|\(([^)]+)\)|\{"([^"]+)"\}|\{([^}]+)\}))?$'
    )
    edge_split_re = re.compile(r"\s*(?:--+>?|==+>?|\.-+>?)\s*(?:\|[^|]*\|\s*)?")

    for line in lines[1:]:
        if line.startswith(("subgraph", "end", "classDef", "class ", "style ", "linkStyle ")):
            continue
        if re.search(r"(--+>?|==+>?|\.-+>?)", line):
            parts = [p.strip() for p in edge_split_re.split(line) if p.strip()]
            ids: list[str] = []
            for part in parts:
                m = token_re.match(part)
                if not m:
                    return None
                nid = m.group(1)
                label = next((g for g in m.groups()[1:] if g is not None), None)
                if label is not None:
                    nodes[nid] = label.replace("<br/>", " ").replace("<br>", " ").strip()
                elif nid not in nodes:
                    nodes[nid] = nid
                ids.append(nid)
            for a, b in zip(ids, ids[1:]):
                edges.append((a, b))
        else:
            m = token_re.match(line)
            if m:
                nid = m.group(1)
                label = next((g for g in m.groups()[1:] if g is not None), None)
                if label is not None:
                    nodes[nid] = label.replace("<br/>", " ").replace("<br>", " ").strip()
                elif nid not in nodes:
                    nodes[nid] = nid

    if not nodes or not edges:
        return None
    return direction, nodes, edges


def render_mermaid_svg_builtin(
    mermaid_code: str, out_svg: Path, body_fonts: list[str], monochrome: bool = False
) -> bool:
    """Render simple flowchart LR/TD graphs into crisp vector SVG with local CJK fonts."""
    parsed = parse_mermaid_flowchart(mermaid_code)
    if not parsed:
        return False
    direction, nodes, edges = parsed

    children: dict[str, list[str]] = {n: [] for n in nodes}
    indeg: dict[str, int] = {n: 0 for n in nodes}
    for a, b in edges:
        if b not in children.setdefault(a, []):
            children[a].append(b)
            indeg[b] = indeg.get(b, 0) + 1
            indeg.setdefault(a, 0)

    roots = [n for n in nodes if indeg.get(n, 0) == 0] or [next(iter(nodes))]

    depth: dict[str, int] = {}
    slot: dict[str, float] = {}
    visited: set[str] = set()
    leaf_counter = [0]

    def dfs(u: str, d: int) -> float:
        if u in visited:
            return slot[u]
        visited.add(u)
        depth[u] = d
        ch = [v for v in children.get(u, []) if v not in visited]
        if not ch:
            pos_val = float(leaf_counter[0])
            leaf_counter[0] += 1
            slot[u] = pos_val
            return pos_val
        vals = [dfs(v, d + 1) for v in ch]
        pos_val = (vals[0] + vals[-1]) / 2.0
        slot[u] = pos_val
        return pos_val

    for r in roots:
        dfs(r, 0)
    for n in nodes:
        if n not in visited:
            dfs(n, 0)

    max_depth = max(depth.values()) if depth else 0
    font_size = 13.5
    pad_x = 18.0
    box_h = 33.0
    margin = 16.0
    font_family = ", ".join(body_fonts[:3] + ["sans-serif"])

    node_w = {
        n: max(92.0, text_display_width(lbl) * font_size * 1.06 + 2 * pad_x)
        for n, lbl in nodes.items()
    }

    if monochrome:
        palettes = [
            ("#FFFFFF", "#000000", "#000000", "700"),
            ("#FFFFFF", "#000000", "#000000", "600"),
            ("#FFFFFF", "#000000", "#000000", "400"),
            ("#FFFFFF", "#000000", "#000000", "400"),
        ]
        arrow_color = "#000000"
    else:
        palettes = [
            ("#1E3A5F", "#1E3A5F", "#FFFFFF", "700"),
            ("#EBF3FA", "#3B7DDD", "#1A365D", "600"),
            ("#F7FAFC", "#8AA8C7", "#1F2937", "400"),
            ("#FFFBEB", "#D97706", "#78350F", "400"),
        ]
        arrow_color = "#64748B"

    pos: dict[str, tuple[float, float, float, float]] = {}
    if direction in ("LR", "RL"):
        row_gap = 12.0
        col_gap = 38.0
        col_w = [0.0] * (max_depth + 1)
        for n, d in depth.items():
            col_w[d] = max(col_w[d], node_w[n])
        col_x = [margin]
        for d in range(1, max_depth + 1):
            col_x.append(col_x[-1] + col_w[d - 1] + col_gap)
        total_w = col_x[-1] + col_w[-1] + margin
        total_h = margin * 2 + max(1, leaf_counter[0]) * box_h + max(0, leaf_counter[0] - 1) * row_gap
        for n in nodes:
            d = depth[n]
            w = node_w[n]
            x = col_x[d] if direction == "LR" else total_w - col_x[d] - w
            y = margin + slot[n] * (box_h + row_gap)
            pos[n] = (x, y, w, box_h)
    else:  # TD
        row_gap = 38.0
        col_gap = 16.0
        max_slot_w = max(node_w.values()) if node_w else 120.0
        total_w = margin * 2 + max(1, leaf_counter[0]) * max_slot_w + max(0, leaf_counter[0] - 1) * col_gap
        total_h = margin * 2 + (max_depth + 1) * box_h + max_depth * row_gap
        for n in nodes:
            d = depth[n]
            w = node_w[n]
            cx = margin + slot[n] * (max_slot_w + col_gap) + max_slot_w / 2.0
            x = cx - w / 2.0
            y = margin + d * (box_h + row_gap)
            pos[n] = (x, y, w, box_h)

    svg_parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w:.1f}" height="{total_h:.1f}" '
        f'viewBox="0 0 {total_w:.1f} {total_h:.1f}">',
        "<defs>",
        '  <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        f'    <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill="{arrow_color}"/>',
        "  </marker>",
        "</defs>",
        f'<rect x="0" y="0" width="{total_w:.1f}" height="{total_h:.1f}" rx="8" fill="#FFFFFF"/>',
    ]

    for a, b in edges:
        ax, ay, aw, ah = pos[a]
        bx, by, bw, bh = pos[b]
        if direction == "LR":
            x1, y1 = ax + aw, ay + ah / 2.0
            x2, y2 = bx - 2.0, by + bh / 2.0
            mx = (x1 + x2) / 2.0
            path_d = f"M {x1:.1f} {y1:.1f} C {mx:.1f} {y1:.1f}, {mx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
        elif direction == "RL":
            x1, y1 = ax, ay + ah / 2.0
            x2, y2 = bx + bw + 2.0, by + bh / 2.0
            mx = (x1 + x2) / 2.0
            path_d = f"M {x1:.1f} {y1:.1f} C {mx:.1f} {y1:.1f}, {mx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
        else:
            x1, y1 = ax + aw / 2.0, ay + ah
            x2, y2 = bx + bw / 2.0, by - 2.0
            my = (y1 + y2) / 2.0
            path_d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {my:.1f}, {x2:.1f} {my:.1f}, {x2:.1f} {y2:.1f}"
        svg_parts.append(
            f'<path d="{path_d}" fill="none" stroke="{arrow_color}" stroke-width="1.5" marker-end="url(#arrow)"/>'
        )

    for n, lbl in nodes.items():
        d = depth[n]
        fill, stroke, text_color, weight = palettes[min(d, len(palettes) - 1)]
        x, y, w, h = pos[n]
        svg_parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="6" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
        )
        svg_parts.append(
            f'<text x="{x + w / 2.0:.1f}" y="{y + h / 2.0 + 4.8:.1f}" '
            f'text-anchor="middle" font-family="{escape(font_family)}" '
            f'font-size="{font_size}" font-weight="{weight}" fill="{text_color}">'
            f'{escape(lbl)}</text>'
        )

    svg_parts.append("</svg>")
    out_svg.write_text("\n".join(svg_parts), encoding="utf-8")
    return True


def render_mermaid(
    mermaid_code: str, out_svg: Path, body_fonts: list[str], monochrome: bool = False
) -> bool:
    """Render Mermaid block to SVG: try built-in vector renderer first for simple flowcharts, else mmdc."""
    if render_mermaid_svg_builtin(mermaid_code, out_svg, body_fonts, monochrome=monochrome):
        return True
    mmdc = shutil.which("mmdc")
    if mmdc:
        mmd_in = out_svg.with_suffix(".mmd")
        mmd_in.write_text(mermaid_code, encoding="utf-8")
        res = subprocess.run(
            [mmdc, "-i", str(mmd_in), "-o", str(out_svg), "-b", "white"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and out_svg.exists():
            return True
    return False


def extract_title(md_text: str, fallback: str) -> str:
    """Extract document title from YAML frontmatter or first H1 heading."""
    if md_text.startswith("---\n"):
        end = md_text.find("\n---", 4)
        if end != -1:
            fm = md_text[4:end]
            m = re.search(r'^title\s*:\s*["\']?(.+?)["\']?\s*$', fm, re.M)
            if m:
                return m.group(1).strip()
    for line in md_text.splitlines():
        m = re.match(r"^#\s+(.+)$", line.strip())
        if m:
            return m.group(1).strip()
    return fallback


def resolve_and_normalize_image(
    src: str, md_dir: Path, tmp_dir: Path, converted_idx: list[int]
) -> tuple[str | None, str | None]:
    """Resolve an image link relative to md_dir; convert non-native raster formats to PNG."""
    src_clean = src.strip()
    if src_clean.startswith("<") and src_clean.endswith(">"):
        src_clean = src_clean[1:-1].strip()
    if re.match(r"^https?://", src_clean, re.I):
        return None, f"Remote image URL skipped (download locally first): {src_clean}"

    # Strip optional title after path if any
    candidate = Path(src_clean) if os.path.isabs(src_clean) else (md_dir / src_clean)
    if not candidate.exists():
        unquoted = unquote(src_clean)
        candidate_uq = Path(unquoted) if os.path.isabs(unquoted) else (md_dir / unquoted)
        if candidate_uq.exists():
            candidate = candidate_uq
        else:
            return None, f"Missing image file: {src_clean} (resolved: {candidate})"

    resolved = candidate.resolve()
    ext = resolved.suffix.lower()
    if ext in NATIVE_TYPST_IMAGE_EXTS:
        return str(resolved), None

    # Convert formats like .webp/.bmp/.tiff to PNG via PyMuPDF
    try:
        converted_idx[0] += 1
        out_png = tmp_dir / f"converted_img_{converted_idx[0]}.png"
        doc = pymupdf.open(str(resolved))
        pix = doc[0].get_pixmap()
        pix.save(str(out_png))
        doc.close()
        return str(out_png.resolve()), None
    except Exception as exc:
        return None, f"Failed to convert unsupported image {resolved}: {exc}"


def preprocess_markdown(
    md_text: str,
    md_dir: Path,
    tmp_dir: Path,
    body_fonts: list[str],
    monochrome: bool = False,
) -> tuple[str, dict[str, int], list[str]]:
    """Preprocess Markdown for clean Pandoc -> Typst conversion."""
    warnings: list[str] = []
    stats = {"source_images": 0, "mermaid_rendered": 0, "mermaid_fallback": 0}

    # 1. Fix blockquote list items lacking a blank `>` line before them
    lines = md_text.splitlines()
    fixed_lines: list[str] = []
    for line in lines:
        if (
            re.match(r"^>\s*[-*+]\s+", line)
            and fixed_lines
            and fixed_lines[-1].startswith(">")
            and fixed_lines[-1].strip() != ">"
            and not re.match(r"^>\s*[-*+]\s+", fixed_lines[-1])
        ):
            fixed_lines.append(">")
        fixed_lines.append(line)

    # 2. Replace <br> / <br/> outside fenced code blocks with line-break placeholder
    out_br: list[str] = []
    in_fence = False
    for line in fixed_lines:
        if re.match(r"^\s*(```|~~~)", line):
            in_fence = not in_fence
            out_br.append(line)
        elif in_fence:
            out_br.append(line)
        else:
            out_br.append(re.sub(r"<br\s*/?>", f" {BR_TOKEN} ", line, flags=re.I))
    text = "\n".join(out_br)

    # 3. Render ```mermaid blocks to vector SVGs
    mermaid_idx = [0]

    def replace_mermaid(match: re.Match) -> str:
        mermaid_idx[0] += 1
        svg_path = tmp_dir / f"mermaid_{mermaid_idx[0]}.svg"
        if render_mermaid(match.group(1), svg_path, body_fonts, monochrome=monochrome):
            stats["mermaid_rendered"] += 1
            return f"\n![]({svg_path.resolve()})\n"
        stats["mermaid_fallback"] += 1
        warnings.append(
            f"Mermaid block #{mermaid_idx[0]} uses an unsupported diagram type (install mmdc to render it); kept as code block."
        )
        return match.group(0)

    text = re.sub(r"```mermaid\s*\n(.*?)```", replace_mermaid, text, flags=re.S)

    # 4. Resolve image links (standalone lines and inline images)
    converted_idx = [0]
    src_lines = text.splitlines()
    final_lines: list[str] = []
    standalone_img_re = re.compile(r'^!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)\s*$')
    inline_img_re = re.compile(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)')

    in_fence = False
    for idx, line in enumerate(src_lines):
        if re.match(r"^\s*(```|~~~)", line):
            in_fence = not in_fence
            final_lines.append(line)
            continue
        if in_fence:
            final_lines.append(line)
            continue

        m = standalone_img_re.match(line)
        if m:
            alt, raw_src = m.group(1), m.group(2)
            abs_src, warn = resolve_and_normalize_image(raw_src, md_dir, tmp_dir, converted_idx)
            if warn:
                warnings.append(warn)
                final_lines.append(f"> *[Image unavailable: {alt or raw_src}]*")
                continue
            assert abs_src is not None
            if not abs_src.endswith(".svg"):
                stats["source_images"] += 1
            # Suppress redundant Pandoc figure caption if next non-empty line is already a figure caption
            has_following_caption = False
            for j in range(idx + 1, min(idx + 4, len(src_lines))):
                nxt = src_lines[j].strip()
                if nxt:
                    if re.match(r"^[*_\uff08(]?(?:\u56fe|Figure|Fig\.?)\s*[\dA-Za-z-]", nxt, re.I):
                        has_following_caption = True
                    break
            if has_following_caption or not alt.strip():
                final_lines.append(f"![]({abs_src})")
            else:
                final_lines.append(f"![{alt}]({abs_src})")
        elif "![" in line:
            def repl_inline(im: re.Match) -> str:
                alt, raw_src = im.group(1), im.group(2)
                abs_src, warn = resolve_and_normalize_image(raw_src, md_dir, tmp_dir, converted_idx)
                if warn:
                    warnings.append(warn)
                    return f"*[Image unavailable: {alt or raw_src}]*"
                assert abs_src is not None
                if not abs_src.endswith(".svg"):
                    stats["source_images"] += 1
                return f"![{alt}]({abs_src})"

            final_lines.append(inline_img_re.sub(repl_inline, line))
        else:
            final_lines.append(line)

    return "\n".join(final_lines) + "\n", stats, warnings


def constrain_images_in_typst(typ_body: str, max_img_height_cm: float = 8.2) -> str:
    """Rewrite Pandoc-generated Typst image calls so every image fits cleanly inside page bounds."""

    def make_img_call(path: str, inside_figure: bool) -> str:
        if path.endswith(".svg"):
            # Scale down wide SVGs to 100% text width, but do not blow up small SVGs
            svg_w_pt = None
            try:
                head = Path(path).read_text(encoding="utf-8", errors="ignore")[:500]
                m_w = re.search(r'width="([0-9.]+)"', head)
                if m_w:
                    svg_w_pt = float(m_w.group(1)) * 0.75
            except Exception:
                pass
            if svg_w_pt is not None and svg_w_pt < 460.0:
                core = f'#image("{path}", width: {svg_w_pt:.1f}pt)'
            else:
                core = f'#image("{path}", width: 100%)'
        else:
            try:
                doc = pymupdf.open(path)
                rect = doc[0].rect
                w, h = rect.width, rect.height
                doc.close()
                ratio = w / h if h > 0 else 1.5
                if ratio < 1.15:
                    core = f'#image("{path}", width: 72%, height: {max_img_height_cm - 0.6:.1f}cm, fit: "contain")'
                elif ratio < 1.65:
                    core = f'#image("{path}", width: 80%, height: {max_img_height_cm:.1f}cm, fit: "contain")'
                else:
                    core = f'#image("{path}", width: 88%, height: {max_img_height_cm - 0.2:.1f}cm, fit: "contain")'
            except Exception:
                core = f'#image("{path}", width: 82%, height: {max_img_height_cm:.1f}cm, fit: "contain")'
        return core if inside_figure else f"#align(center)[{core}]"

    # Pandoc emits `#box(width: ...pt, image("..."))` for bare images and `#image("...")` inside #figure(...)
    typ_body = re.sub(
        r'#box\([^()\n]*image\("([^"]+)"\)\)',
        lambda m: make_img_call(m.group(1), inside_figure=False),
        typ_body,
    )
    typ_body = re.sub(
        r'#image\("([^"]+)"\)',
        lambda m: make_img_call(m.group(1), inside_figure=True),
        typ_body,
    )
    return typ_body


def typst_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def parse_length_pt(raw: str) -> tuple[str, float]:
    """Parse a Typst length string (cm/mm/in/pt, bare float treated as cm) -> (typst_str, pt)."""
    s = raw.strip()
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*(cm|mm|in|pt)?$", s, re.I)
    if not m:
        raise ValueError(f"Invalid margin length: {raw!r} (expected e.g. 1.8cm, 18mm, 50pt)")
    val = float(m.group(1))
    unit = (m.group(2) or "cm").lower()
    factor = {"cm": 72.0 / 2.54, "mm": 72.0 / 25.4, "in": 72.0, "pt": 1.0}[unit]
    return f"{val:g}{unit}", val * factor


def parse_margins(margin_spec: str) -> tuple[dict[str, str], dict[str, float]]:
    """Parse margin spec: '1.8cm' (all), '2.0cm,1.8cm' (y,x), or 'top,right,bottom,left'."""
    parts = [p.strip() for p in margin_spec.split(",") if p.strip()]
    if len(parts) == 1:
        t = r = b = l = parts[0]
    elif len(parts) == 2:
        t = b = parts[0]
        r = l = parts[1]
    elif len(parts) == 4:
        t, r, b, l = parts
    else:
        raise ValueError(f"Invalid --margin value: {margin_spec!r} (use 1, 2, or 4 comma-separated lengths)")
    strs: dict[str, str] = {}
    pts: dict[str, float] = {}
    for k, raw in (("top", t), ("right", r), ("bottom", b), ("left", l)):
        strs[k], pts[k] = parse_length_pt(raw)
    return strs, pts


def resolve_table_style(theme: str, table_style: str) -> str:
    """Resolve 'auto' table style based on selected theme."""
    if table_style != "auto":
        return table_style
    return {"modern": "striped", "bw": "grid", "academic": "three-line"}.get(theme, "striped")


def _extract_typst_cell_text(cell_src: str) -> tuple[str, bool]:
    """Extract approximate plain text and bold flag from a Pandoc-generated Typst table cell."""
    s = cell_src.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    is_bold = bool(re.match(r"^\s*#strong\[", s))
    s = s.replace("#linebreak()", "\n")
    # Unwrap common Typst inline markup wrappers while keeping inner text
    for _ in range(4):
        new_s = re.sub(r"#(?:strong|emph|strike|underline|smallcaps)\[([^\[\]]*)\];?", r"\1", s)
        new_s = re.sub(r'#link\("[^"]*"\)\[([^\[\]]*)\];?', r"\1", new_s)
        if new_s == s:
            break
        s = new_s
    # Approximate Typst math spans for width estimation
    def _approx_math(m: re.Match) -> str:
        inner = m.group(1)
        inner = re.sub(r'"([^"]*)"', r"\1", inner)
        inner = inner.replace("tilde.op", "~").replace("times", "x").replace("arrow.r.long", "->")
        inner = re.sub(r"\b[a-z]+\.[a-z.]+\b", "", inner)
        return inner.strip()

    s = re.sub(r"\$([^$]+)\$", _approx_math, s)
    s = re.sub(r"\\([\[\]()*_\-#$`\\])", r"\1", s)
    return s.strip(), is_bold


def _split_typst_args(inner: str) -> list[str]:
    """Split top-level comma-separated arguments inside a Typst #table(...) call."""
    args: list[str] = []
    cur: list[str] = []
    depth_paren = 0
    depth_bracket = 0
    depth_brace = 0
    in_str = False
    in_math = False
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if depth_bracket > 0:
            if ch == "\\" and i + 1 < n:
                cur.append(ch)
                cur.append(inner[i + 1])
                i += 2
                continue
            if ch == "$":
                in_math = not in_math
            elif not in_math:
                if ch == "[":
                    depth_bracket += 1
                elif ch == "]":
                    depth_bracket -= 1
            cur.append(ch)
            i += 1
            continue

        # Code mode (depth_bracket == 0)
        if in_str:
            cur.append(ch)
            if ch == "\\" and i + 1 < n:
                cur.append(inner[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue

        if ch == "/" and i + 1 < n and inner[i + 1] == "/":
            # Line comment in code mode
            while i < n and inner[i] != "\n":
                cur.append(inner[i])
                i += 1
            continue
        if ch == '"':
            in_str = True
            cur.append(ch)
        elif ch == "[":
            depth_bracket += 1
            cur.append(ch)
        elif ch == "(":
            depth_paren += 1
            cur.append(ch)
        elif ch == ")":
            depth_paren -= 1
            cur.append(ch)
        elif ch == "{":
            depth_brace += 1
            cur.append(ch)
        elif ch == "}":
            depth_brace -= 1
            cur.append(ch)
        elif ch == "," and depth_paren == 0 and depth_brace == 0:
            item = "".join(cur).strip()
            if item:
                args.append(item)
            cur = []
        else:
            cur.append(ch)
        i += 1

    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def _find_matching_paren(src: str, open_idx: int) -> int:
    """Find matching ')' for '(' at open_idx in Typst source, respecting content blocks and math."""
    depth_paren = 1
    depth_bracket = 0
    in_str = False
    in_math = False
    i = open_idx + 1
    n = len(src)
    while i < n:
        ch = src[i]
        if depth_bracket > 0:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$":
                in_math = not in_math
            elif not in_math:
                if ch == "[":
                    depth_bracket += 1
                elif ch == "]":
                    depth_bracket -= 1
            i += 1
            continue

        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue

        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth_bracket += 1
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren -= 1
            if depth_paren == 0:
                return i
        i += 1
    return -1


def _compute_column_layout(
    rows_text: list[list[tuple[str, bool]]],
    num_cols: int,
    base_font_size: float,
    text_width_pt: float,
) -> tuple[list[float], float, float, float]:
    """Compute weighted column percentage widths, table font size, and horizontal/vertical inset."""
    if num_cols >= 8:
        tbl_font = min(base_font_size, 8.2)
        inset_x, inset_y = 4.0, 4.5
    elif num_cols >= 6:
        tbl_font = min(base_font_size, 8.6)
        inset_x, inset_y = 4.5, 4.8
    elif num_cols == 5:
        tbl_font = min(base_font_size, 9.2)
        inset_x, inset_y = 5.0, 5.0
    else:
        tbl_font = base_font_size
        inset_x, inset_y = 6.0, 5.0

    header_w = [0.0] * num_cols
    max_token_w = [0.0] * num_cols
    col_cell_ws: list[list[float]] = [[] for _ in range(num_cols)]

    token_split_re = re.compile(r"[\s/\u3001\uff0c,;:\uff1b\uff1a\uff08\uff09()\u3010\u3011\[\]|+]+")
    ascii_alnum_re = re.compile(r"[A-Za-z0-9]")

    for r_idx, row in enumerate(rows_text):
        for c_idx in range(min(num_cols, len(row))):
            txt, is_bold = row[c_idx]
            if not txt:
                continue
            bold_mult = 1.08 if (r_idx == 0 or is_bold) else 1.0
            segs = [seg.strip() for seg in txt.splitlines() if seg.strip()] or [txt]
            seg_max = max(text_display_width(seg) for seg in segs)
            if r_idx == 0:
                header_w[c_idx] = seg_max * bold_mult
            else:
                col_cell_ws[c_idx].append(seg_max * bold_mult)

            # Measure longest unbreakable ASCII/alphanumeric token (allow break after hyphen)
            for chunk in token_split_re.split(txt):
                if not chunk or not ascii_alnum_re.search(chunk):
                    continue
                sub_parts = chunk.split("-")
                for p_i, sub in enumerate(sub_parts):
                    piece = sub + ("-" if p_i < len(sub_parts) - 1 else "")
                    if piece and ascii_alnum_re.search(piece):
                        w = text_display_width(piece) * bold_mult
                        if w > max_token_w[c_idx]:
                            max_token_w[c_idx] = w

    def _calc_min_pts(fsize: float, ix: float) -> list[float]:
        mins: list[float] = []
        for c in range(num_cols):
            # Prevent unbreakable ASCII words from overflowing into adjacent columns
            word_pt = max_token_w[c] * fsize * 1.12
            # Avoid single-character vertical stacking on short headers when space allows
            hdr_cap = 4.2 if num_cols >= 6 else 6.0
            hdr_pt = min(header_w[c], hdr_cap) * fsize
            mins.append(max(word_pt, hdr_pt, 2.2 * fsize) + 2.0 * ix + 2.5)
        return mins

    min_pts = _calc_min_pts(tbl_font, inset_x)
    # If unbreakable tokens still exceed text width, scale down font/inset gracefully
    while sum(min_pts) > text_width_pt and tbl_font > 7.2:
        tbl_font = round(max(7.2, tbl_font - 0.3), 1)
        inset_x = max(3.0, round(inset_x - 0.3, 1))
        min_pts = _calc_min_pts(tbl_font, inset_x)

    des_weights: list[float] = []
    for c in range(num_cols):
        ws = sorted(col_cell_ws[c])
        if ws:
            p75 = ws[min(len(ws) - 1, int(len(ws) * 0.75))]
            avg = sum(ws) / len(ws)
            typical = 0.6 * p75 + 0.4 * avg
        else:
            typical = header_w[c]
        typical = max(typical, header_w[c] * 0.85, 2.0)
        des_weights.append(typical ** 0.62)

    total_min = sum(min_pts)
    if total_min <= text_width_pt:
        rem = text_width_pt - total_min
        w_sum = sum(des_weights) or float(num_cols)
        final_pts = [min_pts[c] + rem * (des_weights[c] / w_sum) for c in range(num_cols)]
    else:
        final_pts = [text_width_pt * (min_pts[c] / total_min) for c in range(num_cols)]

    # Convert to percentages summing cleanly to 100.0
    raw_pcts = [round(100.0 * p / text_width_pt, 1) for p in final_pts]
    diff = round(100.0 - sum(raw_pcts), 1)
    if diff != 0.0 and raw_pcts:
        max_idx = max(range(num_cols), key=lambda idx: raw_pcts[idx])
        raw_pcts[max_idx] = round(raw_pcts[max_idx] + diff, 1)

    return raw_pcts, tbl_font, inset_x, inset_y


def optimize_tables_in_typst(
    typ_body: str,
    *,
    base_font_size: float,
    text_width_pt: float,
    table_style: str,
    rule_color: str,
) -> str:
    """Post-process Pandoc-generated #table(...) blocks for balanced widths, header repeat, and clean alignment."""
    out: list[str] = []
    pos = 0
    n = len(typ_body)
    needle = "#table("

    while pos < n:
        idx = typ_body.find(needle, pos)
        if idx == -1:
            out.append(typ_body[pos:])
            break
        open_paren = idx + len("#table")
        close_paren = _find_matching_paren(typ_body, open_paren)
        if close_paren == -1:
            out.append(typ_body[pos:])
            break

        out.append(typ_body[pos:idx])
        inner = typ_body[open_paren + 1 : close_paren]
        args = _split_typst_args(inner)

        kwargs: list[tuple[str, str]] = []
        positionals: list[str] = []
        for a in args:
            m_kw = re.match(r"^([a-zA-Z_][a-zA-Z0-9_-]*)\s*:\s*(.*)$", a, re.S)
            if m_kw and not a.startswith("[") and not a.startswith("table."):
                kwargs.append((m_kw.group(1), m_kw.group(2).strip()))
            else:
                positionals.append(a)

        # Determine column count from columns: N or columns: (...)
        num_cols = 0
        for k, v in kwargs:
            if k == "columns":
                if re.fullmatch(r"\d+", v):
                    num_cols = int(v)
                elif v.startswith("(") and v.endswith(")"):
                    num_cols = len(_split_typst_args(v[1:-1]))
                break

        has_header_obj = bool(positionals and positionals[0].startswith("table.header("))
        if num_cols <= 0 or not positionals:
            out.append(typ_body[idx : close_paren + 1])
            pos = close_paren + 1
            continue

        # Collect rows of plain text for column width calculation
        cell_items = [p for p in positionals if p.startswith("[")]
        rows_text: list[list[tuple[str, bool]]] = []
        if has_header_obj:
            m_hdr = re.match(r"^table\.header\((.*)\)$", positionals[0], re.S)
            if m_hdr:
                hdr_cells = [x for x in _split_typst_args(m_hdr.group(1)) if x.startswith("[")]
                if hdr_cells:
                    rows_text.append([_extract_typst_cell_text(c) for c in hdr_cells[:num_cols]])
        for r_start in range(0, len(cell_items), num_cols):
            chunk = cell_items[r_start : r_start + num_cols]
            if chunk:
                rows_text.append([_extract_typst_cell_text(c) for c in chunk])

        col_pcts, tbl_font, inset_x, inset_y = _compute_column_layout(
            rows_text, num_cols, base_font_size, text_width_pt
        )

        # Rebuild kwargs: weighted percentage columns, auto->left alignment, adaptive inset
        new_kwargs: list[str] = []
        seen_cols = False
        seen_inset = False
        for k, v in kwargs:
            if k == "columns":
                pct_tuple = ", ".join(f"{p:g}%" for p in col_pcts)
                if num_cols == 1:
                    pct_tuple += ","
                new_kwargs.append(f"  columns: ({pct_tuple}),")
                seen_cols = True
            elif k == "align":
                # Replace unspecified 'auto' alignment with 'left' so outer align(center) does not center cells
                v_fixed = re.sub(r"\bauto\b", "left", v)
                new_kwargs.append(f"  align: {v_fixed},")
            elif k == "inset":
                new_kwargs.append(f"  inset: (x: {inset_x:g}pt, y: {inset_y:g}pt),")
                seen_inset = True
            else:
                new_kwargs.append(f"  {k}: {v},")

        if not seen_cols:
            pct_tuple = ", ".join(f"{p:g}%" for p in col_pcts)
            if num_cols == 1:
                pct_tuple += ","
            new_kwargs.insert(0, f"  columns: ({pct_tuple}),")
        if not seen_inset:
            new_kwargs.append(f"  inset: (x: {inset_x:g}pt, y: {inset_y:g}pt),")

        # Rebuild positional body with table.header(...) wrapping and optional three-line rules
        new_body: list[str] = []
        if has_header_obj:
            new_body.extend(f"  {p}," for p in positionals)
        elif len(positionals) >= num_cols and all(p.startswith("[") for p in positionals[:num_cols]):
            hdr_cells = positionals[:num_cols]
            body_cells = positionals[num_cols:]
            hdr_lines = ["  table.header("]
            if table_style == "three-line":
                hdr_lines.append(f"    table.hline(stroke: 1.0pt + {rule_color}),")
            hdr_lines.append("    " + ", ".join(hdr_cells) + ",")
            if table_style == "three-line":
                hdr_lines.append(f"    table.hline(stroke: 0.75pt + {rule_color}),")
            hdr_lines.append("  ),")
            new_body.append("\n".join(hdr_lines))
            new_body.extend(f"  {c}," for c in body_cells)
            if table_style == "three-line":
                new_body.append(f"  table.hline(stroke: 1.0pt + {rule_color}),")
        else:
            new_body.extend(f"  {p}," for p in positionals)

        table_call = "table(\n" + "\n".join(new_kwargs) + "\n" + "\n".join(new_body) + "\n)"
        if tbl_font < base_font_size - 0.05:
            out.append(f"#{{ set text(size: {tbl_font:g}pt); {table_call} }}")
        else:
            out.append("#" + table_call)

        pos = close_paren + 1

    return "".join(out)


def build_preamble(
    title: str,
    body_fonts: list[str],
    mono_fonts: list[str],
    paper: str,
    font_size: float,
    show_header: bool,
    *,
    theme: str = "modern",
    table_style: str = "auto",
    margins: dict[str, str] | None = None,
    extra_typ_code: str = "",
) -> str:
    body_font_tuple = ", ".join(f'"{typst_str(f)}"' for f in body_fonts)
    mono_font_tuple = ", ".join(f'"{typst_str(f)}"' for f in mono_fonts)
    math_cjk = typst_str(body_fonts[0])
    safe_title = typst_str(title)
    m = margins or {"top": "2.0cm", "bottom": "2.0cm", "left": "1.8cm", "right": "1.8cm"}
    resolved_tbl = resolve_table_style(theme, table_style)

    if theme == "bw":
        text_fill = "black"
        header_footer_fill = "black"
        h1_fill = h2_fill = h3_fill = h4_fill = h5_fill = "black"
        h1_rule = "1.0pt + black"
        h2_bar = None
        inline_code_fill = "none"
        inline_code_stroke = "none"
        inline_code_text = "black"
        block_code_fill = "none"
        block_code_stroke = "0.5pt + black"
        quote_fill = "none"
        quote_stroke = "(left: 2pt + black)"
        caption_fill = "black"
        hr_stroke = "0.6pt + black"
        border_strong = "black"
        border_thin = "black"
        tbl_hdr_fill = "none"
        tbl_alt_fill = "none"
        emoji_colors = {
            "green": "black",
            "red": "black",
            "amber": "black",
            "yellow": "black",
            "blue": "black",
        }
    elif theme == "academic":
        text_fill = "black"
        header_footer_fill = "luma(90)"
        h1_fill = h2_fill = h3_fill = h4_fill = h5_fill = "black"
        h1_rule = "1.0pt + black"
        h2_bar = None
        inline_code_fill = "luma(244)"
        inline_code_stroke = "none"
        inline_code_text = "black"
        block_code_fill = "luma(248)"
        block_code_stroke = "0.5pt + luma(180)"
        quote_fill = "luma(248)"
        quote_stroke = "(left: 2.5pt + luma(90))"
        caption_fill = "luma(70)"
        hr_stroke = "0.6pt + luma(160)"
        border_strong = "black"
        border_thin = "luma(140)"
        tbl_hdr_fill = "luma(240)"
        tbl_alt_fill = "luma(250)"
        emoji_colors = {
            "green": "black",
            "red": "black",
            "amber": "black",
            "yellow": "black",
            "blue": "black",
        }
    else:  # modern (default)
        text_fill = 'rgb("#1F2937")'
        header_footer_fill = "luma(120)"
        h1_fill = 'rgb("#0F2942")'
        h2_fill = 'rgb("#1E3A5F")'
        h3_fill = 'rgb("#1E40AF")'
        h4_fill = 'rgb("#334155")'
        h5_fill = 'rgb("#475569")'
        h1_rule = '1.4pt + rgb("#2563EB")'
        h2_bar = 'rgb("#2563EB")'
        inline_code_fill = 'rgb("#F1F5F9")'
        inline_code_stroke = "none"
        inline_code_text = 'rgb("#0F172A")'
        block_code_fill = 'rgb("#F8FAFC")'
        block_code_stroke = '0.6pt + rgb("#CBD5E1")'
        quote_fill = 'rgb("#F0F7FF")'
        quote_stroke = '(left: 3pt + rgb("#3B82F6"))'
        caption_fill = 'rgb("#475569")'
        hr_stroke = '0.6pt + rgb("#CBD5E1")'
        border_strong = 'rgb("#94A3B8")'
        border_thin = 'rgb("#CBD5E1")'
        tbl_hdr_fill = 'rgb("#EBF3FA")'
        tbl_alt_fill = 'rgb("#F8FAFC")'
        emoji_colors = {
            "green": 'rgb("#16A34A")',
            "red": 'rgb("#DC2626")',
            "amber": 'rgb("#D97706")',
            "yellow": 'rgb("#CA8A04")',
            "blue": 'rgb("#2563EB")',
        }

    header_block = (
        f'''  header: context {{
    if counter(page).get().first() > 1 [
      #set text(size: 8.5pt, fill: {header_footer_fill})
      #h(1fr) {safe_title}
    ]
  }},'''
        if show_header
        else "  header: none,"
    )

    if h2_bar is not None:
        h2_block = f'''#show heading.where(level: 2): it => {{
  set text(size: {font_size + 3.5:.1f}pt, weight: "bold", fill: {h2_fill})
  block(above: 1.3em, below: 0.65em, sticky: true)[
    #box(width: 3.5pt, height: 1.05em, fill: {h2_bar}, baseline: 0.15em)
    #h(6pt)
    #it.body
  ]
}}'''
    else:
        h2_block = f'''#show heading.where(level: 2): it => {{
  set text(size: {font_size + 3.5:.1f}pt, weight: "bold", fill: {h2_fill})
  block(above: 1.25em, below: 0.6em, sticky: true, it)
}}'''

    if resolved_tbl == "three-line":
        table_style_block = '''#set table(
  stroke: none,
  fill: none,
  inset: (x: 6pt, y: 5pt),
)'''
    elif resolved_tbl == "grid":
        table_style_block = f'''#set table(
  stroke: (x, y) => (
    top: if y == 0 {{ 1.0pt + {border_strong} }} else {{ 0.45pt + {border_thin} }},
    bottom: if y == 0 {{ 0.9pt + {border_strong} }} else {{ 0.45pt + {border_thin} }},
    left: 0.45pt + {border_thin},
    right: 0.45pt + {border_thin},
  ),
  fill: none,
  inset: (x: 6pt, y: 5pt),
)'''
    else:  # striped
        if tbl_hdr_fill == "none":
            fill_expr = "none"
        else:
            fill_expr = (
                f"(_, row) => if row == 0 {{ {tbl_hdr_fill} }} "
                f"else if calc.odd(row) {{ white }} else {{ {tbl_alt_fill} }}"
            )
        table_style_block = f'''#set table(
  stroke: 0.5pt + {border_thin},
  fill: {fill_expr},
  inset: (x: 6pt, y: 5pt),
)'''

    extra_block = f"\n// User extra Typst rules\n{extra_typ_code.strip()}\n" if extra_typ_code.strip() else ""

    return f'''#set document(
  title: "{safe_title}",
)

#set page(
  paper: "{paper}",
  margin: (top: {m["top"]}, bottom: {m["bottom"]}, left: {m["left"]}, right: {m["right"]}),
{header_block}
  footer: context [
    #set align(center)
    #set text(size: 8.5pt, fill: {header_footer_fill})
    #counter(page).display("1 / 1", both: true)
  ],
)

#set text(
  font: ({body_font_tuple}),
  size: {font_size}pt,
  lang: "zh",
  region: "cn",
  fill: {text_fill},
)

#set par(
  leading: 0.72em,
  spacing: 0.88em,
  justify: true,
)

#show math.equation: set text(
  font: ("New Computer Modern Math", "{math_cjk}"),
  size: {font_size}pt,
  fill: {text_fill},
)

#show raw.where(block: false): it => box(
  fill: {inline_code_fill},
  stroke: {inline_code_stroke},
  inset: (x: 3.5pt, y: 1.2pt),
  outset: (y: 1.5pt),
  radius: 2.5pt,
  text(font: ({mono_font_tuple}), size: {font_size - 1.0:.1f}pt, fill: {inline_code_text}, it),
)

#show raw.where(block: true): it => block(
  width: 100%,
  fill: {block_code_fill},
  stroke: {block_code_stroke},
  inset: 9pt,
  radius: 4pt,
  breakable: true,
  text(font: ({mono_font_tuple}), size: {font_size - 1.2:.1f}pt, fill: {text_fill}, it),
)

#show heading.where(level: 1): it => {{
  set text(size: {font_size + 7.0:.1f}pt, weight: "bold", fill: {h1_fill})
  block(below: 0.9em, above: 0.2em, sticky: true)[
    #it
    #v(-0.4em)
    #line(length: 100%, stroke: {h1_rule})
  ]
}}

{h2_block}

#show heading.where(level: 3): it => {{
  set text(size: {font_size + 1.5:.1f}pt, weight: "bold", fill: {h3_fill})
  block(above: 1.05em, below: 0.5em, sticky: true, it)
}}

#show heading.where(level: 4): it => {{
  set text(size: {font_size + 0.5:.1f}pt, weight: "bold", fill: {h4_fill})
  block(above: 0.85em, below: 0.4em, sticky: true, it)
}}

#show heading.where(level: 5): it => {{
  set text(size: {font_size:.1f}pt, weight: "bold", fill: {h5_fill})
  block(above: 0.7em, below: 0.35em, sticky: true, it)
}}

#show quote.where(block: true): it => block(
  width: 100%,
  fill: {quote_fill},
  stroke: {quote_stroke},
  inset: (left: 10pt, right: 10pt, top: 7pt, bottom: 7pt),
  radius: (right: 4pt),
  breakable: true,
  it.body,
)

{table_style_block}
#show table: set par(justify: false, leading: 0.62em)
#set table.cell(breakable: false)
#show table.cell.where(y: 0): strong

#show figure: set block(breakable: true)
#show figure.where(kind: image): set block(breakable: false)
#show figure.caption: set text(size: {font_size - 1.2:.1f}pt, fill: {caption_fill})

// Print-safe vector replacements for common status emojis (avoids missing-glyph tofu when no color emoji font is installed)
#show "\u2705": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["green"]}, weight: "bold")[\u2713]
#show "\u274c": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["red"]}, weight: "bold")[\u2717]
#show "\u26a0\ufe0f": "\u26a0"
#show "\u26a0": set text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["amber"]}, weight: "bold")
#show "\u2b50": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["amber"]})[\u2605]
#show "\U0001f534": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["red"]})[\u25cf]
#show "\U0001f7e2": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["green"]})[\u25cf]
#show "\U0001f7e1": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["yellow"]})[\u25cf]
#show "\U0001f535": text(font: ("DejaVu Sans", "{math_cjk}"), fill: {emoji_colors["blue"]})[\u25cf]

#let horizontalrule = line(length: 100%, stroke: {hr_stroke})
{extra_block}'''


def verify_and_preview(
    pdf_path: Path,
    expected_raster_imgs: int,
    preview_dir: Path | None,
    preview_dpi: int,
    *,
    theme: str = "modern",
    margin_pts: dict[str, float] | None = None,
    preview_all: bool = False,
) -> dict[str, int]:
    """Verify PDF layout (image/text/drawing overflows, text collisions, tofu, bw purity) and render previews."""
    doc = pymupdf.open(str(pdf_path))
    num_pages = len(doc)
    total_imgs = 0
    img_overflows: list[tuple[int, tuple[float, float, float, float], tuple[float, float]]] = []
    text_overflows: list[tuple[int, str, tuple[float, float, float, float]]] = []
    draw_overflows: list[tuple[int, tuple[float, float, float, float]]] = []
    text_overlaps: list[tuple[int, str, str, float, float]] = []
    bad_char_hits: list[tuple[int, str]] = []
    non_black_spans: list[tuple[int, int, str]] = []
    colored_pixels_total = 0

    img_pages: list[int] = []
    table_pages: list[int] = []
    warn_pages: set[int] = set()

    right_margin_pt = (margin_pts or {}).get("right", 51.0)
    left_margin_pt = (margin_pts or {}).get("left", 51.0)
    top_margin_pt = (margin_pts or {}).get("top", 56.7)
    bottom_margin_pt = (margin_pts or {}).get("bottom", 56.7)

    for pno, page in enumerate(doc):
        pr = page.rect

        # 1. Raster image bbox overflow check
        infos = page.get_image_info(xrefs=True)
        if infos:
            img_pages.append(pno)
        for info in infos:
            total_imgs += 1
            x0, y0, x1, y1 = info["bbox"]
            if x0 < -1 or y0 < -1 or x1 > pr.width + 1 or y1 > pr.height + 1:
                img_overflows.append((pno + 1, (x0, y0, x1, y1), (pr.width, pr.height)))
                warn_pages.add(pno)

        # 2. Vector drawings overflow + table page heuristic
        drawings = page.get_drawings()
        hline_cnt = 0
        for d in drawings:
            r = d.get("rect")
            if r is None:
                continue
            if r.x0 < -1.5 or r.y0 < -1.5 or r.x1 > pr.width + 1.5 or r.y1 > pr.height + 1.5:
                draw_overflows.append((pno + 1, (r.x0, r.y0, r.x1, r.y1)))
                warn_pages.add(pno)
            if r.width > 40.0 and r.height <= 3.0:
                hline_cnt += 1
        if hline_cnt >= 3:
            table_pages.append(pno)

        # 3. Text spans: overflow, same-line overlap, missing glyph tofu, and bw color purity
        spans: list[tuple[float, float, float, float, str, str, float, int]] = []
        td = page.get_text("dict")
        for blk in td.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for line in blk.get("lines", []):
                for sp in line.get("spans", []):
                    txt = sp.get("text", "")
                    if not txt.strip():
                        continue
                    x0, y0, x1, y1 = sp["bbox"]
                    font = sp.get("font", "")
                    size = float(sp.get("size", 10.0))
                    color = int(sp.get("color", 0))
                    spans.append((x0, y0, x1, y1, txt, font, size, color))

                    # Missing glyph / tofu check
                    if "\ufffd" in txt or "\u2612" in txt:
                        bad_char_hits.append((pno + 1, txt.strip()[:40]))
                        warn_pages.add(pno)

                    # BW pure-black text check
                    if theme == "bw" and color != 0:
                        non_black_spans.append((pno + 1, color, txt.strip()[:30]))
                        warn_pages.add(pno)

                    # Page physical boundary & body horizontal margin check
                    in_body_y = (top_margin_pt - 8.0) <= y0 and y1 <= (pr.height - bottom_margin_pt + 8.0)
                    if x0 < -1.0 or y0 < -1.0 or x1 > pr.width + 1.0 or y1 > pr.height + 1.0:
                        text_overflows.append((pno + 1, txt.strip()[:35], (x0, y0, x1, y1)))
                        warn_pages.add(pno)
                    elif in_body_y and (x1 > pr.width - right_margin_pt + 12.0 or x0 < left_margin_pt - 12.0):
                        text_overflows.append((pno + 1, txt.strip()[:35], (x0, y0, x1, y1)))
                        warn_pages.add(pno)

        # Pairwise same-line non-math span collision detection
        cjk_open_punct = "\uff08\u3010\u300a\u300c\u300e\u201c\u2018\u3008\u3014"
        cjk_close_punct = "\uff09\u3011\u300b\u300d\u300f\u201d\u2019\u3009\u3015\uff0c\u3002\u3001\uff1b\uff1a\uff01\uff1f"
        for i in range(len(spans)):
            ax0, ay0, ax1, ay1, atxt, afont, asize, _ = spans[i]
            if "Math" in afont:
                continue
            ah = ay1 - ay0
            for j in range(i + 1, len(spans)):
                bx0, by0, bx1, by1, btxt, bfont, bsize, _ = spans[j]
                if "Math" in bfont:
                    continue
                oy = min(ay1, by1) - max(ay0, by0)
                if oy <= 0:
                    continue
                bh = by1 - by0
                if oy < 0.45 * min(ah, bh):
                    continue
                ox = min(ax1, bx1) - max(ax0, bx0)
                if ox <= 4.0:
                    continue
                # Ignore Typst optical half-em kerning on full-width CJK punctuation
                left_s, right_s = (atxt, btxt) if ax0 <= bx0 else (btxt, atxt)
                left_t, right_t = left_s.rstrip(), right_s.lstrip()
                if ox <= 0.62 * max(asize, bsize) and (
                    (right_t and right_t[0] in cjk_open_punct)
                    or (left_t and left_t[-1] in cjk_close_punct)
                ):
                    continue
                text_overlaps.append((pno + 1, atxt.strip()[:24], btxt.strip()[:24], round(ox, 1), round(oy, 1)))
                warn_pages.add(pno)

        # 4. BW pixel-level chromaticity check (only on pages without embedded raster images)
        if theme == "bw" and not infos:
            pix_chk = page.get_pixmap(dpi=96, alpha=False)
            samples = pix_chk.samples
            for k in range(0, len(samples), 3):
                r_v, g_v, b_v = samples[k], samples[k + 1], samples[k + 2]
                if max(r_v, g_v, b_v) - min(r_v, g_v, b_v) > 8:
                    colored_pixels_total += 1
            if colored_pixels_total > 0:
                warn_pages.add(pno)

    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        if preview_all or num_pages <= 6:
            chosen: set[int] = set(range(num_pages))
        else:
            chosen = {0, num_pages - 1}
            if num_pages > 1:
                chosen.add(1)
            if img_pages:
                chosen.add(img_pages[0])
                chosen.add(img_pages[len(img_pages) // 2])
            if table_pages:
                chosen.add(table_pages[0])
                chosen.add(table_pages[len(table_pages) // 2])
            chosen.update(warn_pages)
        for pno in sorted(chosen):
            if 0 <= pno < num_pages:
                pix = doc[pno].get_pixmap(dpi=preview_dpi)
                pix.save(str(preview_dir / f"page_{pno + 1:02d}.png"))

    doc.close()

    total_overflows = len(img_overflows) + len(text_overflows) + len(draw_overflows)
    if img_overflows:
        print(f"WARNING: {len(img_overflows)} image bounding-box overflow(s) detected:", file=sys.stderr)
        for pno, bbox, dims in img_overflows[:5]:
            print(f"  page {pno}: bbox={bbox}, page={dims}", file=sys.stderr)
    if text_overflows:
        print(f"WARNING: {len(text_overflows)} text margin/page overflow(s) detected:", file=sys.stderr)
        for pno, snippet, bbox in text_overflows[:5]:
            print(f"  page {pno}: {snippet!r} bbox={tuple(round(v, 1) for v in bbox)}", file=sys.stderr)
    if draw_overflows:
        print(f"WARNING: {len(draw_overflows)} drawing overflow(s) detected:", file=sys.stderr)
        for pno, bbox in draw_overflows[:5]:
            print(f"  page {pno}: rect={tuple(round(v, 1) for v in bbox)}", file=sys.stderr)
    if text_overlaps:
        print(f"WARNING: {len(text_overlaps)} text span overlap(s) detected:", file=sys.stderr)
        for pno, a_s, b_s, ox, oy in text_overlaps[:8]:
            print(f"  page {pno}: {a_s!r} <-> {b_s!r} (ox={ox}pt, oy={oy}pt)", file=sys.stderr)
    if bad_char_hits:
        print(f"WARNING: {len(bad_char_hits)} missing-glyph/tofu span(s) detected:", file=sys.stderr)
        for pno, snippet in bad_char_hits[:5]:
            print(f"  page {pno}: {snippet!r}", file=sys.stderr)
    if theme == "bw" and non_black_spans:
        print(f"WARNING: {len(non_black_spans)} non-black text span(s) detected in bw theme:", file=sys.stderr)
        for pno, col, snippet in non_black_spans[:5]:
            print(f"  page {pno}: color=#{col:06x} {snippet!r}", file=sys.stderr)
    if theme == "bw" and colored_pixels_total > 0:
        print(f"WARNING: {colored_pixels_total} colored pixel(s) detected on non-image pages in bw theme.", file=sys.stderr)
    if expected_raster_imgs and total_imgs < expected_raster_imgs:
        print(
            f"WARNING: expected {expected_raster_imgs} raster images, found {total_imgs} in PDF.",
            file=sys.stderr,
        )

    return {
        "pages": num_pages,
        "embedded_imgs": total_imgs,
        "overflows": total_overflows,
        "text_overlaps": len(text_overlaps),
        "bad_chars": len(bad_char_hits),
        "non_black_spans": len(non_black_spans),
        "colored_pixels": colored_pixels_total,
    }


def convert_file(
    input_md: Path,
    output_pdf: Path,
    *,
    title: str | None = None,
    paper: str = "a4",
    font_size: float = 10.0,
    cjk_font: str | None = None,
    show_header: bool = True,
    max_img_height_cm: float = 8.2,
    theme: str = "modern",
    table_style: str = "auto",
    margin: str = "2.0cm,1.8cm",
    extra_typ: Path | None = None,
    preview_dir: Path | None = None,
    preview_dpi: int = 130,
    preview_all: bool = False,
    keep_typ: Path | None = None,
) -> int:
    if not shutil.which("pandoc"):
        print("ERROR: pandoc is not installed. Install it first (e.g. `sudo apt install pandoc`).", file=sys.stderr)
        return 2

    try:
        margin_strs, margin_pts = parse_margins(margin)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    extra_typ_code = ""
    if extra_typ is not None:
        if not extra_typ.exists():
            print(f"ERROR: --extra-typ file not found: {extra_typ}", file=sys.stderr)
            return 2
        extra_typ_code = extra_typ.read_text(encoding="utf-8")

    input_md = input_md.resolve()
    output_pdf = output_pdf.resolve()
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    raw_md = input_md.read_text(encoding="utf-8")
    doc_title = title or extract_title(raw_md, input_md.stem)
    body_fonts, mono_fonts = detect_fonts(cjk_font)
    resolved_tbl = resolve_table_style(theme, table_style)
    page_w_pt = 595.28 if paper == "a4" else 612.0
    text_width_pt = max(200.0, page_w_pt - margin_pts["left"] - margin_pts["right"])
    rule_color = "black" if theme in ("bw", "academic") else 'rgb("#94A3B8")'

    with tempfile.TemporaryDirectory(prefix="md_to_pdf_") as td:
        tmp_dir = Path(td)
        prep_md, stats, warnings = preprocess_markdown(
            raw_md,
            input_md.parent,
            tmp_dir,
            body_fonts,
            monochrome=(theme == "bw"),
        )
        for w in warnings:
            print(f"WARNING: {w}", file=sys.stderr)

        prep_path = tmp_dir / "preprocessed.md"
        prep_path.write_text(prep_md, encoding="utf-8")

        pandoc_cmd = [
            "pandoc",
            str(prep_path),
            "-f",
            "markdown+tex_math_dollars+pipe_tables+fenced_code_blocks+lists_without_preceding_blankline+strikeout+task_lists+yaml_metadata_block",
            "-t",
            "typst",
            "--wrap=none",
        ]
        res = subprocess.run(pandoc_cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            print(f"ERROR: pandoc failed (exit {res.returncode}):\n{res.stderr}", file=sys.stderr)
            return res.returncode

        typ_body = res.stdout.replace(BR_TOKEN, "#linebreak()")
        typ_body = constrain_images_in_typst(typ_body, max_img_height_cm=max_img_height_cm)
        typ_body = optimize_tables_in_typst(
            typ_body,
            base_font_size=font_size,
            text_width_pt=text_width_pt,
            table_style=resolved_tbl,
            rule_color=rule_color,
        )
        preamble = build_preamble(
            title=doc_title,
            body_fonts=body_fonts,
            mono_fonts=mono_fonts,
            paper=paper,
            font_size=font_size,
            show_header=show_header,
            theme=theme,
            table_style=resolved_tbl,
            margins=margin_strs,
            extra_typ_code=extra_typ_code,
        )
        full_typ = preamble + "\n" + typ_body
        typ_path = tmp_dir / "document.typ"
        typ_path.write_text(full_typ, encoding="utf-8")
        if keep_typ is not None:
            keep_typ.parent.mkdir(parents=True, exist_ok=True)
            keep_typ.write_text(full_typ, encoding="utf-8")

        try:
            typst.compile(str(typ_path), output=str(output_pdf), root="/")
        except Exception as exc:
            print(f"ERROR: typst compilation failed:\n{exc}", file=sys.stderr)
            return 1

    qa = verify_and_preview(
        output_pdf,
        expected_raster_imgs=stats["source_images"],
        preview_dir=preview_dir,
        preview_dpi=preview_dpi,
        theme=theme,
        margin_pts=margin_pts,
        preview_all=preview_all,
    )
    size_kib = output_pdf.stat().st_size / 1024.0
    bw_extra = (
        f" | non_black_spans={qa['non_black_spans']} | colored_pixels={qa['colored_pixels']}"
        if theme == "bw"
        else ""
    )
    has_issue = (
        qa["overflows"] > 0
        or qa["text_overlaps"] > 0
        or qa["bad_chars"] > 0
        or (theme == "bw" and (qa["non_black_spans"] > 0 or qa["colored_pixels"] > 0))
    )
    status = "WARN" if has_issue else "OK"
    print(
        f"{status}: {output_pdf} | {qa['pages']} pages | {size_kib:.1f} KiB | "
        f"raster_images={qa['embedded_imgs']}/{stats['source_images']} | "
        f"mermaid_svg={stats['mermaid_rendered']} | overflows={qa['overflows']} | "
        f"text_overlaps={qa['text_overlaps']} | bad_chars={qa['bad_chars']}{bw_extra}"
    )
    if preview_dir is not None:
        print(f"Preview PNGs saved to: {preview_dir}")
    return 1 if has_issue else 0


def compile_typ_file(
    typ_path: Path,
    output_pdf: Path,
    *,
    theme: str = "modern",
    margin: str = "2.0cm,1.8cm",
    preview_dir: Path | None = None,
    preview_dpi: int = 130,
    preview_all: bool = False,
) -> int:
    """Compile an existing Typst source file directly through the shared compile + QA/preview pipeline."""
    try:
        _, margin_pts = parse_margins(margin)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    typ_path = typ_path.resolve()
    output_pdf = output_pdf.resolve()
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    try:
        typst.compile(str(typ_path), output=str(output_pdf), root="/")
    except Exception as exc:
        print(f"ERROR: typst compilation failed:\n{exc}", file=sys.stderr)
        return 1

    qa = verify_and_preview(
        output_pdf,
        expected_raster_imgs=0,
        preview_dir=preview_dir,
        preview_dpi=preview_dpi,
        theme=theme,
        margin_pts=margin_pts,
        preview_all=preview_all,
    )
    size_kib = output_pdf.stat().st_size / 1024.0
    bw_extra = (
        f" | non_black_spans={qa['non_black_spans']} | colored_pixels={qa['colored_pixels']}"
        if theme == "bw"
        else ""
    )
    has_issue = (
        qa["overflows"] > 0
        or qa["text_overlaps"] > 0
        or qa["bad_chars"] > 0
        or (theme == "bw" and (qa["non_black_spans"] > 0 or qa["colored_pixels"] > 0))
    )
    status = "WARN" if has_issue else "OK"
    print(
        f"{status}: {output_pdf} | {qa['pages']} pages | {size_kib:.1f} KiB | "
        f"raster_images={qa['embedded_imgs']} | overflows={qa['overflows']} | "
        f"text_overlaps={qa['text_overlaps']} | bad_chars={qa['bad_chars']}{bw_extra}"
    )
    if preview_dir is not None:
        print(f"Preview PNGs saved to: {preview_dir}")
    return 1 if has_issue else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert Markdown (with images, LaTeX math, tables, and Mermaid diagrams) to PDF via Pandoc + Typst."
    )
    parser.add_argument(
        "inputs",
        type=Path,
        nargs="*",
        help="Input Markdown file(s), or 'input.md output.pdf' for single-file conversion",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output PDF path (single file) or output directory (batch mode)",
    )
    parser.add_argument(
        "--from-typ",
        type=Path,
        default=None,
        help="Compile an existing .typ file directly through the Typst + QA/preview pipeline",
    )
    parser.add_argument("--title", default=None, help="Override PDF document title and running header")
    parser.add_argument("--paper", default="a4", choices=["a4", "us-letter"], help="Page size (default: a4)")
    parser.add_argument("--font-size", type=float, default=10.0, help="Base body font size in pt (default: 10)")
    parser.add_argument("--cjk-font", default=None, help="Preferred CJK font family name")
    parser.add_argument(
        "--theme",
        default="modern",
        choices=["modern", "bw", "academic"],
        help="Visual theme: modern (blue-accent notes), bw (pure black-and-white print), academic (three-line neutral)",
    )
    parser.add_argument(
        "--table-style",
        default="auto",
        choices=["auto", "striped", "grid", "three-line"],
        help="Table style (default: auto -> striped for modern, grid for bw, three-line for academic)",
    )
    parser.add_argument(
        "--margin",
        default="2.0cm,1.8cm",
        help="Page margins: '1.8cm' (all), '2.0cm,1.8cm' (top/bottom,left/right), or 'top,right,bottom,left'",
    )
    parser.add_argument(
        "--extra-typ",
        type=Path,
        default=None,
        help="Optional Typst snippet file appended to the end of the preamble for custom overrides",
    )
    parser.add_argument("--no-header", action="store_true", help="Disable running header on pages 2+")
    parser.add_argument(
        "--max-img-height",
        type=float,
        default=8.2,
        help="Max raster image height in cm (default: 8.2)",
    )
    parser.add_argument(
        "--preview-dir",
        type=Path,
        default=None,
        help="Optional directory to render preview PNG pages (batch mode writes <dir>/<stem>/page_XX.png)",
    )
    parser.add_argument("--preview-dpi", type=int, default=130, help="DPI for preview PNGs (default: 130)")
    parser.add_argument(
        "--preview-all",
        action="store_true",
        help="Render all pages into --preview-dir (pages <= 6 are rendered in full automatically)",
    )
    parser.add_argument(
        "--keep-typ",
        type=Path,
        default=None,
        help="Save intermediate Typst source to this file (single file) or directory (batch mode)",
    )

    args = parser.parse_args()

    # Mode 1: Direct compilation of an existing .typ file
    if args.from_typ is not None:
        if not args.from_typ.exists():
            print(f"ERROR: Typst file not found: {args.from_typ}", file=sys.stderr)
            return 2
        if len(args.inputs) > 1 or (len(args.inputs) == 1 and args.output is not None):
            print("ERROR: with --from-typ, specify at most one output PDF path.", file=sys.stderr)
            return 2
        if args.output is not None:
            out_pdf = args.output
        elif len(args.inputs) == 1:
            out_pdf = args.inputs[0]
        else:
            out_pdf = args.from_typ.with_suffix(".pdf")
        return compile_typ_file(
            args.from_typ,
            out_pdf,
            theme=args.theme,
            margin=args.margin,
            preview_dir=args.preview_dir,
            preview_dpi=args.preview_dpi,
            preview_all=args.preview_all,
        )

    if not args.inputs:
        parser.error("provide at least one input Markdown file, or use --from-typ <file.typ>")

    # Mode 2: Backwards-compatible single-file form `md_to_pdf.py input.md output.pdf`
    is_single_pair = (
        len(args.inputs) == 2
        and args.output is None
        and args.inputs[1].suffix.lower() == ".pdf"
    )
    if len(args.inputs) == 1 or is_single_pair:
        in_md = args.inputs[0]
        if not in_md.exists():
            print(f"ERROR: input file not found: {in_md}", file=sys.stderr)
            return 2
        if is_single_pair:
            out_pdf = args.inputs[1]
        elif args.output is not None:
            out_pdf = (
                args.output / in_md.with_suffix(".pdf").name
                if args.output.is_dir()
                else args.output
            )
        else:
            out_pdf = in_md.with_suffix(".pdf")
        return convert_file(
            in_md,
            out_pdf,
            title=args.title,
            paper=args.paper,
            font_size=args.font_size,
            cjk_font=args.cjk_font,
            show_header=not args.no_header,
            max_img_height_cm=args.max_img_height,
            theme=args.theme,
            table_style=args.table_style,
            margin=args.margin,
            extra_typ=args.extra_typ,
            preview_dir=args.preview_dir,
            preview_dpi=args.preview_dpi,
            preview_all=args.preview_all,
            keep_typ=args.keep_typ,
        )

    # Mode 3: Native multi-file batch conversion
    ok_cnt = 0
    total = len(args.inputs)
    for in_md in args.inputs:
        if not in_md.exists():
            print(f"ERROR: input file not found: {in_md}", file=sys.stderr)
            continue
        if args.output is not None:
            args.output.mkdir(parents=True, exist_ok=True)
            out_pdf = args.output / in_md.with_suffix(".pdf").name
        else:
            out_pdf = in_md.with_suffix(".pdf")
        item_preview = (args.preview_dir / in_md.stem) if args.preview_dir is not None else None
        item_keep_typ = (args.keep_typ / f"{in_md.stem}.typ") if args.keep_typ is not None else None
        rc = convert_file(
            in_md,
            out_pdf,
            title=args.title if total == 1 else None,
            paper=args.paper,
            font_size=args.font_size,
            cjk_font=args.cjk_font,
            show_header=not args.no_header,
            max_img_height_cm=args.max_img_height,
            theme=args.theme,
            table_style=args.table_style,
            margin=args.margin,
            extra_typ=args.extra_typ,
            preview_dir=item_preview,
            preview_dpi=args.preview_dpi,
            preview_all=args.preview_all,
            keep_typ=item_keep_typ,
        )
        if rc == 0:
            ok_cnt += 1
    print(f"BATCH: {ok_cnt}/{total} succeeded")
    return 0 if ok_cnt == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
