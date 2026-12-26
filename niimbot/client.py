"""Async BLE client for Niimbot label printers (tested on B1).

The B1 exposes the ISSC/Microchip transparent-UART service:
    WRITE  characteristic  49535343-8841-43f4-a8d4-ecbe34729bb3
    NOTIFY characteristic  49535343-1e4d-4bd9-ba61-23c647249616

Frames are the standard Niimbot 55 55 ... AA AA packets (see packet.py).
Responses are read from the notify characteristic and matched by type code.
"""
from __future__ import annotations

import asyncio
import math
import struct

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageOps

from .packet import InfoCode, NiimbotPacket, RequestCode

# The B1 accepts writes on several chars but ALWAYS replies on bef8d6c9-...,
# which is also writable, so we use it as a single read/write pipe. (Confirmed
# by diag.py: writes to the ISSC 49535343 chars only echoed back on bef8d6c9.)
WRITE_UUID = "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"
NOTIFY_UUID = "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"

# Model print-head widths in pixels (203 dpi). B1 = 50mm head = 384 px.
MODEL_WIDTH_PX = {"b1": 384, "b21": 384, "b18": 384, "d11": 96, "d110": 96, "d101": 192}


class NiimbotPrinter:
    def __init__(self, address: str):
        self.address = address
        self._client: BleakClient | None = None
        self._buf = bytearray()
        self._packets: list[NiimbotPacket] = []
        self._evt = asyncio.Event()

    # ---- connection -------------------------------------------------------
    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        await self.disconnect()

    async def connect(self, attempts: int = 3):
        """Connect with retry + a liveness check. The B1 occasionally accepts a
        BLE connection but the link is dead (writes are silently dropped, nothing
        prints). We verify with a heartbeat and retry so a transient drop doesn't
        look like a successful no-op print."""
        last_err = None
        for i in range(attempts):
            try:
                self._client = BleakClient(self.address, timeout=20.0)
                await self._client.connect()
                await self._client.start_notify(NOTIFY_UUID, self._on_notify)
                # liveness: the printer must answer a heartbeat, else the link
                # is a zombie — tear down and retry.
                hb = await self.heartbeat()
                if hb is not None:
                    return
                last_err = RuntimeError("connected but no heartbeat response")
            except Exception as e:
                last_err = e
            # failed — clean up before retrying
            try:
                if self._client:
                    await self._client.disconnect()
            except Exception:
                pass
            self._client = None
            if i < attempts - 1:
                await asyncio.sleep(1.0 * (i + 1))  # linear backoff
        raise RuntimeError(f"failed to connect to {self.address} after "
                           f"{attempts} attempts: {last_err}")

    async def disconnect(self):
        if self._client and self._client.is_connected:
            try:
                await self._client.stop_notify(NOTIFY_UUID)
            except Exception:
                pass
            await self._client.disconnect()

    # ---- transport --------------------------------------------------------
    def _on_notify(self, _char, data: bytearray):
        self._buf.extend(data)
        while len(self._buf) > 6:
            if self._buf[:2] != b"\x55\x55":
                del self._buf[0]
                continue
            length = self._buf[3]
            total = length + 7
            if len(self._buf) < total:
                break
            try:
                pkt = NiimbotPacket.from_bytes(bytes(self._buf[:total]))
                self._packets.append(pkt)
                self._evt.set()
            except AssertionError:
                pass
            del self._buf[:total]

    async def _send(self, pkt: NiimbotPacket):
        # write-WITH-response for BLE flow control. response=False drops packets
        # under backpressure on the B1: ~half lost -> page clips mid-way (~120px),
        # all lost -> nothing feeds. With-response waits for each ACK, no drops.
        await self._client.write_gatt_char(WRITE_UUID, pkt.to_bytes(), response=True)

    async def _transceive(self, reqcode: int, data: bytes, resp_offset: int = 1,
                          timeout: float = 3.0) -> NiimbotPacket | None:
        want = resp_offset + reqcode
        self._packets.clear()
        await self._send(NiimbotPacket(reqcode, data))
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            self._evt.clear()
            try:
                await asyncio.wait_for(self._evt.wait(), timeout=0.3)
            except asyncio.TimeoutError:
                pass
            for pkt in self._packets:
                if pkt.type == want:
                    return pkt
        return None

    # ---- info / status ----------------------------------------------------
    async def get_info(self, key: InfoCode):
        pkt = await self._transceive(RequestCode.GET_INFO, bytes((key,)), key)
        if not pkt:
            return None
        if key == InfoCode.DEVICESERIAL:
            return pkt.data.hex()
        if key in (InfoCode.SOFTVERSION, InfoCode.HARDVERSION):
            return int.from_bytes(pkt.data, "big") / 100
        return int.from_bytes(pkt.data, "big")

    async def heartbeat(self):
        pkt = await self._transceive(RequestCode.HEARTBEAT, b"\x01")
        if not pkt:
            return None
        d = pkt.data
        out = {"raw_len": len(d)}
        if len(d) >= 13:
            out.update(closing=d[9], power=d[10], paper=d[11], rfid=d[12])
        return out

    async def get_rfid(self) -> dict | None:
        """Label-roll chip: uuid | len+barcode | len+serial | total(2) | used(2) | type(1).
        None when no roll / no chip (the printer answers a single 0x00 byte)."""
        pkt = await self._transceive(RequestCode.GET_RFID, b"\x01")
        if not pkt or len(pkt.data) < 2 or pkt.data[0] == 0:
            return None
        d, i = pkt.data, 8
        try:
            n = d[i]; barcode = d[i + 1:i + 1 + n].decode("ascii", "replace"); i += 1 + n
            n = d[i]; serial = d[i + 1:i + 1 + n].decode("ascii", "replace"); i += 1 + n
            total, used, kind = struct.unpack(">HHB", d[i:i + 5])
        except (IndexError, struct.error):
            return None
        return {"uuid": d[:8].hex(), "barcode": barcode, "serial": serial,
                "total": total, "used": used, "label_type": kind}

    async def status_summary(self):
        return {
            "device_type": await self.get_info(InfoCode.DEVICETYPE),
            "battery": await self.get_info(InfoCode.BATTERY),
            "soft_version": await self.get_info(InfoCode.SOFTVERSION),
            "hard_version": await self.get_info(InfoCode.HARDVERSION),
            "serial": await self.get_info(InfoCode.DEVICESERIAL),
            "heartbeat": await self.heartbeat(),
            "rfid": await self.get_rfid(),
        }

    # ---- print flow -------------------------------------------------------
    async def _set_label_density(self, n: int):
        await self._transceive(RequestCode.SET_LABEL_DENSITY, bytes((n,)), 16)

    async def _set_label_type(self, n: int):
        await self._transceive(RequestCode.SET_LABEL_TYPE, bytes((n,)), 16)

    async def _start_print(self, total_pages: int = 1):
        # B1: PrintStart with a 2-byte page count (bare 1-byte start prints blank).
        await self._transceive(RequestCode.START_PRINT, struct.pack(">H", total_pages))

    async def _end_print(self):
        return await self._transceive(RequestCode.END_PRINT, b"\x01")

    async def _start_page(self):
        await self._transceive(RequestCode.START_PAGE_PRINT, b"\x01")

    async def _end_page(self):
        await self._transceive(RequestCode.END_PAGE_PRINT, b"\x01")

    async def _set_page_size(self, rows: int, cols: int, copies: int = 1):
        # B1 wants the 6-byte form (rows=height, cols=width, copies); the 4-byte
        # form prints blank or many copies on this model (documented quirk).
        await self._transceive(
            RequestCode.SET_DIMENSION,
            struct.pack(">HHH", rows, cols, copies),
        )

    async def _get_print_status(self):
        pkt = await self._transceive(RequestCode.GET_PRINT_STATUS, b"\x01", 16)
        if not pkt or len(pkt.data) < 4:
            return None
        page, p1, p2 = struct.unpack(">HBB", pkt.data[:4])
        return {"page": page, "progress1": p1, "progress2": p2}

    @staticmethod
    def _count_pixels(row: bytes, head_px: int) -> bytes:
        """3-byte black-pixel-count section, ported from niimbluelib but with
        MSB-first bit test to match our MSB-first row packing.

        chunk_size = head_px/8/3 bytes; 'split' mode gives one count byte per
        chunk when the row fits in 3 chunks (it does at 384px: 3*16B = 48B).
        """
        chunk = head_px // 8 // 3
        parts = [0, 0, 0]
        total = 0
        split = len(row) <= chunk * 3
        for byte_n, value in enumerate(row):
            chunk_idx = byte_n // chunk if chunk else 0
            for bit_n in range(8):
                if value & (0x80 >> bit_n):        # MSB-first (matches row data)
                    total += 1
                    if split and chunk_idx <= 2:
                        parts[chunk_idx] = min(parts[chunk_idx] + 1, 255)
        if split:
            return bytes(parts)
        return bytes((0, (total >> 8) & 0xFF, total & 0xFF))

    def _encode_image(self, image: Image.Image, head_px: int):
        """Yield bitmap packets, run-length compressed like niimbluelib:
        a run of blank rows -> one EMPTY_ROW packet  pos(2) | repeats(1);
        a run of identical rows -> one IMAGE_ROW packet
            pos(2) | pixel_counts(3) | repeats(1) | row_data.
        Every packet is a BLE write-with-response, so fewer packets = faster print.
        Row bytes are MSB-first (proven correct by the hello-world print)."""
        img = ImageOps.invert(image.convert("L")).convert("1")
        w = img.width
        nbytes = math.ceil(w / 8)
        rows = []
        for y in range(img.height):
            bits = "".join(
                "0" if img.getpixel((x, y)) == 0 else "1" for x in range(w)
            )
            rows.append(int(bits, 2).to_bytes(nbytes, "big"))   # MSB-first
        y = 0
        while y < len(rows):
            row, run = rows[y], 1
            while y + run < len(rows) and rows[y + run] == row and run < 255:
                run += 1
            if not any(row):
                yield NiimbotPacket(RequestCode.EMPTY_ROW, struct.pack(">HB", y, run))
            else:
                counts = self._count_pixels(row, head_px)
                header = struct.pack(">H", y) + counts + struct.pack(">B", run)
                yield NiimbotPacket(RequestCode.IMAGE_ROW, header + row)
            y += run

    async def print_image(self, image: Image.Image, density: int = 3,
                          quantity: int = 1, label_type: int = 1):
        """Print a PIL image. width must be <= the model's head width."""
        head_px = image.width
        await self._set_label_density(density)
        await self._set_label_type(label_type)
        await self._start_print(total_pages=quantity)
        await self._start_page()
        await self._set_page_size(image.height, image.width, quantity)
        for pkt in self._encode_image(image, head_px):
            await self._send(pkt)
            await asyncio.sleep(0.002)
        await self._end_page()
        await asyncio.sleep(0.3)
        for _ in range(30):
            st = await self._get_print_status()
            if st and st.get("page", 0) >= quantity:
                break
            await asyncio.sleep(0.2)
        await self._end_print()


async def find_printer(name_prefix: str = "", timeout: float = 8.0):
    """Return (name, address) of the first Niimbot-looking device."""
    devs = await BleakScanner.discover(timeout=timeout, return_adv=True)
    for addr, (dev, adv) in devs.items():
        nm = dev.name or adv.local_name or ""
        if name_prefix and not nm.startswith(name_prefix):
            continue
        low = nm.lower()
        if any(low.startswith(p) for p in ("niimbot", "b1", "b18", "b21", "d11", "d110")):
            return nm, addr
    return None, None
