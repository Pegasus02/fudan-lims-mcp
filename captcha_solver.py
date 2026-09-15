#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
captcha_solver.py - 自动识别复旦 LIMS (如高分子平台) 验证码 SVG
结合 SVG 矢量干扰线过滤与轻量级 ddddocr 识别
"""

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from typing import Optional

WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_PYTHON = os.environ.get("LIMS_VENV_PYTHON") or os.path.join(WORKSPACE_ROOT, "venv", "bin", "python3")


def _solve_with_ddddocr(svg_str: str) -> Optional[str]:
    try:
        import ddddocr
        from PIL import Image
    except ImportError:
        return None

    try:
        root = ET.fromstring(svg_str)
    except Exception:
        return None

    char_paths = []
    # Find all path elements
    all_paths = root.findall(".//{http://www.w3.org/2000/svg}path") + root.findall(".//path")
    for elem in all_paths:
        fill = elem.attrib.get("fill", "")
        stroke = elem.attrib.get("stroke", "")
        d = elem.attrib.get("d", "")
        # Noise lines are stroked with fill=none or empty fill
        # True character glyphs have non-none fill
        if fill and fill.lower() != "none" and d:
            coords = [float(x) for x in re.findall(r"[-+]?(?:\d*\.\d+|\d+)", d)]
            if len(coords) >= 4:
                xs = coords[0::2]
                min_x = min(xs) if xs else 0
                char_paths.append((min_x, d, coords))

    # Expect exactly 4 characters in LIMS captcha
    char_paths.sort(key=lambda x: x[0])
    if len(char_paths) != 4:
        return None

    ocr = ddddocr.DdddOcr(show_ad=False)
    sips_bin = shutil.which("sips") or "/usr/bin/sips"
    if not os.path.exists(sips_bin):
        return None

    chars = []
    with tempfile.TemporaryDirectory(prefix="lims-ocr-") as tmpdir:
        for i, (min_x, d, coords) in enumerate(char_paths):
            xs = coords[0::2]
            ys = coords[1::2]
            w = max(xs) - min(xs)
            h = max(ys) - min(ys)
            margin = 12
            vb_x = min(xs) - margin
            vb_y = min(ys) - margin
            vb_w = w + margin * 2
            vb_h = h + margin * 2

            single_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120" viewBox="{vb_x} {vb_y} {vb_w} {vb_h}">
<rect x="{vb_x}" y="{vb_y}" width="{vb_w}" height="{vb_h}" fill="white"/>
<path fill="black" d="{d}"/>
</svg>"""
            tmp_svg = os.path.join(tmpdir, f"char_{i}.svg")
            tmp_png = os.path.join(tmpdir, f"char_{i}.png")
            with open(tmp_svg, "w", encoding="utf-8") as f:
                f.write(single_svg)

            proc = subprocess.run(
                [sips_bin, "-s", "format", "png", tmp_svg, "--out", tmp_png],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if proc.returncode != 0 or not os.path.exists(tmp_png):
                return None

            try:
                im = Image.open(tmp_png)
                bg = Image.new("RGB", im.size, (255, 255, 255))
                if im.mode == "RGBA":
                    bg.paste(im, mask=im.split()[3])
                else:
                    bg.paste(im)
                buf = io.BytesIO()
                bg.save(buf, format="PNG")
                c = ocr.classification(buf.getvalue())
                cleaned = re.sub(r"[^A-Za-z0-9]", "", c)
                if not cleaned:
                    return None
                # 保留原始大小写，不要盲目 upper()
                chars.append(cleaned[0])
            except Exception:
                return None

    result = "".join(chars)
    if len(result) == 4 and result.isalnum():
        return result
    return None


def solve_captcha_svg(svg_str: str) -> Optional[str]:
    """
    自动识别 LIMS SVG 格式验证码。
    先尝试直接在当前环境执行，若缺少依赖则调用工作区 venv 执行。
    """
    if not svg_str or not isinstance(svg_str, str):
        return None

    # 1. 尝试当前 Python 环境
    code = _solve_with_ddddocr(svg_str)
    if code:
        return code

    # 2. 如果当前环境没有 ddddocr，回退调用 venv python
    if os.path.exists(VENV_PYTHON):
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".svg", delete=False) as f:
                f.write(svg_str)
                tmp_path = f.name
            try:
                proc = subprocess.run(
                    [VENV_PYTHON, __file__, tmp_path],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                output = proc.stdout.strip()
                if output and len(output) == 4 and output.isalnum():
                    return output
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
        except Exception:
            pass

    return None


def solve_captcha_file(file_path: str) -> Optional[str]:
    """识别指定路径的 SVG 验证码文件"""
    if not os.path.exists(file_path):
        return None
    with open(file_path, "r", encoding="utf-8") as f:
        return solve_captcha_svg(f.read())


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 captcha_solver.py <path_to_svg_file>")
        sys.exit(1)
    target = sys.argv[1]
    res = solve_captcha_file(target)
    if res:
        print(res)
        sys.exit(0)
    else:
        sys.exit(1)
