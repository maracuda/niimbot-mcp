#!/usr/bin/env python3
"""Connect to a Niimbot printer and dump its GATT services/characteristics."""
import asyncio
import sys
from bleak import BleakClient

ADDR = sys.argv[1] if len(sys.argv) > 1 else "3EFDBDD9-300E-9EF2-7D01-3CBC1354A746"


async def main():
    print(f"Connecting to {ADDR} ...")
    async with BleakClient(ADDR, timeout=20.0) as client:
        print(f"Connected: {client.is_connected}\n")
        for svc in client.services:
            print(f"[service] {svc.uuid}  {svc.description}")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                print(f"    [char] {ch.uuid}  ({props})")
        print("\nLooking for the write + notify pair (Nordic UART = 6e40000{2,3}-...):")
        for svc in client.services:
            for ch in svc.characteristics:
                if {"write", "write-without-response"} & set(ch.properties):
                    print(f"  WRITE  -> {ch.uuid}  ({','.join(ch.properties)})")
                if "notify" in ch.properties:
                    print(f"  NOTIFY -> {ch.uuid}  ({','.join(ch.properties)})")


if __name__ == "__main__":
    asyncio.run(main())
