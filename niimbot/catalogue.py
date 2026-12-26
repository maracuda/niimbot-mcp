"""Label size from the roll's barcode via NIIMBOT's cloud catalogue.

The roll's RFID chip carries only a product barcode (plus serial and counters),
not the label size. The official app looks the barcode up in NIIMBOT's
catalogue; so do we. Only the barcode is sent. Results are cached on disk, so
each roll type is looked up once. Endpoint found by hass-niimbot (MIT).

NIIMBOT_LABEL_LOOKUP=false turns the network lookup off (cache still used).
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.request

from .config import CONFIG_DIR

log = logging.getLogger("niimbot")

URL = "https://print.niimbot.com/api/template/getCloudTemplateByOneCode"
CACHE_PATH = CONFIG_DIR / "labels.json"
ENABLED = os.environ.get("NIIMBOT_LABEL_LOOKUP", "true").strip().lower() not in {
    "0", "false", "no", "off"}
_BARCODE = re.compile(r"[A-Za-z0-9]{4,32}")
_NAME_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*[*xх×]\s*(\d+(?:\.\d+)?)")


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def _fetch(barcode: str) -> dict | None:
    req = urllib.request.Request(
        URL, json.dumps({"oneCode": barcode}).encode(),
        {"Content-Type": "application/json",
         "niimbot-user-agent": "AppVersionName/6.6.5 Client/niimbot-mcp"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        return json.loads(resp.read(1_000_000)).get("data")


def parse(data: dict) -> dict | None:
    """{name, width_mm (across the head), height_mm (feed length)} or None.

    The catalogue's width/height do not say which side runs across the head,
    but the product name does: "T50*30-220White" = 50 across x 30 along."""
    names = {n.get("languageCode"): n.get("name")
             for n in (data.get("names") or []) + (data.get("labelNames") or [])}
    name = str(names.get("en") or names.get("zh-cn") or data.get("name") or "")[:64]
    m = _NAME_SIZE.search(name)
    if m:
        across, along = float(m.group(1)), float(m.group(2))
    else:
        try:
            a, b = float(data["width"]), float(data["height"])
        except (KeyError, TypeError, ValueError):
            return None
        # B1-class heads are 48-50 mm: the side that fits runs across.
        across, along = (max(a, b), min(a, b)) if max(a, b) <= 50 else (min(a, b), max(a, b))
    return {"name": name or None, "width_mm": across, "height_mm": along}


def lookup(barcode: str | None) -> dict | None:
    """Label info for a roll barcode, or None when unknown. Never raises."""
    if not barcode or not _BARCODE.fullmatch(barcode):
        return None
    cache = _load_cache()
    if barcode in cache:
        return cache[barcode]
    if not ENABLED:
        return None
    try:
        data = _fetch(barcode)
    except Exception as e:  # network trouble: print with the stored size, retry next time
        log.warning("label lookup failed: %s", type(e).__name__)
        return None
    info = parse(data) if data else None
    cache[barcode] = info
    _save_cache(cache)
    return info
