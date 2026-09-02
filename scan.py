#!/usr/bin/env python3
"""Scan for nearby BLE devices and flag likely Niimbot printers."""
import asyncio
import re
from bleak import BleakScanner

# Niimbot model name prefixes commonly seen in BLE advertisements
NIIMBOT_HINTS = re.compile(r"(niimbot|b1|b18|b21|b3|d11|d110|d101|k3|z401)", re.I)


async def main(seconds: float = 8.0):
    print(f"Scanning BLE for {seconds:.0f}s ...\n")
    devices = await BleakScanner.discover(timeout=seconds, return_adv=True)

    rows = []
    for addr, (dev, adv) in devices.items():
        name = dev.name or adv.local_name or "(no name)"
        likely = bool(NIIMBOT_HINTS.search(name))
        rows.append((likely, name, addr, adv.rssi, list(adv.service_uuids or [])))

    # printers first, then by signal strength
    rows.sort(key=lambda r: (not r[0], -(r[3] or -999)))

    print(f"{'':2} {'NAME':<22} {'ADDRESS':<40} {'RSSI':>5}  SERVICES")
    print("-" * 100)
    for likely, name, addr, rssi, svcs in rows:
        mark = "🖨 " if likely else "   "
        svc = ", ".join(svcs) if svcs else "-"
        print(f"{mark}{name:<22} {addr:<40} {rssi!s:>5}  {svc}")

    printers = [r for r in rows if r[0]]
    print()
    if printers:
        print(f"Likely Niimbot printer(s): {len(printers)}")
        for _, name, addr, rssi, _ in printers:
            print(f"  -> {name}  addr={addr}  rssi={rssi}")
    else:
        print("No obvious Niimbot printer by name. Check the full list above "
              "(name may differ); pick the one that appears only when the printer is on.")


if __name__ == "__main__":
    asyncio.run(main())
