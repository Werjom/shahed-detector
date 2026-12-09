"""Отдельный сайт «Сравнение»: живое сопоставление микрофона с шаблонами + управление шаблонами."""

import asyncio
import functools
import json
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import dsp
from .hub import LABELS, Hub, UiClient
from .templates import CLASS_COLORS

STATIC = Path(__file__).parent / "static"
_json = functools.partial(web.json_response, dumps=functools.partial(
    json.dumps, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o)))  # numpy -> python


def add_match_routes(app: web.Application, hub: Hub):
    """Вкладки «Сейчас», «События», «Архив» и их API — в общем приложении с «Отладкой»."""
    r = web.RouteTableDef()
    store = hub.templates
    ev = hub.events

    def tpl_list():
        return sorted((store.summary(t) for t in store.items.values()), key=lambda t: (t["label"], t["name"]))

    def broadcast_templates():
        msg = json.dumps({"type": "templates", "templates": tpl_list()}, ensure_ascii=False)
        for c in hub.match_ui:
            c.push(msg)

    def status():
        now = time.time()
        return {"type": "status", "source": hub.source,
                "live": bool(hub.source and hub.last_audio_t and now - hub.last_audio_t < 3),
                "level": hub.levels[-1] if hub.levels else None}

    @r.get("/")
    async def index(_):
        return web.FileResponse(STATIC / "match.html", headers={"Cache-Control": "no-cache"})

    @r.get("/ws")
    async def ws(req):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        c = UiClient(ws)
        c.push(json.dumps({"type": "init", "labels": LABELS, "colors": CLASS_COLORS, "templates": tpl_list(),
                           "history": list(hub.matcher.history), "threshold": hub.matcher.threshold,
                           "mode": hub.modes.state(), "recent_events": ev.query()[:8],
                           "alert": hub.alerts.state()},
                          ensure_ascii=False))
        hub.match_ui.add(c)

        async def writer():
            try:
                while True:
                    m = await c.q.get()
                    await ws.send_str(m)
            except (ConnectionResetError, RuntimeError):
                pass  # вкладку закрыли

        async def status_loop():
            while True:
                c.push(json.dumps(status(), ensure_ascii=False))
                await asyncio.sleep(2)

        tasks = [asyncio.create_task(writer()), asyncio.create_task(status_loop())]
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            for t in tasks:
                t.cancel()
            hub.match_ui.discard(c)
        return ws

    @r.get("/archive")
    async def archive_page(_):
        return web.FileResponse(STATIC / "archive.html", headers={"Cache-Control": "no-cache"})

    # --- архив -------------------------------------------------------------

    arc = hub.archive
    MAX_AUDIO = 30 * 60

    def rng(q, limit=None):
        try:
            t0, t1 = float(q["from"]), float(q["to"])
        except (KeyError, ValueError):
            raise web.HTTPBadRequest(text="нужны from и to (unix-время)")
        if t1 <= t0:
            raise web.HTTPBadRequest(text="to <= from")
        if limit and t1 - t0 > limit:
            raise web.HTTPBadRequest(text=f"участок длиннее {limit // 60} мин")
        return t0, t1

    @r.get("/api/archive/info")
    async def arc_info(_):
        a, b = arc.span()
        return _json({"start": a, "end": b, "hours": arc.hours, "days": arc.days, "bytes": arc.size_bytes(),
                      "tiers": arc.stats(),
                      "chunks": len(arc.index), "labels": LABELS, "colors": CLASS_COLORS,
                      "threshold": hub.matcher.threshold, "now": time.time()})

    @r.post("/api/archive/hours")
    async def arc_hours(req):
        d = await req.json()
        if "hours" in d:  # сколько держать сырым
            arc.hours = max(1.0, min(24 * 7, float(d["hours"])))
            hub.settings.d["archive_hours"] = arc.hours
        if "days" in d:   # сколько держать вообще (сжатым)
            arc.days = max(arc.hours / 24, min(365, float(d["days"])))
            hub.settings.d["archive_days"] = arc.days
        hub.settings.save()
        return _json({"hours": arc.hours, "days": arc.days})

    @r.get("/api/archive/overview")
    async def arc_overview(req):
        t0, t1 = rng(req.query)
        return _json(arc.overview(t0, t1, int(req.query.get("bins", 1500))))

    @r.get("/api/archive/audio.wav")
    async def arc_audio(req):
        t0, t1 = rng(req.query, MAX_AUDIO)
        pcm, _ = arc.read(t0, t1)
        import io, wave
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(dsp.SR)
            w.writeframes(pcm.astype("<i2").tobytes())
        return web.Response(body=buf.getvalue(), content_type="audio/wav", headers={"Cache-Control": "no-store"})

    @r.get("/api/archive/spec.png")
    async def arc_spec(req):
        t0, t1 = rng(req.query, MAX_AUDIO)
        w = max(200, min(4000, int(req.query.get("w", 1600))))
        pcm, _ = arc.read(t0, t1)
        png = await asyncio.get_running_loop().run_in_executor(None, dsp.spectrogram_png_w, pcm, w)
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "no-store"})

    @r.post("/api/archive/evaluate")
    async def arc_eval(req):
        d = await req.json()
        t0, t1 = rng(d, 10 * 60)
        pcm, cov = arc.read(t0, t1)
        ctx, ccov = arc.read(t0 - 60, t0)  # фон — по минуте до выделения
        bg = None
        if ccov > 0.5:
            import numpy as np
            sec = ctx[: len(ctx) // 16000 * 16000].reshape(-1, 16000).astype(np.float64) / 32768
            lv = 10 * np.log10((sec - sec.mean(axis=1, keepdims=True)).var(axis=1) + 1e-12)
            bg = float(np.median(lv[lv > -119]))
        res = await asyncio.get_running_loop().run_in_executor(None, hub.matcher.evaluate, pcm, bg)
        res["covered"] = round(cov * 100)
        res["threshold"] = hub.matcher.threshold
        return _json(res)

    @r.post("/api/archive/clip")
    async def arc_clip(req):
        d = await req.json()
        t0, t1 = rng(d, 10 * 60)
        pcm, _ = arc.read(t0, t1)
        lab = d.get("label")
        m = hub.clips.save(pcm, t1, label=lab if lab in LABELS else None, note=d.get("note", ""), source="archive")
        return _json(m)

    @r.get("/api/marks")
    async def marks_list(req):
        t0 = float(req.query.get("from", 0)); t1 = float(req.query.get("to", 1e12))
        return _json([m for m in arc.marks if m["t1"] >= t0 and m["t0"] <= t1])

    MARK_KINDS = {"loud": "Громко", "attention": "Обрати внимание", "similar": "Похоже на…", "note": "Заметка"}

    @r.post("/api/marks")
    async def marks_add(req):
        d = await req.json()
        if d.get("kind") not in MARK_KINDS:
            raise web.HTTPBadRequest(text=f"kind из {list(MARK_KINDS)}")
        if "t0" not in d:  # «отметить сейчас»: последние sec секунд
            d["t1"] = time.time(); d["t0"] = d["t1"] - float(d.get("sec", 15))
        lab = d.get("label")
        m = arc.add_mark(t0=float(d["t0"]), t1=float(d.get("t1", d["t0"])), kind=d["kind"],
                         label=lab if lab in LABELS else None, note=str(d.get("note", ""))[:300])
        return _json(m)

    @r.patch("/api/marks/{mid}")
    async def marks_upd(req):
        d = await req.json()
        m = arc.update_mark(req.match_info["mid"], **{k: d[k] for k in ("kind", "label", "note") if k in d})
        if not m:
            raise web.HTTPNotFound()
        return _json(m)

    @r.delete("/api/marks/{mid}")
    async def marks_del(req):
        arc.delete_mark(req.match_info["mid"])
        return _json({"ok": True})

    @r.get("/api/match")
    async def match_last(_):
        return _json(hub.matcher.last or {})

    @r.get("/api/templates")
    async def t_list(_):
        return _json(tpl_list())

    @r.post("/api/templates")
    async def t_create(req):
        d = await req.json()
        name = (d.get("name") or "").strip()[:80]
        label = d.get("label")
        if not name or label not in LABELS:
            raise web.HTTPBadRequest(text=f"нужны name и label из {list(LABELS)}")
        if d.get("from") == "archive":
            t0, t1 = float(d["t0"]), float(d["t1"])
            if not 1 <= t1 - t0 <= 600:
                raise web.HTTPBadRequest(text="участок от 1 с до 10 мин")
            pcm, _ = hub.archive.read(t0, t1)
            source = {"type": "archive", "t0": t0, "t1": t1}
        elif d.get("from") == "clip":
            clip = hub.clips.get(d["clip"])
            if not clip:
                raise web.HTTPNotFound(text="нет такого клипа")
            pcm = dsp.read_wav(hub.clips.wav_path(d["clip"]))
            a = float(d.get("start") or 0)
            b = float(d.get("end") or len(pcm) / dsp.SR)
            pcm = pcm[int(a * dsp.SR): int(b * dsp.SR)]
            source = {"type": "clip", "clip": d["clip"], "range": [a, b], "note": clip.get("note", "")}
        else:
            sec = float(d.get("sec", 10))
            pcm = hub.last(sec)
            source = {"type": "live", "at": time.time(), "sec": sec}
        if len(pcm) < dsp.SR:
            raise web.HTTPBadRequest(text="нужно хотя бы 1 с звука")
        t = store.create(pcm, name, label, source)
        broadcast_templates()
        return _json(store.summary(t))

    @r.patch("/api/templates/{tid}")
    async def t_update(req):
        d = await req.json()
        if "label" in d and d["label"] not in LABELS:
            raise web.HTTPBadRequest(text="метка")
        t = store.update(req.match_info["tid"], **d)
        if not t:
            raise web.HTTPNotFound()
        src = t.get("source") or {}
        if "label" in d and src.get("type") == "event" and src.get("event") in ev.items:
            ev.update(src["event"], label=d["label"])  # класс шаблона -> метка события
        broadcast_templates()
        return _json(store.summary(t))

    @r.delete("/api/templates/{tid}")
    async def t_delete(req):
        t = store.items.get(req.match_info["tid"])
        src = (t or {}).get("source") or {}
        if src.get("type") == "event" and src.get("event") in ev.items:
            ev.update(src["event"], template_id=None)  # шаблон удалили — связь снимаем, метку оставляем
        store.delete(req.match_info["tid"])
        broadcast_templates()
        return _json({"ok": True})

    @r.get("/t/{tid}.wav")
    async def t_wav(req):
        p = store.dir / f"{req.match_info['tid']}.wav"
        if req.match_info["tid"] not in store.items or not p.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(p)

    @r.get("/t/{tid}.png")
    async def t_png(req):
        if req.match_info["tid"] not in store.items:
            raise web.HTTPNotFound()
        return web.Response(body=store.png(req.match_info["tid"]), content_type="image/png")

    @r.post("/api/threshold")
    async def threshold(req):
        v = float((await req.json())["value"])
        m = hub.modes.current()
        hub.modes.update({m: {"threshold": max(0.0, min(100.0, v))}})
        hub.matcher.threshold = hub.modes.params()["threshold"]
        return _json({"threshold": hub.matcher.threshold, "mode": m})

    # --- режимы ------------------------------------------------------------

    @r.get("/api/mode")
    async def mode_get(_):
        return _json(hub.modes.state())

    @r.post("/api/mode")
    async def mode_set(req):
        hub.modes.update(await req.json())
        hub.matcher.threshold = hub.modes.params()["threshold"]
        st = hub.modes.state()
        msg = json.dumps({"type": "mode", **st}, ensure_ascii=False)
        for c in hub.match_ui:
            c.push(msg)
        return _json(st)

    # --- сценарии и телефон ---------------------------------------------------

    from .rules import ACTION_TYPES, COND_TYPES
    from .alerts import THREAT_NAMES

    def rules_meta():
        return {"rules": hub.rules.rules, "cond_types": COND_TYPES, "action_types": ACTION_TYPES,
                "labels": LABELS, "threats": {k: v for k, v in THREAT_NAMES.items() if k not in ("unknown", "allclear")},
                "detectors": {k: d.title for k, d in hub.dets.all.items()}}

    def phone_status():
        now = time.time()
        last = hub.matcher.last or {}
        b = last.get("best")
        a = hub.alerts
        return {"type": "status", "t": now,
                "online": bool(hub.last_audio_t and now - hub.last_audio_t < 3), "source": hub.source,
                "rssi": (hub.stat or {}).get("rssi"),
                "best": {"label": b["label"], "score": b["score"], "name": b.get("name")} if b else None,
                "threshold": hub.matcher.threshold, "mode": hub.modes.current(now), "wake": hub.rules.wake.state(),
                "delivery": hub.rules.delivery,
                "alert": {"active": a.active, "since": a.since, "threats": [t["name"] for t in a.threats()],
                          "near": [p["text"] for p in a.near()][:3]}}

    @r.get("/api/phone/status")
    async def phone_status_get(_):
        st = phone_status()
        st["phones"] = len(hub.rules.phones)
        return _json(st)

    @r.get("/api/phone/live")
    async def phone_live(req):
        """Всё для экрана «Сейчас» одним запросом: уровни и уверенность главного за 10 мин, ответы алгоритмов."""
        now = time.time()
        last = hub.matcher.last or {}
        # для графиков на телефоне хватает точки раз в 2 с (меньше трафика по мобильной сети)
        lv = [{"t": x["t"], "db": x["rms_db"]} for x in list(hub.levels)[-600::2]]
        hist = [h for h in list(hub.matcher.history)[::4] if h["t"] > now - 600]
        dets = {n: {"title": hub.dets.all[n].title, "best": r.get("best"), "score": r.get("score"), "info": r.get("info")}
                for n, r in (last.get("dets") or {}).items()}
        return _json({**phone_status(), "levels": lv, "history": hist, "dets": dets,
                      "main": hub.dets.cfg["main"], "main_title": hub.dets.all[hub.dets.cfg["main"]].title,
                      "excess": (last.get("live") or {}).get("excess"), "run": last.get("run"),
                      "labels": LABELS, "colors": CLASS_COLORS})

    # --- классы ----------------------------------------------------------------

    @r.get("/api/classes")
    async def cls_list(_):
        return _json(hub.classes.public())

    @r.post("/api/classes")
    async def cls_create(req):
        d = await req.json()
        try:
            c = hub.classes.create(d.get("name"), d.get("color", "#9aa3b5"), d.get("kind", "noise"), d.get("transient", False))
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e))
        if c["kind"] == "threat":  # новая угроза — сразу в события обоих режимов
            for m in ("day", "night"):
                hub.modes.d[m]["classes"] = list(dict.fromkeys(hub.modes.d[m]["classes"] + [c["key"]]))
            hub.settings.save()
        hub.add_log("server", f"новый класс «{c['name']}» ({c['kind']})")
        broadcast_templates()
        return _json(c)

    @r.patch("/api/classes/{key}")
    async def cls_update(req):
        try:
            c = hub.classes.update(req.match_info["key"], **(await req.json()))
        except KeyError:
            raise web.HTTPNotFound()
        broadcast_templates()
        return _json(c)

    @r.delete("/api/classes/{key}")
    async def cls_delete(req):
        key, to = req.match_info["key"], req.query.get("move_to", "ignore")
        c = hub.classes.get(key)
        if not c:
            raise web.HTTPNotFound()
        if c.get("builtin"):
            raise web.HTTPBadRequest(text="встроенный класс удалить нельзя — можно переименовать")
        if to == key or to not in LABELS:
            raise web.HTTPBadRequest(text="move_to — существующий другой класс")
        moved = {"templates": 0, "events": 0, "clips": 0}
        for t in list(store.items.values()):
            if t["label"] == key:
                store.update(t["id"], label=to); moved["templates"] += 1
        for e in list(ev.items.values()):
            if e.get("label") == key:
                ev.update(e["id"], label=to); moved["events"] += 1
        for cl in hub.clips.list():
            if cl.get("label") == key:
                hub.clips.update(cl["id"], label=to); moved["clips"] += 1
        for m in ("day", "night"):
            hub.modes.d[m]["classes"] = [x for x in hub.modes.d[m]["classes"] if x != key]
        hub.classes.delete(key)
        hub.add_log("server", f"класс «{c['name']}» удалён, перенесено в «{LABELS[to]}»: {moved}")
        broadcast_templates()
        return _json({"ok": True, "moved": moved})

    @r.get("/api/delivery")
    async def delivery_get(_):
        return _json(hub.rules.delivery)

    @r.post("/api/delivery")
    async def delivery_set(req):
        hub.rules.set_delivery(await req.json())
        hub.add_log("server", f"доставка: {hub.rules.delivery}")
        return _json(hub.rules.delivery)

    @r.get("/api/wake")
    async def wake_get(_):
        return _json(hub.rules.wake.state())

    @r.post("/api/wake")
    async def wake_set(req):
        d = await req.json()
        try:
            hub.rules.wake.set(d.get("setting"), d.get("minutes"),
                               **{k: d[k] for k in ("sleep_from", "sleep_to", "ack_awake_min") if k in d})
        except ValueError as e:
            raise web.HTTPBadRequest(text=f"неверное значение: {e}")
        st = hub.rules.wake.state()
        hub.rules.broadcast({"type": "wake", **st})
        hub.add_log("server", f"моё состояние: {st['name']}" + (f" до {time.strftime('%H:%M', time.localtime(st['until']))}" if st["until"] else ""))
        return _json(st)

    @r.get("/api/rules")
    async def rules_get(_):
        return _json(rules_meta())

    @r.put("/api/rules")
    async def rules_put(req):
        d = await req.json()
        rules = d.get("rules")
        if not isinstance(rules, list):
            raise web.HTTPBadRequest(text="нужен список rules")
        for x in rules:
            if not all(c.get("type") in COND_TYPES for c in x.get("conditions", [])) or \
                    not all(a.get("type") in ACTION_TYPES for a in x.get("actions", [])):
                raise web.HTTPBadRequest(text=f"неизвестный тип в «{x.get('name')}»")
        hub.rules.save_rules(rules)
        return _json(rules_meta())

    @r.post("/api/rules/{rid}/test")
    async def rules_test(req):
        rule = next((x for x in hub.rules.rules if x["id"] == req.match_info["rid"]), None)
        if not rule:
            raise web.HTTPNotFound()
        inc = hub.rules.fire(rule, ["ТЕСТ — проверка сценария"], test=True)
        return _json(inc)

    @r.get("/api/incidents")
    async def inc_list(req):
        return _json(hub.rules.incidents[-int(req.query.get("limit", 50)):][::-1])

    @r.post("/api/incidents/{iid}/ack")
    async def inc_ack(req):
        d = await req.json() if req.can_read_body else {}
        inc = hub.rules.ack(req.match_info["iid"], d.get("verdict", "ok"), d.get("by", "web"))
        if not inc:
            raise web.HTTPNotFound()
        return _json(inc)

    def phone_digest(st):
        """Что важно телефону: статус шлём только при изменении этого (экономия батареи — радио не будим зря)."""
        b = st.get("best")
        thr_hit = b["label"] if b and b["score"] >= st["threshold"] and hub.classes.kind(b["label"]) == "threat" else None
        a, w = st["alert"], st["wake"]
        return json.dumps([st["online"], a["active"], sorted(a["threats"]), a["near"], w["current"], w.get("until"),
                           st["delivery"].get("alarms"), thr_hit, st["mode"]], ensure_ascii=False, default=str)

    @r.get("/ws/phone")
    async def ws_phone(req):
        ws = web.WebSocketResponse(heartbeat=90)  # редкий пинг — меньше пробуждений радио на телефоне
        await ws.prepare(req)
        c = UiClient(ws)
        hub.rules.phones.add(c)
        hub.add_log("server", f"телефон подключился ({req.remote})")
        c.push(json.dumps({"type": "hello", **rules_meta(), "incidents": hub.rules.incidents[-30:][::-1]},
                          ensure_ascii=False))

        async def writer():
            try:
                while True:
                    await ws.send_str(await c.q.get())
            except (ConnectionResetError, RuntimeError):
                pass

        async def status_loop():
            last, last_t = None, 0.0
            while True:
                st = phone_status()
                dg = phone_digest(st)
                if dg != last or time.time() - last_t > 60:  # изменилось важное — сразу; иначе раз в минуту
                    c.push(json.dumps(st, ensure_ascii=False, default=str))
                    last, last_t = dg, time.time()
                await asyncio.sleep(2)

        tasks = [asyncio.create_task(writer()), asyncio.create_task(status_loop())]
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                d = json.loads(msg.data)
                if d.get("type") == "ack":
                    hub.rules.ack(d["id"], d.get("verdict", "ok"), "phone")
                elif d.get("type") == "delivery":
                    hub.rules.set_delivery(d.get("set") or {})
                elif d.get("type") == "wake":
                    hub.rules.wake.set(d.get("setting"), d.get("minutes"))
                    hub.rules.broadcast({"type": "wake", **hub.rules.wake.state()})
                elif d.get("type") == "rules":
                    hub.rules.save_rules(d["rules"])
                elif d.get("type") == "test":
                    rule = next((x for x in hub.rules.rules if x["id"] == d.get("id")), None)
                    if rule:
                        hub.rules.fire(rule, ["ТЕСТ — проверка сценария"], test=True)
        finally:
            for t in tasks:
                t.cancel()
            hub.rules.phones.discard(c)
            hub.add_log("server", "телефон отключился")
        return ws

    # --- статистика и здоровье ------------------------------------------------

    @r.get("/stats")
    async def stats_page(_):
        return web.FileResponse(STATIC / "stats.html", headers={"Cache-Control": "no-cache"})

    @r.get("/api/stats/catalog")
    async def st_cat(_):
        from .stats import catalog
        return _json(catalog())

    @r.get("/api/stats/series")
    async def st_series(req):
        q = req.query
        keys = [k for k in q.get("keys", "").split(",") if k][:24]
        t1 = float(q.get("to", time.time())); t0 = float(q.get("from", t1 - 86400))
        res = await asyncio.get_running_loop().run_in_executor(
            None, hub.stats.series, keys, t0, t1, int(q.get("bins", 200)), hub)
        return _json(res)

    @r.get("/api/stats/summary")
    async def st_sum(req):
        t1 = float(req.query.get("to", time.time())); t0 = float(req.query.get("from", t1 - 86400))
        return _json(hub.stats.summary(t0, t1, hub))

    @r.get("/api/health")
    async def health(_):
        from .stats import health as h
        return _json(await asyncio.get_running_loop().run_in_executor(None, h, hub))

    # --- алгоритмы и нагрузка ------------------------------------------------

    @r.get("/algos")
    async def algos_page(_):
        return web.FileResponse(STATIC / "algos.html", headers={"Cache-Control": "no-cache"})

    @r.get("/api/system")
    async def sys_get(_):
        return _json(hub.sysmon.state())

    @r.get("/api/detectors")
    async def det_get(_):
        return _json({**hub.dets.state(), "threshold": hub.matcher.threshold, "labels": LABELS, "colors": CLASS_COLORS})

    @r.post("/api/detectors")
    async def det_set(req):
        hub.dets.update(await req.json())
        return _json(hub.dets.state())

    @r.post("/api/detectors/yamnet/train")
    async def det_train(_):
        """Собрать размеченные примеры (шаблоны, события и клипы с классом) и обучить голову YAMNet."""
        def collect():
            samples = []
            for t in store.items.values():
                p = store.dir / f"{t['id']}.wav"
                if p.exists():
                    samples.append((dsp.read_wav(p), t["label"], "tpl:" + t["id"]))
            for e in ev.items.values():
                # у события есть шаблон из того же звука — он уже взят выше, второй раз не берём
                if e.get("label") and e.get("template_id") not in store.items:
                    try:
                        samples.append((ev.audio(e), e["label"], "ev:" + e["id"]))
                    except Exception:
                        pass
            for c in hub.clips.list():
                if c.get("label"):
                    samples.append((dsp.read_wav(hub.clips.wav_path(c["id"])), c["label"], "clip:" + c["id"]))
            return hub.dets.all["yamnet"].train(samples)
        try:
            info = await asyncio.get_running_loop().run_in_executor(None, collect)
        except Exception as e:
            raise web.HTTPBadRequest(text=str(e))
        hub.add_log("server", f"YAMNet дообучена: {info}")
        return _json(info)

    @r.get("/api/detectors/compare")
    async def det_compare(req):
        """Сравнение с разметкой: для каждого размеченного события — что сказал каждый алгоритм."""
        days = float(req.query.get("days", 30))
        rows = [e for e in ev.query(time.time() - days * 86400) if e.get("label") and e.get("dets") is not None]
        out = {}
        thr = hub.matcher.threshold
        for name in hub.dets.all:
            n = ok = fp_ = fn = 0
            conf = {}
            for e in rows:
                d = e["dets"].get(name)
                said = d["label"] if d and d["score"] >= thr else "ignore"
                truth = e["label"] if e["label"] in ("shahed", "rocket", "ppo", "moto", "car") else "ignore"
                n += 1
                ok += said == truth
                fp_ += truth == "ignore" and said != "ignore"
                fn += truth != "ignore" and said != truth
                conf[f"{truth}→{said}"] = conf.get(f"{truth}→{said}", 0) + 1
            out[name] = {"n": n, "acc": round(100 * ok / n, 1) if n else None, "false_alarm": fp_, "missed": fn,
                         "confusion": dict(sorted(conf.items(), key=lambda x: -x[1]))}
        return _json({"labeled": len(rows), "by": out, "threshold": thr})

    # --- тревога -----------------------------------------------------------

    @r.get("/api/alert")
    async def alert_get(_):
        return _json(hub.alerts.state())

    @r.post("/api/alert/config")
    async def alert_cfg(req):
        d = await req.json()
        c = hub.alerts.cfg
        if "oblast" in d:
            from .alerts import OBLASTS
            if d["oblast"] and d["oblast"] not in OBLASTS:
                raise web.HTTPBadRequest(text="область")
            c["oblast"] = d["oblast"]
        for k in ("keywords", "local_channels", "near"):
            if k in d:
                c[k] = str(d[k])[:400]
        if d.get("token") is not None and d["token"] != "":
            c["token"] = "" if d["token"] == "-" else str(d["token"]).strip()
        if "boost" in d:
            c["boost"] = bool(d["boost"])
        hub.settings.save()
        hub.alerts.refresh_relevance()
        if not c["token"]:  # без токена статус берётся по области из уже скачанных данных ubilling — сразу
            hub.alerts.api_threats, hub.alerts.api_locations = [], []
            hub.alerts._set_active(bool(hub.alerts.oblast_states.get(c["oblast"])), "ubilling (область)")
        hub._alert_changed()
        return _json(hub.alerts.state())

    @r.get("/api/alert/history")
    async def alert_hist(req):
        return _json(hub.alerts.history_range(float(req.query.get("from", 0)), float(req.query.get("to", 1e12))))

    # --- события -----------------------------------------------------------

    ev = hub.events

    @r.get("/events")
    async def events_page(_):
        return web.FileResponse(STATIC / "events.html", headers={"Cache-Control": "no-cache"})

    @r.get("/api/events")
    async def ev_list(req):
        q = req.query
        items = ev.query(float(q.get("from", 0)), float(q.get("to", 1e12)), q.get("mode") or None,
                         q.get("label") or None, q.get("unreviewed") in ("1", "true"))
        lim = int(q.get("limit", 300))
        return _json({"total": len(items), "items": items[:lim]})

    @r.get("/api/events/summary")
    async def ev_summary(req):
        days = float(req.query.get("days", 14))
        from .events import summarize
        return _json(summarize(ev.query(time.time() - days * 86400), hub.modes))

    def auto_on():
        return hub.settings.d.get("auto_template", True)

    def ev_tpl_name(e, label):
        return f"{LABELS.get(label, label)} {time.strftime('%d.%m %H:%M:%S', time.localtime(e['t0']))}"

    async def sync_event_template(e):
        """Метка события -> шаблон: есть метка — шаблон с этим классом (создать/переклассить), нет — удалить."""
        tid, label = e.get("template_id"), e.get("label")
        if tid and tid not in store.items:
            tid = None
        if label and not tid:
            pcm = await asyncio.get_running_loop().run_in_executor(None, ev.audio, e)
            if len(pcm) >= dsp.SR:
                t = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: store.create(pcm, ev_tpl_name(e, label), label,
                                               {"type": "event", "event": e["id"], "t0": e["t0"], "t1": e["t1"], "auto": True}))
                ev.update(e["id"], template_id=t["id"])
        elif label and tid and store.items[tid]["label"] != label:
            store.update(tid, label=label, name=ev_tpl_name(e, label))
        elif not label and tid:
            store.delete(tid)
            ev.update(e["id"], template_id=None)
        broadcast_templates()

    @r.patch("/api/events/{eid}")
    async def ev_patch(req):
        d = await req.json()
        if "label" in d and d["label"] not in (None, *LABELS):
            raise web.HTTPBadRequest(text="метка")
        e = ev.update(req.match_info["eid"], **{k: d[k] for k in ("label", "note") if k in d})
        if not e:
            raise web.HTTPNotFound()
        if "label" in d and auto_on():
            await sync_event_template(e)
        return _json(ev.items[e["id"]])

    # --- настройки событий ----------------------------------------------------

    from .events import EVENT_DEFAULTS, MODE_DEFAULTS, events_cfg, preview

    def ev_config():
        return {"day": hub.modes.d["day"], "night": hub.modes.d["night"], "events": events_cfg(hub.settings),
                "defaults": {"day": MODE_DEFAULTS["day"], "night": MODE_DEFAULTS["night"], "events": EVENT_DEFAULTS},
                "labels": LABELS, "kinds": {c["key"]: c["kind"] for c in hub.classes.items},
                "log_hours": round(len(hub.evlog) / 7200, 1)}

    @r.get("/api/events/config")
    async def evc_get(_):
        return _json(ev_config())

    def _clean(d):
        """Проверка присланных параметров: только известные ключи, приведение типов."""
        out = {"day": {}, "night": {}, "events": {}}
        for m in ("day", "night"):
            for k, v in (d.get(m) or {}).items():
                if k in MODE_DEFAULTS[m]:
                    dv = MODE_DEFAULTS[m][k]
                    out[m][k] = [x for x in v if x in LABELS] if isinstance(dv, list) else type(dv)(v)
        for k, v in (d.get("events") or {}).items():
            if k in EVENT_DEFAULTS:
                out["events"][k] = type(EVENT_DEFAULTS[k])(v)
        return out

    @r.post("/api/events/config")
    async def evc_set(req):
        d = await req.json()
        if d.get("reset"):
            for m in ("day", "night"):
                classes = hub.modes.d[m]["classes"]  # свои классы-угрозы не теряем
                hub.modes.d[m].update({**MODE_DEFAULTS[m], "classes": classes})
            events_cfg(hub.settings).update(EVENT_DEFAULTS)
        else:
            c = _clean(d)
            for m in ("day", "night"):
                hub.modes.d[m].update(c[m])
            events_cfg(hub.settings).update(c["events"])
        hub.settings.save()
        hub.matcher.threshold = hub.modes.params()["threshold"]
        hub.add_log("server", "настройки событий изменены")
        return _json(ev_config())

    @r.post("/api/events/preview")
    async def evc_preview(req):
        """Сколько событий было бы за последние N часов: с проверяемыми настройками и с текущими."""
        d = await req.json()
        hours = min(24.0, float(d.get("hours", 24)))
        cut = time.time() - hours * 3600
        log = [x for x in list(hub.evlog) if x[0] >= cut]
        c = _clean(d)
        new_params = {m: {**hub.modes.d[m], **c[m]} for m in ("day", "night")}
        new_cfg = {**events_cfg(hub.settings), **c["events"]}
        cur_params = {m: dict(hub.modes.d[m]) for m in ("day", "night")}
        cur_cfg = dict(events_cfg(hub.settings))

        def summarize(evs):
            by_r, by_c, by_m = {}, {}, {}
            for e in evs:
                for k in e["reasons"]:
                    by_r[k] = by_r.get(k, 0) + 1
                cl = (e["reasons"].get("class") or {}).get("label")
                if cl:
                    by_c[cl] = by_c.get(cl, 0) + 1
                by_m[e["mode"]] = by_m.get(e["mode"], 0) + 1
            return {"n": len(evs), "by_reason": by_r, "by_class": by_c, "by_mode": by_m,
                    "sample": [{"t0": e["t0"], "dur": e["dur"], "reasons": e["reasons"], "mode": e["mode"]} for e in evs[-40:]]}

        def work():
            return summarize(preview(log, new_params, new_cfg)), summarize(preview(log, cur_params, cur_cfg))
        new, cur = await asyncio.get_running_loop().run_in_executor(None, work)
        return _json({"hours": round(len(log) / 7200, 1), "new": new, "current": cur})

    @r.get("/api/events/autotemplate")
    async def ev_auto_get(_):
        return _json({"on": auto_on()})

    @r.post("/api/events/autotemplate")
    async def ev_auto_set(req):
        d = await req.json()
        if "on" in d:
            hub.settings.d["auto_template"] = bool(d["on"])
            hub.settings.save()
        done = 0
        if d.get("backfill"):  # уже размеченные события без шаблона -> шаблоны
            for e in list(ev.items.values()):
                if e.get("label") and not (e.get("template_id") in store.items):
                    await sync_event_template(e)
                    done += 1
        return _json({"on": auto_on(), "created": done})

    @r.post("/api/events/purge")
    async def ev_purge(req):
        """Удалить НЕразобранные события за период (разобранные не трогаем)."""
        d = await req.json()
        items = ev.query(float(d.get("from", 0)), float(d.get("to", 1e12)), unreviewed=True)
        for e in items:
            ev.delete(e["id"])
        return _json({"deleted": len(items)})

    @r.delete("/api/events/{eid}")
    async def ev_del(req):
        ev.delete(req.match_info["eid"])
        return _json({"ok": True})

    @r.post("/api/events/{eid}/template")
    async def ev_tpl(req):
        e = ev.items.get(req.match_info["eid"])
        d = await req.json()
        if not e or d.get("label") not in LABELS or not d.get("name"):
            raise web.HTTPBadRequest(text="нужны name и label")
        pcm = await asyncio.get_running_loop().run_in_executor(None, ev.audio, e)
        old = e.get("template_id")
        if old in store.items:
            store.delete(old)
        t = store.create(pcm, d["name"][:80], d["label"], {"type": "event", "event": e["id"], "t0": e["t0"], "t1": e["t1"]})
        ev.update(e["id"], label=d["label"], template_id=t["id"])
        broadcast_templates()
        return _json(store.summary(t))

    @r.get("/ev/{eid}.ogg")
    async def ev_audio(req):
        e = ev.items.get(req.match_info["eid"])
        if not e or not ev.path(e, "ogg").exists():
            raise web.HTTPNotFound()
        return web.FileResponse(ev.path(e, "ogg"), headers={"Content-Type": "audio/ogg"})

    @r.get("/ev/{eid}.png")
    async def ev_png(req):
        e = ev.items.get(req.match_info["eid"])
        if not e:
            raise web.HTTPNotFound()
        png = await asyncio.get_running_loop().run_in_executor(None, ev.png, e)
        return web.Response(body=png, content_type="image/png")

    @r.get("/nav.js")
    async def nav_js(_):
        return web.FileResponse(STATIC / "nav.js", headers={"Cache-Control": "no-cache"})

    app.add_routes(r)
