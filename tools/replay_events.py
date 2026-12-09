"""Прогон архива через сравнение + детектор событий (для настройки правил).
python tools/replay_events.py --data /srv/data/shahed --hours 12"""
import argparse, json, sys, time, collections
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from shahed.hub import Settings, LABELS
from shahed.archive import Archive
from shahed.templates import TemplateStore, Matcher
from shahed.events import Modes, EventStore, EventDetector, events_cfg
from shahed.detectors import Detectors
ap = argparse.ArgumentParser(); ap.add_argument("--data", default="/data"); ap.add_argument("--hours", type=float, default=12)
ap.add_argument("--end", type=float, default=None); ap.add_argument("--alert", action="store_true", help="считать, что шла тревога (ночной режим)"); ap.add_argument("--tmp", default="/tmp/replay"); a = ap.parse_args()
root = Path(a.data); tmp = Path(a.tmp); tmp.mkdir(parents=True, exist_ok=True)
st = Settings(root); st.path = tmp / "settings.json"   # не трогаем настоящие настройки
modes = Modes(st)
if a.alert: modes.alert_active = lambda: True
modes.d["night"]["classes"] = [c for c in modes.d["night"]["classes"] if c != "other"]
arc = Archive(root, list(LABELS)); store = TemplateStore(root); m = Matcher(store)
det = EventDetector(EventStore(tmp), modes, events_cfg(st))
dets = Detectors(root, st)  # главный и включённые — из настроек сервера
print("главный:", dets.cfg["main"], "включены:", [k for k in dets.all if dets.enabled(k)])
end = a.end or arc.span()[1]; t = end - a.hours * 3600
evs, n = [], 0
while t < end:
    pcm, cov = arc.read(t, min(end, t + 600))
    if cov > 0.5:
        for i in range(16000, len(pcm) + 1, 8000):
            now = t + i / 16000
            m.threshold = modes.params(modes.current(now))["threshold"]
            w = pcm[i - 16000:i]
            res = m.step(w, now); res["mode"] = modes.current(now)
            r = dets.step(res, w, m.threshold, now)
            res["dets"] = {k: {"best": v["best"], "score": v["score"]} for k, v in r.items()}
            if dets.cfg["main"] != "templates":
                res["best"] = dets.main_best(res)
            e = det.step(res, now, res["dets"]); n += 1
            if e: evs.append(e)
    else:
        det.cur = None; det.bg.clear()
    t += 600
c = collections.Counter(tuple(sorted(e["reasons"])) for e in evs)
print(f"шагов {n}, событий {len(evs)}"); print("комбинации:", c.most_common())
for e in evs[-40:]:
    r = e["reasons"]; cl = r.get("class")
    print(time.strftime("%d %H:%M:%S", time.localtime(e["t0"])), e["mode"], e["dur"], "пик", e["peak"], "фон", e["bg"],
          {k: (v if k != "class" else f'{v["label"]} «{v["name"]}» {v["score"]:.0f}') for k, v in r.items()})
