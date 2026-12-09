"""Кадровый протокол ESP <-> хост (см. docs/protocol.md)."""

import binascii
import struct

MAGIC = b"\xA5\x5A"
AUDIO, STAT, LOG, HELLO = 0x01, 0x02, 0x03, 0x04
MAX_LEN = 4096


def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) — как в прошивке."""
    return binascii.crc_hqx(data, crc)


class FrameParser:
    """Кормим сырыми байтами, получаем кадры. Мусор между кадрами (загрузчик,
    паника) отдаётся как текст — его полезно видеть."""

    def __init__(self):
        self.buf = bytearray()
        self.bad_crc = 0
        self.frames = 0

    def feed(self, data: bytes):
        """-> список (type, payload); type=None — кусок сырого текста."""
        self.buf += data
        out = []
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                keep = 1 if self.buf.endswith(MAGIC[:1]) else 0
                junk = self.buf[: len(self.buf) - keep]
                if junk:
                    out.append((None, bytes(junk)))
                del self.buf[: len(self.buf) - keep]
                return out
            if i:
                out.append((None, bytes(self.buf[:i])))
                del self.buf[:i]
            if len(self.buf) < 5:
                return out
            typ, ln = self.buf[2], struct.unpack_from("<H", self.buf, 3)[0]
            if ln > MAX_LEN:
                del self.buf[:1]
                continue
            if len(self.buf) < 7 + ln:
                return out
            body = bytes(self.buf[2 : 5 + ln])
            (crc,) = struct.unpack_from("<H", self.buf, 5 + ln)
            if crc16(body) != crc:
                self.bad_crc += 1
                del self.buf[:1]
                continue
            out.append((typ, body[3:]))
            self.frames += 1
            del self.buf[: 7 + ln]


def build_frame(typ: int, payload: bytes) -> bytes:
    body = bytes([typ]) + struct.pack("<H", len(payload)) + payload
    return MAGIC + body + struct.pack("<H", crc16(body))
