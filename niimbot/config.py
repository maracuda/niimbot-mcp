"""Persistent Niimbot MCP settings.

Stored at ~/.config/niimbot-mcp/config.json so paper geometry and the printer
address survive across sessions. The agent reads/writes this via MCP tools;
nothing here talks to the printer.
"""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib

CONFIG_DIR = pathlib.Path(
    os.environ.get("NIIMBOT_CONFIG_DIR", "~/.config/niimbot-mcp")
).expanduser()
CONFIG_PATH = CONFIG_DIR / "config.json"

DPI = 203  # all current Niimbot models


@dataclasses.dataclass
class PaperConfig:
    # Physical label, as loaded in the printer. width = across the head.
    label_width_mm: float = 50.0
    label_height_mm: float = 30.0
    # Printer
    address: str = ""              # BLE address / CoreBluetooth UUID
    name: str = ""                 # advertised name, e.g. B1-H930060419
    head_px: int = 384             # print-head width in px (B1 = 384)
    # Print defaults
    density: int = 3               # 1..5
    label_type: int = 1            # 1 = gap/with-gaps label
    orientation: str = "horizontal"  # "horizontal" | "vertical"
    safe_margin_mm: float = 3.0    # keep content this far from every edge
    # Label roll, from its RFID chip + the NIIMBOT catalogue (see apply_roll)
    auto_paper: bool = True        # take label size from the loaded roll
    roll_barcode: str = ""
    roll_name: str = ""

    # --- derived px geometry -------------------------------------------
    def mm_to_px(self, mm: float) -> int:
        return round(mm / 25.4 * DPI)

    @property
    def margin_px(self) -> int:
        return self.mm_to_px(self.safe_margin_mm)

    @property
    def width_px(self) -> int:
        """Pixels across the print head (clamped to head width)."""
        return min(self.mm_to_px(self.label_width_mm), self.head_px)

    @property
    def height_px(self) -> int:
        """Pixels along the feed direction (label length)."""
        return self.mm_to_px(self.label_height_mm)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def load() -> PaperConfig:
    if CONFIG_PATH.exists():
        raw = json.loads(CONFIG_PATH.read_text())
        fields = {f.name for f in dataclasses.fields(PaperConfig)}
        return PaperConfig(**{k: v for k, v in raw.items() if k in fields})
    return PaperConfig()


def save(cfg: PaperConfig) -> pathlib.Path:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg.to_dict(), indent=2))
    return CONFIG_PATH


def apply_roll(rfid: dict | None, label: dict | None) -> PaperConfig:
    """Store the loaded roll (RFID read + catalogue lookup) into the config.

    Label size changes only when auto_paper is on and the catalogue knew the
    barcode; otherwise the stored size stays (a roll without a chip prints with
    whatever niimbot_set_paper said)."""
    cfg = load()
    if not rfid:
        return cfg
    changed = rfid["barcode"] != cfg.roll_barcode
    cfg.roll_barcode = rfid["barcode"]
    if rfid.get("label_type"):
        changed |= cfg.label_type != rfid["label_type"]
        cfg.label_type = rfid["label_type"]
    if label:
        cfg.roll_name = label.get("name") or ""
        if cfg.auto_paper and label.get("width_mm") and label.get("height_mm"):
            changed |= (cfg.label_width_mm, cfg.label_height_mm) != (
                label["width_mm"], label["height_mm"])
            cfg.label_width_mm = label["width_mm"]
            cfg.label_height_mm = label["height_mm"]
    if changed:
        save(cfg)
    return cfg
