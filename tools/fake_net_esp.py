"""Эмулятор ESP по Wi-Fi (TCP): AUTH + кадры. python tools/fake_net_esp.py --host 127.0.0.1 --sec 8"""
import argparse, socket, struct, sys, time, threading
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from shahed import proto
ap = argparse.ArgumentParser(); ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=7700)
ap.add_argument("--sec", type=float, default=8); ap.add_argument("--token", default="-"); a = ap.parse_args()
s = socket.create_connection((a.host, a.port)); s.sendall(f"AUTH {a.token} fake\n".encode())
def rx():
    for line in s.makefile():
        print("cmd <-", line.strip())
threading.Thread(target=rx, daemon=True).start()
s.sendall(proto.build_frame(proto.HELLO, b'{"fw":"fake-net","name":"fake"}'))
t0 = time.monotonic(); seq = 0; rng = np.random.default_rng()
while seq * 512 / 16000 < a.sec:
    pcm = rng.normal(0, 500, 512).astype("<i2")
    s.sendall(proto.build_frame(proto.AUDIO, struct.pack("<I", seq) + pcm.tobytes()))
    if seq % 31 == 0:
        s.sendall(proto.build_frame(proto.STAT, b'{"up":1,"wifi":1,"rssi":-61,"ip":"127.0.0.1","srv":1,"net_drop":0,"gain_db":18,"hpf":40,"limit":1}'))
    seq += 1; time.sleep(max(0, t0 + seq * 512 / 16000 - time.monotonic()))
