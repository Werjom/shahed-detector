"""Алгоритмы обнаружения: работают параллельно на одном звуке, главный — будит, остальные — «в тени».

  A templates — ближайший шаблон (Matcher, уже посчитан в hub)
  B engine    — трекер мотора по физике: ровный «гребень» гармоник вала 80–145 Гц, без скачков оборотов, долго
  C yamnet    — нейросеть YAMNet (Google, AudioSet 521 класс) + своя «голова» на эмбеддингах, обученная на наших метках
  D vote      — голосование: класс засчитывается, если его видят хотя бы двое

Каждый возвращает {"scores": {класс: 0..100}, "best": класс|None, "score": float, "info": {...}}.
Учитывается время работы каждого (мс на шаг) и сколько раз он «сработал бы» за последний час.
"""

import collections
import csv
import logging
import os
import re
import shutil
import time
from pathlib import Path

import numpy as np

log = logging.getLogger("detectors")
MODELS = Path(__file__).resolve().parents[1] / "models"
ATTN = ("shahed", "rocket", "ppo", "moto", "car")


def _best(scores, skip=("ignore",)):
    items = [(v, k) for k, v in scores.items() if k not in skip]
    if not items:
        return None, 0.0
    v, k = max(items)
    return (k if v >= 1 else None), round(float(v), 1)


class Detector:
    name = title = desc = ""

    def __init__(self):
        self.ms = 0.0        # скользящее среднее времени шага
        self.hits = collections.deque(maxlen=20000)  # времена срабатываний (score >= порога)
        self.last = None

    def step(self, ctx) -> dict:
        raise NotImplementedError

    def public(self):
        return {"name": self.name, "title": self.title, "desc": self.desc, "ms": round(self.ms, 2),
                "core_pct": round(self.ms / 500 * 100, 2), "hits_1h": sum(1 for t in self.hits if t > time.time() - 3600) / 2,
                "last": self.last}


# --- A: шаблоны ---------------------------------------------------------------

class TemplatesDet(Detector):
    name, title = "templates", "A · Шаблоны"
    desc = "Ищет самый похожий кусок среди твоих шаблонов. Понятный, учится сразу, потом переносится на ESP."

    def step(self, ctx):
        res = ctx["match"]
        b = res.get("best")
        scores = dict(res.get("classes") or {})
        best, sc = _best(scores)
        return {"scores": scores, "best": best, "score": sc,
                "info": {"template": b["name"] if b else None, "template_score": b["score"] if b else None}}


# --- B: трекер мотора --------------------------------------------------------------

class EngineDet(Detector):
    name, title = "engine", "B · Трекер мотора"
    desc = ("Правила из физики: ровный «гребень» гармоник с частотой вала 80–145 Гц (лопасти ×2), без скачков оборотов, "
            "дольше 10 с, плавный Доплер. Мотоцикл/машина — тот же гребень, но обороты скачут. Обучения не требует.")

    def __init__(self):
        super().__init__()
        self.h = collections.deque(maxlen=80)  # 40 с по 0,5 с

    @staticmethod
    def fold(f0):
        g = f0
        while g >= 160:
            g /= 2
        while g < 75:
            g *= 2
        return g

    def step(self, ctx):
        L = ctx["live"]
        eng = bool(L["harm"] >= 10 and L.get("hcount", 0) >= 50)
        self.h.append({"eng": eng, "shaft": self.fold(L["f0"]), "level": L["level"]})
        # длина текущего «мотора» с конца (допускаем 1 пропуск подряд)
        run, gap = [], 0
        for f in reversed(self.h):
            if f["eng"]:
                run.append(f)
                gap = 0
            else:
                gap += 1
                if gap > 1:
                    break
        run.reverse()
        run_s = len(run) / 2
        info = {"engine": eng, "run_s": run_s}
        if len(run) < 4:
            scores = {"shahed": 0.0, "moto": 0.0, "ignore": 100.0}
            return {"scores": scores, "best": None, "score": 0.0, "info": info}
        sh = np.array([f["shaft"] for f in run[-40:]])
        d = 12 * np.log2(sh[1:] / sh[:-1])
        d = d[np.abs(np.abs(d) - 12) > 1.5]           # октавные перескоки оценки — не считаем
        stab = float(np.median(np.abs(d))) if len(d) else 0.0
        jumps = int(np.sum(np.abs(d) > 1.0))            # скачки оборотов (газ, передачи)
        shaft = float(np.median(sh))
        slope = float(12 * np.log2(sh[-1] / sh[0]) / max(0.5, (len(sh) - 1) / 2)) if len(sh) > 1 else 0.0
        band = 1.0 if 80 <= shaft <= 145 else max(0.0, 1 - min(abs(shaft - 80), abs(shaft - 145)) / 30)
        stab_f = float(np.clip(1 - (stab - 0.15) / 0.5, 0, 1))
        jump_f = max(0.0, 1 - jumps / 3)
        dur_f = min(1.0, run_s / 12)
        shahed = 100 * dur_f * stab_f * jump_f * band
        moto = 100 * min(1.0, run_s / 4) * (1 - stab_f * jump_f)
        scores = {"shahed": round(shahed, 1), "moto": round(moto, 1), "ignore": round(max(0.0, 100 - max(shahed, moto)), 1)}
        best, sc = _best(scores)
        info.update({"shaft_hz": round(shaft, 1), "stab": round(stab, 2), "jumps": jumps, "slope": round(slope, 2),
                     "trend": "приближается" if slope > 0.05 else "удаляется" if slope < -0.05 else "—"})
        return {"scores": scores, "best": best, "score": sc, "info": info}


# --- C: YAMNet ---------------------------------------------------------------------

GROUPS = {  # AudioSet -> наши классы (для работы «из коробки», пока нет своей головы)
    "ppo": r"^(Explosion|Gunshot, gunfire|Machine gun|Fusillade|Artillery fire|Cap gun|Fireworks|Firecracker|Burst, pop|Boom|Eruption)$",
    "shahed": r"^(Propeller, airscrew|Aircraft engine|Light engine \(high frequency\)|Aircraft|Fixed-wing aircraft, airplane|Motorboat, speedboat|Boat, Water vehicle|Lawn mower|Chainsaw|Buzz)$",
    "moto": r"^(Motorcycle)$",
    "car": r"^(Car|Vehicle|Motor vehicle \(road\)|Car passing by|Traffic noise, roadway noise|Truck|Bus|Race car, auto racing|Accelerating, revving, vroom|Idling|Vehicle horn, car horn, honking|Tire squeal|Skidding)$",
}


def yam_norm(x: np.ndarray) -> np.ndarray:
    """Выравнивание громкости перед YAMNet: она обучена на обычных записях, а наш поток тихий
    (фон около −58 дБFS) — без этого тихие удары и далёкие звуки она считает «тишиной».
    Поднимаем до −28 дБFS по RMS, но не больше чем на +30 дБ и без перегруза."""
    rms = float(np.sqrt(np.mean(x * x))) + 1e-9
    g = min(10 ** (30 / 20), 10 ** (-28 / 20) / rms)
    y = x * max(1.0, g)
    return np.clip(y, -1, 1)


class YamnetDet(Detector):
    name, title = "yamnet", "C · Нейросеть YAMNet"
    desc = ("Нейросеть Google, обученная на 2 млн роликов (521 класс звуков): сразу узнаёт птиц, голоса, машины, "
            "выстрелы, взрывы. «Шахеда» в ней нет — поэтому поверх её эмбеддингов учится своя голова на твоих метках.")

    def __init__(self, data_dir: Path):
        super().__init__()
        self.data_dir = data_dir
        self.it = None
        self.names = []
        self.group_idx = {}
        self.head = None
        self.head_info = None
        self.loaded = False
        self.error = None

    def load(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            self.it, self.inp, self.o_scores, self.o_emb = self._make()
            with open(MODELS / "yamnet_class_map.csv") as f:
                self.names = [r["display_name"] for r in csv.DictReader(f)]
            for g, rx in GROUPS.items():
                self.group_idx[g] = [i for i, n in enumerate(self.names) if re.match(rx, n)]
            self._load_head()
        except Exception as e:
            self.error = repr(e)
            log.exception("YAMNet не загрузилась")

    @staticmethod
    def _make():
        from ai_edge_litert.interpreter import Interpreter
        it = Interpreter(model_path=str(MODELS / "yamnet.tflite"), num_threads=1)
        inp = it.get_input_details()[0]["index"]
        it.resize_tensor_input(inp, [15600])
        it.allocate_tensors()
        outs = it.get_output_details()
        return it, inp, outs[0]["index"], outs[1]["index"]

    def infer(self, x: np.ndarray, rt=None):
        """x: float32 15600 -> (scores 521, emb 1024). rt — свой экземпляр (для обучения в другом потоке)."""
        it, inp, o_s, o_e = rt or (self.it, self.inp, self.o_scores, self.o_emb)
        it.set_tensor(inp, x.astype(np.float32))
        it.invoke()
        return it.get_tensor(o_s).reshape(-1), it.get_tensor(o_e).reshape(-1)

    def _load_head(self):
        p = self.data_dir / "yamnet_head.npz"
        if p.exists():
            z = np.load(p, allow_pickle=True)
            self.head = {k: z[k] for k in ("W", "b", "mu", "sd")}
            self.head["classes"] = list(z["classes"])
            self.head_info = z["info"].item()

    def step(self, ctx):
        self.load()
        if not self.it:
            return {"scores": {}, "best": None, "score": 0.0, "info": {"error": self.error}}
        x = yam_norm(ctx["window"][-15600:].astype(np.float32) / 32768.0)
        s, emb = self.infer(x)
        zs = {g: float(s[idx].max() * 100) if idx else 0.0 for g, idx in self.group_idx.items()}
        top = np.argsort(s)[::-1][:3]
        info = {"top": [f"{self.names[i]} {s[i] * 100:.0f}%" for i in top], "mode": "из коробки"}
        scores = dict(zs)
        if self.head:
            e = (emb - self.head["mu"]) / self.head["sd"]
            z = self.head["W"] @ e + self.head["b"]
            p = np.exp(z - z.max())
            p /= p.sum()
            for c, v in zip(self.head["classes"], p):
                scores[c] = float(v * 100)
            info["mode"] = "дообучена"
        scores = {k: round(v, 1) for k, v in scores.items()}
        scores.setdefault("ignore", round(max(0.0, 100 - max([v for k, v in scores.items() if k != "ignore"] or [0])), 1))
        best, sc = _best(scores)
        return {"scores": scores, "best": best, "score": sc, "info": info}

    # --- обучение головы ------------------------------------------------------

    def train(self, samples):
        """samples: [(pcm int16, label, source_id)] -> обучает softmax-регрессию на эмбеддингах."""
        self.load()
        if not self.it:
            raise RuntimeError(self.error or "модель не загружена")
        rt = self._make()  # отдельный экземпляр: живой анализ продолжает работать параллельно
        X, Y, G = [], [], []
        for pcm, lab, src in samples:
            x = pcm.astype(np.float32) / 32768.0
            if len(x) < 15600:
                x = np.pad(x, (0, 15600 - len(x)))
            wins = [x[i:i + 15600] for i in range(0, len(x) - 15600 + 1, 8000)]
            lv = np.array([10 * np.log10(np.mean(w * w) + 1e-12) for w in wins])
            if lab == "ignore" or len(wins) <= 2:
                keep = np.ones(len(wins), bool)
            elif lab in ("ppo", "rocket"):  # взрывные: только сам удар, как и в шаблонах
                keep = lv >= lv.max() - 6
            else:
                keep = lv >= np.percentile(lv, 90) - 12
            for w, k in zip(wins, keep):
                if k:
                    X.append(self.infer(yam_norm(w), rt)[1])
                    Y.append(lab)
                    G.append(src)
        cnt = collections.Counter(Y)
        classes = sorted(c for c, n in cnt.items() if n >= 5)
        if len(classes) < 2:
            raise RuntimeError(f"мало данных: нужно ≥2 классов по ≥5 окон, есть {dict(cnt)}")
        m = np.isin(Y, classes)
        X, Y, G = np.array(X)[m], np.array(Y)[m], np.array(G)[m]
        mu, sd = X.mean(0), X.std(0) + 1e-6
        Xn = (X - mu) / sd
        yi = np.array([classes.index(c) for c in Y])
        # проверка на отложенных источниках (не на окнах из тех же записей)
        rng = np.random.default_rng(0)
        srcs = np.unique(G)
        test_src = set(rng.choice(srcs, max(1, len(srcs) // 5), replace=False)) if len(srcs) >= 5 else set()
        te = np.array([g in test_src for g in G])
        W, b = self._fit(Xn[~te], yi[~te], len(classes))
        acc = None
        if te.any():
            pred = np.argmax(Xn[te] @ W.T + b, axis=1)
            acc = round(float(np.mean(pred == yi[te])) * 100, 1)
        W, b = self._fit(Xn, yi, len(classes))  # финальная — на всём
        info = {"trained": time.time(), "n": int(len(Y)), "per_class": {c: int(np.sum(Y == c)) for c in classes},
                "holdout_acc": acc, "holdout_n": int(te.sum()), "sources": int(len(srcs))}
        np.savez(self.data_dir / "yamnet_head.npz", W=W, b=b, mu=mu, sd=sd, classes=np.array(classes), info=np.array(info))
        self._load_head()
        return info

    @staticmethod
    def _fit(X, y, k, epochs=300, lr=0.1, l2=1e-2):
        n, d = X.shape
        W, b = np.zeros((k, d)), np.zeros(k)
        Y = np.eye(k)[y]
        wts = (1 / np.sqrt(np.bincount(y, minlength=k)[y]))  # мягкая балансировка: редкие классы не раздуваем
        wts = wts / wts.mean()
        for _ in range(epochs):
            z = X @ W.T + b
            p = np.exp(z - z.max(1, keepdims=True))
            p /= p.sum(1, keepdims=True)
            g = (p - Y) * wts[:, None] / n
            W -= lr * (g.T @ X + l2 * W)
            b -= lr * g.sum(0)
        return W, b

    def public(self):
        d = super().public()
        d["model"] = {"loaded": bool(self.it), "error": self.error, "head": self.head_info,
                      "head_classes": self.head["classes"] if self.head else None}
        return d


# --- D: голосование ------------------------------------------------------------------

class VoteDet(Detector):
    name, title = "vote", "D · Голосование"
    desc = "Класс засчитывается, только если его видят хотя бы двое из включённых A/B/C (берётся второй по силе голос)."

    def step(self, ctx):
        others = [r for n, r in ctx["results"].items() if n != "vote"]
        labels = {k for r in others for k in r["scores"]}
        scores = {}
        for k in labels:
            v = sorted((r["scores"].get(k, 0.0) for r in others), reverse=True)
            scores[k] = round(v[1] if len(v) >= 2 else (v[0] if v else 0.0), 1)
        best, sc = _best(scores)
        return {"scores": scores, "best": best, "score": sc, "info": {"voters": len(others)}}


# --- менеджер ---------------------------------------------------------------------------

class Detectors:
    def __init__(self, data_dir: Path, settings):
        self.settings = settings
        c = settings.d.setdefault("detectors", {})
        c.setdefault("main", "templates")
        en = c.setdefault("enabled", {})
        for k, v in {"templates": True, "engine": True, "yamnet": True, "vote": False}.items():
            en.setdefault(k, v)
        self.cfg = c
        self.all = {"templates": TemplatesDet(), "engine": EngineDet(), "yamnet": YamnetDet(data_dir), "vote": VoteDet()}
        self.results = {}

    def enabled(self, name):
        return self.cfg["enabled"].get(name, False) or name == self.cfg["main"]

    def step(self, match_res, window, threshold, now, match_ms=0.0) -> dict:
        ctx = {"match": match_res, "live": match_res["live"], "window": window, "results": {}}
        for name in ("templates", "engine", "yamnet", "vote"):
            if not self.enabled(name):
                continue
            det = self.all[name]
            t = time.perf_counter()
            try:
                r = det.step(ctx)
            except Exception as e:
                log.exception("детектор %s", name)
                r = {"scores": {}, "best": None, "score": 0.0, "info": {"error": repr(e)}}
            dt = (time.perf_counter() - t) * 1000 + (match_ms if name == "templates" else 0.0)  # A = само сравнение
            det.ms = det.ms * 0.95 + dt * 0.05 if det.ms else dt
            det.last = r
            if r["best"] in ATTN and r["score"] >= threshold:
                det.hits.append(now)
            ctx["results"][name] = r
        self.results = ctx["results"]
        return self.results

    def main_best(self, match_res):
        """Лучший результат главного алгоритма в формате match_res["best"] (для событий)."""
        m = self.cfg["main"]
        if m == "templates":
            return match_res.get("best")
        r = self.results.get(m)
        if not r or not r["best"]:
            return None
        return {"label": r["best"], "score": r["score"], "name": self.all[m].title, "id": None}

    def state(self):
        return {"main": self.cfg["main"], "enabled": {k: self.enabled(k) for k in self.all},
                "list": [self.all[k].public() for k in self.all]}

    def update(self, d):
        if d.get("main") in self.all:
            self.cfg["main"] = d["main"]
        for k, v in (d.get("enabled") or {}).items():
            if k in self.all:
                self.cfg["enabled"][k] = bool(v)
                if not v:
                    self.all[k].last = None
        self.settings.save()


# --- нагрузка на сервер -------------------------------------------------------------

class SysMon:
    def __init__(self, data_dir: Path, bulk_dir: Path | None = None):
        self.data_dir = data_dir
        self.bulk_dir = bulk_dir
        self.hist = collections.deque(maxlen=300)  # 10 мин по 2 с
        self._prev = None
        self.cores = os.cpu_count() or 1

    @staticmethod
    def _cpu_times():
        with open("/proc/stat") as f:
            v = [int(x) for x in f.readline().split()[1:]]
        idle = v[3] + v[4]
        return sum(v), idle

    @staticmethod
    def _proc_times():
        with open("/proc/self/stat") as f:
            v = f.read().rsplit(")", 1)[1].split()
        return int(v[11]) + int(v[12])  # utime + stime, тики

    @staticmethod
    def _temp():
        best = None
        for p in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
            try:
                t = int(p.read_text()) / 1000
                best = t if best is None else max(best, t)
            except Exception:
                pass
        return best

    def sample(self):
        tot, idle = self._cpu_times()
        pt, now = self._proc_times(), time.time()
        s = {"t": now}
        if self._prev:
            ptot, pidle, ppt, pnow = self._prev
            dt = tot - ptot
            s["cpu"] = round(100 * (1 - (idle - pidle) / dt), 1) if dt else 0.0
            hz = os.sysconf("SC_CLK_TCK")
            s["proc"] = round(100 * (pt - ppt) / hz / (now - pnow) / self.cores, 1)   # % от всего CPU
            s["proc_core"] = round(100 * (pt - ppt) / hz / (now - pnow), 1)          # % одного ядра
        self._prev = (tot, idle, pt, now)
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":")
                mem[k] = int(v.split()[0])
        s["mem_used_pct"] = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
        with open("/proc/self/status") as f:
            s["rss_mb"] = round(int(next(l for l in f if l.startswith("VmRSS")).split()[1]) / 1024, 1)
        s["load"] = [round(x, 2) for x in os.getloadavg()]
        s["temp"] = self._temp()
        du = shutil.disk_usage(self.data_dir)
        s["disk_free_gb"] = round(du.free / 1e9, 1)
        s["disk_used_pct"] = round(100 * du.used / du.total, 1)
        if self.bulk_dir:
            db = shutil.disk_usage(self.bulk_dir)
            s["hdd_free_gb"] = round(db.free / 1e9, 1)
            s["hdd_used_pct"] = round(100 * db.used / db.total, 1)
        s["mem_total_gb"] = round(mem["MemTotal"] / 1024 / 1024, 1)
        if "cpu" in s:
            self.hist.append(s)
        return s

    def state(self):
        return {"now": self.hist[-1] if self.hist else None, "cores": self.cores,
                "hist": [{"t": h["t"], "cpu": h["cpu"], "proc": h["proc"]} for h in self.hist]}
