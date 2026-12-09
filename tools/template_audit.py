"""Аудит шаблонов на реальной записи: как часто и какие шаблоны «узнают» фон.
python tools/template_audit.py --hours 3 [--end ts]"""
import argparse, collections, sys, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from shahed.hub import Settings, LABELS
from shahed.archive import Archive
from shahed.templates import TemplateStore, Matcher
ap = argparse.ArgumentParser(); ap.add_argument("--data", default="/data"); ap.add_argument("--bulk", default="/bulk")
ap.add_argument("--hours", type=float, default=3); ap.add_argument("--end", type=float); ap.add_argument("--thr", type=float, default=62)
a = ap.parse_args()
arc = Archive(Path(a.data), list(LABELS), bulk=Path(a.bulk)); st = TemplateStore(Path(a.data)); m = Matcher(st)
m.threshold = a.thr
end = a.end or arc.span()[1]; t = end - a.hours * 3600
rows = []
while t < end:
    pcm, cov = arc.read(t, min(end, t + 600))
    if cov > 0.5:
        for i in range(16000, len(pcm) + 1, 8000):
            r = m.step(pcm[i - 16000:i], t + i / 16000)
            b = r["best"]
            rows.append((r["live"]["excess"], b["label"] if b else None, b["score"] if b else 0, b["name"] if b else None))
    t += 600
n = len(rows)
quiet = [r for r in rows if r[0] < 3]
loud = [r for r in rows if r[0] >= 10]
def hits(rs): return [r for r in rs if r[1] not in (None, "ignore") and r[2] >= a.thr]
print(f"кадров {n} ({n/7200:.1f} ч), порог {a.thr}%")
print(f"ТИШИНА (над фоном < 3 дБ): {len(quiet)} кадров, «узнал» не-фон: {len(hits(quiet))} = {100*len(hits(quiet))/max(1,len(quiet)):.2f}%")
print(f"ГРОМКО (≥ 10 дБ над фоном): {len(loud)} кадров, «узнал» не-фон: {len(hits(loud))} = {100*len(hits(loud))/max(1,len(loud)):.1f}%")
c = collections.Counter((r[1], r[3]) for r in hits(quiet))
print("в тишине срабатывают:", c.most_common(8))
c = collections.Counter((r[1], r[3]) for r in hits(loud))
print("на громком:", c.most_common(8))
best_quiet = collections.Counter(r[3] for r in quiet)
print("кто лучший в тишине (как и должно — фон):", best_quiet.most_common(5))
sc = np.array([r[2] for r in quiet if r[1] not in (None, "ignore")])
if len(sc): print(f"проценты не-фоновых классов в тишине: медиана {np.median(sc):.0f}%, 95-й перцентиль {np.percentile(sc,95):.0f}%, максимум {sc.max():.0f}%")
