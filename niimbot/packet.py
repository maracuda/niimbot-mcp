"""Niimbot BLE protocol: packet framing + codec.

Frame layout:  55 55 | TYPE | LEN | DATA... | XOR_CHECKSUM | AA AA
checksum = TYPE ^ LEN ^ (each data byte)
"""
from __future__ import annotations

import enum


class RequestCode(enum.IntEnum):
    GET_INFO = 0x40
    GET_RFID = 0x1A
    HEARTBEAT = 0xDC
    SET_LABEL_TYPE = 0x23
    SET_LABEL_DENSITY = 0x21
    START_PRINT = 0x01
    END_PRINT = 0xF3
    START_PAGE_PRINT = 0x03
    END_PAGE_PRINT = 0xE3
    ALLOW_PRINT_CLEAR = 0x20
    SET_DIMENSION = 0x13
    SET_QUANTITY = 0x15
    GET_PRINT_STATUS = 0xA3
    IMAGE_ROW = 0x85  # bitmap row payload
    EMPTY_ROW = 0x84  # run of blank rows: pos(2) | repeats(1)


class InfoCode(enum.IntEnum):
    DENSITY = 1
    PRINTSPEED = 2
    LABELTYPE = 3
    LANGUAGETYPE = 6
    AUTOSHUTDOWNTIME = 7
    DEVICETYPE = 8
    SOFTVERSION = 9
    BATTERY = 10
    DEVICESERIAL = 11
    HARDVERSION = 12


class NiimbotPacket:
    __slots__ = ("type", "data")

    def __init__(self, type_: int, data: bytes):
        self.type = type_
        self.data = bytes(data)

    @classmethod
    def from_bytes(cls, pkt: bytes) -> "NiimbotPacket":
        assert pkt[:2] == b"\x55\x55", "bad prefix"
        assert pkt[-2:] == b"\xaa\xaa", "bad suffix"
        type_ = pkt[2]
        length = pkt[3]
        data = pkt[4 : 4 + length]
        checksum = type_ ^ length
        for b in data:
            checksum ^= b
        assert checksum == pkt[-3], "checksum mismatch"
        return cls(type_, data)

    def to_bytes(self) -> bytes:
        checksum = self.type ^ len(self.data)
        for b in self.data:
            checksum ^= b
        return bytes(
            (0x55, 0x55, self.type, len(self.data), *self.data, checksum, 0xAA, 0xAA)
        )

    def __repr__(self) -> str:
        return f"<NiimbotPacket type=0x{self.type:02x} data={self.data.hex()}>"
