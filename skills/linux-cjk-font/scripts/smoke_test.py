#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# dependencies = ["matplotlib", "numpy", "pillow"]
# ///
"""
One-click CJK Font Verification & Smoke Test Script for WSL / Linux.

Tests, each one measured -- an [OK] means the check ran and held:
1. Matplotlib Chinese + math + negative sign rendering. FAIL on any UserWarning
   or logged missing-glyph message (both mean tofu boxes); matplotlib's other
   logged warnings (e.g. findfont falling back to another weight) are WARN.
2. Pillow box-drawing table: every line of the table should render at the
   same pixel width. WARN otherwise, with the font metrics that explain why:
   only a 2:1 table font (Sarasa Term SC / Mono SC) lines up, so an ordinary
   CJK font such as Microsoft YaHei or WenQuanYi always warns here, while its
   CJK text renders fine. A misaligned table is a font choice, not a broken
   install, so it does not fail the run.
3. OpenCV + PIL bridge: the overlay must actually change pixels.

Usage:
  smoke_test.py [output_dir] [--font PATH]

Exit code: 0 = no FAIL (WARN lines may be printed, e.g. a table font that is
not 2:1), 1 = at least one FAIL.

WHY THE CHECKS ARE MEASURED
An earlier version printed [OK] after saving each image, whatever was in it.
On a Linux box whose first CJK font was WenQuanYi Zen Hei it reported
"Pillow Monospace test passed" for a table whose border rows were 990 px wide
and whose text rows were 458-475 px, and "ZERO WARNINGS" right below four
matplotlib `findfont` warnings: matplotlib logs those through `logging`, not
`warnings`, so a warnings filter never sees them.
"""

import argparse
import logging
import os
import sys
import warnings
from collections import Counter

# Add current directory to path so cjk_font can be imported
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cjk_font import setup_matplotlib_cjk, find_cjk_font, get_pillow_font, draw_cv2_cjk_text, is_valid_cjk_font

TABLE_TEXT = """┌──────┬──────────────────────┬────────────┬──────────┐
│ 序号 │ 测试用例名称         │ 响应耗时   │ 验证状态 │
├──────┼──────────────────────┼────────────┼──────────┤
│ 001  │ CJK 字形物理加载     │ 1.2 ms     │ 通过     │
│ 002  │ 负号 '-' 正常渲染    │ 0.8 ms     │ 通过     │
│ 003  │ 多进程 Worker 继承   │ 4.5 ms     │ 通过     │
│ 004  │ 表格竖线无缝闭合     │ 0.5 ms     │ 通过     │
└──────┴──────────────────────┴────────────┴──────────┘"""


class _LogCollector(logging.Handler):
    """Keep the WARNING+ records a logger emits, instead of printing them."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class _Results:
    def __init__(self):
        self.fails = 0
        self.warns = 0

    def ok(self, msg):
        print(f"[OK] {msg}")

    def warn(self, msg):
        self.warns += 1
        print(f"[WARN] {msg}")

    def fail(self, msg):
        self.fails += 1
        print(f"[FAIL] {msg}")


def test_matplotlib(r, output_dir, font_path):
    print("\n--- 1. Testing Matplotlib & Seaborn Backend ---")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    mpl_logger = logging.getLogger("matplotlib")
    collector = _LogCollector()
    mpl_logger.addHandler(collector)
    old_propagate = mpl_logger.propagate
    mpl_logger.propagate = False
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            active_name = setup_matplotlib_cjk(font_path)
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.5), dpi=150)

            # Negative coordinates & LaTeX
            x = np.linspace(-3, 3, 100)
            ax1.plot(x, np.sin(x), label=r"正弦曲线 $y=\sin(x)$", color="#2563eb")
            ax1.plot(x, -np.cos(x), label=r"负余弦基准 $y=-\cos(x)$", color="#dc2626", linestyle="--")
            ax1.set_title(f"【Smoke Test】Matplotlib 中文与负号 ({active_name})", fontsize=11)
            ax1.set_xlabel(r"时间变量 $t \in [-3, 3]$ (秒)")
            ax1.set_ylabel("振幅指标 (dB)")
            ax1.legend()
            ax1.grid(True, linestyle=":", alpha=0.6)

            # Bar chart
            categories = ["算法 A", "算法 B", "优化后 C", "基准 D"]
            scores = [88.5, 91.2, 97.6, 85.0]
            bars = ax2.bar(categories, scores, color=["#60a5fa", "#34d399", "#f59e0b", "#94a3b8"])
            ax2.set_title("【Smoke Test】分类柱状图中文标签", fontsize=11)
            ax2.set_ylabel("综合得分 (分)")
            ax2.set_ylim(70, 105)
            for b in bars:
                ax2.annotate(f"{b.get_height():.1f}", xy=(b.get_x() + b.get_width()/2, b.get_height()),
                             xytext=(0, 2), textcoords="offset points", ha="center", va="bottom", fontsize=9)

            plt.tight_layout()
            mpl_out = os.path.join(output_dir, "smoke_test_matplotlib.png")
            plt.savefig(mpl_out, bbox_inches="tight")
            plt.close(fig)
    finally:
        mpl_logger.removeHandler(collector)
        mpl_logger.propagate = old_propagate

    # Missing glyphs arrive both ways: text as a UserWarning, mathtext as a
    # logged "does not have a glyph ... substituting with a dummy symbol".
    # Either one is a tofu box in the image. Other logged warnings (findfont
    # settling for another weight) leave the text readable: WARN, not FAIL.
    glyph_logs = [m for m in collector.messages if "glyph" in m.lower()]
    other_logs = [m for m in collector.messages if "glyph" not in m.lower()]
    missing = [str(w.message) for w in caught if issubclass(w.category, UserWarning)] + glyph_logs
    if missing:
        r.fail(f"Matplotlib reported {len(missing)} missing glyph(s) or other UserWarning(s): {mpl_out}")
        for msg, n in Counter(missing).most_common(5):
            print(f"       {n}x {msg}")
    else:
        r.ok(f"Matplotlib rendered with no missing glyph and no UserWarning: {mpl_out}")
    if other_logs:
        r.warn(f"matplotlib logged {len(other_logs)} other warning(s) while rendering:")
        for msg, n in Counter(other_logs).most_common(5):
            print(f"       {n}x {msg}")


def test_pillow_table(r, output_dir, font_path):
    print("\n--- 2. Testing Pillow Monospace Box-Drawing Table ---")
    from PIL import Image, ImageDraw

    size = 18
    font = get_pillow_font(size=size, font_path=font_path)
    lines = TABLE_TEXT.split("\n")
    widths = [font.getlength(l) for l in lines]
    max_w = max(widths)
    img_w = int(max_w + 50)
    img_h = int(24 * len(lines) + 60)

    img = Image.new("RGB", (img_w, img_h), color="#181825")
    draw = ImageDraw.Draw(img)
    draw.text((25, 15), "【CJK 字符对齐与制表符测试】", font=get_pillow_font(size=20, font_path=font_path), fill="#cdd6f4")
    draw.multiline_text((25, 45), TABLE_TEXT, font=font, fill="#bac2de", spacing=0)

    pil_out = os.path.join(output_dir, "smoke_test_pillow_table.png")
    img.save(pil_out)

    # Every line of TABLE_TEXT is 55 display columns wide (a CJK character
    # counts 2, everything else 1), so on a 2:1 font the lines are equally wide.
    # WARN, not FAIL: on the default font of most machines (Microsoft YaHei,
    # WenQuanYi) CJK rendering works and only this table misaligns, and a
    # FAIL there turned the whole check red on every machine without Sarasa.
    if max_w - min(widths) < 1.0:
        r.ok(f"Pillow table aligned: all {len(lines)} lines are {max_w:.0f} px wide: {pil_out}")
        return
    ascii_w, cjk_w, box_w = font.getlength("A"), font.getlength("中"), font.getlength("─")
    r.warn(f"Pillow table columns do not line up (this font is not 2:1): line widths range "
           f"{min(widths):.0f}-{max_w:.0f} px: {pil_out}")
    print(f"       font metrics at {size} px: ASCII 'A' {ascii_w:g}, CJK '中' {cjk_w:g}, box '─' {box_w:g}")
    print("       a table font needs CJK = 2 x ASCII and box = ASCII. Use Sarasa Term SC or")
    print("       Sarasa Mono SC (SKILL.md section 3), or test another file with --font PATH")


def test_cv2_bridge(r, output_dir, font_path):
    print("\n--- 3. Testing OpenCV Array Bridge ---")
    import numpy as np
    from PIL import Image

    blank = np.zeros((150, 400, 3), dtype=np.uint8)
    blank[:] = (40, 40, 45)
    res_img = draw_cv2_cjk_text(blank, "OpenCV 图像中文标注正常！", (20, 50), font_size=20,
                                color=(0, 255, 128), font_path=font_path)
    cv2_out = os.path.join(output_dir, "smoke_test_cv2_bridge.png")
    Image.fromarray(res_img[:, :, ::-1]).save(cv2_out)

    changed = int(np.any(res_img != blank, axis=2).sum())
    if res_img.shape == blank.shape and changed > 0:
        r.ok(f"OpenCV-PIL bridge drew {changed} pixels, shape kept: {cv2_out}")
    else:
        r.fail(f"OpenCV-PIL bridge drew nothing (changed pixels: {changed}, "
               f"shape {res_img.shape} vs {blank.shape}): {cv2_out}")


def run_smoke_test(output_dir: str = "/tmp/cjk_smoke_test", font_path=None) -> int:
    os.makedirs(output_dir, exist_ok=True)
    print("=" * 60)
    print("Running WSL Python CJK Font Smoke Test")
    print("=" * 60)

    # Font discovery, or the font given with --font
    if font_path:
        if not is_valid_cjk_font(font_path):
            print(f"[FAIL] --font {font_path}: missing, or has no glyph for '中' / '国'")
            return 1
        print(f"[OK] Testing the given font: {font_path}")
    else:
        found_path, font_name = find_cjk_font()
        if not found_path:
            print("[FAIL] No CJK font found in standard WSL/Windows paths!")
            print("   Please install fonts-wqy-microhei or mount Windows Fonts directory.")
            return 1
        print(f"[OK] Found Primary CJK Font: '{font_name}'")
        print(f"   Physical Path: {found_path}")

    r = _Results()
    test_matplotlib(r, output_dir, font_path)
    test_pillow_table(r, output_dir, font_path)
    test_cv2_bridge(r, output_dir, font_path)

    print("\n" + "=" * 60)
    if r.fails:
        print(f"[FAIL] {r.fails} check(s) failed, {r.warns} warning(s). See above.")
    elif r.warns:
        print(f"[OK] All checks passed, with {r.warns} warning(s) listed above.")
    else:
        print("[OK] All checks passed with zero warnings.")
    print(f"     Output test figures saved to: {output_dir}")
    print("=" * 60)
    return 1 if r.fails else 0


def main():
    parser = argparse.ArgumentParser(description="CJK font smoke test for Matplotlib, Pillow and OpenCV")
    parser.add_argument("output_dir", nargs="?", default="/tmp/cjk_smoke_test",
                        help="where to write the test images (default: /tmp/cjk_smoke_test)")
    parser.add_argument("--font", metavar="PATH",
                        help="test this font file instead of the first one found")
    args = parser.parse_args()
    sys.exit(run_smoke_test(args.output_dir, args.font))


if __name__ == "__main__":
    main()
