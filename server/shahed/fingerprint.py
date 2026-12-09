"""Отпечаток звука: окно 1 с, шаг 0,5 с.

Признаки не зависят от громкости и от того, на что записано (YouTube или наш INMP441):
  shape[32]  — форма спектра: мел-полосы 50–8000 Гц в дБ минус среднее
  harm       — выраженность «гребня» гармоник, дБ над медианой спектра
  f0         — шаг гармоник, Гц (40–400: вал мотора / лопасти)
  stab       — стабильность тона: медиана |Δ| между соседними окнами, полутоны (по истории 3 с)
  slope      — тренд тона, полутонов/с (Доплер: + приближается, − удаляется) — только для показа
  hcount     — % из первых 16 гармоник (до 3 кГц), торчащих над соседним фоном: у мотора много, у шума мало
  onsets     — резких импульсов в секунду (выстрелы, хлопки)
  crest      — пик/RMS, дБ (импульсность)
  level      — уровень, дБFS — только для показа и тренда

Позже этот же расчёт переносится в C (общий код ESP/сервер), поэтому только простые операции.
"""

import collections

import numpy as np

from . import dsp

FP_VERSION = 3  # менять при любом изменении признаков — шаблоны пересчитаются из своих wav
SR = 16000
WIN = SR          # 1 с
HOP = SR // 2     # 0,5 с
N_MEL = 32
_FB, MEL_CENTERS = dsp.mel_filterbank(N_MEL, 1024, SR, 50, 8000)
_W1024 = np.hanning(1024)
_NL = 16384
_FL = np.fft.rfftfreq(_NL, 1 / SR)
_CANDS = np.arange(40, 400, 0.5)
_HIDX = np.array([np.round(_CANDS * k / (SR / _NL)).astype(int) for k in range(1, 9)])  # (8, n)
_REF = (_FL > 50) & (_FL < 3000)
_MEL_REF_DB = 10 * np.log10((_W1024.sum() / 2) ** 2)  # синус полной шкалы -> 0 дБ


def frame_features(x: np.ndarray) -> dict:
    """x: int16/float окно ~1 с -> признаки одного окна (без истории)."""
    x = x.astype(np.float64) / 32768.0
    x = x - x.mean()
    level = 10 * np.log10(np.mean(x * x) + 1e-12)

    fr = np.lib.stride_tricks.sliding_window_view(x, 1024)[::512]
    P = np.mean(np.abs(np.fft.rfft(fr * _W1024, axis=1)) ** 2, axis=0)
    mel = 10 * np.log10(_FB @ P + 1e-12)
    shape = mel - mel.mean()

    L = 10 * np.log10(np.abs(np.fft.rfft(x * np.hanning(len(x)), _NL)) ** 2 + 1e-12)
    sc = L[_HIDX].mean(axis=0)
    i = int(np.argmax(sc))
    harm = float(sc[i] - np.median(L[_REF]))
    f0 = float(_CANDS[i])
    # доля первых 16 гармоник (до 3 кГц), торчащих над соседним фоном на 10+ дБ, в процентах
    hits = tot = 0
    df = SR / _NL
    for k in range(1, 17):
        fk = k * f0
        if fk > 3000:
            break
        c, w, wf = int(fk / df), max(1, int(fk * 0.01 / df)), max(3, int(f0 / 2 / df))
        peak = L[max(0, c - w): c + w + 1].max()
        floor = np.median(L[max(0, c - wf): c + wf + 1])
        hits += peak - floor > 10
        tot += 1
    hcount = 100 * hits / max(tot, 1)

    e = x[: len(x) // 80 * 80].reshape(-1, 80)
    en = 10 * np.log10((e * e).mean(axis=1) + 1e-12)
    base = np.convolve(en, np.ones(40) / 40, "same")
    hits = np.where((en - base > 10) & (np.diff(en, prepend=en[0]) > 6))[0]
    n_on, last = 0, -100
    for h in hits:
        if h - last > 6:
            n_on += 1
        last = h
    onsets = n_on * SR / len(x)
    crest = float(20 * np.log10(np.abs(x).max() / (np.sqrt(np.mean(x * x)) + 1e-12) + 1e-12))

    return {"level": round(float(level), 2), "shape": np.round(shape, 2).tolist(),
            "mel_mean": round(float(mel.mean() - _MEL_REF_DB), 2), "f0": f0,
            "harm": round(harm, 2), "hcount": round(float(hcount), 1), "onsets": onsets, "crest": round(crest, 2)}


def _semi(a, b):
    return 12 * np.log2(b / a)


class Tracker:
    """Добавляет к окнам признаки по истории: стабильность и тренд тона, тренд уровня."""

    def __init__(self, n=6):
        self.h = collections.deque(maxlen=n)

    def push(self, f: dict) -> dict:
        self.h.append(f)
        pairs = [(a, b) for a, b in zip(self.h, list(self.h)[1:]) if a["harm"] > 8 and b["harm"] > 8]
        d = [_semi(a["f0"], b["f0"]) for a, b in pairs]
        d = [v for v in d if abs(v) < 7]  # октавные ошибки не считаем
        f = dict(f)
        f["stab"] = round(float(np.median(np.abs(d))), 3) if d else 3.0
        f["slope"] = round(float(np.median(d)) * 2, 3) if d else 0.0  # на 0,5 с -> на 1 с
        lv = [g["level"] for g in self.h]
        f["level_trend"] = round((lv[-1] - lv[0]) / (0.5 * (len(lv) - 1)), 2) if len(lv) > 1 else 0.0
        return f


def fingerprints(pcm: np.ndarray) -> list:
    """Вся запись -> список отпечатков с шагом 0,5 с (для шаблонов)."""
    if len(pcm) < WIN:
        pcm = np.pad(pcm, (0, WIN - len(pcm)))
    tr = Tracker()
    return [tr.push(frame_features(pcm[s: s + WIN])) for s in range(0, len(pcm) - WIN + 1, HOP)]


# --- сравнение -------------------------------------------------------------

# масштаб «типичной разницы» и вес каждого признака
SCALE = {"shape": 6.0, "harm": 6.0, "stab": 0.6, "f0": 0.5, "onsets": 3.0, "crest": 4.0, "hcount": 25.0}
WEIGHT = {"shape": 3.0, "harm": 1.5, "stab": 1.5, "f0": 2.0, "onsets": 1.5, "crest": 1.0, "hcount": 2.5}
_WSUM = sum(WEIGHT.values())


def to_vec(f: dict) -> np.ndarray:
    return np.array(f["shape"] + [f["harm"], f.get("stab", 3.0), np.log2(f["f0"]), f["onsets"], f["crest"], f.get("hcount", 0)])


def distances(live: np.ndarray, M: np.ndarray) -> np.ndarray:
    """live: (D,), M: (n, D) -> нормированное расстояние (≈1 = «обычная» разница)."""
    d_shape = np.mean(((M[:, :N_MEL] - live[:N_MEL]) / SCALE["shape"]) ** 2, axis=1)
    h_l, h_m = live[N_MEL], M[:, N_MEL]
    d_harm = ((h_m - h_l) / SCALE["harm"]) ** 2
    d_stab = ((M[:, N_MEL + 1] - live[N_MEL + 1]) / SCALE["stab"]) ** 2
    df = M[:, N_MEL + 2] - live[N_MEL + 2]
    df = np.minimum(np.abs(df), np.abs(np.abs(df) - 1) + 0.35)  # ошибка на октаву — частичный штраф
    d_f0 = np.where((h_l > 8) & (h_m > 8), (df / SCALE["f0"]) ** 2, 1.0)
    d_on = ((M[:, N_MEL + 3] - live[N_MEL + 3]) / SCALE["onsets"]) ** 2
    d_cr = ((M[:, N_MEL + 4] - live[N_MEL + 4]) / SCALE["crest"]) ** 2
    d_hc = ((M[:, N_MEL + 5] - live[N_MEL + 5]) / SCALE["hcount"]) ** 2
    d2 = (WEIGHT["shape"] * d_shape + WEIGHT["harm"] * np.minimum(d_harm, 9) + WEIGHT["stab"] * np.minimum(d_stab, 9)
          + WEIGHT["f0"] * d_f0 + WEIGHT["onsets"] * np.minimum(d_on, 9) + WEIGHT["crest"] * np.minimum(d_cr, 9)
          + WEIGHT["hcount"] * np.minimum(d_hc, 9)) / _WSUM
    return np.sqrt(d2)


def score(d):
    return 100 * np.exp(-0.5 * np.asarray(d) ** 2)
