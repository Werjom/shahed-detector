"""Центральное состояние: поток с устройства, кольцевой буфер, анализ, клипы, запись."""

import asyncio
import collections
import json
import logging
import struct
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from . import dsp, proto
from .proc import Processor
from . import fingerprint
from .templates import CLASS_COLORS, ENGINE, TRANSIENT, Matcher, TemplateStore
from .classes import Classes
from .archive import Archive
from .events import EventDetector, EventStore, Modes, encode_opus, events_cfg
from .alerts import Alerts
from .detectors import Detectors, SysMon
from .stats import Stats
from .rules import RuleEngine

log = logging.getLogger("hub")

RING_SEC = 300
POST_WAIT = 1.5
LABELS = {
    "shahed": "Шахед",
    "rocket": "Ракета",
    "ppo": "ППО / взрыв",
    "moto": "Мотоцикл",
    "car": "Машина",
    "other": "Другое",
    "ignore": "Игнорировать",
}


class ClipStore:
    def __init__(self, root: Path):
        self.dir = root / "clips"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _meta_path(self, cid):
        return self.dir / f"{cid}.json"

    def list(self):
        out = []
        for p in sorted(self.dir.glob("*.json"), reverse=True):
            try:
                out.append(json.loads(p.read_text()))
            except Exception:
                log.exception("битый %s", p)
        return out

    def get(self, cid):
        p = self._meta_path(cid)
        return json.loads(p.read_text()) if p.exists() else None

    def save(self, pcm: np.ndarray, t_end: float, **meta):
        dur = len(pcm) / dsp.SR
        cid = datetime.fromtimestamp(t_end - dur).strftime("%Y%m%d-%H%M%S")
        n = 1
        while self._meta_path(cid).exists():
            cid = cid.split("_")[0] + f"_{n}"
            n += 1
        dsp.write_wav(self.dir / f"{cid}.wav", pcm)
        m = {"id": cid, "t": t_end - dur, "dur": round(dur, 2), "label": None, "note": "",
             "rms_db": round(20 * np.log10(np.sqrt(np.mean((pcm / 32768.0) ** 2)) + 1e-9), 1),
             "created": time.time(), **meta}
        self._meta_path(cid).write_text(json.dumps(m, ensure_ascii=False, indent=1))
        return m

    def update(self, cid, **fields):
        m = self.get(cid)
        if m is None:
            return None
        m.update(fields)
        m["updated"] = time.time()
        self._meta_path(cid).write_text(json.dumps(m, ensure_ascii=False, indent=1))
        return m

    def delete(self, cid):
        for ext in ("json", "wav", "png"):
            (self.dir / f"{cid}.{ext}").unlink(missing_ok=True)

    def wav_path(self, cid):
        return self.dir / f"{cid}.wav"

    def png(self, cid) -> bytes:
        p = self.dir / f"{cid}.png"
        if not p.exists():
            p.write_bytes(dsp.spectrogram_png(dsp.read_wav(self.wav_path(cid))))
        return p.read_bytes()


class Recorder:
    """Непрерывная запись в WAV, новый файл каждые ROTATE_SEC."""

    ROTATE_SEC = 600

    def __init__(self, root: Path):
        self.dir = root / "recordings"
        self.wav = None
        self.path = None
        self.started = 0.0
        self.samples = 0

    @property
    def on(self):
        return self.wav is not None

    def start(self):
        if self.wav:
            return
        import wave
        day = self.dir / datetime.now().strftime("%Y%m%d")
        day.mkdir(parents=True, exist_ok=True)
        self.path = day / (datetime.now().strftime("%H%M%S") + ".wav")
        self.wav = wave.open(str(self.path), "wb")
        self.wav.setnchannels(1)
        self.wav.setsampwidth(2)
        self.wav.setframerate(dsp.SR)
        self.started = time.time()
        self.samples = 0
        log.info("запись -> %s", self.path)

    def stop(self):
        if self.wav:
            self.wav.close()
            log.info("запись остановлена %s (%.0f с)", self.path, self.samples / dsp.SR)
        self.wav = None

    def write(self, pcm_bytes: bytes):
        if not self.wav:
            return
        self.wav.writeframes(pcm_bytes)
        self.samples += len(pcm_bytes) // 2
        if time.time() - self.started > self.ROTATE_SEC:
            self.stop()
            self.start()


class UiClient:
    def __init__(self, ws):
        self.ws = ws
        self.q = asyncio.Queue(maxsize=200)
        self.listen = False
        self.dropped = 0

    def push(self, msg):
        try:
            self.q.put_nowait(msg)
        except asyncio.QueueFull:
            self.dropped += 1


class Settings:
    """settings.json: параметры обработки и пресеты."""

    def __init__(self, root: Path):
        self.path = root / "settings.json"
        self.d = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.d.setdefault("proc", {})
        self.d.setdefault("presets", {})

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1))
        tmp.replace(self.path)


BULK_MARKER = ".shahed-bulk"  # лежит в корне каталога на HDD: если его нет — HDD не смонтирован


class Hub:
    def __init__(self, data_dir: Path, bulk_dir: Path | None = None):
        self.data_dir = data_dir
        self.started = time.time()
        self.bulk_dir, self.bulk_problem = None, None
        if bulk_dir:
            if (bulk_dir / BULK_MARKER).exists():
                self.bulk_dir = bulk_dir
            else:
                self.bulk_problem = f"{bulk_dir}: нет {BULK_MARKER} — HDD не смонтирован? Пишу на SSD"
                log.error(self.bulk_problem)
        self.settings = Settings(data_dir)
        self.classes = Classes(self.settings, LABELS, CLASS_COLORS, TRANSIENT, ENGINE)  # свои классы — до всего остального
        import os
        self.device_token = os.environ.get("SHAHED_DEVICE_TOKEN") or self.settings.d.get("device_token", "")
        self.proc = Processor(self.settings.d["proc"])
        self.templates = TemplateStore(data_dir)
        self.matcher = Matcher(self.templates)
        self.modes = Modes(self.settings)
        self.matcher.threshold = self.modes.params()["threshold"]
        self.events = EventStore(self.bulk_dir or data_dir)
        self.detector = EventDetector(self.events, self.modes, events_cfg(self.settings))
        self.evlog = collections.deque(maxlen=24 * 3600 * 2)  # признаки за сутки (0,5 с) — для проверки настроек событий
        self._evlog_path = data_dir / "evlog.pkl"
        try:
            import pickle
            cut = time.time() - 86400
            self.evlog.extend(x for x in pickle.loads(self._evlog_path.read_bytes()) if x[0] >= cut)
        except Exception:
            pass
        self.alerts = Alerts(data_dir, self.settings)
        self.dets = Detectors(data_dir, self.settings)
        self.sysmon = SysMon(data_dir, self.bulk_dir)
        self.stats = Stats(data_dir)
        self.rules = RuleEngine(data_dir, self.settings, self)
        self.stats.sys = lambda: self.sysmon.hist[-1] if self.sysmon.hist else None
        self.modes.alert_active = lambda: self.alerts.active
        self.alerts.on_change = self._alert_changed
        self.match_ui: set[UiClient] = set()
        self.archive = Archive(data_dir, list(LABELS), self.settings.d.get("archive_hours", 24 * 7),
                               self.settings.d.get("archive_days", 180), bulk=self.bulk_dir)
        self._since_match = 0
        self._run_label, self._run_since = None, time.time()
        self.clips = ClipStore(data_dir)
        self.recorder = Recorder(data_dir)
        self.ring = np.zeros(RING_SEC * dsp.SR, np.int16)
        self.total = 0          # сколько сэмплов принято за всё время
        self.last_audio_t = 0.0
        self.tail = np.zeros(dsp.NFFT, np.float32)
        self.ui: set[UiClient] = set()
        self.logs = collections.deque(maxlen=1000)
        self.levels = collections.deque(maxlen=600)  # по секунде: t, rms, peak, f0
        self._sec_acc = []
        self.hello = None
        self.stat = None
        self.stat_t = 0.0
        self.source = None      # описание текущего источника
        self.source_since = 0.0
        self.send_cmd_fn = None
        self.sources = {}
        self.parser = proto.FrameParser()
        self.last_seq = None
        self.drops = 0
        self.frames = 0
        self.raw_text = bytearray()

    # --- источник --------------------------------------------------------

    # Источников может быть несколько (ESP по Wi-Fi и она же через USB-мост). Активен один:
    # Wi-Fi (net:) важнее остальных, среди равных — подключившийся последним. Кадры неактивных игнорируются.

    @staticmethod
    def _prio(name, since):
        return (name.startswith("net:"), since)

    def attach(self, name, send_cmd_fn):
        self.sources[name] = {"send": send_cmd_fn, "parser": proto.FrameParser(), "since": time.time()}
        self.add_log("server", f"источник подключён: {name}")
        if not self.source or self._prio(name, time.time()) > self._prio(self.source, self.source_since):
            self._activate(name)

    def _activate(self, name):
        s = self.sources[name]
        self.source, self.source_since, self.send_cmd_fn = name, s["since"], s["send"]
        self.parser = s["parser"]
        self.last_seq = None
        self.add_log("server", f"активный источник: {name}")
        self.send_cmd("hello")

    def detach(self, name):
        if self.sources.pop(name, None) is None:
            return
        self.add_log("server", f"источник отключён: {name}")
        if self.source == name:
            self.source, self.send_cmd_fn = None, None
            if self.sources:
                self._activate(max(self.sources, key=lambda k: self._prio(k, self.sources[k]["since"])))

    def send_cmd(self, cmd: str):
        if not self.send_cmd_fn:
            return False
        self.send_cmd_fn((cmd.strip() + "\n").encode())
        return True

    def feed(self, data: bytes, src=None):
        if src is not None and src != self.source:
            return
        for typ, payload in self.parser.feed(data):
            try:
                self._on_frame(typ, payload)
            except Exception:
                log.exception("кадр %s", typ)

    # --- обработка кадров --------------------------------------------------

    def _on_frame(self, typ, payload):
        if typ is None:
            self.raw_text += payload
            *lines, rest = self.raw_text.split(b"\n")
            self.raw_text = bytearray(rest[-2000:])
            for ln in lines:
                txt = ln.decode("utf-8", "replace").strip()
                if txt and sum(c.isprintable() for c in txt) > 0.8 * len(txt):
                    self.add_log("raw", txt)
        elif typ == proto.AUDIO:
            self._on_audio(payload)
        elif typ == proto.STAT:
            self.stat = json.loads(payload)
            self.stat_t = time.time()
            self.stats.on_stat(self.stat, {"drops": self.drops})
        elif typ == proto.LOG:
            self.add_log("esp", payload.decode("utf-8", "replace"))
        elif typ == proto.HELLO:
            self.hello = json.loads(payload)
            self.add_log("esp", "HELLO " + payload.decode())

    def _on_audio(self, payload):
        (seq,) = struct.unpack_from("<I", payload)
        pcm_b = payload[4:]
        pcm = np.frombuffer(pcm_b, "<i2")
        if self.last_seq is not None and seq != self.last_seq + 1:
            gap = (seq - self.last_seq - 1) & 0xFFFFFFFF
            if gap < 10000:
                self.drops += gap
        self.last_seq = seq
        self.frames += 1
        self.last_audio_t = time.time()
        self.stats.on_audio(self.last_audio_t)

        n = len(pcm)
        pos = self.total % len(self.ring)
        end = pos + n
        if end <= len(self.ring):
            self.ring[pos:end] = pcm
        else:
            k = len(self.ring) - pos
            self.ring[pos:] = pcm[:k]
            self.ring[: n - k] = pcm[k:]
        self.total += n
        self.recorder.write(pcm_b)
        self.archive.write(pcm_b, self.last_audio_t)

        out = self.proc.process(pcm)
        x = pcm.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(x * x)))
        rms_db = 20 * np.log10(rms + 1e-9)
        if self.proc.p["wf_proc"]:
            x = out.astype(np.float32) / 32768.0
        self.tail = np.concatenate([self.tail[n:], x])
        ps = dsp.power_spectrum(self.tail)
        mel = dsp.to_u8(dsp.mel_db(ps))
        f0 = dsp.peak_freq(ps)
        self._sec_acc.append((rms_db, f0))
        if len(self._sec_acc) * n >= dsp.SR:
            r = np.array(self._sec_acc)
            self.levels.append({"t": round(time.time(), 1),
                                "rms_db": round(float(10 * np.log10(np.mean(10 ** (r[:, 0] / 10)))), 1),
                                "max_db": round(float(r[:, 0].max()), 1),
                                "f0": round(float(np.median(r[:, 1])))})
            self._sec_acc = []

        clip = int(np.count_nonzero((pcm >= 32767) | (pcm <= -32768)) * 255 // n)
        self._since_match += n
        if self._since_match >= fingerprint.HOP and self.total >= fingerprint.WIN:
            self._since_match = 0
            self._run_match()

        spec_msg = b"S" + struct.pack("<ff", rms_db, f0) + mel.tobytes() + bytes([clip])
        audio_msg = None
        for c in self.ui:
            c.push(spec_msg)
            if c.listen:
                audio_msg = audio_msg or b"A" + out.tobytes()
                c.push(audio_msg)

    def _run_match(self):
        try:
            now = time.time()
            self.matcher.threshold = self.modes.params()["threshold"]
            window = self.last(1.0)
            t_m = time.perf_counter()
            res = self.matcher.step(window, now)
            match_ms = (time.perf_counter() - t_m) * 1000
            res["mode"] = self.modes.current(now)
            results = self.dets.step(res, window, self.matcher.threshold, now, match_ms)
            res["dets"] = {n: {"best": r["best"], "score": r["score"], "info": r["info"],
                               "scores": r.get("scores") or {}} for n, r in results.items()}
            main = res["main"] = self.dets.cfg["main"]
            res["main_title"] = self.dets.all[main].title
            res["templates_best"] = res["best"]
            res["templates_classes"] = res["classes"]
            if main != "templates":
                res["best"] = self.dets.main_best(res)
                res["classes"] = dict((results.get(main) or {}).get("scores") or {})
            # «держится» и история — тоже по главному алгоритму (фон/«игнор» не считаем)
            b = res["best"]
            lab = b["label"] if b and b["score"] >= self.matcher.threshold and self.classes.kind(b["label"]) == "threat" else None
            if lab != self._run_label:
                self._run_label, self._run_since = lab, now
            res["run"] = {"label": lab, "sec": round(now - self._run_since, 1)}
            if self.matcher.history:
                self.matcher.history[-1] = {"t": round(now, 1), "label": lab, "score": b["score"] if b else 0}
            closed = self.detector.step(res, now, res["dets"])
            L, b0 = res["live"], res["best"]
            self.evlog.append((now, L["level"], L["harm"], L.get("hcount", 0), L.get("stab", 3), L["f0"], L["onsets"], L["crest"],
                               b0["label"] if b0 else None, b0["score"] if b0 else 0.0, b0.get("name") if b0 else None, res["mode"]))
            self.stats.on_step(res, results, self.matcher.threshold, self.dets, now)
            if closed:
                asyncio.get_running_loop().create_task(self._save_event(closed))
            L, b = res["live"], res["best"]
            mel = dsp.to_u8(np.array(L["shape"]) + L["mel_mean"])
            self.archive.write_overview(res["t"], L["level"], b["score"] if b else 0.0,
                                        b["label"] if b else None, mel)
        except Exception:
            log.exception("сравнение")
            return
        if self.match_ui:
            msg = json.dumps({"type": "match", **res}, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o))
            for c in self.match_ui:
                c.push(msg)

    def save_evlog(self):
        import pickle
        tmp = self._evlog_path.with_suffix(".tmp")
        tmp.write_bytes(pickle.dumps(list(self.evlog), protocol=4))
        tmp.replace(self._evlog_path)

    def _alert_changed(self):
        msg = json.dumps({"type": "alert", **self.alerts.state()}, ensure_ascii=False)
        for c in self.match_ui:
            c.push(msg)
        self.add_log("server", "ТРЕВОГА" if self.alerts.active else "тревога: отбой / обновление")

    async def _save_event(self, e):
        e["alert"] = self.alerts.active
        e["threats"] = sorted({t["type"] for t in self.alerts.threats()}) if self.alerts.active else []
        await asyncio.sleep(POST_WAIT)  # дописать хвост в архив
        try:
            def work():
                self.archive.flush()
                pcm, _ = self.archive.read(e["t0"], e["t1"])
                encode_opus(pcm, self.events.path(e, "ogg"))
                self.events.save(e)
            await asyncio.get_running_loop().run_in_executor(None, work)
        except Exception:
            log.exception("сохранение события")
            return
        msg = json.dumps({"type": "event", "event": e}, ensure_ascii=False)
        for c in self.match_ui:
            c.push(msg)

    # --- утилиты -------------------------------------------------------

    def add_log(self, src, text):
        item = {"t": time.time(), "src": src, "text": text}
        self.logs.append(item)
        msg = json.dumps({"type": "log", **item}, ensure_ascii=False)
        for c in self.ui:
            c.push(msg)

    def last(self, sec: float) -> np.ndarray:
        n = int(min(sec, RING_SEC) * dsp.SR)
        n = min(n, self.total)
        end = self.total % len(self.ring)
        if n <= end:
            return self.ring[end - n : end].copy()
        return np.concatenate([self.ring[len(self.ring) - (n - end) :], self.ring[:end]])

    def status(self):
        now = time.time()
        return {
            "now": now,
            "source": self.source,
            "sources": sorted(self.sources),
            "source_since": self.source_since if self.source else None,
            "audio_age": round(now - self.last_audio_t, 1) if self.last_audio_t else None,
            "stat_age": round(now - self.stat_t, 1) if self.stat_t else None,
            "hello": self.hello,
            "stat": self.stat,
            "frames": self.frames,
            "drops": self.drops,
            "bad_crc": self.parser.bad_crc,
            "buffered_sec": round(min(self.total, len(self.ring)) / dsp.SR, 1),
            "recording": {"on": self.recorder.on, "file": str(self.recorder.path) if self.recorder.on else None,
                          "sec": round(self.recorder.samples / dsp.SR)},
            "level": self.levels[-1] if self.levels else None,
            "ui_clients": len(self.ui),
            "proc": self.proc.info(),
            "labels": LABELS,
        }

    # --- обработка / пресеты -----------------------------------------------

    def set_proc(self, **kw):
        self.proc.update(**kw)
        self.settings.d["proc"] = self.proc.params()
        self.settings.save()

    ESP_KEYS = ("gain_db", "hpf", "limit")

    def esp_cfg(self):
        st = self.stat or {}
        return {k: st[k] for k in self.ESP_KEYS if k in st}

    def apply_esp(self, cfg):
        cmd = {"gain_db": "gain", "hpf": "hpf", "limit": "limit"}
        for k, v in cfg.items():
            if k in cmd:
                self.send_cmd(f"{cmd[k]} {int(v) if k != 'gain_db' else v}")

    def save_preset(self, name):
        self.settings.d["presets"][name] = {"proc": self.proc.params(), "esp": self.esp_cfg(),
                                            "saved": time.time()}
        self.settings.save()

    def load_preset(self, name):
        pr = self.settings.d["presets"][name]
        self.set_proc(**pr["proc"])
        self.apply_esp(pr.get("esp", {}))
