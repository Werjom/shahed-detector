"""Сценарии («когда будить»): условия + действия, считаются на сервере раз в секунду.

Условия (logic: all/any):
  detect   {cls:[...], detector:"main"|"any"|<имя>, min_score:null(=порог режима)|N, hold_s}  — похоже на класс дольше hold_s
  events   {cls:[...]|null, reasons:[...]|null, count, window_min}                        — много событий за окно
  loud     {excess_db, hold_s}                                                             — громче фона
  alert    {threats:[...]|null}                                                            — идёт официальная тревога (и угроза)
  near     {within_min}                                                                    — каналы пишут про мои районы
  approach {}                                                                              — трекер мотора: «приближается»
  mode     {mode:"night"|"day"}
  time     {from:"22:00", to:"07:00"}
  offline  {sec}                                                                           — нет звука с микрофона дольше sec
  wake     {state:"sleep"|"awake"}                                                         — моё состояние (сплю / не сплю)
Действия: alarm {text} · notify {level:"low"|"high", text}
Срабатывает по фронту (условия стали истинны), затем пауза cooldown_min. Эскалация: не подтвердил за after_s — actions.
Моё состояние (Wake): «Не сплю» — будильник превращается в громкое уведомление; «Пауза» — ничего не шлём
(инцидент пишется как подавленный). Сценарий с always=True будит всегда.
Инцидент уходит на телефоны (WebSocket /ws/phone), телефон исполняет действия и шлёт подтверждение.
"""

import json
import logging
import time
import uuid
from datetime import datetime
from pathlib import Path

log = logging.getLogger("rules")

COND_TYPES = {
    "detect": "Похоже на класс",
    "events": "Много событий",
    "loud": "Громко",
    "alert": "Идёт тревога",
    "near": "Пишут про мои районы",
    "approach": "Мотор приближается",
    "mode": "Режим",
    "time": "Время суток",
    "offline": "Микрофон молчит",
    "wake": "Моё состояние",
}
ACTION_TYPES = {"alarm": "Будильник", "notify": "Уведомление"}


def _r(name, conds, actions, logic="all", cooldown=10, escalate=None, enabled=True):
    return {"id": uuid.uuid4().hex[:8], "name": name, "enabled": enabled, "logic": logic, "conditions": conds,
            "actions": actions, "cooldown_min": cooldown, "escalate": escalate}


def default_rules():
    return [
        _r("Шахед во время тревоги → будильник",
           [{"type": "detect", "cls": ["shahed"], "detector": "main", "min_score": None, "hold_s": 10},
            {"type": "alert", "threats": None}],
           [{"type": "alarm", "text": "Похоже на шахед рядом! В коридор."}],
           escalate={"after_s": 45, "actions": [{"type": "alarm", "text": "Повтор: шахед, подтверди"}]}),
        _r("Много громкого ППО → будильник",
           [{"type": "events", "cls": ["ppo"], "reasons": None, "count": 3, "window_min": 3},
            {"type": "loud", "excess_db": 15, "hold_s": 0}],
           [{"type": "alarm", "text": "Рядом работает ППО / взрывы"}]),
        _r("ППО во время тревоги → громкое уведомление",
           [{"type": "detect", "cls": ["ppo"], "detector": "main", "min_score": None, "hold_s": 2},
            {"type": "alert", "threats": None}],
           [{"type": "notify", "level": "high", "text": "{time}: рядом ППО/взрывы. {reasons}"}], cooldown=10),
        _r("Тревога началась → тихое уведомление",
           [{"type": "alert", "threats": None}],
           [{"type": "notify", "level": "low", "text": "Тревога: {threats}"}], cooldown=60),
        _r("Пишут про мои районы → громкое уведомление",
           [{"type": "near", "within_min": 10}],
           [{"type": "notify", "level": "high", "text": "Рядом: {near}"}], cooldown=5),
        _r("Микрофон молчит во время тревоги → громкое уведомление",
           [{"type": "offline", "sec": 60}, {"type": "alert", "threats": None}],
           [{"type": "notify", "level": "high", "text": "Микрофон не шлёт звук уже минуту, а идёт тревога!"}], cooldown=15),
    ]


WAKE_NAMES = {"sleep": "😴 Сплю", "awake": "☀ Не сплю", "pause": "⏸ Пауза"}


class Wake:
    """Моё состояние: auto (по часам сна) / sleep / awake / pause, опционально до времени until."""

    def __init__(self, settings):
        self.settings = settings
        d = settings.d.setdefault("wake", {})
        d.setdefault("setting", "auto")
        d.setdefault("until", None)
        d.setdefault("sleep_from", "23:00")
        d.setdefault("sleep_to", "07:00")
        d.setdefault("ack_awake_min", 30)  # после «Проснулся» — «Не сплю» на столько минут (0 = нет)
        self.d = d

    def _in_sleep(self, now):
        h = datetime.fromtimestamp(now)
        m = h.hour * 60 + h.minute
        a = [int(x) for x in self.d["sleep_from"].split(":")]
        b = [int(x) for x in self.d["sleep_to"].split(":")]
        a, b = a[0] * 60 + a[1], b[0] * 60 + b[1]
        return (a <= m < b) if a <= b else (m >= a or m < b)

    def current(self, now=None):
        now = now or time.time()
        if self.d["until"] and now >= self.d["until"]:
            self.d.update(setting="auto", until=None)
            self.settings.save()
        s = self.d["setting"]
        if s == "auto":
            return "sleep" if self._in_sleep(now) else "awake"
        return s

    def state(self):
        cur = self.current()
        return {**self.d, "current": cur, "name": WAKE_NAMES[cur]}

    def set(self, setting, minutes=None, **cfg):
        if setting:
            if setting not in ("auto", "sleep", "awake", "pause"):
                raise ValueError(setting)
            self.d["setting"] = setting
            self.d["until"] = time.time() + float(minutes) * 60 if minutes and setting != "auto" else None
        for k in ("sleep_from", "sleep_to"):
            if k in cfg:
                datetime.strptime(cfg[k], "%H:%M")
                self.d[k] = cfg[k]
        if "ack_awake_min" in cfg:
            self.d["ack_awake_min"] = max(0, int(cfg["ack_awake_min"]))
        self.settings.save()


DELIVERY_DEFAULTS = {
    "alarms": True,             # будильники вообще (выкл — всё, что будит, приходит громким уведомлением)
    "high": True,               # громкие уведомления
    "low": True,                # тихие уведомления
    "escalation": True,         # повторы, если не подтвердил
    "alarm_only_alert": False,  # будильник только во время официальной тревоги
    "max_alarms_hour": 0,       # не больше N будильников в час (0 — без ограничения), дальше — уведомлениями
    "low_not_sleeping": True,   # тихие уведомления не слать, пока «Сплю»
    "gap_s": 0,                 # минимальный интервал между уведомлениями (не будильниками), с
}


class RuleEngine:
    def __init__(self, root: Path, settings, hub):
        self.hub = hub
        self.settings = settings
        if "rules" not in settings.d:
            settings.d["rules"] = default_rules()
            settings.save()
        self.inc_path = root / "incidents.json"
        self.incidents = json.loads(self.inc_path.read_text()) if self.inc_path.exists() else []
        self.state = {}     # rule_id -> {"on": bool, "last_fire": t, "since": {i: t}}
        for inc in self.incidents:  # пауза между срабатываниями переживает перезапуск сервера
            if not inc.get("test"):
                st = self.state.setdefault(inc["rule_id"], {"on": False, "last_fire": 0, "since": {}})
                st["last_fire"] = max(st["last_fire"], inc["t"])
        self.phones = set()  # UiClient-подобные: .push(str)
        self.wake = Wake(settings)
        dl = settings.d.setdefault("delivery", {})
        for k, v in DELIVERY_DEFAULTS.items():
            dl.setdefault(k, v)
        self.delivery = dl
        self._sent = []  # [(t, тип)] — для лимитов

    @property
    def rules(self):
        return self.settings.d["rules"]

    def save_rules(self, rules):
        for r in rules:
            r.setdefault("id", uuid.uuid4().hex[:8])
        self.settings.d["rules"] = rules
        self.settings.save()
        self.state = {k: v for k, v in self.state.items() if any(r["id"] == k for r in rules)}
        self.broadcast({"type": "rules", "rules": rules})

    # --- условия --------------------------------------------------------------------

    def _cond(self, rid, i, c, now, ctx):
        """-> (истина, текст причины)"""
        t = c["type"]
        st = self.state.setdefault(rid, {"on": False, "last_fire": 0, "since": {}})["since"]

        def held(ok, hold, txt):
            if not ok:
                st.pop(i, None)
                return False, ""
            st.setdefault(i, now)
            return now - st[i] >= hold, txt

        live = ctx["live"]
        if t == "detect":
            thr = c.get("min_score") or ctx["threshold"]
            cls, det = set(c.get("cls") or []), c.get("detector", "main")
            hit = None
            if live:
                if det == "main":
                    b = ctx["best"]
                    hit = b if b and b["label"] in cls and b["score"] >= thr else None
                else:
                    for n, r in ctx["dets"].items():
                        if (det == "any" or det == n) and r.get("best") in cls and r["score"] >= thr:
                            hit = {"label": r["best"], "score": r["score"], "name": n}
                            break
            return held(bool(hit), c.get("hold_s", 0),
                        f"похоже на {hit['label']} {round(hit['score'])}%" if hit else "")
        if t == "events":
            win = now - c.get("window_min", 5) * 60
            n = 0
            for e in self.hub.events.query(win, now + 1):
                r = e.get("reasons") or {}
                if c.get("cls") and ((r.get("class") or {}).get("label") not in c["cls"] and e.get("label") not in c["cls"]):
                    continue
                if c.get("reasons") and not set(c["reasons"]) & set(r):
                    continue
                n += 1
            return n >= c.get("count", 3), f"{n} событий за {c.get('window_min', 5)} мин"
        if t == "loud":
            ex = (ctx["raw_live"] or {}).get("excess")
            return held(live and ex is not None and ex >= c.get("excess_db", 15), c.get("hold_s", 0), f"+{ex} дБ над фоном")
        if t == "alert":
            a = self.hub.alerts
            if not a.active:
                return False, ""
            thr = a.threats()
            th = {x["type"] for x in thr}
            want = set(c.get("threats") or [])
            if want and not (want & th):
                return False, ""
            return True, "тревога" + (": " + ", ".join(sorted({x["name"] for x in thr})) if thr else "")
        if t == "near":
            nr = self.hub.alerts.near(now, c.get("within_min", 10) * 60)
            return bool(nr), ("рядом: " + nr[0]["text"][:80]) if nr else ""
        if t == "approach":
            e = ctx["dets"].get("engine") or {}
            ok = live and (e.get("info") or {}).get("trend") == "приближается" and (e.get("score") or 0) > 0
            return held(ok, c.get("hold_s", 5), "мотор приближается")
        if t == "mode":
            return self.hub.modes.current(now) == c.get("mode", "night"), f"режим {c.get('mode')}"
        if t == "time":
            h = datetime.fromtimestamp(now)
            m = h.hour * 60 + h.minute
            f = [int(x) for x in c.get("from", "22:00").split(":")]
            to = [int(x) for x in c.get("to", "07:00").split(":")]
            a, b = f[0] * 60 + f[1], to[0] * 60 + to[1]
            return (a <= m < b) if a <= b else (m >= a or m < b), f"{c.get('from')}–{c.get('to')}"
        if t == "wake":
            cur = self.wake.current(now)
            return cur == c.get("state", "sleep"), WAKE_NAMES.get(cur, cur)
        if t == "offline":
            age = ctx["audio_age"]
            return age >= c.get("sec", 60), f"звука нет {int(age)} с"
        return False, ""

    # --- такт -------------------------------------------------------------------------

    def tick(self, now=None):
        now = now or time.time()
        h = self.hub
        age = now - (h.last_audio_t or h.started)  # до первого кадра — считаем от запуска сервера
        last = h.matcher.last or {}
        ctx = {"live": age is not None and age < 3, "audio_age": age, "raw_live": last.get("live"),
               "best": last.get("best"), "dets": last.get("dets") or {}, "threshold": h.matcher.threshold}
        for r in self.rules:
            if not r.get("enabled") or not r.get("conditions"):
                continue
            res = [self._cond(r["id"], i, c, now, ctx) for i, c in enumerate(r["conditions"])]
            ok = all(x[0] for x in res) if r.get("logic", "all") == "all" else any(x[0] for x in res)
            st = self.state.setdefault(r["id"], {"on": False, "last_fire": 0, "since": {}})
            if ok and not st["on"] and now - st["last_fire"] >= r.get("cooldown_min", 10) * 60:
                st["last_fire"] = now
                self.fire(r, [x[1] for x in res if x[0] and x[1]], now)
            st["on"] = ok
        # эскалация
        for inc in self.incidents[-50:]:
            esc = inc.get("escalate")
            if esc and self.delivery["escalation"] and not inc.get("acked") and not inc.get("escalated") and not inc.get("suppressed") \
                    and now - inc["t"] >= esc.get("after_s", 60):
                inc["escalated"] = now
                self._send(inc, esc.get("actions") or [], escalation=True)
                self._save_inc()

    def fire(self, rule, reasons, now=None, test=False):
        now = now or time.time()
        a = self.hub.alerts
        inc = {"id": uuid.uuid4().hex[:10], "t": now, "rule_id": rule["id"], "rule": rule["name"], "reasons": reasons,
               "actions": rule.get("actions", []), "escalate": rule.get("escalate"), "test": test, "acked": None,
               "always": bool(rule.get("always")), "wake": self.wake.current(now),
               "alert": a.active, "threats": sorted({t["type"] for t in a.threats()}) if a.active else []}
        self.incidents.append(inc)
        self.incidents = self.incidents[-500:]
        self._save_inc()
        log.info("сценарий «%s»: %s", rule["name"], "; ".join(reasons))
        self.hub.add_log("server", f"сценарий «{rule['name']}»{' (тест)' if test else ''}: {'; '.join(reasons)}")
        self._send(inc, inc["actions"])
        return inc

    def _fmt(self, text, inc):
        a = self.hub.alerts
        nr = a.near()
        return (text or "").replace("{time}", datetime.fromtimestamp(inc["t"]).strftime("%H:%M")) \
            .replace("{reasons}", "; ".join(inc["reasons"])).replace("{rule}", inc["rule"]) \
            .replace("{threats}", ", ".join(t["name"] for t in a.threats()) or "без уточнения") \
            .replace("{near}", nr[0]["text"][:120] if nr else "")

    def set_delivery(self, d):
        for k, v in d.items():
            if k in DELIVERY_DEFAULTS:
                self.delivery[k] = type(DELIVERY_DEFAULTS[k])(v)
        self.settings.save()
        self.broadcast({"type": "delivery", **self.delivery})

    def _policy(self, inc, acts):
        """Глобальные правила доставки -> (действия, пометки). «Будить всегда» и тесты — мимо правил."""
        if inc.get("always") or inc.get("test"):
            return acts, []
        dl, now, notes = self.delivery, time.time(), []
        self._sent = [x for x in self._sent if now - x[0] < 3600]
        alarms_hour = sum(1 for _, t in self._sent if t == "alarm")
        out = []
        for a in acts:
            a = dict(a)
            if a["type"] == "alarm":
                why = None
                if not dl["alarms"]:
                    why = "будильники выключены"
                elif dl["alarm_only_alert"] and not self.hub.alerts.active:
                    why = "будильник только при тревоге"
                elif dl["max_alarms_hour"] and alarms_hour >= dl["max_alarms_hour"]:
                    why = f"лимит {dl['max_alarms_hour']} будильников в час"
                if why:
                    a = {"type": "notify", "level": "high", "text": "🚨 " + a.get("text", ""), "was": "alarm"}
                    notes.append(why)
            if a["type"] == "notify":
                high = a.get("level") == "high"
                if (high and not dl["high"]) or (not high and not dl["low"]):
                    notes.append("громкие выключены" if high else "тихие выключены")
                    continue
                if not high and dl["low_not_sleeping"] and self.wake.current() == "sleep":
                    notes.append("тихие не шлю, пока сплю")
                    continue
                last = max((t for t, k in self._sent if k == "notify"), default=0)
                if dl["gap_s"] and now - last < dl["gap_s"] and a.get("was") != "alarm":
                    notes.append(f"интервал {dl['gap_s']} с")
                    continue
            out.append(a)
        for a in out:
            self._sent.append((now, a["type"]))
        return out, notes

    def _send(self, inc, actions, escalation=False):
        acts = [{**x, "text": self._fmt(x.get("text", ""), inc)} for x in actions]
        # моё состояние: «не сплю» — будильник -> громкое уведомление; «пауза» — ничего (кроме «будить всегда» и тестов)
        wake = self.wake.current()
        if not inc.get("always") and not inc.get("test"):
            if wake == "pause":
                inc["suppressed"] = "пауза"
                self._save_inc()
                self.broadcast({"type": "incident", "incident": {k: v for k, v in inc.items() if k != "actions"},
                                "actions": [], "escalation": escalation})
                return
            if wake == "awake":
                acts = [{"type": "notify", "level": "high", "text": "🚨 " + a.get("text", ""), "was": "alarm"}
                        if a["type"] == "alarm" else a for a in acts]
                inc["downgraded"] = any(a.get("was") == "alarm" for a in acts) or inc.get("downgraded", False)
        acts, notes = self._policy(inc, acts)
        if notes:
            inc["delivery"] = sorted(set(inc.get("delivery", []) + notes))
            inc["downgraded"] = inc.get("downgraded") or any(a.get("was") == "alarm" for a in acts)
            self._save_inc()
        self.broadcast({"type": "incident", "incident": {k: v for k, v in inc.items() if k != "actions"},
                        "actions": acts, "escalation": escalation})

    def ack(self, iid, verdict="ok", by="phone"):
        for inc in self.incidents:
            if inc["id"] == iid:
                inc["acked"] = {"t": time.time(), "verdict": verdict, "by": by}
                # проснулся по будильнику — дальше не будим, только уведомляем (пока в коридоре)
                m = self.wake.d.get("ack_awake_min", 30)
                if verdict == "ok" and m and not inc.get("test") and any(a["type"] == "alarm" for a in inc.get("actions", [])) \
                        and self.wake.current() == "sleep":
                    self.wake.set("awake", m)
                    self.broadcast({"type": "wake", **self.wake.state()})
                self._save_inc()
                self.broadcast({"type": "ack", "id": iid, "verdict": verdict})
                return inc
        return None

    def _save_inc(self):
        self.inc_path.write_text(json.dumps(self.incidents, ensure_ascii=False))

    def broadcast(self, msg):
        s = json.dumps(msg, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o))
        for p in list(self.phones):
            p.push(s)
