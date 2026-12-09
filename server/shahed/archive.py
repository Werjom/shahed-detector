"""Архив: непрерывная запись минутными кусками + «обзор» каждые 0,5 с + метки.

archive/ГГГГММДД/<epoch_ms>.pcm           — сырой int16 LE, 16 кГц моно (32 КБ/с, ~115 МБ/ч)
archive/ГГГГММДД/<epoch_ms>_<n>.opus|flac — то же, сжатое (n — число отсчётов):
    старше `hours` часов -> Opus 48 кбит/с (~20 МБ/ч, отпечатки совпадают на ~98 %),
    куски с метками пользователя -> FLAC (без потерь, ~77 МБ/ч)
overview/ГГГГММДДЧЧ.bin                   — записи OV_DTYPE по 0,5 с (~350 КБ/ч): время, уровень, класс, мел-спектр
marks.json                                — метки пользователя
Старше `days` суток — удаляется.
"""

import collections
import json
import logging
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np

from . import dsp

log = logging.getLogger("archive")
SR = dsp.SR
BPS = 2 * SR  # байт в секунду
CHUNK_SEC = 60
OV_DTYPE = np.dtype([("t", "<f8"), ("level", "<f4"), ("score", "<f4"), ("label", "u1"), ("mel", "u1", 32)])
NO_LABEL = 255


class Archive:
    def __init__(self, root: Path, labels: list, hours: float = 24, days: float = 30, bulk: Path | None = None):
        # объёмное (запись и обзор) — на bulk (HDD), если он есть; метки — рядом с настройками (SSD)
        self.dir = (bulk or root) / "archive"
        self.ovdir = (bulk or root) / "overview"
        self.marks_path = root / "marks.json"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ovdir.mkdir(parents=True, exist_ok=True)
        self.labels = labels
        self.hours = hours   # сколько держать сырым
        self.days = days     # сколько держать вообще
        self._cache = collections.OrderedDict()  # раскодированные сжатые куски
        self.f = None
        self.cur_start = 0.0
        self.cur_samples = 0
        self.index = []  # [start, path] по возрастанию; длительность — по размеру файла
        for p in self.dir.glob("*/*"):
            if p.suffix not in (".pcm", ".opus", ".flac"):
                continue
            try:
                self.index.append([int(p.stem.split("_")[0]) / 1000, p])
            except ValueError:
                pass
        self.index.sort(key=lambda x: x[0])
        self.marks = json.loads(self.marks_path.read_text()) if self.marks_path.exists() else []

    # --- запись ----------------------------------------------------------

    def write(self, pcm_b: bytes, now: float):
        n = len(pcm_b) // 2
        start_of_block = now - n / SR
        expected = self.cur_start + self.cur_samples / SR
        if (self.f is None or self.cur_samples >= CHUNK_SEC * SR
                or abs(start_of_block - expected) > 2.0):  # разрыв потока — новый кусок
            self._open(start_of_block if self.f is None or abs(start_of_block - expected) > 2.0 else expected)
        self.f.write(pcm_b)
        self.cur_samples += n

    def _open(self, start):
        if self.f:
            self.f.close()
        day = self.dir / datetime.fromtimestamp(start).strftime("%Y%m%d")
        day.mkdir(exist_ok=True)
        p = day / f"{int(start * 1000)}.pcm"
        self.f = open(p, "ab", buffering=64 * 1024)
        self.cur_start, self.cur_samples = start, 0
        self.index.append([start, p])

    def flush(self):
        if self.f:
            self.f.flush()

    def close(self):
        if self.f:
            self.f.close()
            self.f = None

    def write_overview(self, t, level, score, label, mel_u8):
        rec = np.zeros(1, OV_DTYPE)
        rec["t"], rec["level"], rec["score"] = t, level, score
        rec["label"] = self.labels.index(label) if label in self.labels else NO_LABEL
        rec["mel"] = mel_u8
        p = self.ovdir / (datetime.fromtimestamp(t).strftime("%Y%m%d%H") + ".bin")
        with open(p, "ab") as f:
            f.write(rec.tobytes())

    # --- чтение ----------------------------------------------------------

    def _dur(self, i):
        start, p = self.index[i]
        if p.suffix != ".pcm":
            return int(p.stem.split("_")[1]) / SR
        if i == len(self.index) - 1 and self.f and not self.f.closed:
            return self.cur_samples / SR
        try:
            return p.stat().st_size / BPS
        except FileNotFoundError:
            return 0.0

    def span(self):
        if not self.index:
            return None, None
        return self.index[0][0], self.index[-1][0] + self._dur(len(self.index) - 1)

    def read(self, t0: float, t1: float):
        """-> (pcm int16 с нулями на месте разрывов, покрытая доля)."""
        self.flush()
        n = int((t1 - t0) * SR)
        out = np.zeros(max(n, 0), np.int16)
        covered = 0
        for i, (start, p) in enumerate(self.index):
            dur = self._dur(i)
            end = start + dur
            if end <= t0 or start >= t1:
                continue
            a, b = max(t0, start), min(t1, end)
            off = int((a - start) * SR)
            cnt = int((b - a) * SR)
            if p.suffix == ".pcm":
                with open(p, "rb") as f:
                    f.seek(off * 2)
                    d = np.frombuffer(f.read(cnt * 2), "<i2")
            else:
                d = self._decode(p)[off: off + cnt]
            dst = int((a - t0) * SR)
            d = d[: max(0, min(len(d), n - dst))]
            out[dst: dst + len(d)] = d
            covered += len(d)
        return out, (covered / n if n else 0)

    def overview(self, t0: float, t1: float, bins: int):
        recs = []
        h = int(t0 // 3600) * 3600
        while h <= t1:
            p = self.ovdir / (datetime.fromtimestamp(h).strftime("%Y%m%d%H") + ".bin")
            if p.exists():
                recs.append(np.fromfile(p, OV_DTYPE))
            h += 3600
        r = np.concatenate(recs) if recs else np.zeros(0, OV_DTYPE)
        r = r[(r["t"] >= t0) & (r["t"] < t1)]
        bins = max(1, min(bins, 4000, int((t1 - t0) / 0.5)))  # не мельче шага записей обзора
        edges = np.linspace(t0, t1, bins + 1)
        idx = np.clip(np.searchsorted(edges, r["t"], side="right") - 1, 0, bins - 1)
        level = np.full(bins, np.nan)
        score = np.zeros(bins)
        label = np.full(bins, NO_LABEL, np.int16)
        mel = np.zeros((bins, 32), np.uint8)
        has = np.zeros(bins, bool)
        if len(r):
            order = np.argsort(r["score"])  # запись с большим score перезапишет меньшую
            for j in order:
                b = idx[j]
                score[b] = r["score"][j]
                label[b] = r["label"][j]
            np.fmax.at(level, idx, r["level"].astype(float))
            np.maximum.at(mel, idx, r["mel"])
            has[idx] = True
        return {"t0": t0, "t1": t1, "bins": bins, "has": has.astype(int).tolist(),
                "level": [None if np.isnan(v) else round(float(v), 1) for v in level],
                "score": np.round(score, 1).tolist(),
                "label": [None if v == NO_LABEL else self.labels[v] for v in label],
                "mel": mel.tobytes().hex()}

    # --- сжатие ----------------------------------------------------------

    def _decode(self, p: Path) -> np.ndarray:
        if p in self._cache:
            self._cache.move_to_end(p)
            return self._cache[p]
        n = int(p.stem.split("_")[1])
        out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"],
                             capture_output=True, check=True).stdout
        d = np.frombuffer(out, "<i2")[:n]
        if len(d) < n:
            d = np.pad(d, (0, n - len(d)))
        self._cache[p] = d
        while len(self._cache) > 40:  # ~77 МБ в памяти максимум
            self._cache.popitem(last=False)
        return d

    def _marked(self, t0, t1):
        return any(m["t1"] >= t0 and m["t0"] <= t1 for m in self.marks)

    def compress_old(self, limit=120) -> int:
        """Сырые куски старше hours -> Opus (или FLAC, если в куске есть метка). Вызывать в фоне."""
        cut = time.time() - self.hours * 3600
        done = 0
        for i in range(len(self.index)):
            start, p = self.index[i]
            if p.suffix != ".pcm" or (self.f and p == Path(self.f.name)):
                continue
            dur = self._dur(i)
            if start + dur >= cut or dur <= 0:
                continue
            n = int(dur * SR)
            flac = self._marked(start, start + dur)
            dst = p.with_name(f"{p.stem}_{n}.{'flac' if flac else 'opus'}")
            tmp = dst.with_suffix(dst.suffix + ".tmp")
            codec = ["-c:a", "flac", "-compression_level", "8", "-f", "flac"] if flac else \
                    ["-c:a", "libopus", "-b:a", "48k", "-application", "audio", "-f", "ogg"]
            try:
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(SR), "-ac", "1",
                                "-i", str(p), *codec, str(tmp)], check=True, capture_output=True)
                tmp.replace(dst)
                self.index[i] = [start, dst]
                p.unlink(missing_ok=True)
                done += 1
            except Exception as e:
                tmp.unlink(missing_ok=True)
                log.warning("сжатие %s: %s", p.name, e)
                break
            if done >= limit:
                break
        return done

    # --- метки -----------------------------------------------------------

    def _save_marks(self):
        tmp = self.marks_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.marks, ensure_ascii=False, indent=1))
        tmp.replace(self.marks_path)

    def add_mark(self, **m):
        m = {"id": uuid.uuid4().hex[:10], "created": time.time(), **m}
        self.marks.append(m)
        self.marks.sort(key=lambda x: x["t0"])
        self._save_marks()
        return m

    def update_mark(self, mid, **kw):
        for m in self.marks:
            if m["id"] == mid:
                m.update(kw)
                self._save_marks()
                return m
        return None

    def delete_mark(self, mid):
        self.marks = [m for m in self.marks if m["id"] != mid]
        self._save_marks()

    # --- чистка ----------------------------------------------------------

    def cleanup(self):
        cut = time.time() - self.days * 86400
        keep = []
        for i, (start, p) in enumerate(self.index):
            if start + self._dur(i) < cut and not (self.f and p == Path(self.f.name)):
                p.unlink(missing_ok=True)
            else:
                keep.append([start, p])
        self.index = keep
        for d in self.dir.iterdir():
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        for p in self.ovdir.glob("*.bin"):
            try:
                if datetime.strptime(p.stem, "%Y%m%d%H").timestamp() + 3600 < cut:
                    p.unlink()
            except ValueError:
                pass

    def size_bytes(self):
        return sum(p.stat().st_size for _, p in self.index if p.exists())

    def stats(self):
        st = {"raw": [0, 0.0], "opus": [0, 0.0], "flac": [0, 0.0]}
        for i, (_, p) in enumerate(self.index):
            k = "raw" if p.suffix == ".pcm" else p.suffix[1:]
            if k in st and p.exists():
                st[k][0] += p.stat().st_size
                st[k][1] += self._dur(i) / 3600
        return {k: {"bytes": v[0], "hours": round(v[1], 2)} for k, v in st.items()}
