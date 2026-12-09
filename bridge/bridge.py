"""Мост USB -> сервер: читает ESP32-C6 с COM-порта и шлёт байты как есть по WebSocket.

Команды с сервера (ping, shift 13, ...) пишет обратно в порт.
В терминале показывает логи ESP и строку уровня раз в секунду.

    pip install pyserial websockets
    python bridge.py                     # порт найдёт сам
    python bridge.py --port COM5 --url wss://<server>:8449/ws/device
    python bridge.py --list              # показать порты
"""

import argparse
import binascii
import json
import os
import socket
import struct
import sys
import threading
import time

import serial
import serial.tools.list_ports
from websockets.sync.client import connect

DEFAULT_URL = os.environ.get("SHAHED_URL", "wss://localhost:8449/ws/device")  # или --url
KNOWN_VID = {0x303A: "Espressif USB", 0x1A86: "CH34x", 0x10C4: "CP210x", 0x0403: "FTDI"}


def find_port():
    ports = [p for p in serial.tools.list_ports.comports() if p.vid in KNOWN_VID]
    ports.sort(key=lambda p: p.vid != 0x303A)  # родной USB C6 в приоритете
    return ports[0].device if ports else None


class MiniParser:
    """Только чтобы показывать логи/статус в терминале; на сервер идут сырые байты."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        while True:
            i = self.buf.find(b"\xA5\x5A")
            if i < 0:
                del self.buf[:-1]
                return
            del self.buf[:i]
            if len(self.buf) < 5:
                return
            ln = struct.unpack_from("<H", self.buf, 3)[0]
            if ln > 4096:
                del self.buf[:1]
                continue
            if len(self.buf) < 7 + ln:
                return
            body = bytes(self.buf[2 : 5 + ln])
            if binascii.crc_hqx(body, 0xFFFF) == struct.unpack_from("<H", self.buf, 5 + ln)[0]:
                yield body[0], body[3:]
                del self.buf[: 7 + ln]
            else:
                del self.buf[:1]


def ts():
    return time.strftime("%H:%M:%S")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()

    if a.list:
        for p in serial.tools.list_ports.comports():
            print(f"{p.device:12} {p.vid and hex(p.vid)}:{p.pid and hex(p.pid)} {p.description}")
        return

    url = a.url + ("&" if "?" in a.url else "?") + "name=" + socket.gethostname()
    state = {"ws": None, "ser": None, "bytes": 0, "frames": 0}
    lock = threading.Lock()

    def ws_loop():
        while True:
            try:
                with connect(url, max_size=1 << 20, open_timeout=10) as ws:
                    print(f"{ts()} [bridge] сервер: подключено {a.url}")
                    state["ws"] = ws
                    ws.send(f"bridge {socket.gethostname()} port={state['ser'] and state['ser'].port}")
                    for msg in ws:
                        if isinstance(msg, str):
                            print(f"{ts()} [cmd] {msg.strip()}")
                            with lock:
                                if state["ser"]:
                                    state["ser"].write(msg.encode())
            except Exception as e:
                print(f"{ts()} [bridge] сервер: {e!r}, повтор через 3 с")
            state["ws"] = None
            time.sleep(3)

    threading.Thread(target=ws_loop, daemon=True).start()

    parser = MiniParser()
    last_print = 0
    while True:
        port = a.port or find_port()
        if not port:
            print(f"{ts()} [bridge] ESP не найдена (--list, --port COMx), жду…")
            time.sleep(3)
            continue
        try:
            s = serial.Serial(port, a.baud, timeout=0.05)
        except Exception as e:
            print(f"{ts()} [bridge] {port}: {e}")
            time.sleep(3)
            continue
        print(f"{ts()} [bridge] порт {port} открыт")
        with lock:
            state["ser"] = s
        s.write(b"hello\n")
        try:
            while True:
                data = s.read(4096)
                if not data:
                    continue
                state["bytes"] += len(data)
                ws = state["ws"]
                if ws:
                    try:
                        ws.send(data)
                    except Exception:
                        pass
                for typ, p in parser.feed(data):
                    state["frames"] += 1
                    if typ == 0x03:
                        print(f"{ts()} [esp] {p.decode('utf-8', 'replace')}")
                    elif typ == 0x04:
                        print(f"{ts()} [hello] {p.decode()}")
                    elif typ == 0x02 and time.time() - last_print > 5:
                        st = json.loads(p)
                        last_print = time.time()
                        g = st.get
                        print(f"{ts()} [stat] up={g('up')}s rms={g('rms_db')}dB peak={g('peak_db')}dB "
                              f"raw_peak={g('raw_peak')} clip={g('clipped')} lim={g('limited', '-')} "
                              f"gain={g('gain_db', g('shift'))} hpf={g('hpf', '-')} i2s_err={g('i2s_err')} "
                              f"heap={g('heap')} | USB {state['bytes'] / 1024:.0f}KB, "
                              f"сервер {'OK' if state['ws'] else 'нет'}")
        except serial.SerialException as e:
            print(f"{ts()} [bridge] порт потерян: {e}")
        except KeyboardInterrupt:
            sys.exit(0)
        finally:
            with lock:
                state["ser"] = None
            s.close()
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
