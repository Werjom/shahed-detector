"""Запуск: python -m shahed [--serial PORT] [--demo] [--port 8098] [--data DIR]"""

import argparse
import asyncio
import logging
import struct
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import web

from . import dsp, proto
from .hub import Hub
from .matchweb import add_match_routes
from .web import make_app

log = logging.getLogger("main")


async def device_server(hub: Hub, port: int):
    """ESP по Wi-Fi: TCP, первая строка "AUTH <token> <name>", дальше кадры; команды — строки обратно."""

    async def handle(reader, writer):
        peer = writer.get_extra_info("peername")[0]
        try:
            line = (await asyncio.wait_for(reader.readline(), 10)).decode(errors="replace").split()
            if len(line) < 2 or line[0] != "AUTH":
                raise ValueError(f"плохое приветствие {line!r}")
            if hub.device_token and line[1] != hub.device_token:
                raise ValueError("неверный ключ")
        except Exception as e:
            hub.add_log("server", f"устройство {peer} отклонено: {e}")
            writer.close()
            return
        src = f"net:{line[2] if len(line) > 2 else 'esp'}@{peer}"
        hub.attach(src, writer.write)
        try:
            while True:
                data = await asyncio.wait_for(reader.read(16384), 10)  # тишина 10 с = связь умерла
                if not data:
                    break
                hub.feed(data, src)
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            hub.detach(src)
            writer.close()

    srv = await asyncio.start_server(handle, "0.0.0.0", port)
    log.info("приём ESP по Wi-Fi: TCP %d", port)
    return srv


def serial_source(hub: Hub, loop, port: str, baud: int):
    """Локальный режим: ESP воткнута прямо в эту машину."""
    import serial  # pyserial

    name = f"serial:{port}"
    while True:
        try:
            s = serial.Serial(port, baud, timeout=0.05)
        except Exception as e:
            log.warning("не открыть %s: %s", port, e)
            time.sleep(2)
            continue
        loop.call_soon_threadsafe(hub.attach, name, lambda b: s.write(b))
        try:
            while True:
                data = s.read(4096)
                if data:
                    loop.call_soon_threadsafe(hub.feed, data, name)
        except Exception as e:
            log.warning("%s: %s", port, e)
        finally:
            loop.call_soon_threadsafe(hub.detach, name)
            s.close()
            time.sleep(1)


async def demo_source(hub: Hub):
    """Синтетика через тот же протокол: фон + иногда «мотор» с гармониками."""
    hub.attach("demo", lambda b: hub.add_log("demo", "cmd " + b.decode().strip()))
    hub.feed(proto.build_frame(proto.HELLO, b'{"fw":"demo","chip":"none","sr":16000,"block":512}'))
    rng = np.random.default_rng()
    seq, t, phase = 0, 0.0, 0.0
    start = time.monotonic()
    while True:
        n = 512
        cyc = t % 40  # каждые 40 с: 15 с «мотора», нарастающего и затухающего
        amp = max(0.0, np.sin(np.pi * (cyc - 10) / 15)) if 10 <= cyc < 25 else 0.0
        f0 = 180 + 6 * np.sin(t / 3)
        k = np.arange(n) / dsp.SR
        ph = phase + 2 * np.pi * f0 * k
        sig = sum(np.sin(h * ph) / h for h in range(1, 8)) * 0.05 * amp
        noise = rng.normal(0, 0.003, n)
        pcm = np.clip((sig + noise) * 32767, -32768, 32767).astype("<i2")
        phase = (ph[-1] + 2 * np.pi * f0 / dsp.SR) % (2 * np.pi)
        hub.feed(proto.build_frame(proto.AUDIO, struct.pack("<I", seq) + pcm.tobytes()))
        seq += 1
        t += n / dsp.SR
        if seq % 31 == 0:
            hub.feed(proto.build_frame(proto.STAT, b'{"up":%d,"shift":14,"stream":1}' % int(t)))
        await asyncio.sleep(max(0, start + t - time.monotonic()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8098)
    ap.add_argument("--match-port", type=int, default=8099, help="сайт «Сравнение» (0 = выкл)")
    ap.add_argument("--data", default="./data")
    ap.add_argument("--bulk", default=None, help="каталог на HDD для архива/обзора/событий (с файлом .shahed-bulk)")
    ap.add_argument("--fw", default=None, help="каталог с .bin прошивки для скачивания из UI")
    ap.add_argument("--device-port", type=int, default=7700, help="TCP для ESP по Wi-Fi (0 = выкл)")
    ap.add_argument("--dl", default=None, help="каталог с файлами для ноутбука (bridge.py)")
    ap.add_argument("--serial", help="COM5 / /dev/ttyACM0 — читать ESP напрямую")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--demo", action="store_true", help="синтетический источник без железа")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    data = Path(a.data)
    data.mkdir(parents=True, exist_ok=True)
    hub = Hub(data, Path(a.bulk) if a.bulk else None)
    app = make_app(hub, Path(a.fw).resolve() if a.fw else None, Path(a.dl).resolve() if a.dl else None)
    add_match_routes(app, hub)  # один сайт: Сейчас / События / Архив / Отладка

    async def on_start(_):
        loop = asyncio.get_running_loop()
        if a.serial:
            threading.Thread(target=serial_source, args=(hub, loop, a.serial, a.baud), daemon=True).start()
        app["hk"] = asyncio.create_task(housekeeping())
        app["alerts"] = asyncio.create_task(hub.alerts.run())

        async def sysmon():
            while True:
                try:
                    hub.sysmon.sample()
                except Exception:
                    log.exception("sysmon")
                await asyncio.sleep(2)
        app["sysmon"] = asyncio.create_task(sysmon())

        async def rules_tick():
            while True:
                try:
                    hub.rules.tick()
                except Exception:
                    log.exception("сценарии")
                await asyncio.sleep(1)
        app["rules"] = asyncio.create_task(rules_tick())
        if a.device_port:
            app["dev"] = await device_server(hub, a.device_port)
        if a.demo:
            app["demo"] = asyncio.create_task(demo_source(hub))

    async def housekeeping():
        while True:
            try:
                hub.archive.flush()
                hub.archive.cleanup()
                hub.events.cleanup()
                await asyncio.get_running_loop().run_in_executor(None, hub.save_evlog)
                n = await asyncio.get_running_loop().run_in_executor(None, hub.archive.compress_old)
                if n:
                    log.info("архив: сжато кусков %d", n)
            except Exception:
                log.exception("чистка архива")
            await asyncio.sleep(300)

    async def on_stop(_):
        hub.recorder.stop()
        hub.archive.close()
        hub.stats.flush()
        hub.save_evlog()

    app.on_startup.append(on_start)
    app.on_shutdown.append(on_stop)

    async def serve():
        runners = []
        rn = web.AppRunner(app)
        await rn.setup()
        runners.append(rn)
        for port in (a.port, a.match_port):  # оба порта — один и тот же сайт (старые ссылки работают)
            if port:
                await web.TCPSite(rn, a.host, port).start()
                print(f"http://{a.host}:{port}/")
        try:
            await asyncio.Event().wait()
        finally:
            for rn in runners:
                await rn.cleanup()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
