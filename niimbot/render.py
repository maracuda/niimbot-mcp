"""Render content to a print-ready bitmap for a Niimbot label.

Orientation model
-----------------
The print head lays down rows that are `head_px` wide, fed along the label's
length. `label_width_mm` is the dimension ACROSS the head, so text reading
left-to-right across that width needs NO rotation.

  * "horizontal" (default): text reads left-to-right across the label width.
    Canvas is (width_px x length_px), no rotation.
  * "vertical": text reads along the label length (rotated 90°), useful for
    long thin labels. Canvas is (length_px x width_px) then rotated so head
    rows = width_px.

In both cases the bytes handed to the printer are `width_px` (== head-facing)
wide. Everything is 1-bit (black on white); the client inverts+packs.
"""
from __future__ import annotations

import io
import pathlib

import qrcode
from PIL import Image, ImageDraw, ImageFont

from .config import PaperConfig

_FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/SFNS.ttf",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    for p in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _orient(canvas: Image.Image, orientation: str) -> Image.Image:
    """Rotate so the head-facing dimension is width_px.
    horizontal = no rotation (width already across head);
    vertical  = rotate 90° (length becomes across head)."""
    if orientation == "vertical":
        return canvas.rotate(90, expand=True)
    return canvas


def _canvas_dims(cfg: PaperConfig, orientation: str) -> tuple[int, int]:
    """(canvas_w, canvas_h) BEFORE orientation rotation.
    horizontal: width across head, read L->R  -> (width_px, height_px)
    vertical:   length across head (rotated)  -> (height_px, width_px)"""
    if orientation == "vertical":
        return cfg.height_px, cfg.width_px
    return cfg.width_px, cfg.height_px


def render_text(text: str, cfg: PaperConfig, orientation: str | None = None,
                font_size: int | None = None, align: str = "center") -> Image.Image:
    orientation = orientation or cfg.orientation
    cw, ch = _canvas_dims(cfg, orientation)

    canvas = Image.new("L", (cw, ch), 255)
    draw = ImageDraw.Draw(canvas)

    # auto-size the font to fill ~80% of the reading dimension if not given
    size = font_size or max(12, int(ch * 0.55))
    font = _load_font(size)
    while size > 8:
        bbox = draw.multiline_textbbox((0, 0), text, font=font, align=align)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if tw <= cw * 0.95 and th <= ch * 0.95:
            break
        size -= 2
        font = _load_font(size)

    bbox = draw.multiline_textbbox((0, 0), text, font=font, align=align)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (cw - tw) / 2 - bbox[0]
    y = (ch - th) / 2 - bbox[1]
    draw.multiline_text((x, y), text, fill=0, font=font, align=align)
    return _orient(canvas, orientation)


def render_qr(data: str, cfg: PaperConfig, orientation: str | None = None,
              scale: float = 0.9, caption: str | None = None) -> Image.Image:
    orientation = orientation or cfg.orientation
    cw, ch = _canvas_dims(cfg, orientation)

    canvas = Image.new("L", (cw, ch), 255)
    qr = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("L")

    if caption:
        draw = ImageDraw.Draw(canvas)
        font = _load_font(max(10, int(ch * 0.11)))
        cbbox = draw.textbbox((0, 0), caption, font=font)
        cap_w, cap_h = cbbox[2] - cbbox[0], cbbox[3] - cbbox[1]
        # QR fits the space left above the caption
        box = int(min(cw, ch - cap_h - 4) * scale)
        qr_img = qr_img.resize((box, box), Image.NEAREST)
        top = (ch - cap_h - 4 - box) // 2
        canvas.paste(qr_img, ((cw - box) // 2, max(0, top)))
        draw.text(((cw - cap_w) / 2 - cbbox[0], ch - cap_h - 2),
                  caption, fill=0, font=font)
    else:
        box = int(min(cw, ch) * scale)
        qr_img = qr_img.resize((box, box), Image.NEAREST)
        canvas.paste(qr_img, ((cw - box) // 2, (ch - box) // 2))
    return _orient(canvas, orientation)


def render_image(src: str | bytes | Image.Image, cfg: PaperConfig,
                 orientation: str | None = None, fit: str = "contain",
                 mode: str = "threshold", threshold: int = 128) -> Image.Image:
    """Render an image to a label bitmap.

    mode: "threshold" (default) -> hard black/white at `threshold`, best for
          logos/line art; "dither" -> Floyd-Steinberg, best for photos.
    Transparent PNGs are flattened onto white first.
    """
    orientation = orientation or cfg.orientation
    cw, ch = _canvas_dims(cfg, orientation)

    if isinstance(src, Image.Image):
        img = src
    elif isinstance(src, (bytes, bytearray)):
        img = Image.open(io.BytesIO(src))
    else:
        img = Image.open(pathlib.Path(src).expanduser())

    # Flatten any alpha/palette transparency onto a white background.
    if img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    ):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, rgba)
    img = img.convert("L")

    canvas = Image.new("L", (cw, ch), 255)
    iw, ih = img.size
    if fit == "stretch":
        img = img.resize((cw, ch))
        canvas.paste(img, (0, 0))
    else:  # contain
        ratio = min(cw / iw, ch / ih)
        nw, nh = max(1, int(iw * ratio)), max(1, int(ih * ratio))
        img = img.resize((nw, nh))
        canvas.paste(img, ((cw - nw) // 2, (ch - nh) // 2))

    if mode == "dither":
        canvas = canvas.convert("1")           # Floyd-Steinberg
    else:  # threshold
        canvas = canvas.point(lambda p: 0 if p < threshold else 255, mode="L")
    return _orient(canvas.convert("L"), orientation)
