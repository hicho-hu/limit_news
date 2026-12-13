"""Original text-based graphics; no publisher photos or charts are reused."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def font(size):
    paths = [
        os.getenv("EDITORIAL_FONT", ""),
        os.getenv("WECHAT_COVER_FONT", ""),
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    selected = next((path for path in paths if path and Path(path).is_file()), None)
    if not selected:
        raise ValueError("生成原创图解需要中文字体，请配置 EDITORIAL_FONT")
    return ImageFont.truetype(selected, size)


def lines(draw, text, selected_font, width):
    output, current = [], ""
    for char in text:
        if char == "\n" or (current and draw.textlength(current + char, font=selected_font) > width):
            output.append(current)
            current = "" if char == "\n" else char
        else:
            current += char
    if current:
        output.append(current)
    return output


def paragraph(draw, xy, value, size=28, width=950, color="#29384b", spacing=12):
    selected_font = font(size)
    x, y = xy
    for line in lines(draw, value, selected_font, width):
        draw.text((x, y), line, font=selected_font, fill=color)
        y += size + spacing
    return y


def generate_graphics(directory, report, sources):
    directory.mkdir(parents=True, exist_ok=True)
    assets = []

    def save(picture, filename, caption, role):
        path = directory / filename
        picture.save(path, format="JPEG", quality=91, optimize=True)
        assets.append(
            {
                "file": "assets/" + filename,
                "caption": caption,
                "role": role,
                "rights": "self_created",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )

    cover = Image.new("RGB", (1200, 600), "#163650")
    draw = ImageDraw.Draw(cover)
    paragraph(draw, (70, 55), "海外观察  ·  多源原创解读", 27, color="#bad5e6")
    paragraph(draw, (70, 155), report["title"], 58, 1060, "#ffffff", 18)
    paragraph(draw, (70, 470), f"综合 {len(sources)} 家媒体报道 / 自制文字封面", 27, color="#bad5e6")
    save(cover, "cover.jpg", "原创文字封面，不是新闻现场照片。", "cover")

    facts = report["facts"][:3]
    picture = Image.new("RGB", (1200, 260 + 240 * len(facts)), "#f2f5f8")
    draw = ImageDraw.Draw(picture)
    paragraph(draw, (65, 45), "这些事实，有哪些报道支持？", 39)
    for i, fact in enumerate(facts):
        y = 135 + i * 240
        draw.rounded_rectangle((60, y, 1140, y + 218), radius=12, fill="white")
        bottom = paragraph(draw, (90, y + 25), fact["text"], 30, 1010)
        refs = " / ".join(dict.fromkeys(item["source_id"] for item in fact["evidence"]))
        paragraph(draw, (90, min(bottom + 12, y + 170)), "依据：" + refs, 23, color="#607389")
    paragraph(draw, (65, picture.height - 65), "自制图解 · S 编号对应文末来源 · 不是媒体原图", 23, color="#68798a")
    save(picture, "facts.jpg", "原创事实核对图，依据文末所列报道整理。", "facts")

    nodes = report["transmission"]
    picture = Image.new("RGB", (1200, 240 + len(nodes) * 170), "#ffffff")
    draw = ImageDraw.Draw(picture)
    paragraph(draw, (65, 45), "从新闻事件到市场影响：观察路径", 38)
    for i, node in enumerate(nodes):
        y = 130 + 170 * i
        draw.rounded_rectangle((90, y, 1110, y + 130), radius=12, fill="#eaf0f6")
        paragraph(draw, (125, y + 32), node, 30, 940)
        if i < len(nodes) - 1:
            draw.line((600, y + 137, 600, y + 162), fill="#8299ad", width=3)
    paragraph(
        draw, (65, picture.height - 65), "自制分析框架 · 属于条件性推演，不是既成事实或涨跌预测", 23, color="#68798a"
    )
    save(picture, "transmission.jpg", "原创传导路径图；其中关系为分析框架，不代表确定结果。", "analysis")
    return assets
