"""Спектры, мел-полосы, WAV и PNG-спектрограммы (только numpy + stdlib)."""

import struct
import wave
import zlib

import numpy as np

SR = 16000
NFFT = 1024
N_MELS = 64
FMIN, FMAX = 40.0, 8000.0
DB_LO, DB_HI = -110.0, -20.0  # диапазон отображения, дБ относительно полной шкалы


def _hz2mel(f):
    return 2595.0 * np.log10(1.0 + f / 700.0)


def _mel2hz(m):
    return 700.0 * (10 ** (m / 2595.0) - 1.0)


def mel_filterbank(n_mels=N_MELS, nfft=NFFT, sr=SR, fmin=FMIN, fmax=FMAX):
    bins = np.fft.rfftfreq(nfft, 1 / sr)
    edges = _mel2hz(np.linspace(_hz2mel(fmin), _hz2mel(fmax), n_mels + 2))
    fb = np.zeros((n_mels, len(bins)), np.float32)
    for i in range(n_mels):
        lo, c, hi = edges[i : i + 3]
        up = (bins - lo) / (c - lo)
        down = (hi - bins) / (hi - c)
        fb[i] = np.maximum(0, np.minimum(up, down))
    fb /= np.maximum(fb.sum(axis=1, keepdims=True), 1e-9)
    return fb, edges[1:-1]


MEL_FB, MEL_CENTERS = mel_filterbank()
WINDOW = np.hanning(NFFT).astype(np.float32)
# нормировка: синус полной шкалы -> 0 дБ
_POW_REF = (WINDOW.sum() / 2) ** 2
_FREQS = np.fft.rfftfreq(NFFT, 1 / SR)
_LOW = (_FREQS >= 50) & (_FREQS <= 1000)


def power_spectrum(x: np.ndarray) -> np.ndarray:
    """x: float32 в [-1, 1], длина NFFT."""
    x = x - x.mean()
    return (np.abs(np.fft.rfft(x * WINDOW)) ** 2) / _POW_REF


def mel_db(pspec: np.ndarray) -> np.ndarray:
    return 10 * np.log10(MEL_FB @ pspec + 1e-12)


def peak_freq(pspec: np.ndarray) -> float:
    """Самый сильный пик 50–1000 Гц — грубый ориентир для гула мотора."""
    sub = pspec[_LOW]
    return float(_FREQS[_LOW][int(np.argmax(sub))])


def to_u8(db: np.ndarray) -> np.ndarray:
    return np.clip((db - DB_LO) / (DB_HI - DB_LO) * 255, 0, 255).astype(np.uint8)


def spectrogram_u8(pcm: np.ndarray, hop=256) -> np.ndarray:
    """int16 PCM -> (n_mels, frames) uint8, низкие частоты снизу."""
    x = pcm.astype(np.float32) / 32768.0
    if len(x) < NFFT:
        x = np.pad(x, (0, NFFT - len(x)))
    n = 1 + (len(x) - NFFT) // hop
    frames = np.lib.stride_tricks.sliding_window_view(x, NFFT)[::hop][:n]
    frames = frames - frames.mean(axis=1, keepdims=True)
    p = (np.abs(np.fft.rfft(frames * WINDOW, axis=1)) ** 2) / _POW_REF
    db = 10 * np.log10(p @ MEL_FB.T + 1e-12)
    return to_u8(db.T[::-1])


# --- палитра и PNG -------------------------------------------------------

def _palette():
    # тёмно-синий -> фиолетовый -> оранжевый -> светло-жёлтый (в духе magma/inferno)
    stops = [(0, (0, 0, 4)), (0.25, (60, 15, 110)), (0.5, (160, 40, 110)),
             (0.75, (245, 120, 40)), (1.0, (252, 250, 180))]
    pal = np.zeros((256, 3), np.uint8)
    for i in range(256):
        t = i / 255
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                k = (t - t0) / (t1 - t0)
                pal[i] = [round(a + (b - a) * k) for a, b in zip(c0, c1)]
                break
    return pal


PALETTE = _palette()


def png_rgb(img: np.ndarray) -> bytes:
    """img: (h, w, 3) uint8 -> PNG."""
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))

    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def spectrogram_png_w(pcm: np.ndarray, width: int, height_scale=3) -> bytes:
    """Спектрограмма ровно в width колонок (для архива): шаг подбирается под длину."""
    x = pcm.astype(np.float32) / 32768.0
    if len(x) < NFFT:
        x = np.pad(x, (0, NFFT - len(x)))
    n = len(x) - NFFT
    starts = np.linspace(0, n, width).astype(int)
    idx = starts[:, None] + np.arange(NFFT)[None, :]
    frames = x[idx]
    frames = frames - frames.mean(axis=1, keepdims=True)
    p = (np.abs(np.fft.rfft(frames * WINDOW, axis=1)) ** 2) / _POW_REF
    db = 10 * np.log10(p @ MEL_FB.T + 1e-12)
    spec = np.repeat(to_u8(db.T[::-1]), height_scale, axis=0)
    return png_rgb(PALETTE[spec])


def spectrogram_png(pcm: np.ndarray, height_scale=3, max_width=1600) -> bytes:
    spec = spectrogram_u8(pcm)
    if spec.shape[1] > max_width:  # длинные записи ужимаем по времени (максимум)
        k = -(-spec.shape[1] // max_width)
        w = spec.shape[1] // k
        spec = spec[:, : w * k].reshape(spec.shape[0], w, k).max(axis=2)
    spec = np.repeat(spec, height_scale, axis=0)
    return png_rgb(PALETTE[spec])


# --- WAV -----------------------------------------------------------------

def write_wav(path, pcm: np.ndarray, sr=SR):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.astype("<i2").tobytes())


def read_wav(path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2")
