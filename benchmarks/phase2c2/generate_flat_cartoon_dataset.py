"""Create the original, deterministic flat-cartoon LoRA training set.

The only source is the drawing code below.  SVG and PNG are written under the
ignored experiment directory; the manifest records the caption and generator
identity so the set can be regenerated without external assets.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw


WIDTH = HEIGHT = 512
BACKGROUND = (248, 245, 236)
INK = (48, 58, 74)
PALETTE = {
    "red": (224, 92, 85),
    "blue": (76, 133, 190),
    "yellow": (241, 190, 69),
    "green": (93, 164, 117),
    "purple": (141, 103, 178),
    "orange": (232, 135, 65),
    "cream": (255, 250, 231),
}


CASES: tuple[dict[str, Any], ...] = (
    {"id": "object_apple", "category": "single_object", "caption": "flat cartoon illustration of one red apple on a small table, centered object, plain warm background"},
    {"id": "object_book", "category": "single_object", "caption": "flat cartoon illustration of one blue book on a small table, centered object, plain warm background"},
    {"id": "person_wave", "category": "basic_action", "caption": "flat cartoon illustration of one child waving with one raised hand, standing alone, plain warm background"},
    {"id": "person_read", "category": "basic_action", "caption": "flat cartoon illustration of one child reading a blue book, seated at a table, plain warm background"},
    {"id": "space_left", "category": "spatial_relation", "caption": "flat cartoon illustration of a red apple to the left of a blue book on a table, clear horizontal separation"},
    {"id": "space_right", "category": "spatial_relation", "caption": "flat cartoon illustration of a blue cup to the right of a yellow ball on a table, clear horizontal separation"},
    {"id": "people_two_talk", "category": "daily_communication", "caption": "flat cartoon illustration of two children facing each other and talking beside a table, no text"},
    {"id": "people_two_greet", "category": "daily_communication", "caption": "flat cartoon illustration of two children greeting each other with raised hands, no text"},
    {"id": "people_three", "category": "person_count", "caption": "flat cartoon illustration of exactly three children standing in a row, all visible, plain background"},
    {"id": "class_pair", "category": "classroom_activity", "caption": "flat cartoon illustration of two children sharing one book at a classroom table, simple classroom objects"},
    {"id": "class_three", "category": "classroom_activity", "caption": "flat cartoon illustration of three children sitting around a classroom table, one teacher board without writing"},
    {"id": "object_cup", "category": "single_object", "caption": "flat cartoon illustration of one orange cup on a small table, centered object, plain warm background"},
)


def _svg_wrap(body: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" '
        'viewBox="0 0 512 512">'
        f'<rect width="512" height="512" fill="#f8f5ec"/>{body}</svg>\n'
    )


def _svg_person(x: int, y: int, shirt: str, *, hand: str = "down", seated: bool = False) -> str:
    px = x - 18
    py = y - 90
    body = f'<circle cx="{x}" cy="{py}" r="20" fill="#f2c7a5" stroke="#303a4a" stroke-width="4"/>'
    body += f'<rect x="{px}" y="{py + 24}" width="36" height="52" rx="10" fill="{shirt}" stroke="#303a4a" stroke-width="4"/>'
    if seated:
        body += f'<path d="M{x - 16} {py + 76}h32l10 34h-52z" fill="#5f718a" stroke="#303a4a" stroke-width="4"/>'
    else:
        body += f'<path d="M{x - 12} {py + 76}v34M{x + 12} {py + 76}v34" stroke="#303a4a" stroke-width="6" stroke-linecap="round"/>'
    if hand == "up":
        body += f'<path d="M{x + 16} {py + 38}l30 -30" stroke="#f2c7a5" stroke-width="10" stroke-linecap="round"/>'
        body += f'<circle cx="{x + 48}" cy="{py + 8}" r="7" fill="#f2c7a5" stroke="#303a4a" stroke-width="3"/>'
    elif hand == "left":
        body += f'<path d="M{x - 16} {py + 40}l-34 8" stroke="#f2c7a5" stroke-width="10" stroke-linecap="round"/>'
    else:
        body += f'<path d="M{x - 16} {py + 40}l-22 28M{x + 16} {py + 40}l22 28" stroke="#f2c7a5" stroke-width="10" stroke-linecap="round"/>'
    return body


def _svg_object(kind: str, x: int, y: int) -> str:
    if kind == "apple":
        return f'<circle cx="{x}" cy="{y}" r="25" fill="#e05c55" stroke="#303a4a" stroke-width="4"/><path d="M{x} {y - 24}q8 -18 20 -12" fill="none" stroke="#5da475" stroke-width="7" stroke-linecap="round"/>'
    if kind == "book":
        return f'<path d="M{x - 42} {y - 28}q42 -12 84 0v56q-42 -12 -84 0z" fill="#4c85be" stroke="#303a4a" stroke-width="4"/><path d="M{x} {y - 25}v55" stroke="#f8f5ec" stroke-width="3"/>'
    if kind == "cup":
        return f'<path d="M{x - 26} {y - 26}h52l-7 53h-38z" fill="#e88741" stroke="#303a4a" stroke-width="4"/><path d="M{x + 26} {y - 12}q32 0 22 23q-6 13 -22 9" fill="none" stroke="#303a4a" stroke-width="6"/>'
    if kind == "ball":
        return f'<circle cx="{x}" cy="{y}" r="28" fill="#f1be45" stroke="#303a4a" stroke-width="4"/><path d="M{x - 20} {y - 15}q20 15 40 0M{x - 18} {y + 15}q18 -14 36 0" fill="none" stroke="#fffaf0" stroke-width="4"/>'
    raise ValueError(kind)


def _draw_scene(case: dict[str, Any]) -> tuple[Image.Image, str]:
    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image)
    # A consistent ground/table gives the set one restrained visual language.
    draw.rounded_rectangle((76, 350, 436, 380), radius=10, fill=(213, 190, 157), outline=INK, width=4)
    draw.line((116, 380, 100, 460), fill=INK, width=8)
    draw.line((396, 380, 412, 460), fill=INK, width=8)
    body = '<rect x="76" y="350" width="360" height="30" rx="10" fill="#d5be9d" stroke="#303a4a" stroke-width="4"/>'
    body += '<path d="M116 380l-16 80M396 380l16 80" stroke="#303a4a" stroke-width="8"/>'
    case_id = case["id"]
    if case_id == "object_apple":
        draw.ellipse((230, 275, 280, 325), fill=PALETTE["red"], outline=INK, width=4)
        draw.arc((250, 245, 290, 285), 190, 300, fill=PALETTE["green"], width=7)
        body += _svg_object("apple", 255, 300)
    elif case_id == "object_book":
        draw.polygon([(185, 280), (255, 265), (327, 280), (327, 335), (255, 320), (185, 335)], fill=PALETTE["blue"], outline=INK)
        body += _svg_object("book", 255, 300)
    elif case_id == "object_cup":
        draw.polygon([(230, 275), (280, 275), (273, 330), (237, 330)], fill=PALETTE["orange"], outline=INK)
        draw.arc((270, 285, 310, 320), 270, 90, fill=INK, width=6)
        body += _svg_object("cup", 255, 300)
    elif case_id == "person_wave":
        draw.ellipse((236, 164, 276, 204), fill=(242, 199, 165), outline=INK, width=4)
        draw.rounded_rectangle((218, 208, 294, 290), radius=14, fill=PALETTE["blue"], outline=INK, width=4)
        draw.line((250, 290, 240, 350), fill=INK, width=8)
        draw.line((270, 290, 280, 350), fill=INK, width=8)
        draw.line((294, 230, 345, 180), fill=(242, 199, 165), width=10)
        draw.ellipse((338, 168, 354, 184), fill=(242, 199, 165), outline=INK, width=3)
        body += _svg_person(256, 204, "#4c85be", hand="up")
    elif case_id == "person_read":
        draw.ellipse((236, 164, 276, 204), fill=(242, 199, 165), outline=INK, width=4)
        draw.rounded_rectangle((218, 208, 294, 290), radius=14, fill=PALETTE["green"], outline=INK, width=4)
        draw.line((250, 290, 240, 350), fill=INK, width=8)
        draw.line((270, 290, 280, 350), fill=INK, width=8)
        draw.polygon([(294, 255), (347, 240), (347, 286), (294, 274)], fill=PALETTE["blue"], outline=INK)
        body += _svg_person(256, 204, "#5da475", hand="left") + _svg_object("book", 320, 264)
    elif case_id == "space_left":
        draw.ellipse((160, 275, 210, 325), fill=PALETTE["red"], outline=INK, width=4)
        draw.polygon([(300, 280), (350, 268), (400, 280), (400, 330), (350, 320), (300, 330)], fill=PALETTE["blue"], outline=INK)
        body += _svg_object("apple", 185, 300) + _svg_object("book", 350, 300)
    elif case_id == "space_right":
        draw.ellipse((160, 275, 216, 331), fill=PALETTE["yellow"], outline=INK, width=4)
        draw.polygon([(302, 275), (352, 275), (345, 330), (309, 330)], fill=PALETTE["orange"], outline=INK)
        body += _svg_object("ball", 188, 303) + _svg_object("cup", 327, 303)
    elif case_id in {"people_two_talk", "people_two_greet"}:
        greet = case_id == "people_two_greet"
        draw.ellipse((132, 170, 172, 210), fill=(242, 199, 165), outline=INK, width=4)
        draw.rounded_rectangle((114, 214, 190, 296), radius=14, fill=PALETTE["purple"], outline=INK, width=4)
        draw.ellipse((340, 170, 380, 210), fill=(226, 181, 145), outline=INK, width=4)
        draw.rounded_rectangle((322, 214, 398, 296), radius=14, fill=PALETTE["green"], outline=INK, width=4)
        for x in (145, 360):
            draw.line((x, 296, x - 8, 350), fill=INK, width=8)
            draw.line((x + 18, 296, x + 26, 350), fill=INK, width=8)
        if greet:
            draw.line((190, 240, 220, 200), fill=(242, 199, 165), width=10)
            draw.line((322, 240, 292, 200), fill=(226, 181, 145), width=10)
        else:
            draw.line((190, 250, 230, 270), fill=(242, 199, 165), width=10)
            draw.line((322, 250, 282, 270), fill=(226, 181, 145), width=10)
        body += _svg_person(152, 210, "#8d67b2", hand="up" if greet else "left")
        body += _svg_person(360, 210, "#5da475", hand="up" if greet else "left")
    elif case_id == "people_three":
        for x, color in ((150, "#e05c55"), (256, "#4c85be"), (362, "#f1be45")):
            draw.ellipse((x - 20, 150, x + 20, 190), fill=(242, 199, 165), outline=INK, width=4)
            draw.rounded_rectangle((x - 38, 194, x + 38, 276), radius=14, fill=color, outline=INK, width=4)
            draw.line((x - 10, 276, x - 18, 340), fill=INK, width=8)
            draw.line((x + 10, 276, x + 18, 340), fill=INK, width=8)
            body += _svg_person(x, 190, color)
    elif case_id == "class_pair":
        draw.ellipse((144, 170, 184, 210), fill=(242, 199, 165), outline=INK, width=4)
        draw.ellipse((328, 170, 368, 210), fill=(226, 181, 145), outline=INK, width=4)
        draw.rounded_rectangle((126, 214, 202, 290), radius=14, fill=PALETTE["blue"], outline=INK, width=4)
        draw.rounded_rectangle((310, 214, 386, 290), radius=14, fill=PALETTE["purple"], outline=INK, width=4)
        draw.polygon([(218, 250), (294, 250), (294, 292), (218, 292)], fill=PALETTE["blue"], outline=INK)
        body += _svg_person(164, 210, "#4c85be", hand="left", seated=True)
        body += _svg_person(348, 210, "#8d67b2", hand="left", seated=True)
        body += _svg_object("book", 256, 270)
    elif case_id == "class_three":
        draw.rectangle((170, 120, 342, 190), fill=PALETTE["cream"], outline=INK, width=4)
        for x, color in ((170, "#e05c55"), (256, "#4c85be"), (342, "#5da475")):
            draw.ellipse((x - 18, 180, x + 18, 216), fill=(242, 199, 165), outline=INK, width=4)
            draw.rounded_rectangle((x - 32, 220, x + 32, 286), radius=12, fill=color, outline=INK, width=4)
            body += _svg_person(x, 216, color, seated=True)
    else:
        raise ValueError(case_id)
    return image, _svg_wrap(body)


def create_dataset(output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for case in CASES:
        image, svg = _draw_scene(case)
        png_path = output_dir / f"{case['id']}.png"
        svg_path = output_dir / f"{case['id']}.svg"
        image.save(png_path, format="PNG", optimize=True)
        svg_path.write_text(svg, encoding="utf-8")
        records.append(
            {
                **case,
                "png": png_path.name,
                "svg": svg_path.name,
                "png_sha256": hashlib.sha256(png_path.read_bytes()).hexdigest(),
                "svg_sha256": hashlib.sha256(svg_path.read_bytes()).hexdigest(),
                "source": "original_programmatic_svg_and_pillow_renderer",
                "rights": "project-authored; no external images, characters, or artist imitation",
            }
        )
    manifest = {
        "schema": "hanclassstudio.phase2c2_flat_cartoon_dataset.v1",
        "version": "1.0.0",
        "created_at": "deterministic_generation",
        "generator": "benchmarks/phase2c2/generate_flat_cartoon_dataset.py",
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "dimensions": [WIDTH, HEIGHT],
        "count": len(records),
        "records": records,
        "license": "original project-authored procedural artwork",
    }
    (output_dir / "metadata.jsonl").write_text(
        "".join(
            json.dumps({"file_name": item["png"], "text": f"flatcartoonstyle, {item['caption']}"}, ensure_ascii=False) + "\n"
            for item in records
        ),
        encoding="utf-8",
    )
    (output_dir / "dataset-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    manifest = create_dataset(args.output_dir)
    print(json.dumps({"count": manifest["count"], "output_dir": str(args.output_dir)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
