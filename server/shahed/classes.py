"""Классы звуков: встроенные + свои (Собака, Разговор, Сирена…). Хранятся в settings["classes"].

kind:  threat — угроза (может создавать события и будить);  noise — помеха (отсекает ложные, не событие);
       ignore — фон. transient — «взрывной» (сравнивается только удар, не бывает на уровне фона).
Словари LABELS (hub) и CLASS_COLORS (templates) и множества TRANSIENT/ENGINE обновляются на месте,
поэтому весь остальной код видит изменения сразу.
"""

import re
import uuid

BUILTIN = [
    {"key": "shahed", "name": "Шахед", "color": "#f25555", "kind": "threat", "transient": False},
    {"key": "rocket", "name": "Ракета", "color": "#c77dff", "kind": "threat", "transient": True},
    {"key": "ppo", "name": "ППО / взрыв", "color": "#f5a524", "kind": "threat", "transient": True},
    {"key": "moto", "name": "Мотоцикл", "color": "#4ea8ff", "kind": "noise", "transient": False},
    {"key": "car", "name": "Машина", "color": "#2ec4b6", "kind": "noise", "transient": False},
    {"key": "other", "name": "Другое", "color": "#9aa3b5", "kind": "noise", "transient": False},
    {"key": "ignore", "name": "Игнорировать", "color": "#3ecf8e", "kind": "ignore", "transient": False},
]
KINDS = {"threat": "🚨 угроза", "noise": "🔇 помеха", "ignore": "фон"}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class Classes:
    def __init__(self, settings, labels: dict, colors: dict, transient: set, engine: set):
        self.settings = settings
        self.labels, self.colors, self.transient, self.engine = labels, colors, transient, engine
        saved = {c["key"]: c for c in settings.d.get("classes", [])}
        items = []
        for b in BUILTIN:  # встроенные: берём сохранённые правки имени/цвета
            items.append({**b, **{k: v for k, v in saved.pop(b["key"], {}).items() if k in ("name", "color", "kind", "transient")},
                          "builtin": True})
        items += [{**c, "builtin": False} for c in saved.values()]
        self.items = items
        self.apply()

    def apply(self):
        self.labels.clear()
        self.labels.update({c["key"]: c["name"] for c in self.items})
        self.colors.clear()
        self.colors.update({c["key"]: c["color"] for c in self.items})
        self.transient.clear()
        self.transient.update(c["key"] for c in self.items if c["kind"] == "threat" and c.get("transient"))
        self.engine.clear()
        self.engine.update(c["key"] for c in self.items
                           if c["key"] != "ignore" and not (c["kind"] == "threat" and c.get("transient")))
        self.settings.d["classes"] = [{k: v for k, v in c.items() if k != "builtin"} for c in self.items]
        self.settings.save()

    def get(self, key):
        return next((c for c in self.items if c["key"] == key), None)

    def kind(self, key):
        c = self.get(key)
        return c["kind"] if c else "noise"

    def create(self, name, color="#9aa3b5", kind="noise", transient=False):
        name = (name or "").strip()[:40]
        if not name:
            raise ValueError("пустое название")
        if any(c["name"].lower() == name.lower() for c in self.items):
            raise ValueError("такой класс уже есть")
        c = {"key": "c_" + uuid.uuid4().hex[:6], "name": name, "color": color if _HEX.match(color or "") else "#9aa3b5",
             "kind": kind if kind in ("threat", "noise") else "noise", "transient": bool(transient), "builtin": False}
        self.items.append(c)
        self.apply()
        return c

    def update(self, key, **kw):
        c = self.get(key)
        if not c:
            raise KeyError(key)
        if "name" in kw and kw["name"].strip():
            c["name"] = kw["name"].strip()[:40]
        if "color" in kw and _HEX.match(kw["color"] or ""):
            c["color"] = kw["color"]
        if "kind" in kw and kw["kind"] in ("threat", "noise") and key != "ignore":
            c["kind"] = kw["kind"]
        if "transient" in kw:
            c["transient"] = bool(kw["transient"])
        self.apply()
        return c

    def delete(self, key):
        c = self.get(key)
        if not c:
            raise KeyError(key)
        if c["builtin"]:
            raise ValueError("встроенный класс удалить нельзя — можно переименовать")
        self.items.remove(c)
        self.apply()

    def public(self):
        return {"items": self.items, "kinds": KINDS}
