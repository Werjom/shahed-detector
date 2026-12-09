"""Разбор записи: спектрограммы (PNG) + таблица по времени: уровень, основной тон, тональность, импульсы.
   python tools/analyze.py file.wav outdir"""
import sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from shahed import dsp

SR = 16000


def stft_db(x, nfft, hop):
    fr = np.lib.stride_tricks.sliding_window_view(x, nfft)[::hop]
    return 10 * np.log10(np.abs(np.fft.rfft(fr * np.hanning(nfft), axis=1)) ** 2 + 1e-6)


def spec_png(x, path, nfft, hop, fmax, h, dur):
    p = stft_db(x, nfft, hop)
    k = int(fmax / SR * nfft)
    p = p[:, :k].T[::-1]
    lo, hi = np.percentile(p, 20), np.percentile(p, 99.8)
    u = np.clip((p - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    u = u[np.linspace(0, u.shape[0] - 1, h).astype(int)]
    img = dsp.PALETTE[u].copy()
    W = img.shape[1]
    for s in range(int(dur) + 1):  # метки секунд
        c = min(W - 1, int(s * SR / hop))
        img[: 6 if s % 5 else 14, c] = (255, 255, 255)
    for f in range(0, int(fmax) + 1, 500 if fmax > 2000 else 100):  # метки частот
        r = h - 1 - int(f / fmax * (h - 1))
        img[r, : 10 if f % 1000 else 22] = (120, 255, 120)
    Path(path).write_bytes(dsp.png_rgb(img))


def f0_hps(P, freqs, fmin=40, fmax=400):
    """Основной тон гармоник: сумма лог-спектра на k·f0 (k=1..6)."""
    cands = np.arange(fmin, fmax, 1.0)
    df = freqs[1]
    sc = np.zeros(len(cands))
    for k in range(1, 7):
        idx = np.clip(np.round(cands * k / df).astype(int), 0, len(P) - 1)
        sc += P[idx]
    i = int(np.argmax(sc))
    return cands[i], sc[i] / 6 - np.median(P[(freqs > fmin) & (freqs < 3000)])


def main(wav, out):
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    x = dsp.read_wav(wav).astype(np.float64) / 32768
    dur = len(x) / SR
    name = Path(wav).stem
    spec_png(x, out / f"{name}_0-8k.png", 512, 128, 8000, 256, dur)
    spec_png(x, out / f"{name}_0-2k.png", 4096, 128, 2000, 360, dur)

    # таблица по 0,5 с
    nfft = 8192
    freqs = np.fft.rfftfreq(nfft, 1 / SR)
    print(f"{name}: {dur:.1f} с")
    print("   t   rms_dB  f0_Hz  tonal_dB  low<300  300-1k  1k-4k  4k-8k  crest")
    for t0 in np.arange(0, dur - 0.5, 0.5):
        seg = x[int(t0 * SR): int((t0 + 0.5) * SR)]
        rms = 20 * np.log10(seg.std() + 1e-9)
        s = np.pad(seg, (0, max(0, nfft - len(seg))))[:nfft]
        P = 10 * np.log10(np.abs(np.fft.rfft(s * np.hanning(nfft))) ** 2 + 1e-9)
        f0, ton = f0_hps(P, freqs)
        lin = 10 ** (P / 10)
        tot = lin[(freqs > 20)].sum()
        bands = [10 * np.log10(lin[(freqs >= a) & (freqs < b)].sum() / tot + 1e-12)
                 for a, b in [(20, 300), (300, 1000), (1000, 4000), (4000, 8000)]]
        crest = 20 * np.log10(np.abs(seg).max() / (seg.std() + 1e-12))
        print(f"{t0:5.1f}  {rms:6.1f}  {f0:5.0f}  {ton:7.1f}  " + "  ".join(f"{b:6.1f}" for b in bands) + f"  {crest:5.1f}")

    # импульсы (выстрелы/взрывы): резкий рост энергии в 5-мс окнах
    e = x[: len(x) // 80 * 80].reshape(-1, 80)
    en = 10 * np.log10((e ** 2).mean(1) + 1e-12)
    base = np.convolve(en, np.ones(40) / 40, "same")
    on = np.where((en - base > 10) & (np.diff(en, prepend=en[0]) > 6))[0]
    ev, last = [], -1e9
    for i in on:
        if i - last > 6:
            ev.append(i * 80 / SR)
        last = i
    print("импульсы (с):", " ".join(f"{t:.2f}" for t in ev))
    if len(ev) > 2:
        d = np.diff(ev)
        print(f"интервалы: медиана {np.median(d)*1000:.0f} мс, мин {d.min()*1000:.0f} мс")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
