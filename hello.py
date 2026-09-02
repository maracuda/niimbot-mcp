#!/usr/bin/env python3
"""Render 'Hello, World!' and print it on the Niimbot B1."""
import asyncio
import sys

from PIL import Image, ImageDraw, ImageFont

from niimbot import NiimbotPrinter, find_printer

WIDTH = 384          # B1 print-head width in px (50mm @ 203dpi)
HEIGHT = 120         # label length in px (~15mm) -- adjust to your roll
TEXT = " ".join(sys.argv[2:]) if len(sys.argv) > 2 else "Hello, World!"
ADDR = sys.argv[1] if len(sys.argv) > 1 else None


def render(text: str) -> Image.Image:
    img = Image.new("L", (WIDTH, HEIGHT), 255)  # white
    draw = ImageDraw.Draw(img)
    font = None
    for path in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        try:
            font = ImageFont.truetype(path, 44)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((WIDTH - tw) / 2 - bbox[0], (HEIGHT - th) / 2 - bbox[1]),
              text, fill=0, font=font)
    return img


async def main():
    global ADDR
    if not ADDR:
        print("No address given; scanning ...")
        name, ADDR = await find_printer(timeout=8.0)
        if not ADDR:
            print("No Niimbot printer found.")
            return
        print(f"Found {name} @ {ADDR}")

    img = render(TEXT)
    img.save("hello.png")
    print(f"Rendered '{TEXT}' -> hello.png ({img.width}x{img.height})")

    print(f"Connecting to {ADDR} ...")
    async with NiimbotPrinter(ADDR) as p:
        info = await p.status_summary()
        print("Printer status:", info)
        print("Printing ...")
        await p.print_image(img, density=3, quantity=1)
        print("Done.")


if __name__ == "__main__":
    asyncio.run(main())
