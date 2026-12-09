"""Эмулятор моста: генерирует синтетику через тот же протокол и шлёт на /ws/device.
Проверка цепочки без железа:  python tools/fake_bridge.py --url ws://127.0.0.1:8098/ws/device --sec 60"""
import argparse, asyncio, struct, sys, time
from pathlib import Path
import numpy as np
import aiohttp
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from shahed import proto

async def main(a):
    rng = np.random.default_rng(0)
    async with aiohttp.ClientSession() as s, s.ws_connect(a.url + "?name=fake") as ws:
        async def rx():
            async for m in ws:
                print("cmd <-", m.data.strip())
        asyncio.create_task(rx())
        await ws.send_bytes(b"ROM boot junk\r\n" + proto.build_frame(proto.HELLO, b'{"fw":"fake","sr":16000}'))
        seq, t, ph, t0 = 0, 0.0, 0.0, time.monotonic()
        while t < a.sec:
            n = 512; k = np.arange(n) / 16000
            amp = np.clip(1 - abs(t - a.sec / 2) / (a.sec / 3), 0, 1)
            f0 = 190 + 5 * np.sin(t)
            p = ph + 2 * np.pi * f0 * k
            sig = sum(np.sin(h * p) / h for h in range(1, 8)) * 0.08 * amp + rng.normal(0, .003, n)
            ph = (p[-1] + 2 * np.pi * f0 / 16000) % (2 * np.pi)
            pcm = np.clip(sig * 32767, -32768, 32767).astype("<i2")
            await ws.send_bytes(proto.build_frame(proto.AUDIO, struct.pack("<I", seq) + pcm.tobytes()))
            if seq % 31 == 0:
                await ws.send_bytes(proto.build_frame(proto.STAT, b'{"up":%d,"rms_db":-40,"peak_db":-20,"clipped":0,"raw_peak":1,"shift":14,"stream":1,"heap":300000}' % int(t)))
            seq += 1; t += n / 16000
            await asyncio.sleep(max(0, t0 + t - time.monotonic()))

ap = argparse.ArgumentParser(); ap.add_argument("--url", default="ws://127.0.0.1:8098/ws/device"); ap.add_argument("--sec", type=float, default=30)
asyncio.run(main(ap.parse_args()))
