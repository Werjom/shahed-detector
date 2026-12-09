"""Шаблоны: именованные куски звука с классом и набором отпечатков + сравнение в реальном времени."""

import collections
import json
import re
import time
from pathlib import Path

import numpy as np

from . import dsp
from . import fingerprint as fp

CLASS_COLORS = {"shahed": "#f25555", "rocket": "#c77dff", "ppo": "#f5a524", "moto": "#4ea8ff",
                "car": "#2ec4b6", "other": "#9aa3b5", "ignore": "#3ecf8e"}


class TemplateStore:
    def __init__(self, root: Path):
        self.dir = root / "templates"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.items = {}
        self.version = 0
        for p in sorted(self.dir.glob("*.json")):
            t = json.loads(p.read_text())
            self.items[t["id"]] = t
            wav = self.dir / f"{t['id']}.wav"
            if t.get("fp_version") != fp.FP_VERSION and wav.exists():  # признаки поменялись — пересчитать
                t["frames"] = fp.fingerprints(dsp.read_wav(wav))
                t["fp_version"] = fp.FP_VERSION
                self._save(t)

    def _save(self, t):
        (self.dir / f"{t['id']}.json").write_text(json.dumps(t, ensure_ascii=False))
        self.version += 1

    def _new_id(self, name):
        base = re.sub(r"[^a-z0-9]+", "-", name.lower().encode("ascii", "ignore").decode()).strip("-")[:20]
        return f"{time.strftime('%Y%m%d-%H%M%S')}-{base or 't'}-{len(self.items)}"

    def create(self, pcm: np.ndarray, name: str, label: str, source: dict):
        frames = fp.fingerprints(pcm)
        t = {"id": self._new_id(name), "name": name, "label": label, "enabled": True, "created": time.time(),
             "dur": round(len(pcm) / dsp.SR, 2), "source": source, "frames": frames, "fp_version": fp.FP_VERSION}
        dsp.write_wav(self.dir / f"{t['id']}.wav", pcm)
        self.items[t["id"]] = t
        self._save(t)
        return t

    def update(self, tid, **kw):
        t = self.items.get(tid)
        if not t:
            return None
        t.update({k: v for k, v in kw.items() if k in ("name", "label", "enabled")})
        self._save(t)
        return t

    def delete(self, tid):
        self.items.pop(tid, None)
        for ext in ("json", "wav", "png"):
            (self.dir / f"{tid}.{ext}").unlink(missing_ok=True)
        self.version += 1

    def summary(self, t):
        fr = t["frames"]
        return {k: t[k] for k in ("id", "name", "label", "enabled", "dur", "source", "created")} | {
            "n": len(fr),
            "f0": round(float(np.median([f["f0"] for f in fr])), 1),
            "harm": round(float(np.median([f["harm"] for f in fr])), 1),
            "hcount": round(float(np.median([f.get("hcount", 0) for f in fr])), 1),
            "n_active": len(Matcher.active_frames(t)),
        }

    def png(self, tid) -> bytes:
        p = self.dir / f"{tid}.png"
        if not p.exists():
            p.write_bytes(dsp.spectrogram_png(dsp.read_wav(self.dir / f"{tid}.wav"), height_scale=2))
        return p.read_bytes()


TRANSIENT = {"ppo", "rocket"}            # взрывы/выстрелы: не бывают на уровне фона
ENGINE = {"shahed", "moto", "car", "other"}


def quiet_factor(label, excess, engine_like):
    """Поправка на громкость: отпечаток от уровня не зависит, поэтому тишина «похожа» на громкий взрыв.
    excess — насколько живой звук громче фона (дБ)."""
    if label in TRANSIENT and excess < 6:
        return 0.4 + 0.1 * max(0.0, excess)
    if label in ENGINE and not engine_like and excess < 4:
        return 0.6 + 0.1 * max(0.0, excess)
    return 1.0


class Matcher:
    """Живой поток -> отпечатки каждые 0,5 с -> сравнение со всеми включёнными шаблонами."""

    def __init__(self, store: TemplateStore):
        self.store = store
        self.tracker = fp.Tracker()
        self._ver = -1
        self.history = collections.deque(maxlen=720)  # 6 минут по 0,5 с
        self.run_label, self.run_since = None, time.time()
        self.threshold = 40.0
        self.last = None
        self.bg = collections.deque(maxlen=120)  # уровни за 60 с -> фон

    QUIET_DB = 12  # кадры тише громкой части шаблона на столько дБ — это фон вокруг звука, их не сравниваем

    PEAK_DB = 6    # у взрывных классов (ППО, ракета) — только сам удар: не тише пика шаблона больше чем на столько

    @classmethod
    def active_frames(cls, t):
        """Индексы кадров шаблона, участвующих в сравнении. У «Игнорировать» — все (там тишина и есть суть).
        Длинный шаблон ППО — это секунда взрыва и десятки секунд речи/собак/ветра вокруг; сравнивать надо удар."""
        fr = t["frames"]
        if t["label"] == "ignore" or len(fr) < 3:
            return list(range(len(fr)))
        lv = [f["level"] for f in fr]
        if t["label"] in TRANSIENT:
            return [i for i, v in enumerate(lv) if v >= max(lv) - cls.PEAK_DB]
        top = float(np.percentile(lv, 90))
        return [i for i, v in enumerate(lv) if v >= top - cls.QUIET_DB]

    def _rebuild(self):
        rows, owner = [], []
        for t in self.store.items.values():
            if not t["enabled"]:
                continue
            for i in self.active_frames(t):
                rows.append(fp.to_vec(t["frames"][i]))
                owner.append((t["id"], i))
        self.M = np.array(rows) if rows else np.zeros((0, fp.N_MEL + 6))
        self.owner = owner
        self._ver = self.store.version

    def evaluate(self, pcm: np.ndarray, bg_level: float | None = None) -> dict:
        """Оценка участка записи: каждый отпечаток против всех шаблонов."""
        if self._ver != self.store.version:
            self._rebuild()
        frames = fp.fingerprints(pcm)
        out = {"n": len(frames), "templates": [], "classes": {}, "timeline": [], "features": {}}
        if not frames:
            return out
        V = np.array([fp.to_vec(f) for f in frames])
        bg = bg_level if bg_level is not None else float(np.percentile([f["level"] for f in frames], 20))
        qf = [(f["level"] - bg, f["harm"] >= 10 and f.get("hcount", 0) >= 50) for f in frames]
        feats = {k: [f[k] for f in frames] for k in ("level", "f0", "harm", "hcount", "stab", "slope", "onsets", "crest")}
        tonal = [f["harm"] > 8 for f in frames]
        out["features"] = {
            "level_max": round(max(feats["level"]), 1), "level_med": round(float(np.median(feats["level"])), 1),
            "f0_med": round(float(np.median([f for f, t in zip(feats["f0"], tonal) if t])), 1) if any(tonal) else None,
            "tonal_share": round(100 * sum(tonal) / len(tonal)),
            **{k: round(float(np.median(feats[k])), 2) for k in ("harm", "hcount", "stab", "slope", "onsets", "crest")}}
        if not len(self.M):
            return out
        per = {}  # tid -> массив лучших score по кадрам участка
        for v, (exc, eng) in zip(V, qf):
            d = fp.distances(v, self.M)
            best = {}
            for (tid, _), dist in zip(self.owner, d):
                if tid not in best or dist < best[tid]:
                    best[tid] = dist
            for tid, dist in best.items():
                per.setdefault(tid, []).append(float(fp.score(dist)) * quiet_factor(self.store.items[tid]["label"], exc, eng))
        for tid, sc in per.items():
            t = self.store.items[tid]
            out["templates"].append({"id": tid, "name": t["name"], "label": t["label"],
                                     "median": round(float(np.median(sc)), 1), "max": round(max(sc), 1),
                                     "above": round(100 * np.mean(np.array(sc) >= self.threshold))})
        out["templates"].sort(key=lambda r: -r["median"])
        for r in out["templates"]:
            out["classes"][r["label"]] = max(out["classes"].get(r["label"], 0), r["median"])
        for i in range(len(frames)):
            tid = max(per, key=lambda k: per[k][i])
            s = per[tid][i]
            out["timeline"].append({"label": self.store.items[tid]["label"] if s >= self.threshold else None,
                                    "score": round(s, 1)})
        return out

    def step(self, window: np.ndarray, now: float) -> dict:
        if self._ver != self.store.version:
            self._rebuild()
        live = self.tracker.push(fp.frame_features(window))
        bg = float(np.median(self.bg)) if len(self.bg) >= 20 else live["level"]
        self.bg.append(live["level"])
        live["excess"] = round(live["level"] - bg, 1)
        engine_like = live["harm"] >= 10 and live.get("hcount", 0) >= 50
        res = {"t": now, "live": live, "ranking": [], "classes": {}, "best": None}
        if len(self.M):
            d = fp.distances(fp.to_vec(live), self.M)
            best_of = {}
            for (tid, i), dist in zip(self.owner, d):
                if tid not in best_of or dist < best_of[tid][0]:
                    best_of[tid] = (dist, i)
            ranking = sorted(({"id": tid, "frame": v[1],
                               "score": round(float(fp.score(v[0])) * quiet_factor(
                                   self.store.items[tid]["label"], live["excess"], engine_like), 1)}
                              for tid, v in best_of.items()), key=lambda r: -r["score"])
            res["ranking"] = ranking
            for r in ranking:
                lab = self.store.items[r["id"]]["label"]
                res["classes"][lab] = max(res["classes"].get(lab, 0), r["score"])
            top = ranking[0]
            t = self.store.items[top["id"]]
            res["best"] = {"id": top["id"], "name": t["name"], "label": t["label"], "score": top["score"],
                           "shape": t["frames"][top["frame"]]["shape"], "f0": t["frames"][top["frame"]]["f0"]}

        lab = res["best"]["label"] if res["best"] and res["best"]["score"] >= self.threshold else None
        if lab != self.run_label:
            self.run_label, self.run_since = lab, now
        res["run"] = {"label": lab, "sec": round(now - self.run_since, 1)}
        res["threshold"] = self.threshold
        self.history.append({"t": round(now, 1), "label": lab,
                             "score": res["best"]["score"] if res["best"] else 0})
        self.last = res
        return res
