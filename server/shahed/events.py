"""События: короткие участки, на которые стоит обратить внимание, + режимы день/ночь.

Каждые 0,5 с детектор смотрит на результат сравнения и признаки и решает, есть ли повод:
  class   — лучший шаблон из «внимательного» класса выше порога режима
  loud    — уровень выше фона (медиана за 60 с) на loud_db
  impulse — резкие импульсы (хлопки, выстрелы)
  tonal   — ровный гул с гармониками (мотор?), даже если шаблона нет
Поводы, идущие подряд (разрыв ≤ 3 с), склеиваются в одно событие (не длиннее 60 с) с запасом 2 с по краям.
Звук события сохраняется копией в events/ГГГГММ/<id>.ogg (Opus 48k) — живёт дольше архива.
"""

import collections
import json
import logging
import subprocess
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from . import dsp

log = logging.getLogger("events")

_COMMON = {  # по режимам одинаковое по умолчанию, но настраивается отдельно для дня и ночи
    "class_hold_s": 1.0,      # класс держится столько секунд подряд
    "loud": True,             # повод «громко»
    "loud_min_level": -70.0,  # и сам звук не тише, дБFS
    "impulse": True,          # повод «хлопки»
    "impulse_min": 2.0,       # хлопков в секунду
    "impulse_excess": 6.0,    # и громче фона на, дБ
    "tonal": True,            # повод «гул мотора без шаблона»
    "tonal_hold_s": 3.0,      # держится, с
    "tonal_harm": 12.0,       # выраженность гребня гармоник, дБ
    "tonal_hcount": 60.0,     # доля видимых гармоник, %
}
MODE_DEFAULTS = {
    "day": {"threshold": 75, "loud_db": 18.0, "class_excess": 6.0, "classes": ["shahed", "rocket", "ppo"], **_COMMON},
    "night": {"threshold": 62, "loud_db": 12.0, "class_excess": 4.0, "classes": ["shahed", "rocket", "ppo", "moto", "car"], **_COMMON},
}
EVENT_DEFAULTS = {
    "gap_s": 3.0,       # поводы с разрывом не больше — одно событие
    "pre_s": 2.0,       # запас звука до
    "post_s": 2.0,      # и после
    "max_len_s": 60.0,  # длиннее — режем на несколько
    "min_hits": 2,      # событие только из «громко/хлопков» короче стольких окон по 0,5 с — щелчок, не событие
}


class Modes:
    """Режим: auto (по часам) / day / night. Хранится в settings["modes"]."""

    def __init__(self, settings):
        self.settings = settings
        d = settings.d.setdefault("modes", {})
        d.setdefault("setting", "auto")
        d.setdefault("night_from", 22)
        d.setdefault("night_to", 7)
        for k, v in MODE_DEFAULTS.items():
            d.setdefault(k, {})
            for kk, vv in v.items():
                d[k].setdefault(kk, vv)
        self.d = d

    alert_active = staticmethod(lambda: False)  # подменяет hub: идёт ли официальная тревога

    def boosted(self) -> bool:
        """Авто-режим + тревога + «во время тревоги чувствительнее» -> ночные настройки."""
        return self.d["setting"] == "auto" and self.alert_active() and self.settings.d.get("alerts", {}).get("boost", True)

    def current(self, now=None) -> str:
        if self.d["setting"] in ("day", "night"):
            return self.d["setting"]
        if self.boosted():
            return "night"
        h = datetime.fromtimestamp(now or time.time()).hour
        a, b = self.d["night_from"], self.d["night_to"]
        night = (h >= a or h < b) if a > b else (a <= h < b)
        return "night" if night else "day"

    def params(self, mode=None):
        return self.d[mode or self.current()]

    def state(self):
        return {**self.d, "current": self.current(), "alert": self.alert_active(), "boosted": self.boosted()}

    def update(self, body: dict):
        if body.get("setting") in ("auto", "day", "night"):
            self.d["setting"] = body["setting"]
        for k in ("night_from", "night_to"):
            if k in body:
                self.d[k] = int(body[k]) % 24
        for m in ("day", "night"):
            for k, v in (body.get(m) or {}).items():
                if k in MODE_DEFAULTS[m]:
                    self.d[m][k] = type(MODE_DEFAULTS[m][k])(v) if not isinstance(v, list) else list(v)
        self.settings.save()


class EventStore:
    def __init__(self, root: Path):
        self.dir = root / "events"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.items = {}
        for p in self.dir.glob("*/*.json"):
            try:
                e = json.loads(p.read_text())
                self.items[e["id"]] = e
            except Exception:
                log.exception("битое событие %s", p)

    def _dir(self, e):
        d = self.dir / datetime.fromtimestamp(e["t0"]).strftime("%Y%m")
        d.mkdir(exist_ok=True)
        return d

    def path(self, e, ext):
        return self._dir(e) / f"{e['id']}.{ext}"

    def save(self, e):
        self.path(e, "json").write_text(json.dumps(e, ensure_ascii=False))
        self.items[e["id"]] = e

    def update(self, eid, **kw):
        e = self.items.get(eid)
        if not e:
            return None
        e.update(kw)
        self.save(e)
        return e

    def delete(self, eid):
        e = self.items.pop(eid, None)
        if e:
            for ext in ("json", "ogg", "png"):
                self.path(e, ext).unlink(missing_ok=True)

    def query(self, t0=0, t1=1e12, mode=None, label=None, unreviewed=False):
        out = [e for e in self.items.values() if t0 <= e["t0"] <= t1]
        if mode:
            out = [e for e in out if e["mode"] == mode]
        if label:
            out = [e for e in out if e.get("label") == label or (e.get("best") or {}).get("label") == label]
        if unreviewed:
            out = [e for e in out if not e.get("label")]
        return sorted(out, key=lambda e: -e["t0"])

    def audio(self, e) -> np.ndarray:
        p = self.path(e, "ogg")
        out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-f", "s16le", "-ac", "1", "-ar", str(dsp.SR), "-"],
                             capture_output=True, check=True).stdout
        return np.frombuffer(out, "<i2")

    def png(self, e) -> bytes:
        p = self.path(e, "png")
        if not p.exists():
            p.write_bytes(dsp.spectrogram_png_w(self.audio(e), 480, height_scale=2))
        return p.read_bytes()

    def cleanup(self, days=180):
        cut = time.time() - days * 86400
        for eid in [k for k, e in self.items.items() if e["t0"] < cut]:
            self.delete(eid)


def events_cfg(settings):
    d = settings.d.setdefault("events_cfg", {})
    for k, v in EVENT_DEFAULTS.items():
        d.setdefault(k, v)
    return d


class EventDetector:
    def __init__(self, store, modes, cfg: dict):
        self.store = store
        self.modes = modes
        self.cfg = cfg
        self.bg = collections.deque(maxlen=120)  # уровни за 60 с
        self.cur = None
        self.tonal_run = 0
        self.cls_run, self.cls_last = 0, None

    def step(self, res: dict, now: float, dets: dict | None = None):
        """-> закрытое событие (dict без звука) или None. dets — ответы всех алгоритмов (для сравнения)."""
        mode = self.modes.current(now)
        P = self.modes.params(mode)
        L, b = res["live"], res.get("best")
        bg = float(np.median(self.bg)) if len(self.bg) >= 20 else None
        self.bg.append(L["level"])

        reasons = {}
        excess = L["level"] - bg if bg is not None else 0.0
        engine = L["harm"] >= 10 and L.get("hcount", 0) >= 50  # гул мотора бывает не громче фона
        cls_hit = bool(b and b["label"] in P["classes"] and b["score"] >= P["threshold"] and (
            excess >= P["class_excess"] or (engine and b["label"] in ("shahed", "rocket", "moto", "car"))))
        # класс должен держаться class_hold_s подряд — одиночные всплески не считаем
        self.cls_run = (self.cls_run + 1) if cls_hit and b["label"] == self.cls_last else (1 if cls_hit else 0)
        self.cls_last = b["label"] if cls_hit else None
        if cls_hit and self.cls_run >= max(1, round(P["class_hold_s"] * 2)):
            reasons["class"] = {"label": b["label"], "name": b["name"], "score": b["score"]}
        if P["loud"] and bg is not None and L["level"] - bg >= P["loud_db"] and L["level"] > P["loud_min_level"]:
            reasons["loud"] = round(L["level"] - bg, 1)
        if P["impulse"] and L["onsets"] >= P["impulse_min"] and L["crest"] >= 12 and excess >= P["impulse_excess"]:
            reasons["impulse"] = L["onsets"]
        tonal = L["harm"] >= P["tonal_harm"] and L.get("hcount", 0) >= P["tonal_hcount"] and L.get("stab", 3) < 0.5 \
            and 60 <= L["f0"] <= 400
        self.tonal_run = self.tonal_run + 1 if tonal else 0
        if P["tonal"] and self.tonal_run >= max(1, round(P["tonal_hold_s"] * 2)):
            reasons["tonal"] = round(L["f0"])

        E = self.cfg
        closed = None
        if self.cur and (now - self.cur["last"] > E["gap_s"] or now - self.cur["start"] > E["max_len_s"]):
            closed = self._close()
        if reasons:
            if not self.cur:
                self.cur = {"start": now - (P["tonal_hold_s"] if "tonal" in reasons else 1.0), "last": now, "reasons": {},
                            "hits": 0, "peak": -120.0, "bg": bg, "best": None, "mode": mode, "dets": {}}
            c = self.cur
            c["last"] = now
            c["hits"] += 1
            c["peak"] = max(c["peak"], L["level"])
            for k, v in reasons.items():
                if k == "loud":
                    c["reasons"][k] = max(c["reasons"].get(k, 0), v)
                elif k == "impulse":
                    c["reasons"][k] = c["reasons"].get(k, 0) + v / 2  # ~ импульсов всего
                else:
                    c["reasons"][k] = v if k != "class" or v["score"] >= c["reasons"].get(k, {}).get("score", 0) \
                        else c["reasons"][k]
            if b and (not c["best"] or b["score"] > c["best"]["score"]):
                c["best"] = {"label": b["label"], "name": b["name"], "score": b["score"], "id": b.get("id")}
        if self.cur and dets:  # что каждый алгоритм видел за время события (максимум по неигнор-классам)
            for n, r in dets.items():
                if r.get("best") and r["score"] > self.cur["dets"].get(n, {}).get("score", -1):
                    self.cur["dets"][n] = {"label": r["best"], "score": r["score"]}
        return closed

    def _close(self):
        c, self.cur = self.cur, None
        if c["hits"] < self.cfg["min_hits"] and set(c["reasons"]) <= {"loud", "impulse"}:
            return None  # одиночный щелчок — не событие
        t0, t1 = c["start"] - self.cfg["pre_s"], c["last"] + self.cfg["post_s"]
        eid = datetime.fromtimestamp(t0).strftime("%Y%m%d-%H%M%S")
        n = 1
        while self.store is not None and eid in self.store.items:
            eid = eid.split("_")[0] + f"_{n}"
            n += 1
        r = c["reasons"]
        if "impulse" in r:
            r["impulse"] = int(round(r["impulse"]))
        return {"id": eid, "t0": round(t0, 2), "t1": round(t1, 2), "dur": round(t1 - t0, 1), "mode": c["mode"],
                "reasons": r, "peak": round(c["peak"], 1), "bg": None if c["bg"] is None else round(c["bg"], 1),
                "best": c["best"], "dets": c["dets"], "label": None, "note": "", "created": time.time()}


def encode_opus(pcm: np.ndarray, path: Path):
    tmp = path.with_suffix(".tmp")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(dsp.SR), "-ac", "1", "-i", "-",
                    "-c:a", "libopus", "-b:a", "48k", "-application", "audio", "-f", "ogg", str(tmp)],
                   input=pcm.astype("<i2").tobytes(), check=True, capture_output=True)
    tmp.replace(path)


def summarize(events: list, modes: Modes) -> list:
    """Сводки по периодам: ночь (night_from..night_to) и день, новые сверху."""
    a, b = modes.d["night_from"], modes.d["night_to"]
    groups = {}
    for e in events:
        dt = datetime.fromtimestamp(e["t0"])
        h = dt.hour
        night = (h >= a or h < b) if a > b else (a <= h < b)
        if night:
            # ночь относим к дате её начала
            d0 = dt.date() if h >= a else datetime.fromtimestamp(e["t0"] - 86400).date()
            key = ("night", d0.isoformat())
        else:
            key = ("day", dt.date().isoformat())
        g = groups.setdefault(key, {"kind": key[0], "date": key[1], "n": 0, "by_class": {}, "by_reason": {},
                                    "labeled": 0, "t0": e["t0"], "t1": e["t1"], "peak": -120})
        g["n"] += 1
        g["t0"], g["t1"] = min(g["t0"], e["t0"]), max(g["t1"], e["t1"])
        g["peak"] = max(g["peak"], e["peak"])
        lab = e.get("label") or ((e.get("reasons") or {}).get("class") or {}).get("label")
        if lab:
            g["by_class"][lab] = g["by_class"].get(lab, 0) + 1
        for k in e["reasons"]:
            g["by_reason"][k] = g["by_reason"].get(k, 0) + 1
        g["labeled"] += bool(e.get("label"))
    return sorted(groups.values(), key=lambda g: -g["t0"])


# --- проверка настроек на записанных признаках (без звука) --------------------------------

class _FixedModes:
    """Режим — как был записан в момент звука; параметры — проверяемые (ещё не сохранённые)."""

    def __init__(self, params):
        self.p = params
        self.cur = "night"

    def current(self, now=None):
        return self.cur

    def params(self, mode=None):
        return self.p[mode or self.cur]


def preview(log, params: dict, cfg: dict) -> list:
    """log: [(t, level, harm, hcount, stab, f0, onsets, crest, label, score, name, mode)] -> события."""
    fm = _FixedModes(params)
    det = EventDetector(None, fm, cfg)
    out = []
    for t, level, harm, hcount, stab, f0, onsets, crest, label, score, name, mode in log:
        fm.cur = mode
        res = {"live": {"level": level, "harm": harm, "hcount": hcount, "stab": stab, "f0": f0, "onsets": onsets, "crest": crest},
               "best": {"label": label, "score": score, "name": name} if label else None}
        e = det.step(res, t)
        if e:
            out.append(e)
    if det.cur:
        e = det._close()
        if e:
            out.append(e)
    return out
