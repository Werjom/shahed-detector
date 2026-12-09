"""Официальная тревога и тип угрозы.

Источники (опрашиваются в фоне):
  alerts.in.ua API  — если задан токен: тревога вплоть до громады + типы угроз (основной источник);
  ubilling.net.ua   — без токена: тревога по областям (запасной, раз в минуту — там строгий лимит);
  t.me/s/kpszsu     — публичная веб-версия канала Повітряних сил: что летит и куда (баллистика, БпЛА, КАБ…);
                      сообщение «про нас», если упоминает область/город из настроек (регулярки ниже + свои слова);
  местные каналы    — например kievinform_ua1 (Киев по районам): все сообщения «про нас»,
                      а упоминание своих районов (near) — «рядом».
«Відбій» в канале гасит угрозы из этого канала, объявленные до него.
"""

import asyncio
import html
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

import aiohttp

log = logging.getLogger("alerts")

OBLASTS = {  # название как у ubilling/alerts.in.ua -> как ищем в тексте каналов
    "м. Київ": r"Ки[їє]в(?!щин)", "Київська область": r"Київщин|Ки[їє]в",
    "Вінницька область": r"Вінниц|Вінничин", "Волинська область": r"Волин|Луцьк",
    "Дніпропетровська область": r"Дніпр", "Донецька область": r"Донеч|Донецьк|Краматорськ|Слов.янськ",
    "Житомирська область": r"Житомир", "Закарпатська область": r"Закарпат|Ужгород",
    "Запорізька область": r"Запоріж", "Івано-Франківська область": r"Франків|Прикарпат",
    "Кіровоградська область": r"Кіровоградщин|Кропивницьк", "Луганська область": r"Луганщин|Луганськ",
    "Львівська область": r"Льв[іо]в|Львівщин", "Миколаївська область": r"Микола[їє]в|Миколаївщин",
    "Одеська область": r"Одес", "Полтавська область": r"Полтав", "Рівненська область": r"Рівн",
    "Сумська область": r"Сум[иаиуі]\b|Сумщин", "Тернопільська область": r"Терноп[іо]л",
    "Харківська область": r"Харк[іо]в|Харківщин", "Херсонська область": r"Херсон",
    "Хмельницька область": r"Хмельниц|Хмельниччин", "Черкаська область": r"Черкас|Черкащин",
    "Чернівецька область": r"Чернівц|Буковин", "Чернігівська область": r"Черніг[іо]в|Чернігівщин",
}

THREATS = [  # (тип, регулярка по тексту канала) — порядок = приоритет
    ("allclear", r"(?i)відбій"),
    ("ballistic", r"(?i)баліст|Іскандер|KN-23"),
    ("mig31k", r"МіГ-31|(?i:кинджал)"),
    ("cruise", r"(?i)крилат|Калібр|Х-101|Х-555|Х-22|Х-59|Х-69"),
    ("jet_drone", r"(?i)реактивн"),
    ("drones", r"БпЛА|(?i:шахед|дрон|мопед|герань)|🛵"),
    ("missile", r"(?i)ракет|🚀"),
    ("kab", r"КАБ"),
    ("aviation", r"(?i)авіаці|Ту-95|Ту-22|Ту-160|літак"),
    ("explosion", r"(?i)вибух|💥"),
    ("air_defense", r"(?i)збиття|збит|ППО|мобільн\w* груп"),
    ("incoming", r"✈️|⚠️|(?i:курс|йде|летить|в укриття)"),
]
THREAT_NAMES = {"ballistic": "баллистика", "mig31k": "МиГ-31К / Кинджал", "cruise": "крылатые ракеты",
                "missile": "ракеты", "jet_drone": "реактивные БпЛА", "drones": "дроны (шахеды)", "kab": "КАБы",
                "aviation": "авиация", "unknown": "сообщение", "explosion": "взрывы", "air_defense": "работа ПВО",
                "incoming": "летит (курс)", "allclear": "отбой",
                # типы alerts.in.ua
                "ballistic_missiles": "баллистика", "cruise_missiles": "крылатые ракеты",
                "mig31k_departure": "МиГ-31К / Кинджал", "guided_aerial_bombs": "КАБы",
                "tactic_aircraft_activity": "тактическая авиация", "strategic_aircraft_activity": "стратегическая авиация",
                "unspecified_missiles": "ракеты", "air_defense": "работа ПВО"}
TG_CHANNEL = "kpszsu"
THREAT_TTL = 30 * 60  # сообщение канала «актуально» 30 мин


def classify(text):
    out = [k for k, rx in THREATS if re.search(rx, text)]
    if "allclear" in out:
        return ["allclear"]
    if "incoming" in out and len(out) > 1:
        out.remove("incoming")  # есть что-то конкретнее
    if "jet_drone" in out and "drones" in out:
        out.remove("drones")
    if "missile" in out and len(out) > 1 and {"ballistic", "cruise", "mig31k"} & set(out):
        out.remove("missile")
    return out or ["unknown"]


def parse_tg(page: str):
    """HTML t.me/s/<канал> -> [(id, unix, text)]; посты без текста (только фото) пропускаются."""
    out = []
    for block in page.split('class="tgme_widget_message_wrap')[1:]:
        pid = re.search(r'data-post="[^/]+/(\d+)"', block)
        body = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)
        dt = re.search(r'<time datetime="([^"]+)"', block)
        if not (pid and body and dt):
            continue
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", body.group(1)))).strip()
        out.append((int(pid.group(1)), datetime.fromisoformat(dt.group(1)).timestamp(), text))
    return out


class Alerts:
    def __init__(self, root: Path, settings):
        self.settings = settings
        c = settings.d.setdefault("alerts", {})
        c.setdefault("oblast", "")          # как в OBLASTS
        c.setdefault("keywords", "")        # свои слова через запятую: город, район, громада
        c.setdefault("token", "")           # alerts.in.ua
        c.setdefault("boost", True)         # во время тревоги — ночная чувствительность
        c.setdefault("local_channels", "")  # местные каналы через запятую (все сообщения — про нас)
        c.setdefault("near", "")            # свои районы/улицы: упоминание = «рядом»
        self.cfg = c
        self.hist_path = root / "alerts_history.json"
        self.history = json.loads(self.hist_path.read_text()) if self.hist_path.exists() else []
        for h in self.history:  # незакрытые записи от прошлого запуска — закрываем, чтобы не накладывались
            if h.get("t1") is None:
                h["t1"] = max(h["t0"], self.hist_path.stat().st_mtime if self.hist_path.exists() else h["t0"])
        self.active = False
        self.since = None
        self.src = None
        self.api_threats = []                # из alerts.in.ua
        self.api_locations = []
        self.oblast_states = {}
        self.feed = []                       # последние сообщения канала [{id,t,text,types,rel}]
        self.last_tg_id = {}
        self.errors = {}
        self.updated = {}
        self.on_change = None

    # --- что показывать -------------------------------------------------------

    def _rx(self):
        parts = []
        if self.cfg["oblast"] in OBLASTS:
            parts.append(OBLASTS[self.cfg["oblast"]])
        parts += [re.escape(w.strip()) for w in self.cfg["keywords"].split(",") if w.strip()]
        return re.compile("|".join(parts), re.I) if parts else None

    def threats(self, now=None):
        now = now or time.time()
        types = {}
        for t in self.api_threats:
            types[t["threat_type"]] = {"type": t["threat_type"], "name": THREAT_NAMES.get(t["threat_type"], t["threat_type"]),
                                       "src": "alerts.in.ua", "text": t.get("source_message", "")}
        cleared = {}  # канал -> время последнего «відбій»
        for p in self.feed:
            if "allclear" in p["types"]:
                cleared[p["ch"]] = max(cleared.get(p["ch"], 0), p["t"])
        for p in self.feed:
            if p["rel"] and now - p["t"] < THREAT_TTL and p["t"] > cleared.get(p["ch"], 0):
                for k in p["types"]:
                    if k in ("allclear", "unknown"):
                        continue
                    types.setdefault(k, {"type": k, "name": THREAT_NAMES.get(k, k), "src": p["ch"],
                                         "text": p["text"], "t": p["t"]})
        return list(types.values())

    def near(self, now=None, window=15 * 60):
        """Сообщения про свои районы за последние 15 мин (после отбоя в том же канале — не считаем)."""
        now = now or time.time()
        return [p for p in self.feed if p.get("near") and now - p["t"] < window]

    def channels(self):
        loc = [c.strip().lstrip("@").split("/")[-1] for c in self.cfg["local_channels"].split(",") if c.strip()]
        return [(TG_CHANNEL, False)] + [(c, True) for c in loc if c and c != TG_CHANNEL]

    def state(self):
        return {"active": self.active, "since": self.since, "src": self.src, "threats": self.threats(),
                "near": self.near(),
                "locations": self.api_locations, "feed": self.feed[:40], "cfg": {**self.cfg, "token": bool(self.cfg["token"])},
                "oblasts": list(OBLASTS), "oblast_states": self.oblast_states, "errors": self.errors, "updated": self.updated}

    def history_range(self, t0, t1):
        out = [h for h in self.history if (h.get("t1") or time.time()) >= t0 and h["t0"] <= t1]
        return out

    # --- обновление -----------------------------------------------------------

    def _set_active(self, on: bool, src: str):
        now = time.time()
        self.src = src
        if on == self.active:
            return
        self.active = on
        if on:
            self.since = now
            self.history.append({"t0": now, "t1": None, "src": src, "threats": []})
            log.info("ТРЕВОГА (%s)", src)
        else:
            if self.history and self.history[-1]["t1"] is None:
                self.history[-1]["t1"] = now
                self.history[-1]["threats"] = sorted({t["type"] for t in self.threats()})
            self.since = None
            log.info("отбой (%s)", src)
        self.history = self.history[-2000:]
        self.hist_path.write_text(json.dumps(self.history, ensure_ascii=False))
        if self.on_change:
            self.on_change()

    async def _get(self, s, url, **kw):
        async with s.get(url, timeout=aiohttp.ClientTimeout(total=15), **kw) as r:
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}")
            return await r.text()

    async def poll_api(self, s):
        tok = self.cfg["token"]
        d = json.loads(await self._get(s, "https://api.alerts.in.ua/v1/alerts/active.json",
                                       headers={"Authorization": f"Bearer {tok}"}))
        rx, ob = self._rx(), self.cfg["oblast"]
        mine = [a for a in d.get("alerts", []) if a.get("alert_type") == "air_raid" and (
            (ob and (a.get("location_title") == ob or (a.get("location_oblast") == ob and a.get("location_type") == "oblast")))
            or (rx and rx.search(a.get("location_title", ""))))]
        self.api_locations = [a["location_title"] for a in mine]
        self.api_threats = [t for a in mine for t in (a.get("threats") or [])]
        self._set_active(bool(mine), "alerts.in.ua")

    async def poll_ubilling(self, s):
        d = json.loads(await self._get(s, "https://ubilling.net.ua/aerialalerts/"))
        self.oblast_states = {k: v["alertnow"] for k, v in d.get("states", {}).items()}
        ob = self.cfg["oblast"]
        if ob in self.oblast_states and not self.cfg["token"]:
            self._set_active(self.oblast_states[ob], "ubilling (область)")

    def _near_rx(self):
        w = [re.escape(x.strip()) for x in self.cfg["near"].split(",") if x.strip()]
        return re.compile("|".join(w), re.I) if w else None

    def _mark(self, p, local):
        rx, nrx = self._rx(), self._near_rx()
        p["rel"] = local or bool(rx and rx.search(p["text"]))
        p["near"] = bool(nrx and nrx.search(p["text"]))

    async def poll_tg(self, s):
        changed = False
        for ch, local in self.channels():
            try:
                page = await self._get(s, f"https://t.me/s/{ch}", headers={"User-Agent": "Mozilla/5.0"})
            except Exception as e:
                self.errors[f"tg:{ch}"] = str(e)[:100]
                continue
            self.errors.pop(f"tg:{ch}", None)
            last = self.last_tg_id.get(ch, 0)
            new = [p for p in parse_tg(page) if p[0] > last]
            for pid, ts, text in new:
                p = {"ch": ch, "id": pid, "t": ts, "text": text, "types": classify(text), "local": local}
                self._mark(p, local)
                self.feed.append(p)
                changed |= p["rel"]
            if new:
                self.last_tg_id[ch] = max(p[0] for p in new)
        self.feed = sorted(self.feed, key=lambda p: -p["t"])[:120]
        if changed and self.on_change:
            self.on_change()

    def refresh_relevance(self):
        loc = {c for c, l in self.channels() if l}
        for p in self.feed:
            self._mark(p, p["ch"] in loc)

    async def run(self):
        async with aiohttp.ClientSession() as s:
            tick = 0
            while True:
                jobs = [("tg", self.poll_tg, 2)]  # каждые 30 с
                if self.cfg["token"]:
                    jobs.append(("api", self.poll_api, 1))       # каждые 15 с
                jobs.append(("ubilling", self.poll_ubilling, 4))  # каждые 60 с
                for name, fn, every in jobs:
                    if tick % every:
                        continue
                    try:
                        await fn(s)
                        self.errors.pop(name, None)
                        self.updated[name] = time.time()
                    except Exception as e:
                        self.errors[name] = f"{type(e).__name__}: {e}"[:200]
                tick += 1
                await asyncio.sleep(15)
