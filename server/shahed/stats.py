"""Статистика: поминутная запись всего, что стоит смотреть на графиках, + каталог показателей + проверка здоровья.

stats.sqlite: таблица m(t — начало минуты, j — JSON с полями ниже). Исторические показатели, которые были до
сборщика, берутся из других источников: уровень и классы — из «обзора» архива, события — из EventStore,
тревоги — из истории тревог.
"""

import collections
import json
import sqlite3
import time
from pathlib import Path

import numpy as np

ATTN = ("shahed", "rocket", "ppo", "moto", "car")
DET_TITLES = {"templates": "A Шаблоны", "engine": "B Мотор", "yamnet": "C Нейросеть", "vote": "D Голосование"}
CLS = {"shahed": "Шахед", "rocket": "Ракета", "ppo": "ППО/взрыв", "moto": "Мотоцикл", "car": "Машина", "other": "Другое", "ignore": "Игнор"}
REASONS = {"class": "похоже", "loud": "громко", "impulse": "хлопки", "tonal": "гул мотора"}


def catalog():
    """Каталог показателей: key, группа, название, единица, как сводить по времени, тип графика."""
    c = []
    add = lambda k, g, n, u, agg="mean", kind="line", src="stats": c.append(
        {"key": k, "group": g, "name": n, "unit": u, "agg": agg, "kind": kind, "src": src})
    g = "Звук"
    add("level_med", g, "Уровень (медиана)", "дБ")
    add("level_max", g, "Уровень (максимум)", "дБ", "max")
    add("level_p10", g, "Фон (тихие 10%)", "дБ", "min")
    add("excess_max", g, "Пик над фоном", "дБ", "max")
    add("ov.level", g, "Уровень — из архива (история)", "дБ", "max", "line", "overview")
    for k in ATTN:
        add(f"ov.cls.{k}", g, f"Главный алгоритм: «{CLS[k]}» (история)", "с", "sum", "bar", "overview")
    g = "Устройство и сеть"
    add("online_s", g, "Звук шёл", "% времени", "mean")
    add("rssi", g, "Сигнал Wi-Fi", "дБм")
    add("drops", g, "Потерянные кадры (сервер)", "шт", "sum", "bar")
    add("net_drop", g, "Потерянные кадры (ESP, очередь Wi-Fi)", "шт", "sum", "bar")
    add("reconnects", g, "Переподключения", "шт", "sum", "bar")
    add("clipped", g, "Клиппинг (перегрузка)", "отсч.", "sum", "bar")
    add("limited", g, "Работа лимитера", "отсч.", "sum", "bar")
    add("heap_min", g, "Свободная память ESP (минимум)", "КБ", "min")
    g = "События"
    add("ev.total", g, "Событий всего", "шт", "sum", "bar", "events")
    for k, n in REASONS.items():
        add(f"ev.reason.{k}", g, f"Событий «{n}»", "шт", "sum", "bar", "events")
    for k in ATTN:
        add(f"ev.cls.{k}", g, f"Событий «похоже: {CLS[k]}»", "шт", "sum", "bar", "events")
    add("ev.labeled", g, "Размечено тобой", "шт", "sum", "bar", "events")
    g = "Тревога"
    add("alert", g, "Официальная тревога", "% времени", "mean", "line", "alerts")
    add("night", g, "Ночной режим (в т.ч. из-за тревоги)", "% времени", "mean")
    g = "Алгоритмы"
    for d, dn in DET_TITLES.items():
        add(f"det.{d}.any", g, f"{dn}: сработал (любой класс)", "с", "sum", "bar")
        for k in ("shahed", "ppo", "moto"):
            add(f"det.{d}.{k}", g, f"{dn}: «{CLS[k]}»", "с", "sum", "bar")
        add(f"det.{d}.ms", g, f"{dn}: время на шаг", "мс")
    g = "Сервер"
    add("cpu", g, "CPU сервера", "%")
    add("proc", g, "CPU нашего сервиса", "% ядра")
    add("temp", g, "Температура CPU", "°C", "max")
    add("rss", g, "Память сервиса", "МБ")
    add("load1", g, "Load average (1 мин)", "")
    return c


class Stats:
    def __init__(self, root: Path):
        self.db = sqlite3.connect(root / "stats.sqlite", check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS m (t INTEGER PRIMARY KEY, j TEXT)")
        self.db.commit()
        self.started = time.time()
        self._reset(int(time.time() // 60 * 60))
        self._prev = {}

    def _reset(self, minute):
        self.minute = minute
        self.a = {"levels": [], "excess": [], "online": 0, "night": 0, "steps": 0,
                  "det": collections.defaultdict(lambda: collections.defaultdict(float)), "det_ms": {},
                  "rssi": [], "heap": [], "clipped": 0, "limited": 0, "drops": 0, "net_drop": 0, "reconnects": 0}

    # --- сбор (вызывается из hub) ----------------------------------------------

    def on_step(self, res, results, threshold, dets_obj, now):
        """Каждые 0,5 с после сравнения."""
        self._roll(now)
        a = self.a
        L = res["live"]
        a["steps"] += 1
        a["levels"].append(L["level"])
        if L.get("excess") is not None:
            a["excess"].append(L["excess"])
        a["night"] += res.get("mode") == "night"
        for n, r in results.items():
            if r.get("best") in ATTN and r["score"] >= threshold:
                a["det"][n][r["best"]] += 0.5
                a["det"][n]["any"] += 0.5
            a["det_ms"][n] = dets_obj.all[n].ms

    def on_audio(self, now):
        self.a["online"] += 1  # кадр 32 мс

    def on_stat(self, st: dict, hub_counters: dict):
        """STAT с ESP раз в секунду + счётчики хаба (потери, переподключения) — берём приращения."""
        a = self.a
        if st.get("rssi"):
            a["rssi"].append(st["rssi"])
        if st.get("heap_min"):
            a["heap"].append(st["heap_min"] / 1024)
        a["clipped"] += st.get("clipped", 0) or 0
        a["limited"] += st.get("limited", 0) or 0
        for k, v in (("drops", hub_counters.get("drops", 0)), ("net_drop", st.get("net_drop")), ("reconnects", st.get("net_rc"))):
            if v is None:
                continue
            p = self._prev.get(k)
            if p is not None and v >= p:
                a[k] += v - p
            self._prev[k] = v

    def _roll(self, now):
        m = int(now // 60 * 60)
        if m != self.minute:
            self.flush()
            self._reset(m)

    def flush(self, sysmon=None):
        a = self.a
        if not a["steps"] and not a["online"]:
            return
        lv = np.array(a["levels"]) if a["levels"] else None
        row = {
            "level_med": round(float(np.median(lv)), 1) if lv is not None else None,
            "level_max": round(float(lv.max()), 1) if lv is not None else None,
            "level_p10": round(float(np.percentile(lv, 10)), 1) if lv is not None else None,
            "excess_max": round(float(max(a["excess"])), 1) if a["excess"] else None,
            # первая минута после запуска неполная — долю «звук шёл» по ней не считаем
            "online_s": round(min(100.0, a["online"] * 0.032 / 60 * 100), 1) if self.minute >= self.started - 1 else None,
            "night": round(100 * a["night"] / a["steps"], 1) if a["steps"] else None,
            "rssi": round(float(np.median(a["rssi"])), 1) if a["rssi"] else None,
            "heap_min": round(min(a["heap"]), 1) if a["heap"] else None,
            "clipped": a["clipped"], "limited": a["limited"], "drops": a["drops"], "net_drop": a["net_drop"],
            "reconnects": a["reconnects"],
        }
        for n, d in a["det"].items():
            for k, v in d.items():
                row[f"det.{n}.{k}"] = v
        for n, ms in a["det_ms"].items():
            row[f"det.{n}.ms"] = round(ms, 2)
        if self.sys:
            s = self.sys()
            if s:
                row.update({"cpu": s.get("cpu"), "proc": s.get("proc_core"), "temp": s.get("temp"),
                            "rss": s.get("rss_mb"), "load1": (s.get("load") or [None])[0]})
        self.db.execute("INSERT OR REPLACE INTO m VALUES (?, ?)", (self.minute, json.dumps(row)))
        self.db.commit()

    sys = None  # функция -> последний замер SysMon

    # --- чтение ---------------------------------------------------------------

    def rows(self, t0, t1):
        cur = self.db.execute("SELECT t, j FROM m WHERE t >= ? AND t < ? ORDER BY t", (int(t0), int(t1)))
        return [(t, json.loads(j)) for t, j in cur]

    @staticmethod
    def _agg(vals, how):
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        if how == "sum":
            return round(float(sum(vals)), 2)
        if how == "max":
            return round(float(max(vals)), 2)
        if how == "min":
            return round(float(min(vals)), 2)
        return round(float(np.mean(vals)), 2)

    def series(self, keys, t0, t1, bins, hub):
        cat = {c["key"]: c for c in catalog()}
        step = max(60, (t1 - t0) / max(1, bins))
        step = min([s for s in (60, 300, 900, 1800, 3600, 3 * 3600, 6 * 3600, 86400) if s >= step] or [86400])
        n = int(np.ceil((t1 - t0) / step))
        edges = [t0 + i * step for i in range(n + 1)]
        idx = lambda t: min(n - 1, int((t - t0) // step))
        out = {}
        need_rows = any(cat.get(k, {}).get("src") == "stats" for k in keys)
        rows = self.rows(t0, t1) if need_rows else []
        for k in keys:
            c = cat.get(k)
            if not c:
                continue
            buckets = [[] for _ in range(n)]
            if c["src"] == "stats":
                for t, r in rows:
                    if k in r or k.startswith("det."):
                        buckets[idx(t)].append(r.get(k, 0 if k.startswith("det.") and not k.endswith(".ms") else None))
            elif c["src"] == "events":
                for e in hub.events.query(t0, t1):
                    b = idx(e["t0"])
                    r = e.get("reasons") or {}
                    if k == "ev.total":
                        buckets[b].append(1)
                    elif k == "ev.labeled":
                        buckets[b].append(1 if e.get("label") else 0)
                    elif k.startswith("ev.reason."):
                        buckets[b].append(1 if k[10:] in r else 0)
                    elif k.startswith("ev.cls."):
                        buckets[b].append(1 if (r.get("class") or {}).get("label") == k[7:] else 0)
                buckets = [bk or [0] for bk in buckets]
            elif c["src"] == "alerts":
                now = time.time()
                for i in range(n):
                    a, b = edges[i], min(edges[i + 1], now)
                    if b <= a:
                        continue
                    cov = sum(max(0, min(b, h.get("t1") or now) - max(a, h["t0"])) for h in hub.alerts.history_range(a, b))
                    buckets[i].append(min(100.0, 100 * cov / (b - a)))
            elif c["src"] == "overview":
                ov = hub.archive.overview(t0, edges[-1], n * 20)
                per = max(1, ov["bins"] // n)
                bt = (ov["t1"] - ov["t0"]) / ov["bins"]
                for j in range(ov["bins"]):
                    if not ov["has"][j]:
                        continue
                    i = idx(ov["t0"] + j * bt)
                    if k == "ov.level":
                        buckets[i].append(ov["level"][j])
                    else:
                        cls = k.split(".")[-1]
                        # доля бинов обзора с этим классом выше порога -> секунды
                        hit = ov["label"][j] == cls and ov["score"][j] >= hub.matcher.threshold
                        buckets[i].append(bt if hit else 0)
            out[k] = [self._agg(b, c["agg"]) for b in buckets]
        return {"t": edges[:-1], "step": step, "series": out}

    # --- сводка и здоровье ----------------------------------------------------

    def summary(self, t0, t1, hub):
        rows = self.rows(t0, t1)
        ev = hub.events.query(t0, t1)
        al = hub.alerts.history_range(t0, t1)
        now = min(t1, time.time())
        alert_s = sum(max(0, min(now, h.get("t1") or now) - max(t0, h["t0"])) for h in al)
        on = [r["online_s"] for _, r in rows if r.get("online_s") is not None]
        day = [r["level_med"] for _, r in rows if r.get("level_med") is not None and (r.get("night") or 0) < 50]
        night = [r["level_med"] for _, r in rows if r.get("level_med") is not None and (r.get("night") or 0) >= 50]
        det = collections.defaultdict(float)
        for _, r in rows:
            for k, v in r.items():
                if k.startswith("det.") and k.endswith(".any"):
                    det[k.split(".")[1]] += v
        return {
            "minutes": len(rows), "online_pct": round(float(np.mean(on)), 1) if on else None,
            "drops": sum(r.get("drops", 0) for _, r in rows), "net_drop": sum(r.get("net_drop", 0) for _, r in rows),
            "reconnects": sum(r.get("reconnects", 0) for _, r in rows), "clipped": sum(r.get("clipped", 0) for _, r in rows),
            "level_day": round(float(np.median(day)), 1) if day else None,
            "level_night": round(float(np.median(night)), 1) if night else None,
            "events": len(ev), "events_labeled": sum(1 for e in ev if e.get("label")),
            "events_by_reason": dict(collections.Counter(k for e in ev for k in (e.get("reasons") or {}))),
            "events_by_class": dict(collections.Counter((e.get("reasons") or {}).get("class", {}).get("label") for e in ev
                                                        if (e.get("reasons") or {}).get("class"))),
            "alerts": len(al), "alert_hours": round(alert_s / 3600, 2),
            "det_hit_s": {k: round(v) for k, v in det.items()},
            "cpu_mean": self._agg([r.get("cpu") for _, r in rows], "mean"), "cpu_max": self._agg([r.get("cpu") for _, r in rows], "max"),
            "temp_max": self._agg([r.get("temp") for _, r in rows], "max"),
        }


def health(hub) -> list:
    """Список проверок: (что, статус ok|warn|fail, подробности)."""
    out = []
    add = lambda n, s, d: out.append({"name": n, "status": s, "detail": d})
    st = hub.status()
    s = st.get("stat") or {}
    age = st.get("audio_age")
    add("Звук с микрофона", "ok" if age is not None and age < 3 else "fail",
        f"последний кадр {age} с назад · источник {st.get('source') or '—'}")
    if s.get("rssi"):
        r = s["rssi"]
        add("Сигнал Wi-Fi", "ok" if r > -70 else "warn" if r > -80 else "fail", f"{r} дБм")
    now = time.time()
    rows = hub.stats.rows(now - 3600, now)
    if rows:
        frames = sum(r.get("online_s") or 0 for _, r in rows) / 100 * 60 / 0.032
        lost = sum((r.get("drops") or 0) + (r.get("net_drop") or 0) for _, r in rows)
        pct = 100 * lost / max(1, frames)
        add("Потери звука за час", "ok" if pct < 1 else "warn" if pct < 5 else "fail", f"{pct:.2f}% ({lost} кадров)")
        on = float(np.mean([r["online_s"] for _, r in rows if r.get("online_s") is not None] or [0]))
        add("Звук шёл за час", "ok" if on > 98 else "warn" if on > 80 else "fail", f"{on:.1f}% времени")
        cl = sum(r.get("clipped", 0) for _, r in rows)
        add("Перегрузка (клиппинг) за час", "ok" if cl == 0 else "warn", f"{cl} отсчётов")
    # разрывы архива за сутки
    idx = [(a, hub.archive._dur(i)) for i, (a, _) in enumerate(hub.archive.index)]
    gaps = [(a2 - (a1 + d1)) for (a1, d1), (a2, _) in zip(idx, idx[1:]) if a2 > now - 86400 and a2 - (a1 + d1) > 5]
    add("Разрывы записи за сутки", "ok" if sum(gaps) < 300 else "warn" if sum(gaps) < 3600 else "fail",
        f"{len(gaps)} шт, всего {sum(gaps) / 60:.1f} мин")
    if hub.bulk_problem:
        add("HDD для архива", "fail", hub.bulk_problem)
    elif hub.bulk_dir:
        add("HDD для архива", "ok", f"архив, обзор и звук событий — {hub.bulk_dir}")
    sm = hub.sysmon.hist[-1] if hub.sysmon.hist else {}
    if sm:
        add("SSD (настройки, шаблоны)", "ok" if sm["disk_free_gb"] > 10 else "warn" if sm["disk_free_gb"] > 3 else "fail", f"свободно {sm['disk_free_gb']} ГБ")
        if "hdd_free_gb" in sm:
            add("HDD (архив)", "ok" if sm["hdd_free_gb"] > 30 else "warn" if sm["hdd_free_gb"] > 10 else "fail", f"свободно {sm['hdd_free_gb']} ГБ")
        if sm.get("temp"):
            add("Температура CPU", "ok" if sm["temp"] < 80 else "warn" if sm["temp"] < 90 else "fail", f"{sm['temp']:.0f}°C")
        add("Нагрузка CPU", "ok" if sm["cpu"] < 70 else "warn", f"сервер {sm['cpu']}%, наш сервис {sm['proc_core']}% ядра")
    al = hub.alerts
    stale = {k: round(now - v) for k, v in al.updated.items() if now - v > 180}
    add("Источники тревоги", "ok" if not al.errors and not stale else "warn",
        (f"ошибки: {al.errors}" if al.errors else "") + (f" давно не обновлялись: {stale}" if stale else "") or "обновляются")
    if not al.cfg.get("near"):
        add("Мои районы для «рядом»", "warn", "не заданы — вкладка «События» → «Тревога»")
    y = hub.dets.all["yamnet"]
    if hub.dets.enabled("yamnet"):
        add("Нейросеть YAMNet", "ok" if y.it else "fail", "загружена" + (" и дообучена" if y.head else ", не дообучена") if y.it else (y.error or "не загружена"))
    ev24 = hub.events.query(now - 86400)
    add("Событий за сутки", "ok" if len(ev24) < 150 else "warn", f"{len(ev24)} (много — вероятно, ложные; размечай и добавляй шаблоны)")
    lab = sum(1 for e in hub.events.items.values() if e.get("label"))
    add("Разметка", "ok" if lab >= 50 else "warn", f"размечено событий: {lab} (для честного сравнения алгоритмов нужно 50+)")
    cnt = collections.Counter(t["label"] for t in hub.templates.items.values() if t["enabled"])
    add("Шаблоны", "ok" if cnt.get("ignore", 0) >= 3 and cnt.get("moto", 0) + cnt.get("car", 0) >= 2 else "warn",
        ", ".join(f"{CLS.get(k, k)} {v}" for k, v in cnt.most_common()) + " (нужны мото/машины/фон — против ложных)")
    return out
