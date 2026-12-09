"""Обработка для прослушивания: полоса, эквалайзер, шумодав, АРУ, громкость, лимитер.

Работает поблочно в реальном времени (STFT 512 / hop 256, задержка 32 мс).
На детектор и клипы не влияет — только на то, что слышно в наушниках (и, по желанию, на водопад).
"""

import copy

import numpy as np

SR = 16000
N = 512
HOP = N // 2
_F = np.fft.rfftfreq(N, 1 / SR)
_F[0] = 1.0
_W = np.sqrt(np.hanning(N + 1)[:N]).astype(np.float64)  # sqrt(периодический Ханн): W²+сдвиг = 1

DEFAULTS = {
    "bypass": False,       # A/B: слушать поток с ESP как есть
    "lowcut": 80,          # Гц, срез низов (0 = выкл)
    "highcut": 8000,       # Гц, срез верхов (8000 = выкл)
    "eq_low": 0.0,         # дБ, полка 150 Гц
    "eq_mid": 0.0,         # дБ, колокол
    "eq_mid_f": 800,       # Гц, центр колокола
    "eq_high": 0.0,        # дБ, полка 3 кГц
    "nr": 0,               # дБ подавления шума (0 = выкл)
    "nr_over": 1.5,        # пересубтракция (агрессивность)
    "nr_smooth": 0.8,      # 0..1 инерция шумодава: больше — меньше «бульканья», но смазывает атаки
    "nr_mode": "auto",     # auto — шум отслеживается сам; profile — снятый кнопкой профиль
    "agc": False,          # автоусиление
    "agc_target": -24,     # дБFS
    "agc_max": 24,         # дБ, максимум подъёма
    "gain": 0.0,           # дБ, итоговое усиление
    "limiter": True,       # мягкий лимитер на выходе
    "wf_proc": False,      # водопад по обработанному сигналу
}


class Processor:
    def __init__(self, params=None):
        self.p = {**DEFAULTS, **(params or {})}
        self.inbuf = np.zeros(N)
        self.ola = np.zeros(HOP)
        self.pending = np.zeros(0)
        self.noise = np.full(len(_F), 1e-6)
        self.psm = np.full(len(_F), 1e-6)
        self.gprev = np.ones(len(_F))
        self._fresh = True
        self.pprev = np.zeros(len(_F))
        self.profile = None
        self._learn = None
        self.agc_gain = 1.0
        self.last_rms_db = -120.0
        self.last_nr_db = 0.0
        self._build_curve()

    # --- параметры -------------------------------------------------------

    def update(self, **kw):
        for k, v in kw.items():
            if k not in DEFAULTS:
                raise KeyError(k)
            t = type(DEFAULTS[k])
            self.p[k] = (v in (True, 1, "1", "true", "on")) if t is bool else t(v)
        self._build_curve()

    def params(self):
        return copy.deepcopy(self.p)

    def _build_curve(self):
        f, p = _F, self.p
        g = np.ones(len(f))
        if p["lowcut"] > 0:
            g /= np.sqrt(1 + (p["lowcut"] / f) ** 8)       # ~24 дБ/окт
        if p["highcut"] < 8000:
            g /= np.sqrt(1 + (f / p["highcut"]) ** 8)
        db = (p["eq_low"] / (1 + (f / 150) ** 2)
              + p["eq_high"] / (1 + (3000 / f) ** 2)
              + p["eq_mid"] * np.exp(-0.5 * (np.log2(f / max(p["eq_mid_f"], 20)) / 0.5) ** 2))
        g *= 10 ** (db / 20)
        g[0] = 0.0
        self.curve = g

    def learn_noise(self, sec=2.0):
        """Снять профиль шума за следующие sec секунд (молчи и не шуми :)."""
        self._learn = {"left": int(sec * SR / HOP), "acc": np.zeros(len(_F)), "n": 0}

    def info(self):
        return {"rms_db": round(self.last_rms_db, 1), "agc_db": round(float(20 * np.log10(self.agc_gain)), 1),
                "nr_db": round(self.last_nr_db, 1), "profile": self.profile is not None,
                "learning": self._learn is not None}

    # --- обработка -------------------------------------------------------

    def _frame(self, frame):
        X = np.fft.rfft(frame * _W)
        P = (X.real ** 2 + X.imag ** 2)

        # отслеживание шума: сглаженная мощность, быстро вниз, медленно вверх (~3 дБ/с)
        if self._fresh:  # первый кадр — стартовая оценка шума, иначе разгон занял бы десятки секунд
            self.psm, self.noise, self._fresh = P.copy(), P.copy(), False
        self.psm = 0.9 * self.psm + 0.1 * P
        down = self.psm < self.noise
        self.noise[down] = 0.8 * self.noise[down] + 0.2 * self.psm[down]
        self.noise[~down] *= 1.0055
        if self._learn:
            L = self._learn
            L["acc"] += P
            L["n"] += 1
            L["left"] -= 1
            if L["left"] <= 0:
                self.profile = L["acc"] / L["n"]
                self._learn = None

        G = self.curve
        p = self.p
        if p["nr"] > 0:
            nz = self.profile if (p["nr_mode"] == "profile" and self.profile is not None) else self.noise
            floor = 10 ** (-p["nr"] / 20)
            # Винер с «decision-directed» оценкой априорного SNR (Эфраим–Малах):
            # меньше «бульканья», чем у простого вычитания спектров
            bias = 1.0 if nz is self.profile else 1.5
            nz = nz * bias * p["nr_over"]
            a = 0.8 + 0.19 * p["nr_smooth"]
            post = P / (nz + 1e-12)
            prio = a * self.gprev ** 2 * self.pprev / (nz + 1e-12) + (1 - a) * np.maximum(post - 1, 0)
            m = np.maximum(prio / (1 + prio), floor)
            self.pprev = P
            self.gprev = m
            self.last_nr_db = float(-20 * np.log10(np.mean(m) + 1e-9))
            G = G * m
        else:
            self.last_nr_db = 0.0
        return np.fft.irfft(X * G, N) * _W

    def process(self, pcm: np.ndarray) -> np.ndarray:
        x = pcm.astype(np.float64) / 32768.0
        self.pending = np.concatenate([self.pending, x])
        out = []
        while len(self.pending) >= HOP:
            hop, self.pending = self.pending[:HOP], self.pending[HOP:]
            self.inbuf = np.concatenate([self.inbuf[HOP:], hop])
            y = self._frame(self.inbuf)
            out.append(self.ola + y[:HOP])
            self.ola = y[HOP:]
        y = np.concatenate(out) if out else np.zeros(0)
        if self.p["bypass"]:
            y = x[: len(y)] if len(y) <= len(x) else np.pad(x, (0, len(y) - len(x)))

        if len(y) and not self.p["bypass"]:
            rms = np.sqrt(np.mean(y * y)) + 1e-9
            if self.p["agc"]:
                want = 10 ** ((self.p["agc_target"] - 20 * np.log10(rms)) / 20)
                want = min(want, 10 ** (self.p["agc_max"] / 20))
                k = 0.5 if want < self.agc_gain else 0.05   # атака быстрая, отпускание медленное
                new = self.agc_gain * (want / self.agc_gain) ** k
                y = y * np.linspace(self.agc_gain, new, len(y))
                self.agc_gain = new
            else:
                self.agc_gain = 1.0
            y = y * 10 ** (self.p["gain"] / 20)
            if self.p["limiter"]:
                a = np.abs(y)
                t = 0.5
                over = a > t
                y[over] = np.sign(y[over]) * (t + (a[over] - t) / (1 + (a[over] - t) / (1 - t)))
        if len(y):
            self.last_rms_db = float(20 * np.log10(np.sqrt(np.mean(y * y)) + 1e-9))
        return (np.clip(y, -1, 1) * 32767).astype("<i2")


def process_offline(pcm: np.ndarray, params: dict, profile=None) -> np.ndarray:
    """Прогнать запись через ту же цепочку (для клипов)."""
    pr = Processor(params)
    pr.profile = profile
    # разогреть оценку шума на первых 2 с, чтобы шумодав не «включался» посреди клипа
    warm = pcm[: 2 * SR]
    pr.process(warm)
    pr.inbuf[:] = 0
    pr.ola[:] = 0
    pr.pending = np.zeros(0)
    pr.agc_gain = 1.0
    y = pr.process(np.concatenate([pcm, np.zeros(N, np.int16)]))
    return y[HOP : HOP + len(pcm)] if len(y) > HOP else y
