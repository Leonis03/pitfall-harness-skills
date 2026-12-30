#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# dependencies = ["python-pptx", "pymupdf"]
# ///
"""
High-Fidelity PPT/PPTX to Markdown Converter with Layout Recovery & QA Audit.

Features:
- Pure Standard Markdown: Zero HTML tags (<p>, <b>, <br>, <table>, <sup>, <sub>).
- .ppt Support: Auto-converts legacy .ppt via headless LibreOffice (profile-isolated).
- Accurate Group & Rotation Geometry: Composes GROUP affine transforms and rotated
  bounding boxes into true slide-canvas EMU coordinates.
- Dynamic Reading Order: Overlap/center-based row clustering instead of hard grid
  flooring, preventing cross-column scrambling on near-aligned flowcharts.
- Smart Title Detection & Dedup: Rejects footer/caption TITLE placeholders, picks
  upper-canvas headers, and deduplicates against plain-text normalized body lines.
- Subscript / Superscript Preservation: Reads a:rPr/@baseline in both body text and
  GFM tables (maps to Unicode sub/super or LaTeX fallback; zero HTML).
- Clean Run Merging & Hyperlinks: Merges adjacent runs with identical styles, keeps
  boundary spaces outside **/* markers, drops dead internal slideN.xml links, and
  recovers external shape-level hyperlinks (hlinkClick).
- Multimedia & OLE Awareness: Reports embedded videos/audio (optional --extract-av)
  and OLE objects with preview status.
- Image Extraction Hygiene: Tracks extracted rIds properly, fixes Image 0 numbering,
  and deduplicates identical blobs across slides via SHA-256.
- Expanded PUA Recovery & Audit: Maps common MathType/Symbol PUA glyphs and warns
  about any unmapped U+E000-U+F8FF codepoints.
- Visual Grounding Hooks: Optional LibreOffice + PyMuPDF previews, --formula-map
  injection, and structured QA summary (--qa-json).
"""

import os
import sys
import re
import json
import math
import shutil
import tempfile
import argparse
import subprocess
import hashlib
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional, Set
from dataclasses import dataclass, field

# Ensure UTF-8 stdout/stderr across platforms
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
except ImportError:
    sys.exit("Error: python-pptx is required. Run via 'uv run --with python-pptx --with pymupdf ...'")

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DGM_NS = "http://schemas.openxmlformats.org/drawingml/2006/diagram"

# Common MathType / Symbol / Wingdings Private Use Area (PUA) glyph mapping
PUA_GLYPH_MAP = {
    '\uf020': ' ',
    '\uf025': '%',
    '\uf02b': '+',
    '\uf02d': '-',
    '\uf03d': '=',
    '\uf044': 'Δ',
    '\uf061': 'α',
    '\uf062': 'β',
    '\uf064': 'δ',
    '\uf065': 'ε',
    '\uf066': 'φ',
    '\uf067': 'γ',
    '\uf06c': 'λ',
    '\uf06d': 'μ',
    '\uf070': 'π',
    '\uf071': 'θ',
    '\uf073': 'σ',
    '\uf074': 'τ',
    '\uf076': '\u2756',
    '\uf077': 'ω',
    '\uf07e': '～',
    '\uf0a3': '≤',
    '\uf0a5': '∞',
    '\uf0a7': '§',
    '\uf0ab': '\u2194',
    '\uf0ac': '←',
    '\uf0ad': '↑',
    '\uf0ae': '→',
    '\uf0af': '↓',
    '\uf0b0': '°',
    '\uf0b1': '±',
    '\uf0b3': '≥',
    '\uf0b4': '×',
    '\uf0b6': '\u2202',
    '\uf0b7': '\u2022',
    '\uf0b8': '÷',
    '\uf0b9': '≠',
    '\uf0bb': '≈',
    '\uf0c5': '\u2297',
    '\uf0c6': '\u2205',
    '\uf0c7': '∩',
    '\uf0c8': '∪',
    '\uf0cc': '\u2282',
    '\uf0cd': '\u2286',
    '\uf0ce': '∈',
    '\uf0cf': '\u2209',
    '\uf0d0': '∠',
    '\uf0d1': '\u2207',
    '\uf0d7': '×',
    '\uf0d8': '\u27a2',
    '\uf0db': '\u21d4',
    '\uf0dc': '\u21d0',
    '\uf0de': '\u21d2',
    '\uf0e0': '\u25ca',
    '\uf0e5': '∑',
    '\uf0e9': '\u2308',
    '\uf0ea': '\u230a',
    '\uf0f9': '\u2309',
    '\uf0fa': '\u230b',
    '\uf0fc': '\u2713',
}

SUP_MAP = str.maketrans({
    '0': '\u2070', '1': '\u00b9', '2': '\u00b2', '3': '\u00b3', '4': '\u2074',
    '5': '\u2075', '6': '\u2076', '7': '\u2077', '8': '\u2078', '9': '\u2079',
    '+': '\u207a', '-': '\u207b', '\u2212': '\u207b', '–': '\u207b', '—': '\u207b', '－': '\u207b', '=': '\u207c', '(': '\u207d', ')': '\u207e',
    'n': '\u207f', 'i': '\u2071',
})

SUB_MAP = str.maketrans({
    '0': '\u2080', '1': '\u2081', '2': '\u2082', '3': '\u2083', '4': '\u2084',
    '5': '\u2085', '6': '\u2086', '7': '\u2087', '8': '\u2088', '9': '\u2089',
    '+': '\u208a', '-': '\u208b', '\u2212': '\u208b', '–': '\u208b', '—': '\u208b', '－': '\u208b', '=': '\u208c', '(': '\u208d', ')': '\u208e',
    'a': '\u2090', 'e': '\u2091', 'h': '\u2095', 'i': '\u1d62', 'j': '\u2c7c', 'k': '\u2096',
    'l': '\u2097', 'm': '\u2098', 'n': '\u2099', 'o': '\u2092', 'p': '\u209a', 'r': '\u1d63',
    's': '\u209b', 't': '\u209c', 'u': '\u1d64', 'v': '\u1d65', 'x': '\u2093',
})

SUP_VALID_CHARS = set("0123456789+-\u2212–—－=()ni")
SUB_VALID_CHARS = set("0123456789+-\u2212–—－=()aehijklmnoprstuvx")

NORMALIZE_CHAR_MAP = {
    '\u318d': '·',  # Hangul Letter Araea used as multiplication middle dot
    '\u00a0': ' ',  # Non-breaking space
    '\t': ' ',      # Inline tab alignment
}

NAV_TEXT_LABELS = {"返回", "首页", "目录", "上一页", "下一页"}

_CTRL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def sniff_image_ext(blob: bytes, fallback_ext: str = "png") -> str:
    """Detect real image extension from magic bytes (fixes EMF mislabeled as WMF)."""
    if len(blob) >= 8 and blob[:8] == b'\x89PNG\r\n\x1a\n':
        return "png"
    if len(blob) >= 3 and blob[:3] == b'\xff\xd8\xff':
        return "jpg"
    if len(blob) >= 6 and blob[:6] in (b'GIF87a', b'GIF89a'):
        return "gif"
    if len(blob) >= 12 and blob[:4] == b'RIFF' and blob[8:12] == b'WEBP':
        return "webp"
    if len(blob) >= 4 and blob[:4] in (b'II*\x00', b'MM\x00*'):
        return "tiff"
    if len(blob) >= 44 and blob[:4] == b'\x01\x00\x00\x00' and blob[40:44] == b' EMF':
        return "emf"
    if len(blob) >= 4 and blob[:4] in (b'\xd7\xcd\xc6\x9a', b'\x01\x00\x09\x00', b'\x02\x00\x09\x00'):
        return "wmf"
    if len(blob) >= 2 and blob[:2] == b'BM':
        return "bmp"
    if b'<svg' in blob[:256].lower():
        return "svg"
    return (fallback_ext or "png").lstrip('.').lower()


def convert_image_to_png_if_needed(blob: bytes, ext: str) -> Tuple[bytes, str]:
    """Convert EMF/WMF/TIFF blobs to PNG via LibreOffice for universal Markdown rendering."""
    if ext not in ("emf", "wmf", "tiff", "tif"):
        return blob, ext
    if not shutil.which("soffice"):
        return blob, ext
    tmp_dir = Path(tempfile.mkdtemp(prefix="img2png_"))
    try:
        src = tmp_dir / f"src.{ext}"
        src.write_bytes(blob)
        profile_dir = tmp_dir / "lo_profile"
        res = subprocess.run(
            [
                "soffice", "--headless",
                "--convert-to", "png",
                "--outdir", str(tmp_dir),
                f"-env:UserInstallation=file://{profile_dir}",
                str(src),
            ],
            capture_output=True, text=True, timeout=60,
        )
        out_png = tmp_dir / "src.png"
        if res.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 0:
            return out_png.read_bytes(), "png"
    except Exception:
        pass
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return blob, ext


def get_picture_blob_and_ext(shape, slide) -> Tuple[Optional[bytes], str, Optional[str]]:
    """Safely extract picture bytes (with rels fallback for formats like .webp)."""
    rId = get_shape_picture_rid(shape)
    try:
        img = shape.image
        blob = img.blob
        ext = sniff_image_ext(blob, img.ext or "png")
        return blob, ext, rId
    except Exception:
        if rId and rId in slide.part.rels:
            try:
                rel = slide.part.rels[rId]
                blob = rel.target_part.blob
                target_ref = getattr(rel, "target_ref", "") or ""
                ext = sniff_image_ext(blob, Path(target_ref).suffix.lstrip('.') or "png")
                return blob, ext, rId
            except Exception:
                pass
    return None, "png", rId


def detect_nav_icon_hashes(prs) -> Set[str]:
    """Identify repeating small template/navigation icons (e.g., <<, >>, exit buttons)."""
    total_slides = len(prs.slides)
    if total_slides < 4:
        return set()
    min_slides = max(4, int(total_slides * 0.15))
    max_icon_emu = 640080  # ~0.70 inch

    hash_slides: Dict[str, Set[int]] = {}
    hash_max_dim: Dict[str, float] = {}
    for s_idx, slide in enumerate(prs.slides, 1):
        items = flatten_shapes_with_coords(slide.shapes)
        for it in items:
            sh = it.shape
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                blob, _, _ = get_picture_blob_and_ext(sh, slide)
                if not blob:
                    continue
                h = hashlib.sha256(blob).hexdigest()
                hash_slides.setdefault(h, set()).add(s_idx)
                dim = max(it.width, it.height)
                hash_max_dim[h] = max(hash_max_dim.get(h, 0.0), dim)

    return {
        h for h, slides in hash_slides.items()
        if len(slides) >= min_slides and hash_max_dim.get(h, 1e12) <= max_icon_emu
    }


def extract_smartart_markdown(slide, unmapped_pua: Optional[Set[str]] = None) -> Tuple[List[str], int]:
    """Recover SmartArt hierarchies from ppt/diagrams/data*.xml referenced by dgm:relIds."""
    import xml.etree.ElementTree as ET
    lines: List[str] = []
    count = 0
    seen_rids: Set[str] = set()

    for rel_el in slide._element.iter(f"{{{DGM_NS}}}relIds"):
        dm_rid = rel_el.get(f"{{{R_NS}}}dm")
        if not dm_rid or dm_rid in seen_rids or dm_rid not in slide.part.rels:
            continue
        seen_rids.add(dm_rid)
        try:
            blob = slide.part.rels[dm_rid].target_part.blob
            root = ET.fromstring(blob)
        except Exception:
            continue

        pts: Dict[str, Tuple[str, str]] = {}  # modelId -> (type, text)
        for pt in root.iter(f"{{{DGM_NS}}}pt"):
            mid = pt.get("modelId", "")
            ptype = pt.get("type", "node")
            if not mid:
                continue
            txts = [t.text for t in pt.iter(f"{{{A_NS}}}t") if t.text]
            txt = apply_pangu_spacing(clean_pua_symbols("".join(txts).strip(), unmapped_pua))
            pts[mid] = (ptype, txt)

        children: Dict[str, List[Tuple[int, str]]] = {}
        has_parent: Set[str] = set()
        for cxn in root.iter(f"{{{DGM_NS}}}cxn"):
            if cxn.get("type", "parOf") != "parOf":
                continue
            src = cxn.get("srcId", "")
            dst = cxn.get("destId", "")
            if not src or not dst or dst not in pts:
                continue
            if pts[dst][0] in ("pres", "sibTrans", "parTrans"):
                continue
            ord_val = int(cxn.get("srcOrd", "0") or 0)
            children.setdefault(src, []).append((ord_val, dst))
            has_parent.add(dst)

        for k in children:
            children[k].sort(key=lambda x: x[0])

        # Find roots: doc node children or nodes with text and no parent
        roots = [mid for mid, (ptype, _) in pts.items() if ptype == "doc"]
        if not roots:
            roots = [mid for mid, (ptype, txt) in pts.items() if mid not in has_parent and ptype == "node" and txt]

        block: List[str] = []

        def _walk(node_id: str, depth: int, visited: Set[str]) -> None:
            if node_id in visited:
                return
            visited.add(node_id)
            ptype, txt = pts.get(node_id, ("", ""))
            next_depth = depth
            if ptype not in ("doc", "pres", "sibTrans", "parTrans") and txt:
                block.append(f"{'  ' * depth}- {txt}")
                next_depth = depth + 1
            for _, cid in children.get(node_id, []):
                _walk(cid, next_depth, visited)

        visited_nodes: Set[str] = set()
        for rid in roots:
            _walk(rid, 0, visited_nodes)

        if block:
            count += 1
            lines.append(f"> **SmartArt Diagram {count}:**")
            lines.append("")
            lines.extend(block)
            lines.append("")

    return lines, count


@dataclass
class TransformedShape:
    shape: Any
    left: float
    top: float
    width: float
    height: float
    in_group: bool = False
    is_rotated: bool = False


@dataclass
class SlideQARecord:
    slide: int
    title: str
    warnings: List[str] = field(default_factory=list)


def clean_pua_symbols(text: str, unmapped_sink: Optional[Set[str]] = None) -> str:
    """Replace PUA glyphs & non-standard dots, strip ASCII control chars, record leftovers."""
    for pua_char, replacement in PUA_GLYPH_MAP.items():
        if pua_char in text:
            text = text.replace(pua_char, replacement)
    for bad_ch, good_ch in NORMALIZE_CHAR_MAP.items():
        if bad_ch in text:
            text = text.replace(bad_ch, good_ch)
    text = _CTRL_RE.sub(' ', text)
    if unmapped_sink is not None:
        for ch in text:
            cp = ord(ch)
            if 0xE000 <= cp <= 0xF8FF:
                unmapped_sink.add(f"U+{cp:04X}")
    return text


def is_blank_uniform_image(blob: bytes) -> bool:
    """Return True if an image blob decodes to a single uniform color/transparent frame."""
    try:
        import pymupdf
        pix = pymupdf.Pixmap(blob)
        samples = pix.samples
        n = len(samples)
        if n == 0:
            return True
        stride = max(1, n // 4096)
        first = samples[0]
        # Check RGB/RGBA channels via sampled tuples
        ch = pix.n
        step = max(ch, (n // (ch * 1024)) * ch)
        if ch <= 0:
            return False
        ref = samples[0:ch]
        for idx in range(0, n - ch + 1, step):
            if samples[idx:idx + ch] != ref:
                return False
        return True
    except Exception:
        return False


def get_autoshape_blipfill_rids(slide) -> Set[str]:
    """Return rIds used only by non-Picture AutoShape spPr/blipFill (e.g., gradient fills)."""
    fill_rids: Set[str] = set()
    for sp in slide._element.iter(f"{{{P_NS}}}sp"):
        spPr = sp.find(f"{{{P_NS}}}spPr")
        if spPr is None:
            continue
        blipFill = spPr.find(f"{{{A_NS}}}blipFill")
        if blipFill is None:
            continue
        for blip in blipFill.iter(f"{{{A_NS}}}blip"):
            rId = blip.get(f"{{{R_NS}}}embed")
            if rId:
                fill_rids.add(rId)
    return fill_rids


def format_script_text(text: str, baseline: int, prev_text: str = "") -> Tuple[str, bool]:
    """Convert superscript (baseline > 0) or subscript (baseline < 0) without HTML."""
    stripped = text.strip()
    if not stripped:
        return text, False
    if baseline > 0:
        if stripped.upper() == "TM":
            return text.replace(stripped, "\u2122"), True
        if stripped.upper() == "SM":
            return text.replace(stripped, "\u2120"), True
        if stripped == "\u00ae":
            return text, True
        if stripped in ("o", "O") and re.search(r'\d\s*$', prev_text):
            return text.replace(stripped, "°"), True
        if all(c in SUP_VALID_CHARS for c in stripped):
            return text.replace(stripped, stripped.translate(SUP_MAP)), True
        return f"$^{{{stripped}}}$", True
    elif baseline < 0:
        if all(c in SUB_VALID_CHARS for c in stripped):
            return text.replace(stripped, stripped.translate(SUB_MAP)), True
        return f"$_{{{stripped}}}$", True
    return text, False


def apply_pangu_spacing(text: str) -> str:
    """Insert a half-width space between CJK and Latin/digit characters safely."""
    # Protect Markdown links/images so URLs and paths are never altered
    tokens: List[str] = []

    def _mask(m):
        tokens.append(m.group(0))
        return f"\x00LINK{len(tokens) - 1}\x00"

    masked = re.sub(r'!?\[[^\]]*\]\([^)]*\)', _mask, text)
    # Collapse decorative multiple spaces inside prose runs (preserve single space)
    masked = re.sub(r' {2,}', ' ', masked)
    # Normalize space before full-width punctuation and half-width comma
    masked = re.sub(r'\s+([，。、；：！？,])', r'\1', masked)
    # Normalize accidental space between digit and degree Celsius sign: "37 ℃" -> "37℃"
    masked = re.sub(r'(\d)\s+℃', r'\1℃', masked)
    # CJK <-> Latin/Digit spacing (do not touch around CJK script/math chars blindly)
    masked = re.sub(r'([\u4e00-\u9fa5])([A-Za-z0-9])', r'\1 \2', masked)
    masked = re.sub(r'([A-Za-z0-9])([\u4e00-\u9fa5])', r'\1 \2', masked)
    # Also add space between Unicode subscript/superscript digits and following CJK? Keep clean for CO2调节器

    for idx, tok in enumerate(tokens):
        masked = masked.replace(f"\x00LINK{idx}\x00", tok)
    return masked


def normalize_heading_text(text: str) -> str:
    """Clean heading whitespace (including decorative CJK kerning like '内 容 提 要' or '前      言')."""
    raw = re.sub(r'[\r\n\x0b]+', ' ', text).strip()
    raw = _CTRL_RE.sub(' ', raw)
    # Collapse 2-char CJK spaced headings with 2+ spaces: "前      言" -> "前言"
    if re.fullmatch(r'[\u4e00-\u9fa5]\s{2,}[\u4e00-\u9fa5]', raw):
        raw = re.sub(r'\s+', '', raw)
    text = re.sub(r'\s{2,}', ' ', raw)
    # Collapse single-char CJK spaced headings: "内 容 提 要" -> "内容提要"
    if re.fullmatch(r'[\u4e00-\u9fa5](?:\s+[\u4e00-\u9fa5]){2,}', text):
        text = re.sub(r'\s+', '', text)
    return apply_pangu_spacing(text)


def strip_markdown_plain(text: str) -> str:
    """Strip Markdown inline markers and whitespace for deduplication comparison."""
    s = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', text)
    s = re.sub(r'[*_`]', '', s)
    s = re.sub(r'\s+', '', s)
    return s


def is_external_url(url: Optional[str]) -> bool:
    if not url:
        return False
    return bool(re.match(r'^(https?://|mailto:|ftp://)', url.strip(), re.I))


def is_internal_slide_link(url: Optional[str]) -> bool:
    if not url:
        return False
    return bool(re.fullmatch(r'slide\d+\.xml', url.strip(), re.I))


def get_run_baseline(run) -> int:
    """Read a:rPr/@baseline directly from XML (1000ths of percent)."""
    r_el = getattr(run, "_r", None)
    if r_el is None:
        return 0
    rPr = r_el.find(f"{{{A_NS}}}rPr")
    if rPr is None:
        return 0
    val = rPr.get("baseline")
    if not val:
        return 0
    try:
        return int(val)
    except ValueError:
        return 0


def get_run_hyperlink(run) -> Optional[str]:
    try:
        hl = run.hyperlink
        if hl and hl.address:
            return hl.address.strip()
    except Exception:
        pass
    return None


def get_shape_hyperlink(shape, slide) -> Optional[str]:
    """Check shape-level cNvPr/a:hlinkClick for external links."""
    el = getattr(shape, "_element", None)
    if el is None:
        return None
    for hlink in el.iter(f"{{{A_NS}}}hlinkClick"):
        rId = hlink.get(f"{{{R_NS}}}id")
        if rId and rId in slide.part.rels:
            rel = slide.part.rels[rId]
            target = getattr(rel, "target_ref", None)
            if is_external_url(target):
                return target.strip()
    return None


def get_shape_picture_rid(shape) -> Optional[str]:
    """Extract embedded blip rId from a Picture shape if present."""
    el = getattr(shape, "_element", None)
    if el is None:
        return None
    for blip in el.iter(f"{{{A_NS}}}blip"):
        rId = blip.get(f"{{{R_NS}}}embed")
        if rId:
            return rId
    return None


def extract_paragraph_markdown(
    paragraph,
    unmapped_pua: Optional[Set[str]] = None,
    qa_stats: Optional[Dict[str, int]] = None,
    internal_link_warnings: Optional[List[str]] = None,
) -> str:
    """Assemble clean Markdown for one paragraph by merging adjacent same-style runs."""
    raw_runs: List[Tuple[str, bool, bool, Optional[str], int]] = []
    prev_plain = ""
    for run in paragraph.runs:
        t = run.text
        if not t:
            continue
        t = clean_pua_symbols(t, unmapped_sink=unmapped_pua)
        baseline = get_run_baseline(run)
        if baseline != 0:
            t, converted = format_script_text(t, baseline, prev_text=prev_plain)
            if converted and qa_stats is not None:
                qa_stats["scripts_converted"] = qa_stats.get("scripts_converted", 0) + 1
        prev_plain += t
        link = get_run_hyperlink(run)
        if is_internal_slide_link(link):
            if internal_link_warnings is not None:
                internal_link_warnings.append(link)
            if qa_stats is not None:
                qa_stats["internal_links_stripped"] = qa_stats.get("internal_links_stripped", 0) + 1
            link = None
        elif link and not is_external_url(link):
            link = None
        is_bold = bool(run.font.bold)
        is_italic = bool(run.font.italic)
        raw_runs.append((t, is_bold, is_italic, link, 1 if baseline != 0 else 0))

    if not raw_runs:
        return ""

    # Merge adjacent runs that share the same (bold, italic, link) style,
    # also letting whitespace-only runs inherit the neighboring style to avoid **A** **B**
    merged: List[List[Any]] = []
    for text, is_bold, is_italic, link, _ in raw_runs:
        if not text.strip():
            # Keep whitespace separate unless merging into previous run with same style
            if merged:
                merged[-1][0] += text
            else:
                merged.append([text, False, False, None])
            continue
        if merged and merged[-1][1] == is_bold and merged[-1][2] == is_italic and merged[-1][3] == link:
            merged[-1][0] += text
        else:
            merged.append([text, is_bold, is_italic, link])

    parts: List[str] = []
    # Group contiguous bold runs without links to avoid **...** ***E*1** collisions
    i = 0
    while i < len(merged):
        text, is_bold, is_italic, link = merged[i]
        if not text.strip():
            parts.append(" ")
            i += 1
            continue
        if is_bold and link is None:
            # Check if adjacent merged runs are also bold without link (differing only in italic)
            j = i + 1
            has_italic_mix = is_italic
            while j < len(merged) and merged[j][3] is None and (merged[j][1] or not merged[j][0].strip()):
                if merged[j][2]:
                    has_italic_mix = True
                j += 1
            if j > i + 1 and has_italic_mix:
                inner_parts = []
                for k in range(i, j):
                    tk, _, itk, _ = merged[k]
                    if not tk.strip():
                        inner_parts.append(" ")
                    elif itk:
                        lw = tk[:len(tk) - len(tk.lstrip())]
                        tw = tk[len(tk.rstrip()):]
                        inner_parts.append(f"{lw}*{tk.strip()}*{tw}")
                    else:
                        inner_parts.append(tk)
                combined = "".join(inner_parts)
                lead_ws = combined[:len(combined) - len(combined.lstrip())]
                trail_ws = combined[len(combined.rstrip()):]
                core = combined.strip()
                parts.append(f"{lead_ws}**{core}**{trail_ws}")
                i = j
                continue
        lead_ws = text[:len(text) - len(text.lstrip())]
        trail_ws = text[len(text.rstrip()):]
        core = text.strip()
        if is_bold and is_italic:
            formatted = f"***{core}***"
        elif is_bold:
            formatted = f"**{core}**"
        elif is_italic:
            formatted = f"*{core}*"
        else:
            formatted = core
        if link:
            formatted = f"[{formatted}]({link})"
        parts.append(f"{lead_ws}{formatted}{trail_ws}")
        i += 1

    res = "".join(parts).strip()
    # Collapse accidental adjacent identical bold/italic markers and bold-only punctuation
    res = re.sub(r'\*\*\*\s*\*\*\*', '', res)
    res = re.sub(r'\*\*\*\*', '', res)
    res = re.sub(r'\*\*([。，、；：！？,\.;:!?]+)\*\*', r'\1', res)
    return apply_pangu_spacing(res)


def format_gfm_table(
    table,
    unmapped_pua: Optional[Set[str]] = None,
    qa_stats: Optional[Dict[str, int]] = None,
) -> List[str]:
    """Convert a PowerPoint table shape into GFM Markdown table lines with script recovery."""
    rows = table.rows
    cols = table.columns
    if not rows or not cols:
        return []

    matrix: List[List[str]] = []
    for row in rows:
        row_cells = []
        for cell in row.cells:
            para_texts = []
            for p in cell.text_frame.paragraphs:
                p_parts = []
                prev_plain = ""
                for run in p.runs:
                    t = run.text
                    if not t:
                        continue
                    t = clean_pua_symbols(t, unmapped_sink=unmapped_pua)
                    bl = get_run_baseline(run)
                    if bl != 0:
                        t, converted = format_script_text(t, bl, prev_text=prev_plain)
                        if converted and qa_stats is not None:
                            qa_stats["scripts_converted"] = qa_stats.get("scripts_converted", 0) + 1
                    prev_plain += t
                    p_parts.append(t)
                pt = "".join(p_parts).strip()
                if pt:
                    para_texts.append(pt)
            cell_text = " ".join(para_texts)
            cell_text = re.sub(r'[\r\n]+', ' ', cell_text)
            cell_text = cell_text.replace('|', '\\|')
            cell_text = apply_pangu_spacing(cell_text)
            row_cells.append(cell_text)
        matrix.append(row_cells)

    if not matrix or all(not cell.strip() for row in matrix for cell in row):
        return []

    lines = [
        "| " + " | ".join(matrix[0]) + " |",
        "| " + " | ".join(["---"] * len(matrix[0])) + " |",
    ]
    for row in matrix[1:]:
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    return lines


def _compose_affine(
    parent_tf: Tuple[float, float, float, float],
    child_x: float,
    child_y: float,
    child_w: float,
    child_h: float,
) -> Tuple[float, float, float, float]:
    """Map coordinates using (tx, ty, sx, sy): x' = tx + sx * x."""
    tx, ty, sx, sy = parent_tf
    return (tx + sx * child_x, ty + sy * child_y, sx * child_w, sy * child_h)


def _rotated_bbox(left: float, top: float, w: float, h: float, rot_deg: float) -> Tuple[float, float, float, float]:
    """Return axis-aligned visual bounding box (left, top, width, height) after rotation."""
    if not rot_deg or abs(rot_deg % 360.0) < 1e-3:
        return (left, top, w, h)
    rad = math.radians(rot_deg)
    c = abs(math.cos(rad))
    s = abs(math.sin(rad))
    new_w = w * c + h * s
    new_h = w * s + h * c
    cx = left + w / 2.0
    cy = top + h / 2.0
    return (cx - new_w / 2.0, cy - new_h / 2.0, new_w, new_h)


def flatten_shapes_with_coords(
    shapes,
    parent_tf: Tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    in_group: bool = False,
) -> List[TransformedShape]:
    """Recursively unpack GROUP shapes while preserving slide-canvas EMU coordinates."""
    flat: List[TransformedShape] = []
    for shape in shapes:
        sh_left = float(getattr(shape, "left", 0) or 0)
        sh_top = float(getattr(shape, "top", 0) or 0)
        sh_w = float(getattr(shape, "width", 0) or 0)
        sh_h = float(getattr(shape, "height", 0) or 0)
        rot = float(getattr(shape, "rotation", 0.0) or 0.0)

        abs_l, abs_t, abs_w, abs_h = _compose_affine(parent_tf, sh_left, sh_top, sh_w, sh_h)

        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            # Compute child-to-parent transform from grpSpPr/xfrm
            xfrm = None
            try:
                xfrm = shape._element.grpSpPr.xfrm
            except Exception:
                xfrm = None
            if xfrm is not None and xfrm.chExt is not None and xfrm.chOff is not None:
                ch_off_x = float(xfrm.chOff.x or 0)
                ch_off_y = float(xfrm.chOff.y or 0)
                ch_ext_cx = float(xfrm.chExt.cx or 1) or 1.0
                ch_ext_cy = float(xfrm.chExt.cy or 1) or 1.0
                sx = abs_w / ch_ext_cx
                sy = abs_h / ch_ext_cy
                tx = abs_l - sx * ch_off_x
                ty = abs_t - sy * ch_off_y
                child_tf = (tx, ty, sx, sy)
            else:
                child_tf = (abs_l, abs_t, parent_tf[2], parent_tf[3])
            if hasattr(shape, "shapes"):
                flat.extend(flatten_shapes_with_coords(shape.shapes, child_tf, in_group=True))
        else:
            vis_l, vis_t, vis_w, vis_h = _rotated_bbox(abs_l, abs_t, abs_w, abs_h, rot)
            flat.append(TransformedShape(
                shape=shape,
                left=vis_l,
                top=vis_t,
                width=vis_w,
                height=vis_h,
                in_group=in_group,
                is_rotated=bool(rot and abs(rot % 360.0) >= 1.0),
            ))
    return flat


def cluster_shapes_reading_order(items: List[TransformedShape]) -> List[TransformedShape]:
    """Order shapes top-to-bottom, left-to-right using dynamic vertical overlap clustering."""
    if len(items) <= 1:
        return items

    # Sort preliminarily by vertical center, then top, then left
    ordered_y = sorted(items, key=lambda x: (x.top + x.height * 0.5, x.top, x.left))
    rows: List[List[TransformedShape]] = []

    for item in ordered_y:
        i_top, i_bot = item.top, item.top + max(item.height, 1.0)
        i_mid = (i_top + i_bot) / 2.0
        placed = False
        for row in rows:
            # Compare against row's average top/bottom envelope
            r_top = sum(r.top for r in row) / len(row)
            r_bot = sum(r.top + max(r.height, 1.0) for r in row) / len(row)
            r_mid = (r_top + r_bot) / 2.0
            overlap = min(i_bot, r_bot) - max(i_top, r_top)
            min_h = max(min(i_bot - i_top, r_bot - r_top), 1.0)
            # Same row if vertical center is close (~0.25 in) OR strong overlap (>=45%)
            if abs(i_mid - r_mid) <= 220000 or (overlap / min_h) >= 0.45:
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])

    # Sort rows by mean vertical top, and shapes within each row by left coordinate
    rows.sort(key=lambda r: sum(x.top for x in r) / len(r))
    result: List[TransformedShape] = []
    for row in rows:
        row.sort(key=lambda x: x.left)
        result.extend(row)
    return result


def detect_slide_visual_flags(slide) -> List[str]:
    """Detect diagrams, connectors, arrows, rotated shapes, or charts needing visual review."""
    flags: List[str] = []
    el = slide._element
    cxn_count = sum(1 for _ in el.iter(f"{{{P_NS}}}cxnSp"))
    if cxn_count > 0:
        flags.append(f"connectors({cxn_count})")
    arrow_prsts = set()
    for geom in el.iter(f"{{{A_NS}}}prstGeom"):
        prst = geom.get("prst", "")
        if "arrow" in prst.lower():
            arrow_prsts.add(prst)
    if arrow_prsts:
        flags.append(f"arrows({','.join(sorted(arrow_prsts))})")
    chart_count = sum(1 for sh in slide.shapes if getattr(sh, "has_chart", False))
    if chart_count > 0:
        flags.append(f"charts({chart_count})")
    return flags


def convert_ppt_to_pptx(ppt_path: Path, out_dir: Path) -> Path:
    """Convert legacy .ppt to .pptx via headless LibreOffice with profile isolation."""
    out_dir.mkdir(parents=True, exist_ok=True)
    profile_id = hashlib.md5(str(ppt_path.resolve()).encode()).hexdigest()[:8]
    profile_dir = f"/tmp/lo_profile_ppt2pptx_{profile_id}"
    cmd = [
        "soffice", "--headless",
        "--convert-to", "pptx",
        "--outdir", str(out_dir),
        f"-env:UserInstallation=file://{profile_dir}",
        str(ppt_path),
    ]
    print(f"[*] Converting legacy .ppt '{ppt_path.name}' -> .pptx via LibreOffice...")
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if res.returncode != 0:
        sys.exit(f"Error: LibreOffice failed to convert .ppt to .pptx:\n{res.stderr}")
    target = out_dir / f"{ppt_path.stem}.pptx"
    if not target.is_file():
        candidates = list(out_dir.glob("*.pptx"))
        if len(candidates) == 1:
            return candidates[0]
        sys.exit(f"Error: Expected converted PPTX not found: {target}")
    return target


def render_previews(pptx_path: Path, output_dir: Path, dpi: int = 150) -> Dict[int, str]:
    """Render high-resolution full slide previews using LibreOffice and PyMuPDF."""
    try:
        import pymupdf
    except ImportError:
        print("[!] PyMuPDF not found, skipping preview rendering.", file=sys.stderr)
        return {}

    output_dir.mkdir(parents=True, exist_ok=True)
    stem = pptx_path.stem
    profile_id = hashlib.md5(str(pptx_path.resolve()).encode()).hexdigest()[:8]
    profile_dir = f"/tmp/lo_profile_pptx2md_{profile_id}"

    pdf_temp_dir = output_dir / ".pdf_tmp"
    pdf_temp_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "soffice", "--headless",
        "--convert-to", "pdf",
        "--outdir", str(pdf_temp_dir),
        f"-env:UserInstallation=file://{profile_dir}",
        str(pptx_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if res.returncode != 0:
            print(f"[!] LibreOffice failed to render PDF: {res.stderr}", file=sys.stderr)
            return {}
    except Exception as e:
        print(f"[!] Error invoking LibreOffice: {e}", file=sys.stderr)
        return {}

    generated_pdf = pdf_temp_dir / f"{stem}.pdf"
    if not generated_pdf.exists():
        candidates = list(pdf_temp_dir.glob("*.pdf"))
        if len(candidates) == 1:
            generated_pdf = candidates[0]
        else:
            return {}

    doc = pymupdf.open(str(generated_pdf))
    previews: Dict[int, str] = {}
    zoom = dpi / 72.0
    mat = pymupdf.Matrix(zoom, zoom)

    for i, page in enumerate(doc):
        slide_num = i + 1
        out_img = output_dir / f"slide_{slide_num:03d}.png"
        pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB)
        pix.save(str(out_img))
        previews[slide_num] = str(out_img)

    doc.close()
    try:
        generated_pdf.unlink()
        pdf_temp_dir.rmdir()
    except Exception:
        pass

    return previews


def get_max_font_pt(shape) -> float:
    """Estimate largest explicit font size (in pt) inside a text frame."""
    max_pt = 0.0
    if not shape.has_text_frame:
        return max_pt
    for p in shape.text_frame.paragraphs:
        for r in p.runs:
            sz = r.font.size
            if sz is not None:
                try:
                    max_pt = max(max_pt, sz.pt)
                except Exception:
                    pass
    return max_pt


def convert_pptx(
    source_path: Path,
    pptx_path: Path,
    output_md_path: Path,
    media_dir: Optional[Path] = None,
    render_previews_flag: bool = False,
    dpi: int = 150,
    formula_map: Optional[Dict[str, str]] = None,
    extract_av: bool = False,
    qa_json_path: Optional[Path] = None,
) -> Dict[str, Any]:
    stem = source_path.stem
    prs = Presentation(str(pptx_path))
    slide_height = float(prs.slide_height or 6858000)
    slide_width = float(prs.slide_width or 9144000)
    output_dir = output_md_path.parent
    output_dir.mkdir(parents=True, exist_ok=True)

    if media_dir is None:
        media_dir = output_dir / f"figures_{stem}"
    media_dir.mkdir(parents=True, exist_ok=True)

    if render_previews_flag:
        previews_dir = output_dir / f"previews_{stem}"
        print(f"[*] Rendering {len(prs.slides)} slide previews at {dpi} DPI...")
        render_previews(pptx_path, previews_dir, dpi=dpi)

    md_output_lines = [
        f"# {stem}",
        "",
        "> Converted from PowerPoint presentation with high layout and table fidelity.",
        "",
        "---",
        "",
    ]

    total_images_saved = 0
    total_images_reused = 0
    total_tables = 0
    total_videos = 0
    total_oles = 0
    total_smartart = 0
    total_nav_icons_skipped = 0
    nav_icon_hashes = detect_nav_icon_hashes(prs)
    unmapped_pua: Set[str] = set()
    qa_stats: Dict[str, int] = {
        "scripts_converted": 0,
        "internal_links_stripped": 0,
        "shape_links_recovered": 0,
    }
    qa_slides: List[SlideQARecord] = []
    saved_blobs: Dict[str, str] = {}  # sha256 -> relative path

    for s_idx, slide in enumerate(prs.slides):
        slide_num = s_idx + 1
        slide_md: List[str] = []
        slide_warnings: List[str] = []
        internal_links_here: List[str] = []

        # 1. Transform all shapes (including nested GROUP shapes) into canvas EMU coords
        all_items = flatten_shapes_with_coords(slide.shapes)

        # 2. Detect Slide Title smartly (only accept upper-canvas, non-breadcrumb TITLE placeholder!)
        title_item: Optional[TransformedShape] = None
        slide_title: Optional[str] = None
        for item in all_items:
            sh = item.shape
            if sh.is_placeholder:
                ph_type = sh.placeholder_format.type
                if ph_type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE):
                    text = sh.text.strip() if sh.has_text_frame else ""
                    is_corner_breadcrumb = (item.left > slide_width * 0.55 and item.width < slide_width * 0.45)
                    # Reject TITLE placeholder if a higher ungrouped non-breadcrumb header sits clearly above it
                    has_higher_header = any(
                        other is not item
                        and not other.in_group
                        and not other.is_rotated
                        and other.shape.has_text_frame
                        and other.shape.text_frame.text.strip()
                        and other.top < slide_height * 0.12
                        and other.top < item.top - slide_height * 0.08
                        and other.left < slide_width * 0.55
                        for other in all_items
                    )
                    if text and item.top < slide_height * 0.45 and not is_corner_breadcrumb and not has_higher_header:
                        first_line = re.split(r'[\r\n\x0b]+', text)[0].strip()
                        if first_line:
                            slide_title = normalize_heading_text(clean_pua_symbols(first_line, unmapped_pua))
                            if len([p for p in sh.text_frame.paragraphs if p.text.strip()]) <= 1 and '\x0b' not in text and '\n' not in text:
                                title_item = item
                            break

        # Order remaining shapes with dynamic row clustering
        content_items = [it for it in all_items if it is not title_item]
        content_items = cluster_shapes_reading_order(content_items)

        # Fallback title: prefer topmost non-rotated, non-breadcrumb header in upper 30% of canvas
        if not slide_title:
            candidates = []
            for it in content_items:
                sh = it.shape
                if not sh.has_text_frame:
                    continue
                txt = sh.text_frame.text.strip()
                if not txt:
                    continue
                first_line = re.split(r'[\r\n\x0b]+', txt)[0].strip()
                if not first_line or len(first_line) > 60:
                    continue
                if it.top < slide_height * 0.30 and it.top >= -slide_height * 0.05:
                    is_corner_breadcrumb = (it.left > slide_width * 0.55 and it.width < slide_width * 0.45)
                    non_empty_paras = sum(1 for p in sh.text_frame.paragraphs if p.text.strip())
                    top_band = int(max(it.top, 0) // (slide_height * 0.10))
                    score = (
                        1 if not is_corner_breadcrumb else 0,
                        1 if not it.in_group else 0,
                        1 if not it.is_rotated else 0,
                        -top_band,
                        1 if non_empty_paras == 1 else 0,
                        round(get_max_font_pt(sh), 1),
                        1 if it.width >= slide_width * 0.30 else 0,
                        -it.top,
                    )
                    candidates.append((score, first_line, it, txt))
            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                _, chosen_line, chosen_it, raw_txt = candidates[0]
                slide_title = normalize_heading_text(clean_pua_symbols(chosen_line, unmapped_pua))
                # Only remove the shape if it's purely that single heading line
                if len([p for p in chosen_it.shape.text_frame.paragraphs if p.text.strip()]) == 1 and '\x0b' not in raw_txt and '\n' not in raw_txt:
                    title_item = chosen_it
                    content_items = [it for it in content_items if it is not chosen_it]

        if not slide_title:
            slide_title = f"Slide {slide_num}"

        title_plain = strip_markdown_plain(slide_title)

        slide_md.append(f"## Slide {slide_num}: {slide_title}")
        slide_md.append("")

        # 3. External formula/diagram injection
        slide_key = str(slide_num)
        if formula_map and slide_key in formula_map:
            slide_md.append(f"> **Visual Grounding / Formula Correction:**\n> {formula_map[slide_key]}\n")

        # 4. Detect visual diagram features
        vis_flags = detect_slide_visual_flags(slide)
        if any(it.is_rotated for it in content_items):
            vis_flags.append("rotated_shapes")
        if vis_flags:
            slide_warnings.append("visual_review:" + ",".join(vis_flags))

        # 5. Extract content from shapes
        slide_img_idx = 0
        extracted_rel_ids: Set[str] = set()
        slide_img_hashes: Set[str] = set()
        autoshape_fill_rids = get_autoshape_blipfill_rids(slide)
        shape_ext_links: List[str] = []

        for item in content_items:
            sh = item.shape

            # Track shape-level external hyperlinks
            sh_link = get_shape_hyperlink(sh, slide)
            if sh_link and sh_link not in shape_ext_links:
                shape_ext_links.append(sh_link)
                qa_stats["shape_links_recovered"] += 1

            # A. Table Shape
            if sh.has_table:
                tbl_lines = format_gfm_table(sh.table, unmapped_pua=unmapped_pua, qa_stats=qa_stats)
                if tbl_lines:
                    slide_md.extend(tbl_lines)
                    total_tables += 1
                continue

            # B. Picture Shape
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                blob, ext, rId = get_picture_blob_and_ext(sh, slide)
                if rId:
                    extracted_rel_ids.add(rId)
                if not blob or len(blob) < 200 or is_blank_uniform_image(blob):
                    continue
                h = hashlib.sha256(blob).hexdigest()
                if h in nav_icon_hashes:
                    total_nav_icons_skipped += 1
                    continue
                slide_img_hashes.add(h)
                slide_img_idx += 1
                if h in saved_blobs:
                    rel_img_path = saved_blobs[h]
                    total_images_reused += 1
                else:
                    out_blob, out_ext = convert_image_to_png_if_needed(blob, ext)
                    if is_blank_uniform_image(out_blob):
                        slide_img_idx -= 1
                        continue
                    total_images_saved += 1
                    img_filename = f"slide_{slide_num:03d}_{slide_img_idx}.{out_ext}"
                    abs_img_path = media_dir / img_filename
                    abs_img_path.write_bytes(out_blob)
                    rel_img_path = os.path.relpath(abs_img_path, output_dir).replace('\\', '/')
                    saved_blobs[h] = rel_img_path

                slide_md.append(f"![Slide {slide_num} Image {slide_img_idx}]({rel_img_path})")
                slide_md.append("")
                continue

            # C. Text Frame Shape
            if sh.has_text_frame:
                tf = sh.text_frame
                # Skip standalone pure navigation-button text boxes ("返 回", "首页", etc.)
                tf_plain = strip_markdown_plain(tf.text)
                if tf_plain in NAV_TEXT_LABELS:
                    continue
                non_empty_paras = [p for p in tf.paragraphs if p.text.strip()]
                if not non_empty_paras:
                    continue
                min_lvl = min((getattr(p, "level", 0) or 0) for p in non_empty_paras)
                emitted_any = False
                for p in non_empty_paras:
                    # Split paragraphs with embedded soft line breaks (\x0b) cleanly
                    raw_p_text = p.text or ""
                    if '\x0b' in raw_p_text:
                        for sub in re.split(r'[\x0b\r\n]+', raw_p_text):
                            sub_clean = apply_pangu_spacing(clean_pua_symbols(sub.strip(), unmapped_pua))
                            if not sub_clean:
                                continue
                            if title_plain and strip_markdown_plain(sub_clean) == title_plain:
                                continue
                            level = max(0, (getattr(p, "level", 0) or 0) - min_lvl)
                            indent = "  " * level
                            slide_md.append(f"{indent}- {sub_clean}")
                            emitted_any = True
                        continue
                    line_text = extract_paragraph_markdown(
                        p,
                        unmapped_pua=unmapped_pua,
                        qa_stats=qa_stats,
                        internal_link_warnings=internal_links_here,
                    )
                    if not line_text:
                        continue
                    # Deduplicate exact title match (plain-text comparison!)
                    if title_plain and strip_markdown_plain(line_text) == title_plain:
                        continue
                    level = max(0, (getattr(p, "level", 0) or 0) - min_lvl)
                    indent = "  " * level
                    slide_md.append(f"{indent}- {line_text}")
                    emitted_any = True
                if emitted_any:
                    slide_md.append("")

        # 6. Extract blipFill / OLE preview / unplaced slide relationship images
        av_notes: List[str] = []
        ole_count_here = 0
        seen_av_hashes: Set[str] = set()

        for rId, rel in slide.part.rels.items():
            rtype = (rel.reltype or "").lower()
            target_ref = getattr(rel, "target_ref", "") or ""

            if "image" in rtype and rId not in extracted_rel_ids:
                try:
                    blob = rel.target_part.blob
                    if len(blob) < 200 or is_blank_uniform_image(blob):
                        continue
                    # Skip small gradient-fill bitmaps attached solely to AutoShape spPr/blipFill
                    if rId in autoshape_fill_rids and len(blob) < 2000:
                        continue
                    h = hashlib.sha256(blob).hexdigest()
                    if h in nav_icon_hashes:
                        total_nav_icons_skipped += 1
                        extracted_rel_ids.add(rId)
                        continue
                    if h in slide_img_hashes:
                        continue
                    slide_img_hashes.add(h)
                    slide_img_idx += 1
                    if h in saved_blobs:
                        rel_img_path = saved_blobs[h]
                        total_images_reused += 1
                    else:
                        raw_ext = sniff_image_ext(blob, Path(target_ref).suffix.lstrip('.') or "png")
                        out_blob, out_ext = convert_image_to_png_if_needed(blob, raw_ext)
                        if is_blank_uniform_image(out_blob):
                            slide_img_idx -= 1
                            continue
                        total_images_saved += 1
                        img_filename = f"slide_{slide_num:03d}_{slide_img_idx}.{out_ext}"
                        abs_img_path = media_dir / img_filename
                        abs_img_path.write_bytes(out_blob)
                        rel_img_path = os.path.relpath(abs_img_path, output_dir).replace('\\', '/')
                        saved_blobs[h] = rel_img_path
                    extracted_rel_ids.add(rId)
                    slide_md.append(f"![Slide {slide_num} Image {slide_img_idx}]({rel_img_path})")
                    slide_md.append("")
                except Exception:
                    pass
            elif any(k in rtype for k in ("video", "audio")):
                try:
                    blob = rel.target_part.blob
                    bh = hashlib.sha256(blob).hexdigest()
                    if bh in seen_av_hashes:
                        continue
                    seen_av_hashes.add(bh)
                    total_videos += 1
                    ext = Path(target_ref).suffix.lstrip('.') or ("mp4" if "video" in rtype else "wav")
                    size_mb = len(blob) / (1024 * 1024)
                    kind = "Video" if "video" in rtype else "Audio"
                    media_name = Path(target_ref).name or f"slide_{slide_num:03d}.{ext}"
                    if extract_av:
                        av_filename = f"slide_{slide_num:03d}_{media_name}"
                        av_path = media_dir / av_filename
                        av_path.write_bytes(blob)
                        rel_av = os.path.relpath(av_path, output_dir).replace('\\', '/')
                        av_notes.append(f"> **Embedded {kind}:** [{media_name}]({rel_av}) ({size_mb:.2f} MB)")
                    else:
                        av_notes.append(f"> **Embedded {kind} (not extracted):** `{media_name}` ({size_mb:.2f} MB)")
                    slide_warnings.append(f"embedded_{kind.lower()}:{media_name}({size_mb:.2f}MB)")
                except Exception:
                    pass
            elif "oleobject" in rtype:
                ole_count_here += 1
                total_oles += 1

        # 6b. SmartArt Diagrams (ppt/diagrams/data*.xml)
        sa_lines, sa_count = extract_smartart_markdown(slide, unmapped_pua=unmapped_pua)
        if sa_count > 0:
            total_smartart += sa_count
            slide_md.extend(sa_lines)
            slide_warnings.append(f"smartart:{sa_count}")

        if av_notes:
            slide_md.extend(av_notes)
            slide_md.append("")

        if ole_count_here > 0:
            slide_md.append(f"> **Note:** This slide contains {ole_count_here} embedded OLE object(s); preview images extracted if available.")
            slide_md.append("")
            slide_warnings.append(f"ole_objects:{ole_count_here}")

        if shape_ext_links:
            for url in shape_ext_links:
                slide_md.append(f"> **Link:** [{url}]({url})")
            slide_md.append("")

        if internal_links_here:
            slide_warnings.append(f"internal_links_stripped:{','.join(sorted(set(internal_links_here)))}")

        # 7. Speaker Notes
        if slide.has_notes_slide:
            try:
                notes_tf = slide.notes_slide.notes_text_frame
                notes_text = notes_tf.text.strip() if notes_tf else ""
                if notes_text and not re.fullmatch(r'\d+', notes_text):
                    clean_notes = apply_pangu_spacing(clean_pua_symbols(notes_text, unmapped_pua))
                    slide_md.append("> **Speaker Notes:**")
                    for n_line in clean_notes.split('\n'):
                        if n_line.strip():
                            slide_md.append(f"> {n_line.strip()}")
                    slide_md.append("")
            except Exception:
                pass

        if slide_warnings:
            qa_slides.append(SlideQARecord(slide=slide_num, title=slide_title, warnings=slide_warnings))

        md_output_lines.extend(slide_md)
        md_output_lines.append("---")
        md_output_lines.append("")

    # Collapse 3+ consecutive newlines to a single blank line
    final_md = re.sub(r'\n{3,}', '\n\n', "\n".join(md_output_lines)).strip() + "\n"
    output_md_path.write_text(final_md, encoding="utf-8")

    report: Dict[str, Any] = {
        "source": str(source_path),
        "output_md": str(output_md_path),
        "media_dir": str(media_dir),
        "total_slides": len(prs.slides),
        "images_saved": total_images_saved,
        "images_reused": total_images_reused,
        "tables": total_tables,
        "embedded_av": total_videos,
        "ole_objects": total_oles,
        "smartart_recovered": total_smartart,
        "nav_icons_skipped": total_nav_icons_skipped,
        "scripts_converted": qa_stats["scripts_converted"],
        "internal_links_stripped": qa_stats["internal_links_stripped"],
        "shape_links_recovered": qa_stats["shape_links_recovered"],
        "unmapped_pua": sorted(unmapped_pua),
        "flagged_slides": [
            {"slide": r.slide, "title": r.title, "warnings": r.warnings}
            for r in qa_slides
        ],
    }

    if qa_json_path is not None:
        qa_json_path.parent.mkdir(parents=True, exist_ok=True)
        qa_json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[+] Successfully converted '{source_path.name}' -> '{output_md_path}'")
    print(
        f"    Slides: {len(prs.slides)}, Images saved: {total_images_saved} "
        f"(reused: {total_images_reused}), Tables: {total_tables}, "
        f"Sub/Sup converted: {qa_stats['scripts_converted']}"
    )
    if total_videos or total_oles or total_smartart or total_nav_icons_skipped or unmapped_pua or qa_stats["internal_links_stripped"] or qa_stats["shape_links_recovered"]:
        print(
            f"    QA: AV={total_videos}, OLE={total_oles}, SmartArt={total_smartart}, "
            f"NavIconsSkipped={total_nav_icons_skipped}, "
            f"InternalLinksStripped={qa_stats['internal_links_stripped']}, "
            f"ShapeLinksRecovered={qa_stats['shape_links_recovered']}, "
            f"UnmappedPUA={sorted(unmapped_pua) if unmapped_pua else 'none'}"
        )
    if qa_slides:
        flagged_nums = ", ".join(str(r.slide) for r in qa_slides)
        print(f"    Flagged slides ({len(qa_slides)}): {flagged_nums}")

    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input_file", type=Path, help="Path to source .pptx or .ppt file")
    parser.add_argument("output_md", type=Path, nargs="?", default=None, help="Path to output .md file")
    parser.add_argument("--media-dir", type=Path, default=None, help="Directory to save extracted slide images")
    parser.add_argument("--render-previews", action="store_true", help="Render full slide previews via LibreOffice")
    parser.add_argument("--dpi", type=int, default=150, help="DPI for slide previews (default: 150)")
    parser.add_argument("--formula-map", type=Path, default=None, help="JSON map for formula or diagram correction")
    parser.add_argument("--extract-av", action="store_true", help="Extract embedded video/audio files into media dir")
    parser.add_argument("--keep-converted-pptx", type=Path, default=None, help="Keep intermediate .pptx converted from .ppt in this dir")
    parser.add_argument("--qa-json", type=Path, default=None, help="Write structured QA audit summary to JSON file")
    args = parser.parse_args()

    if not args.input_file.is_file():
        sys.exit(f"Error: Input file not found: {args.input_file}")

    suffix = args.input_file.suffix.lower()
    if suffix not in (".pptx", ".ppt"):
        sys.exit(f"Error: Unsupported file extension '{suffix}'. Expected .pptx or .ppt")

    if args.output_md is None:
        args.output_md = args.input_file.with_suffix(".md")

    formula_dict = None
    if args.formula_map and args.formula_map.is_file():
        try:
            formula_dict = json.loads(args.formula_map.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[!] Warning: failed to parse formula map: {e}", file=sys.stderr)

    tmp_dir: Optional[str] = None
    try:
        if suffix == ".ppt":
            if args.keep_converted_pptx is not None:
                work_dir = args.keep_converted_pptx
            else:
                tmp_dir = tempfile.mkdtemp(prefix="ppt2md_")
                work_dir = Path(tmp_dir)
            pptx_path = convert_ppt_to_pptx(args.input_file, work_dir)
        else:
            pptx_path = args.input_file

        convert_pptx(
            source_path=args.input_file,
            pptx_path=pptx_path,
            output_md_path=args.output_md,
            media_dir=args.media_dir,
            render_previews_flag=args.render_previews,
            dpi=args.dpi,
            formula_map=formula_dict,
            extract_av=args.extract_av,
            qa_json_path=args.qa_json,
        )
    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
