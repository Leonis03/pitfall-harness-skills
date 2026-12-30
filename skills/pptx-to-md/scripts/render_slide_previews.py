#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# dependencies = ["pymupdf"]
# ///
"""
High-Resolution Slide Preview Renderer for Visual Grounding & AI Review.

Pipeline:
1. Optional: if input is legacy .ppt, converts .ppt -> .pptx via LibreOffice.
2. Pre-flight check: warns if common Windows CJK fonts are missing (can cause
   text overlap/clipping in LibreOffice renders).
3. Converts .pptx -> .pdf using headless LibreOffice with UserProfile isolation.
4. Uses PyMuPDF to render each page at 150/200/300 DPI PNG.
"""

import os
import sys
import shutil
import tempfile
import argparse
import subprocess
import hashlib
from pathlib import Path
from typing import List, Optional

# Ensure UTF-8 stdout/stderr across platforms
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import pymupdf
except ImportError:
    sys.exit("Error: pymupdf is required. Run via 'uv run --with pymupdf ...'")


def check_cjk_fonts() -> None:
    """Warn if common PowerPoint CJK fonts are unavailable to fontconfig."""
    if not shutil.which("fc-list"):
        return
    try:
        res = subprocess.run(["fc-list", ":lang=zh", "family"], capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            return
        families = res.stdout.lower()
        if not families.strip():
            print(
                "[!] Warning: No CJK fonts found in fontconfig (fc-list :lang=zh is empty). "
                "Chinese text may render as blank boxes.",
                file=sys.stderr,
            )
            return
        recommended = {
            "SimSun": ("simsun", "宋体", "songti"),
            "SimHei": ("simhei", "黑体", "heiti"),
            "Microsoft YaHei": ("yahei", "微软雅黑"),
        }
        missing = [name for name, keys in recommended.items() if not any(k in families for k in keys)]
        if missing:
            print(
                f"[!] Font hint: Missing common Windows PPT fonts ({', '.join(missing)}). "
                "LibreOffice fallback metrics may cause slight line-wrap overlap or clipping.",
                file=sys.stderr,
            )
    except Exception:
        pass


def render_previews(input_path: Path, output_dir: Path, dpi: int = 150) -> List[Path]:
    check_cjk_fonts()
    output_dir.mkdir(parents=True, exist_ok=True)
    profile_id = hashlib.md5(str(input_path.resolve()).encode()).hexdigest()[:8]
    profile_dir = f"/tmp/lo_profile_preview_{profile_id}"

    pdf_temp_dir = Path(tempfile.mkdtemp(prefix="ppt_pdf_"))
    try:
        print(f"[*] Converting '{input_path.name}' to PDF via LibreOffice...")
        cmd = [
            "soffice", "--headless",
            "--convert-to", "pdf",
            "--outdir", str(pdf_temp_dir),
            f"-env:UserInstallation=file://{profile_dir}",
            str(input_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if res.returncode != 0:
            print(f"[-] LibreOffice conversion failed:\n{res.stderr}", file=sys.stderr)
            sys.exit(1)

        generated_pdf = pdf_temp_dir / f"{input_path.stem}.pdf"
        if not generated_pdf.exists():
            candidates = list(pdf_temp_dir.glob("*.pdf"))
            if len(candidates) == 1:
                generated_pdf = candidates[0]
            else:
                sys.exit(f"[-] Expected PDF not found: {generated_pdf}")

        doc = pymupdf.open(str(generated_pdf))
        print(f"[*] Rendering {len(doc)} slides at {dpi} DPI...")
        zoom = dpi / 72.0
        mat = pymupdf.Matrix(zoom, zoom)
        saved_images: List[Path] = []

        for i, page in enumerate(doc):
            slide_num = i + 1
            out_img = output_dir / f"slide_{slide_num:03d}.png"
            pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB)
            pix.save(str(out_img))
            saved_images.append(out_img)

        doc.close()
    finally:
        shutil.rmtree(pdf_temp_dir, ignore_errors=True)

    print(f"[+] Successfully rendered {len(saved_images)} slide previews to '{output_dir}'")
    return saved_images


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input_file", type=Path, help="Path to source .pptx or .ppt file")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory to save rendered slide PNGs")
    parser.add_argument("--dpi", type=int, default=150, help="DPI for slide rendering (default: 150)")
    args = parser.parse_args()

    if not args.input_file.is_file():
        sys.exit(f"Error: Input file not found: {args.input_file}")
    if args.input_file.suffix.lower() not in (".pptx", ".ppt"):
        sys.exit(f"Error: Unsupported file extension '{args.input_file.suffix}'. Expected .pptx or .ppt")

    if args.out_dir is None:
        args.out_dir = args.input_file.parent / f"previews_{args.input_file.stem}"

    render_previews(args.input_file, args.out_dir, dpi=args.dpi)


if __name__ == "__main__":
    main()
