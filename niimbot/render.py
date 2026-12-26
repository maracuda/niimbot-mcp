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
    # Windows (Cyrillic included)
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arial.ttf",
    # macOS
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/SFNS.ttf",
    # Linux
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    for p in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    """Greedy word wrap of every paragraph to max_w px. Explicit '\\n' is kept;
    a single word wider than max_w stays on its own line (the fit loop shrinks it)."""
    out: list[str] = []
    for para in text.split("\n"):
        line = ""
        for word in para.split():
            cand = f"{line} {word}" if line else word
            if line and draw.textlength(cand, font=font) > max_w:
                out.append(line)
                line = word
            else:
                line = cand
        out.append(line)
    return "\n".join(out)


def normalize_text(text: str) -> str:
    """LLM tool calls often send a literal backslash-n instead of a line break."""
    return text.replace("\r\n", "\n").replace("\\n", "\n").strip()


def _fit_text(draw: ImageDraw.ImageDraw, text: str, uw: int, uh: int,
              font_size: int | None = None, align: str = "center"):
    """Largest font (step 2px, down to 8px) at which the word-wrapped text fits
    uw x uh. Returns (font, wrapped_text, size, fits)."""
    size = font_size or max(12, int(uh * 0.55))
    while True:
        font = _load_font(size)
        wrapped = _wrap(draw, text, font, uw)
        b = draw.multiline_textbbox((0, 0), wrapped, font=font, align=align)
        if (b[2] - b[0] <= uw and b[3] - b[1] <= uh) or size <= 8:
            return font, wrapped, size, (b[2] - b[0] <= uw and b[3] - b[1] <= uh)
        size -= 2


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


# Legibility floors (px). Below these, thermal output is unreliable.
MIN_FONT_PX = 14          # smaller than this rarely reads on a 203dpi thermal head
MIN_QR_MODULE_PX = 3      # each QR module needs >=3px to scan reliably
MIN_IMAGE_LONG_PX = 48    # an image scaled below this is too small to be useful


def _usable(cw: int, ch: int, cfg: PaperConfig) -> tuple[int, int]:
    """Canvas minus the safe margin on all sides — content must stay inside this
    to avoid printing off the label edge."""
    m = cfg.margin_px
    return max(1, cw - 2 * m), max(1, ch - 2 * m)


def check_fit(kind: str, cfg: PaperConfig, *, text: str | None = None,
              data: str | None = None, caption: str | None = None,
              image_path: str | None = None, orientation: str | None = None,
              font_size: int | None = None) -> dict:
    """Report whether content will print legibly at the current label size.

    Returns {"fits": bool, "warnings": [...], "details": {...}}. Never prints or
    raises for oversize content — it advises so the agent can shrink the content,
    change orientation, or pick a bigger label before committing to paper.
    """
    orientation = orientation or cfg.orientation
    cw, ch = _canvas_dims(cfg, orientation)
    warnings: list[str] = []
    details: dict = {"canvas_px": [cw, ch], "orientation": orientation}

    if kind == "text":
        assert text is not None
        text = normalize_text(text)
        uw, uh = _usable(cw, ch, cfg)
        details["usable_px"] = [uw, uh]
        probe = Image.new("L", (cw, ch), 255)
        draw = ImageDraw.Draw(probe)
        _, wrapped, size, ok = _fit_text(draw, text, uw, uh, font_size)
        fitted = size if ok else None
        details["fitted_font_px"] = fitted
        details["lines"] = wrapped.count("\n") + 1
        if fitted is None:
            warnings.append(
                f"Text does not fit at any size down to 8px on a {cw}x{ch}px label. "
                "Shorten it, split across lines, or use a bigger label.")
        elif fitted < MIN_FONT_PX:
            warnings.append(
                f"Text fits only at {fitted}px (< {MIN_FONT_PX}px legibility floor) — "
                "likely hard to read. Shorten it or use a bigger/rotated label.")

    elif kind == "qr":
        assert data is not None
        qr = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(data)
        qr.make(fit=True)
        modules = qr.modules_count + 2  # + border
        cap_reserve = int(ch * 0.11) + 4 if caption else 0
        box = int(min(cw, ch - cap_reserve) * 0.9)
        module_px = box / modules if modules else 0
        details.update(qr_version=qr.version, modules=modules,
                       qr_box_px=box, module_px=round(module_px, 2),
                       payload_len=len(data))
        if module_px < MIN_QR_MODULE_PX:
            warnings.append(
                f"QR would render at {module_px:.1f}px/module (< {MIN_QR_MODULE_PX}px) — "
                f"{modules} modules for {len(data)} chars won't scan at this size. "
                "Shorten the payload, drop the caption, or use a bigger label.")

    elif kind == "image":
        assert image_path is not None
        with Image.open(pathlib.Path(image_path).expanduser()) as im:
            iw, ih = im.size
        ratio = min(cw / iw, ch / ih)
        nw, nh = int(iw * ratio), int(ih * ratio)
        details.update(source_px=[iw, ih], scaled_px=[nw, nh])
        if max(nw, nh) < MIN_IMAGE_LONG_PX:
            warnings.append(
                f"Image scales to {nw}x{nh}px (long side < {MIN_IMAGE_LONG_PX}px) — "
                "too small to be useful. Use a bigger label or crop the source.")
    else:
        raise ValueError(f"unknown kind: {kind!r}")

    return {"fits": not warnings, "warnings": warnings, "details": details}


def render_text(text: str, cfg: PaperConfig, orientation: str | None = None,
                font_size: int | None = None, align: str = "center") -> Image.Image:
    orientation = orientation or cfg.orientation
    cw, ch = _canvas_dims(cfg, orientation)
    text = normalize_text(text)

    canvas = Image.new("L", (cw, ch), 255)
    draw = ImageDraw.Draw(canvas)
    uw, uh = _usable(cw, ch, cfg)

    # auto-size + word-wrap to fill the usable (margin-inset) area
    font, text, _, _ = _fit_text(draw, text, uw, uh, font_size, align)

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
    m = cfg.margin_px
    uw, uh = _usable(cw, ch, cfg)   # usable box, margin-inset
    qr = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("L")

    if caption:
        draw = ImageDraw.Draw(canvas)
        font = _load_font(max(10, int(uh * 0.13)))
        cbbox = draw.textbbox((0, 0), caption, font=font)
        cap_w, cap_h = cbbox[2] - cbbox[0], cbbox[3] - cbbox[1]
        # QR fills the usable box above the caption
        box = int(min(uw, uh - cap_h - 4) * scale)
        qr_img = qr_img.resize((box, box), Image.NEAREST)
        top = m + (uh - cap_h - 4 - box) // 2
        canvas.paste(qr_img, ((cw - box) // 2, max(m, top)))
        # caption sits inside the bottom margin, not on the edge
        draw.text(((cw - cap_w) / 2 - cbbox[0], ch - m - cap_h),
                  caption, fill=0, font=font)
    else:
        box = int(min(uw, uh) * scale)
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
