#!/usr/bin/env python3
"""Find which characteristic the B1 actually answers on.

Subscribes to every notify-capable characteristic, then sends a GET_INFO
(device type) on each writable characteristic and reports what comes back.
"""
import asyncio
import sys

from bleak import BleakClient

from niimbot.packet import NiimbotPacket, RequestCode, InfoCode

ADDR = sys.argv[1] if len(sys.argv) > 1 else "3EFDBDD9-300E-9EF2-7D01-3CBC1354A746"

got: dict[str, list[str]] = {}


def mk_cb(uuid):
    def cb(_c, data: bytearray):
        got.setdefault(uuid, []).append(bytes(data).hex())
    return cb


async def main():
    async with BleakClient(ADDR, timeout=20.0) as client:
        notifies, writes = [], []
        for svc in client.services:
            for ch in svc.characteristics:
                if "notify" in ch.properties:
                    notifies.append(ch.uuid)
                if {"write", "write-without-response"} & set(ch.properties):
                    writes.append(ch)

        for u in notifies:
            try:
                await client.start_notify(u, mk_cb(u))
                print(f"subscribed notify {u}")
            except Exception as e:
                print(f"notify {u} failed: {e}")

        pkt = NiimbotPacket(RequestCode.GET_INFO, bytes((InfoCode.DEVICETYPE,)))
        for ch in writes:
            got.clear()
            wr = "write" in ch.properties
            print(f"\n--- writing GET_INFO to {ch.uuid} (response={wr}) ---")
            try:
                await client.write_gatt_char(ch.uuid, pkt.to_bytes(), response=wr)
            except Exception as e:
                print(f"  write failed: {e}")
                continue
            await asyncio.sleep(1.2)
            if got:
                for u, msgs in got.items():
                    print(f"  RESPONSE on {u}: {msgs}")
            else:
                print("  (no response)")


if __name__ == "__main__":
    asyncio.run(main())
