#!/usr/bin/env python3
"""生成 WellKnown / 同心元 品牌资源（logo、favicon）。

用法: python3 scripts/gen_brand_assets.py
输出: src/assets/img/metahub.png, public/favicon.ico
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT_BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
FONT_REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
SC_BOLD, SC_REG = 2, 2

INK = (22, 50, 79, 255)        # 深海军蓝
INK_SOFT = (22, 50, 79, 150)   # 副标题
GOLD = (201, 162, 39, 255)     # 金色点缀
GOLD_SOFT = (201, 162, 39, 170)
NAVY_TOP = (27, 59, 95)
NAVY_BOTTOM = (13, 36, 60)


def draw_mark(size: int, light: bool = False) -> Image.Image:
    """绘制「知识枢纽」标记：同心环 + 三个节点 + 中心点。"""
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pad = 0
    if light:
        # 深色背景上用白色底板，保证对比度
        d.rounded_rectangle([pad, pad, s - pad - 1, s - pad - 1], radius=int(s * 0.26),
                            fill=(255, 255, 255, 242))
        ring_col = (176, 138, 25, 255)
        node_col = GOLD
        core_col = (22, 50, 79, 255)
    else:
        d.rounded_rectangle([pad, pad, s - pad - 1, s - pad - 1], radius=int(s * 0.26), fill=NAVY_TOP)
        grad = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        for y in range(s):
            t = y / max(1, s - 1)
            col = tuple(int(NAVY_TOP[i] + (NAVY_BOTTOM[i] - NAVY_TOP[i]) * t) for i in range(3)) + (255,)
            gd.line([(0, y), (s, y)], fill=col)
        mask = Image.new("L", (s, s), 0)
        ImageDraw.Draw(mask).rounded_rectangle([pad, pad, s - pad - 1, s - pad - 1], radius=int(s * 0.26), fill=255)
        img.paste(grad, (0, 0), mask)
        ring_col = GOLD_SOFT
        node_col = GOLD
        core_col = (255, 255, 255, 235)

    c = s / 2
    r_out = s * 0.30
    r_in = s * 0.155
    lw = max(2, int(s * 0.022))

    d.ellipse([c - r_out, c - r_out, c + r_out, c + r_out], outline=ring_col, width=lw)
    d.ellipse([c - r_in, c - r_in, c + r_in, c + r_in], outline=ring_col, width=lw)

    node_r = s * 0.062
    for ang in (-90, 30, 150):
        rad = math.radians(ang)
        nx, ny = c + r_out * math.cos(rad), c + r_out * math.sin(rad)
        d.ellipse([nx - node_r, ny - node_r, nx + node_r, ny + node_r], fill=node_col)

    dr = s * 0.045
    d.ellipse([c - dr, c - dr, c + dr, c + dr], fill=core_col)

    return img.resize((size, size), Image.LANCZOS)


def letterspaced(draw, xy, text, font, fill, spacing):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + spacing


def build_logo(w=560, h=126, light: bool = False) -> Image.Image:
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    mark = draw_mark(72, light=light)
    img.paste(mark, (6, (h - 72) // 2), mark)

    d = ImageDraw.Draw(img)
    f_cn = ImageFont.truetype(FONT_BOLD, 42, index=SC_BOLD)
    f_en = ImageFont.truetype(FONT_REG, 15, index=SC_REG)

    ink = (255, 255, 255, 255) if light else INK
    ink_soft = (255, 255, 255, 185) if light else INK_SOFT

    tx = 6 + 72 + 16
    d.text((tx, 26), "同心元", font=f_cn, fill=ink)
    letterspaced(d, (tx + 2, 88), "WellKnown", f_en, ink_soft, 2.2)

    # 裁掉多余留白，再按目标高度缩放，保证 120px 宽度下字标清晰
    bbox = img.getbbox()
    pad = 4
    img = img.crop((bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad))
    scale = h / img.height
    return img.resize((max(1, round(img.width * scale)), h), Image.LANCZOS)


def build_favicon() -> Image.Image:
    return draw_mark(256)


def main():
    logo_path = ROOT / "src/assets/img/metahub.png"
    logo_path.parent.mkdir(parents=True, exist_ok=True)
    logo = build_logo()
    logo.save(logo_path, "PNG")
    print("wrote", logo_path, logo.size)

    light_path = ROOT / "src/assets/img/metahub-light.png"
    light = build_logo(light=True)
    light.save(light_path, "PNG")
    print("wrote", light_path, light.size)

    fav = build_favicon()
    ico_path = ROOT / "public/favicon.ico"
    fav.save(ico_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128)])
    print("wrote", ico_path)

    # 设置页/关于页可能用到的方形标记
    mark_path = ROOT / "src/assets/img/metahub-mark.png"
    fav.resize((256, 256), Image.LANCZOS).save(mark_path, "PNG")
    print("wrote", mark_path)


if __name__ == "__main__":
    main()
