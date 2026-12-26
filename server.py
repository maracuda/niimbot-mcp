#!/usr/bin/env python3
"""Niimbot label-printer MCP server.

Philosophy: this server is a TOOLSET + GUIDE. It does not decide what to print.
The calling agent composes content (text / QR / image), optionally previews the
rendered bitmap, then prints. Paper geometry is persisted so the agent doesn't
re-supply it every session.

Tools
-----
  niimbot_guide           -> how to use this server + current effective config
  niimbot_get_config      -> current stored paper/printer config
  niimbot_set_paper       -> persist label size / orientation / density / address
  niimbot_scan            -> discover nearby printers
  niimbot_status          -> live battery / paper / version (connects)
  niimbot_preview_text    -> render text to PNG (no print)
  niimbot_preview_qr      -> render QR to PNG (no print)
  niimbot_preview_image   -> render an image file to PNG (no print)
  niimbot_print_text      -> render + print text
  niimbot_print_qr        -> render + print QR
  niimbot_print_image     -> render + print an image file

Run: `python server.py` (stdio) or `python server.py --http [--port 8001]`
(streamable HTTP at http://127.0.0.1:8001/mcp, for Open WebUI).
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import time

from mcp.server.mcpserver import MCPServer

from niimbot import catalogue
from niimbot import config as cfgmod
from niimbot import render
from niimbot.client import NiimbotPrinter, find_printer

mcp = MCPServer("niimbot")

OUT_DIR = pathlib.Path(os.environ.get("NIIMBOT_OUT_DIR", "~/.config/niimbot-mcp/out")).expanduser()


def _out_path(stem: str) -> pathlib.Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUT_DIR / f"{stem}-{int(time.time())}.png"


def _resolve_addr(address: str | None) -> str:
    cfg = cfgmod.load()
    addr = address or cfg.address
    if not addr:
        raise ValueError(
            "No printer address. Run niimbot_scan, then niimbot_set_paper(address=...)."
        )
    return addr


# ----------------------------------------------------------------------------
@mcp.tool()
def niimbot_guide() -> str:
    """Read this FIRST. Explains how to drive the printer and shows current config."""
    cfg = cfgmod.load()
    return f"""NIIMBOT label printer — how to use this toolset

You (the agent) compose the content; this server renders + prints it.

Typical flow:
  1. niimbot_get_config — check paper size, orientation, printer address.
  2. If wrong/empty: niimbot_scan, then niimbot_set_paper(...) to persist.
  3. Compose: pick text / QR / image. Optionally niimbot_preview_* to see the
     rendered PNG BEFORE printing (recommended for layout-sensitive labels).
  4. Print: niimbot_print_text / _qr / _image.

Geometry:
  - Head width is fixed ({cfg.head_px}px, 203 dpi). label_width_mm is ACROSS the
    head; label_height_mm is the feed length.
  - Orientation "horizontal": text reads along the label length (default).
    "vertical": text reads across the width. QR/images auto-fit either way.
  - Content is auto-scaled to the label. For text, you may pass font_size to
    override; leave it off to auto-fit.

Current stored config:
  printer:      {cfg.name or '(unset)'}  addr={cfg.address or '(unset)'}
  roll:         {cfg.roll_name or '(unknown)'}  auto_paper={cfg.auto_paper}
                (size comes from the roll's RFID chip on every print/status)
  label:        {cfg.label_width_mm} x {cfg.label_height_mm} mm
                -> {cfg.width_px} x {cfg.height_px} px
  orientation:  {cfg.orientation}
  density:      {cfg.density} (1-5)   label_type: {cfg.label_type}

Tips:
  - density 3 is a good default; raise to 4-5 for dark/dense output.
  - Multi-line text: pass '\\n' in the text.
  - QR: pass caption= to add a human-readable line under the code.
"""


@mcp.tool()
def niimbot_get_config() -> dict:
    """Return the current stored paper/printer configuration."""
    return cfgmod.load().to_dict()


@mcp.tool()
def niimbot_set_paper(
    label_width_mm: float | None = None,
    label_height_mm: float | None = None,
    orientation: str | None = None,
    density: int | None = None,
    label_type: int | None = None,
    address: str | None = None,
    name: str | None = None,
    head_px: int | None = None,
    auto_paper: bool | None = None,
) -> dict:
    """Persist paper/printer settings for future sessions. Only pass what changes.
    orientation is "horizontal" or "vertical"; density 1-5.
    Label size is normally taken from the loaded roll (auto_paper). Passing a
    size turns that off; auto_paper=True turns it back on."""
    cfg = cfgmod.load()
    if auto_paper is None and (label_width_mm is not None or label_height_mm is not None):
        auto_paper = False
    for k, v in dict(
        label_width_mm=label_width_mm, label_height_mm=label_height_mm,
        orientation=orientation, density=density, label_type=label_type,
        address=address, name=name, head_px=head_px, auto_paper=auto_paper,
    ).items():
        if v is not None:
            setattr(cfg, k, v)
    if cfg.orientation not in ("horizontal", "vertical"):
        raise ValueError("orientation must be 'horizontal' or 'vertical'")
    if not (1 <= cfg.density <= 5):
        raise ValueError("density must be 1..5")
    path = cfgmod.save(cfg)
    return {"saved": str(path), "config": cfg.to_dict()}


@mcp.tool()
async def niimbot_scan(timeout: float = 8.0) -> list[dict]:
    """Scan BLE for nearby Niimbot printers. Returns name + address candidates."""
    from bleak import BleakScanner
    devs = await BleakScanner.discover(timeout=timeout, return_adv=True)
    out = []
    for addr, (dev, adv) in devs.items():
        nm = dev.name or adv.local_name or ""
        low = nm.lower()
        likely = any(low.startswith(p) for p in
                     ("niimbot", "b1", "b18", "b21", "b3", "d11", "d110"))
        out.append({"name": nm or "(no name)", "address": addr,
                    "rssi": adv.rssi, "likely_niimbot": likely})
    out.sort(key=lambda d: (not d["likely_niimbot"], -(d["rssi"] or -999)))
    return out


@mcp.tool()
async def niimbot_status(address: str | None = None) -> dict:
    """Connect and read live battery / paper / firmware / serial, and the loaded
    label roll (its size is looked up and stored in the config)."""
    addr = _resolve_addr(address)
    async with _PRINT_LOCK:
        async with NiimbotPrinter(addr) as p:
            out = await p.status_summary()
            cfg = await _sync_roll(p)
    out["label"] = {"name": cfg.roll_name or None, "width_mm": cfg.label_width_mm,
                    "height_mm": cfg.label_height_mm, "auto_paper": cfg.auto_paper}
    return out


# ---- fit check (no printing) -----------------------------------------------
@mcp.tool()
def niimbot_check_fit(kind: str, text: str | None = None, data: str | None = None,
                      caption: str | None = None, image_path: str | None = None,
                      orientation: str | None = None,
                      font_size: int | None = None) -> dict:
    """Check whether content will print LEGIBLY at the current label size,
    WITHOUT printing. kind = "text" | "qr" | "image".
    Returns {fits, warnings[], details{}}. Call this before printing when you
    are unsure the content fits — warnings explain how to fix an overflow
    (shorten text, shrink QR payload, drop caption, rotate, or bigger label)."""
    cfg = cfgmod.load()
    return render.check_fit(kind, cfg, text=text, data=data, caption=caption,
                            image_path=image_path, orientation=orientation,
                            font_size=font_size)


# ---- previews (no printing) ------------------------------------------------
@mcp.tool()
def niimbot_preview_text(text: str, orientation: str | None = None,
                         font_size: int | None = None) -> dict:
    """Render text to a PNG WITHOUT printing. Returns the file path + px size."""
    cfg = cfgmod.load()
    img = render.render_text(text, cfg, orientation, font_size)
    path = _out_path("text")
    img.save(path)
    return {"png": str(path), "size_px": img.size, "orientation": orientation or cfg.orientation}


@mcp.tool()
def niimbot_preview_qr(data: str, orientation: str | None = None,
                       caption: str | None = None) -> dict:
    """Render a QR code to a PNG WITHOUT printing."""
    cfg = cfgmod.load()
    img = render.render_qr(data, cfg, orientation, caption=caption)
    path = _out_path("qr")
    img.save(path)
    return {"png": str(path), "size_px": img.size}


@mcp.tool()
def niimbot_preview_image(image_path: str, orientation: str | None = None,
                          fit: str = "contain", mode: str = "threshold",
                          threshold: int = 128) -> dict:
    """Render an image file to a label-sized PNG WITHOUT printing.
    mode: "threshold" (logos/line art) or "dither" (photos)."""
    cfg = cfgmod.load()
    img = render.render_image(image_path, cfg, orientation, fit=fit, mode=mode, threshold=threshold)
    path = _out_path("image")
    img.save(path)
    return {"png": str(path), "size_px": img.size}


# ---- printing --------------------------------------------------------------
# One BLE link at a time: two concurrent tool calls must not interleave packets.
_PRINT_LOCK = asyncio.Lock()


async def _sync_roll(p: NiimbotPrinter) -> cfgmod.PaperConfig:
    """Read the loaded roll's chip and take the label size from the catalogue."""
    rfid = await p.get_rfid()
    label = await asyncio.to_thread(catalogue.lookup, rfid["barcode"]) if rfid else None
    return cfgmod.apply_roll(rfid, label)


async def _print_flow(kind, fit_kwargs, render_fn, address, copies, force):
    """Connect -> sync roll size -> fit check -> render -> print, on one BLE link,
    so the bitmap always matches the roll that is actually loaded."""
    addr = _resolve_addr(address)
    async with _PRINT_LOCK:
        async with NiimbotPrinter(addr) as p:
            cfg = await _sync_roll(p)
            fit = render.check_fit(kind, cfg, **fit_kwargs)
            if not fit["fits"] and not force:
                return {"printed": False, "refused_fit": fit,
                        "hint": "Fix the warnings or re-call with force=True to print anyway."}
            img = render_fn(cfg)
            await p.print_image(img, density=cfg.density, quantity=copies,
                                label_type=cfg.label_type)
    return {"printed": True, "copies": copies, "size_px": img.size,
            "label": f"{cfg.label_width_mm:g}x{cfg.label_height_mm:g} mm"
                     + (f" ({cfg.roll_name})" if cfg.roll_name else ""),
            "fit": fit}


@mcp.tool()
async def niimbot_print_text(text: str, orientation: str | None = None,
                             font_size: int | None = None, copies: int = 1,
                             force: bool = False, address: str | None = None) -> dict:
    """Render text and print it. Long text is word-wrapped and auto-sized; use
    '\\n' for explicit lines. Refuses illegible content unless force=True."""
    return await _print_flow(
        "text", dict(text=text, orientation=orientation, font_size=font_size),
        lambda cfg: render.render_text(text, cfg, orientation, font_size),
        address, copies, force)


@mcp.tool()
async def niimbot_print_qr(data: str, orientation: str | None = None,
                           caption: str | None = None, copies: int = 1,
                           force: bool = False, address: str | None = None) -> dict:
    """Render a QR code and print it. Refuses unscannable content unless force=True."""
    return await _print_flow(
        "qr", dict(data=data, caption=caption, orientation=orientation),
        lambda cfg: render.render_qr(data, cfg, orientation, caption=caption),
        address, copies, force)


@mcp.tool()
async def niimbot_print_image(image_path: str, orientation: str | None = None,
                              fit: str = "contain", mode: str = "threshold",
                              threshold: int = 128, copies: int = 1,
                              force: bool = False, address: str | None = None) -> dict:
    """Render an image file and print it. Refuses too-small output unless force=True.
    mode: "threshold" (logos/line art) or "dither" (photos)."""
    return await _print_flow(
        "image", dict(image_path=image_path, orientation=orientation),
        lambda cfg: render.render_image(image_path, cfg, orientation, fit=fit,
                                        mode=mode, threshold=threshold),
        address, copies, force)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Niimbot MCP server")
    ap.add_argument("--http", action="store_true",
                    help="serve streamable HTTP at http://HOST:PORT/mcp instead of stdio")
    ap.add_argument("--host", default=os.environ.get("NIIMBOT_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("NIIMBOT_PORT", "8001")))
    args = ap.parse_args()
    if args.http:
        mcp.run("streamable-http", host=args.host, port=args.port)
    else:
        mcp.run()
