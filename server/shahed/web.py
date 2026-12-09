"""HTTP/WebSocket: UI, API для отладки, приём потока от моста/устройства."""

import asyncio
import functools
import json
import logging
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import dsp
from .hub import LABELS, Hub, UiClient

log = logging.getLogger("web")
STATIC = Path(__file__).parent / "static"
_json = functools.partial(web.json_response, dumps=functools.partial(
    json.dumps, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o)))  # numpy -> python


def make_app(hub: Hub, fw_dir: Path | None, dl_dir: Path | None = None) -> web.Application:
    app = web.Application(client_max_size=4 * 1024 * 1024)
    r = web.RouteTableDef()

    @r.get("/debug")
    async def index(_):
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    # --- поток с устройства (мост с ноутбука, позже — сама ESP по Wi-Fi) ---

    @r.get("/ws/device")
    async def ws_device(req):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(req)
        name = f"ws:{req.query.get('name', 'bridge')}@{req.remote}"
        loop = asyncio.get_running_loop()

        def send(b: bytes):
            loop.create_task(ws.send_str(b.decode()))

        hub.attach(name, send)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    hub.feed(msg.data, name)
                elif msg.type == WSMsgType.TEXT:  # служебный текст от моста
                    hub.add_log("bridge", msg.data)
        finally:
            hub.detach(name)
        return ws

    # --- UI --------------------------------------------------------------

    @r.get("/ws/ui")
    async def ws_ui(req):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        c = UiClient(ws)
        hub.ui.add(c)
        for item in list(hub.logs)[-200:]:
            c.push(json.dumps({"type": "log", **item}, ensure_ascii=False))

        async def writer():
            try:
                while True:
                    m = await c.q.get()
                    if isinstance(m, bytes):
                        await ws.send_bytes(m)
                    else:
                        await ws.send_str(m)
            except (ConnectionResetError, RuntimeError):
                pass  # вкладку закрыли

        async def status_loop():
            while True:
                c.push(json.dumps({"type": "status", **hub.status()}, ensure_ascii=False))
                await asyncio.sleep(1)

        tasks = [asyncio.create_task(writer()), asyncio.create_task(status_loop())]
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                d = json.loads(msg.data)
                if "listen" in d:
                    c.listen = bool(d["listen"])
        finally:
            for t in tasks:
                t.cancel()
            hub.ui.discard(c)
        return ws

    # --- API -------------------------------------------------------------

    @r.get("/api/status")
    async def api_status(_):
        return _json(hub.status())

    @r.get("/api/logs")
    async def api_logs(req):
        n = int(req.query.get("n", 100))
        return _json(list(hub.logs)[-n:])

    @r.get("/api/levels")
    async def api_levels(req):
        n = int(req.query.get("n", 120))
        return _json(list(hub.levels)[-n:])

    @r.post("/api/cmd")
    async def api_cmd(req):
        d = await req.json()
        ok = hub.send_cmd(d["cmd"])
        hub.add_log("cmd", d["cmd"] + ("" if ok else "  (нет устройства)"))
        return _json({"ok": ok})

    @r.get("/api/proc")
    async def proc_get(_):
        pr = hub.settings.d["presets"]
        return _json({"params": hub.proc.params(), "info": hub.proc.info(), "esp": hub.esp_cfg(),
                      "presets": sorted(pr), "notes": {k: v.get("note", "") for k, v in pr.items()}})

    @r.post("/api/proc")
    async def proc_set(req):
        try:
            hub.set_proc(**await req.json())
        except (KeyError, ValueError) as e:
            raise web.HTTPBadRequest(text=f"параметр: {e}")
        return _json(hub.proc.params())

    @r.post("/api/proc/reset")
    async def proc_reset(_):
        from .proc import DEFAULTS
        hub.set_proc(**DEFAULTS)
        return _json(hub.proc.params())

    @r.post("/api/proc/learn")
    async def proc_learn(req):
        d = await req.json() if req.can_read_body else {}
        hub.proc.learn_noise(float(d.get("sec", 2)))
        hub.add_log("server", "снимаю профиль шума…")
        return _json({"ok": True})

    @r.post("/api/presets")
    async def preset_save(req):
        name = (await req.json())["name"].strip().replace("/", "-")[:40]
        if not name:
            raise web.HTTPBadRequest(text="пустое имя")
        hub.save_preset(name)
        return _json(sorted(hub.settings.d["presets"]))

    @r.put("/api/presets/{name}")
    async def preset_put(req):
        """Записать пресет целиком, не применяя: {"proc": {...}, "esp": {"gain_db","hpf","limit"}, "note": ""}."""
        from .proc import DEFAULTS
        d = await req.json()
        proc = {**DEFAULTS, **d.get("proc", {})}
        bad = set(proc) - set(DEFAULTS) | set(d.get("esp", {})) - set(hub.ESP_KEYS)
        if bad:
            raise web.HTTPBadRequest(text=f"неизвестные поля: {sorted(bad)}")
        hub.settings.d["presets"][req.match_info["name"][:40]] = {
            "proc": proc, "esp": d.get("esp", {}), "note": d.get("note", ""), "saved": time.time()}
        hub.settings.save()
        return _json(sorted(hub.settings.d["presets"]))

    @r.post("/api/presets/{name}/load")
    async def preset_load(req):
        name = req.match_info["name"]
        if name not in hub.settings.d["presets"]:
            raise web.HTTPNotFound()
        hub.load_preset(name)
        hub.add_log("server", f"пресет «{name}» загружен")
        return _json(hub.proc.params())

    @r.delete("/api/presets/{name}")
    async def preset_del(req):
        hub.settings.d["presets"].pop(req.match_info["name"], None)
        hub.settings.save()
        return _json(sorted(hub.settings.d["presets"]))

    @r.post("/api/record")
    async def api_record(req):
        d = await req.json()
        hub.recorder.start() if d.get("on") else hub.recorder.stop()
        return _json(hub.status()["recording"])

    def maybe_proc(req, pcm):
        if req.query.get("proc") in ("1", "true"):
            from .proc import process_offline
            return process_offline(pcm, hub.proc.params(), hub.proc.profile)
        return pcm

    @r.get("/api/live.wav")
    async def live_wav(req):
        pcm = maybe_proc(req, hub.last(float(req.query.get("sec", 10))))
        path = hub.data_dir / "tmp_live.wav"
        dsp.write_wav(path, pcm)
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})

    @r.get("/api/live.png")
    async def live_png(req):
        pcm = hub.last(float(req.query.get("sec", 10)))
        return web.Response(body=dsp.spectrogram_png(pcm), content_type="image/png",
                            headers={"Cache-Control": "no-store"})

    @r.get("/api/clips")
    async def clips_list(_):
        return _json(hub.clips.list())

    @r.post("/api/clips")
    async def clips_save(req):
        d = await req.json() if req.can_read_body else {}
        sec = float(d.get("sec", 30))
        pcm = hub.last(sec)
        if not len(pcm):
            raise web.HTTPConflict(text="буфер пуст")
        label = d.get("label")
        if label is not None and label not in LABELS:
            raise web.HTTPBadRequest(text=f"метка: {list(LABELS)}")
        m = hub.clips.save(pcm, hub.last_audio_t or time.time(), label=label,
                           note=d.get("note", ""), source=d.get("source", "manual"))
        hub.add_log("server", f"клип {m['id']} ({m['dur']} с) сохранён")
        return _json(m)

    @r.patch("/api/clips/{cid}")
    async def clips_update(req):
        d = await req.json()
        fields = {k: d[k] for k in ("label", "note") if k in d}
        if fields.get("label") not in (None, *LABELS):
            raise web.HTTPBadRequest(text=f"метка: {list(LABELS)}")
        m = hub.clips.update(req.match_info["cid"], **fields)
        if m is None:
            raise web.HTTPNotFound()
        return _json(m)

    @r.delete("/api/clips/{cid}")
    async def clips_delete(req):
        hub.clips.delete(req.match_info["cid"])
        return _json({"ok": True})

    @r.get("/clips/{cid}.wav")
    async def clip_wav(req):
        p = hub.clips.wav_path(req.match_info["cid"])
        if not p.exists():
            raise web.HTTPNotFound()
        if req.query.get("proc") in ("1", "true"):
            out = hub.data_dir / "tmp_clip_proc.wav"
            dsp.write_wav(out, maybe_proc(req, dsp.read_wav(p)))
            return web.FileResponse(out, headers={"Cache-Control": "no-store"})
        return web.FileResponse(p)

    @r.get("/clips/{cid}.png")
    async def clip_png(req):
        cid = req.match_info["cid"]
        if not hub.clips.wav_path(cid).exists():
            raise web.HTTPNotFound()
        return web.Response(body=hub.clips.png(cid), content_type="image/png")

    # --- прошивка ----------------------------------------------------------

    @r.post("/api/ota")
    async def ota(_):
        """Залить shahed-c6-app.bin на ESP по Wi-Fi (POST http://<ip>/ota)."""
        import aiohttp
        ip = (hub.stat or {}).get("ip")
        p = fw_dir / "shahed-c6-app.bin" if fw_dir else None
        if not ip:
            raise web.HTTPConflict(text="ESP не в Wi-Fi (нет ip в STAT)")
        if not p or not p.exists():
            raise web.HTTPNotFound(text="нет shahed-c6-app.bin — собери прошивку")
        hub.add_log("server", f"OTA: {p.name} ({p.stat().st_size // 1024} КБ) -> http://{ip}/ota")
        headers = {"Content-Type": "application/octet-stream"}
        if hub.device_token:
            headers["X-Token"] = hub.device_token
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as s:
                async with s.post(f"http://{ip}/ota", data=p.read_bytes(), headers=headers) as resp:
                    text = await resp.text()
                    ok = resp.status == 200
        except Exception as e:
            ok, text = False, repr(e)
        hub.add_log("server", f"OTA: {'успех, ESP перезагружается' if ok else 'ошибка ' + text}")
        return _json({"ok": ok, "text": text})


    @r.get("/api/fw")
    async def fw_list(_):
        if not fw_dir or not fw_dir.exists():
            return _json([])
        return _json([{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
                                  for p in sorted(fw_dir.glob("*.bin"))])

    @r.get("/fw/{name}")
    async def fw_get(req):
        p = (fw_dir / req.match_info["name"]) if fw_dir else None
        if not p or p.parent != fw_dir or not p.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{p.name}"'})

    @r.get("/dl/{name}")
    async def dl_get(req):
        p = (dl_dir / req.match_info["name"]) if dl_dir else None
        if not p or p.parent != dl_dir or not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{p.name}"'})

    app.add_routes(r)
    app.router.add_static("/static", STATIC)
    return app
