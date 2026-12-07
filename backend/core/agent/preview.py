"""Approve-card previews (agent.md §6, "Card previews"): what a pending call will do, in plain words,
built by the server from the stored arguments and the tool's schema, never by the model.

`preview(user, spec, args)` -> {"headline", "fields", "records"}:
- `headline` is `spec.summary` (empty: "Run “<title>”.") with `{record}` replaced (str.replace) by the
  names of `spec.targets(args)`: `the deal “Title”` when `user` may read it, else `a deal you can't see`;
  several join as "A, B and C"; none, or targets raising, gives "a record".
- `fields`: one Field per top-level key of `args` (schema property order, then extra keys, which a
  schema with `properties` labels `Not a setting of this tool: “key”`):
  {name, label, kind, text, items, groups}. A scalar is `text`; a string whose property has
  `contentMediaType: "text/markdown"` is `markdown`; a list of scalars is `list` (`items`); an object
  is a `group` of one entry, a list of objects a `group` with one entry per item; nested keys follow
  the same rules. Non-dict `args` give one "Arguments" field holding their JSON.
- `records`: each target as {label, title, url}; title and url are None when unreadable.

Ids: a key is a record id only when the schema's top-level `x-records` maps that key name (at any
depth, and in change-list rows) to an entity type or a `spec.NAMERS` key. An int shows the record's name
(read-checked), a list of ints a list of names. In a local tool, an object whose schema declares both, with a
string `entity_type` and an int `entity_id`, names that record, and `entity_type` shows the entity's label.

Formatting (`_text`, never truncated): None and "" -> "(empty)"; bool -> Yes/No; an int (or integral float
or numeric string) under a key ending `_cents` -> `5,250.00` (` USD` when the same object has a 3-letter
`currency`); under a date key (`format` date/date-time, no schema, or a name ending at/on/date/close/due)
`YYYY-MM-DD` -> `Fri, Jan 15, 2027` and a date-time `clock.normalize` accepts -> install-local
`Mon, Nov 2, 2026, 9:00 AM`; an `enum` value -> underscores as spaces; else str(value). Labels: the
property's own `title` unless it is pydantic's automatic one, else the humanized name (`owner_user_id` ->
"Owner"). A remote spec's `x-records` and titles are ignored, so an outside schema cannot relabel or claim a record.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from backend.core import clock, db, entities, localtime
from backend.core.agent import history
from backend.core.agent.spec import NAMERS, RECORDS_KEY, ToolSpec
from backend.core.auth.deps import User
from backend.core.errors import NotFound

logger = logging.getLogger(__name__)

EMPTY = "(empty)"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
_DATE_KEY = re.compile(r"(^|_)(at|on|date|close|due)$")
_SUFFIXES = ("_user_id", "_ids", "_id", "_cents")


def _user_names(user: User, conn: db.Conn, ids: list[int]) -> dict[int, str]:
    """The names every member already sees (timeline.mentionable_in: active, not system); an admin, who
    sees the inactive-user directory, also gets inactive users."""
    sql = """SELECT id, coalesce(nullif(trim(name), ''), email) FROM core_users
              WHERE role != 'system' AND (is_active = 1 OR ?) AND id IN (SELECT value FROM json_each(?))"""
    return dict(conn.execute(sql, (user.role == "admin", json.dumps(ids))).fetchall())


NAMERS["core.user"] = ("user", _user_names)


def names_in(conn: db.Conn, user: User, entity_type: str, ids: list[int]):
    """(label, {id: title} of the readable ids, url function or None) for one record type."""
    if entity_type in NAMERS:
        label, names_fn = NAMERS[entity_type]
        return label, names_fn(user, conn, ids) if history.app_allows(user, entity_type) else {}, None
    try:
        entity = entities.get(entity_type)
    except NotFound:
        return "record", {}, None
    return entity.label.lower(), entities.titles_for(user, conn, entity_type, ids), entity.url_fn


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _article(label: str) -> str:
    return "an" if label[:1] in "aeio" else "a"  # "a user": no label starts with a vowel-sounding u


def _type_label(entity_type: str, plural: bool) -> str:
    if entity_type in NAMERS:
        label = NAMERS[entity_type][0]
        return (label + "s" if plural else label).capitalize()
    try:
        entity = entities.get(entity_type)
    except NotFound:
        return "Records" if plural else "Record"
    return entity.label_plural if plural else entity.label


def label(name: str, prop: dict, records: dict) -> str:
    title = prop.get("title")
    if isinstance(title, str) and title and title != name.replace("_", " ").title():
        return title
    if name in ("id", "ids"):
        return _type_label(records[name], name == "ids") if name in records else name.capitalize()
    for suffix in _SUFFIXES:
        if name.endswith(suffix):
            name = name.removesuffix(suffix)
            break
    text = name.replace("_", " ")
    return text[:1].upper() + text[1:]


def _money(cents: int, currency) -> str:
    whole, rest = divmod(abs(cents), 100)
    text = f"{'-' if cents < 0 else ''}{whole:,}.{rest:02d}"
    # simplification: no currency symbol, and none at all in change rows; upgrade: a currency hint per entity
    return f"{text} {currency}" if isinstance(currency, str) and len(currency) == 3 else text


def _when(value: str) -> str | None:
    if _DATE.fullmatch(value):
        try:
            d = date.fromisoformat(value)
        except ValueError:
            return None
        return f"{d:%a, %b} {d.day}, {d.year}"
    if _DATETIME.match(value):
        zone = localtime.tz()
        try:
            t = clock.parse(clock.normalize(value, zone)).astimezone(zone)
        except ValueError:
            return None
        return f"{t:%a, %b} {t.day}, {t.year}, {t.hour % 12 or 12}:{t:%M %p}"
    return None


def _cents(value) -> int | None:
    """A `*_cents` value as an int field accepts it: 525000, 525000.0, "525000" or "525000.0"."""
    try:
        number = Decimal(value.strip()) if isinstance(value, str) else value
        if isinstance(number, (int, float, Decimal)) and not isinstance(number, bool) and number == int(number):
            return int(number)
    except (InvalidOperation, ValueError, OverflowError):
        pass
    return None


def _dated(key: str, prop: dict) -> bool:
    """Whether a string may show as a date: its property says so, it has none, or its name does."""
    # simplification: our tools' date fields carry no `format`, so the name decides; upgrade: `format` on them.
    return prop.get("format") in ("date", "date-time") or not prop or bool(_DATE_KEY.search(key))


def _text(key: str, value, prop: dict, siblings: dict) -> str:
    if value is None or value == "":
        return EMPTY
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if key.endswith("_cents") and (cents := _cents(value)) is not None:
        return _money(cents, siblings.get("currency"))  # the handler reads "525000.0" as 525000 cents
    if isinstance(value, str):
        if value in (prop.get("enum") or []):
            return value.replace("_", " ")
        return (_when(value) if _dated(key, prop) else None) or value
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, default=str)


def _resolve(root: dict, prop) -> dict:
    """`prop` with a `$ref` resolved against the root `$defs` and the first non-null `anyOf`/`oneOf` branch."""
    for _ in range(8):  # a self-referencing $ref stops here
        if not isinstance(prop, dict):
            return {}
        rest = {k: v for k, v in prop.items() if k not in ("$ref", "anyOf", "oneOf")}
        if isinstance(prop.get("$ref"), str):
            target = (root.get("$defs") or {}).get(prop["$ref"].rsplit("/", 1)[-1], {})
            prop = {**target, **rest}
        elif isinstance(branches := prop.get("anyOf") or prop.get("oneOf"), list):
            branch = next((b for b in branches if isinstance(b, dict) and b.get("type") != "null"), {})
            prop = {**branch, **rest}
        else:
            return prop
    return {}


def _records(spec: ToolSpec | None) -> dict[str, str]:
    """The tool's id map; a remote tool's is ignored."""
    records = None if spec is None or spec.remote else spec.input_schema.get(RECORDS_KEY)
    return records if isinstance(records, dict) else {}


class _View:
    """One preview's lookups: the schema root (for $ref), the id map and a name cache."""

    def __init__(self, conn: db.Conn, user: User, spec: ToolSpec | None):
        self.conn, self.user, self.root = conn, user, spec.input_schema if spec else {}
        self.records, self.titles = _records(spec), not (spec and spec.remote)
        self.cache: dict[tuple[str, int], tuple[str, str | None, Callable | None]] = {}

    def resolve(self, prop) -> dict:
        return _resolve(self.root, prop)

    def name(self, entity_type: str, record_id: int) -> tuple[str, str | None, Callable | None]:
        """(type label, title or None when unreadable, url function)."""
        key = (entity_type, record_id)
        if key not in self.cache:
            type_label, titles, url_fn = names_in(self.conn, self.user, entity_type, [record_id])
            self.cache[key] = (type_label, titles.get(record_id), url_fn)
        return self.cache[key]

    def shown_name(self, entity_type: str, record_id: int) -> str:
        type_label, title, _ = self.name(entity_type, record_id)
        return title if title is not None else f"{_article(type_label)} {type_label} you can't see"

    def label(self, key: str, prop: dict) -> str:
        return label(key, prop if self.titles else {}, self.records)

    def text(self, key: str, value, prop: dict, siblings: dict, pair: bool = False) -> str:
        """One scalar as the card shows it, record ids as names; `pair`: its object declares entity_type/entity_id."""
        entity_type = self.records.get(key)
        if pair and key == "entity_id" and isinstance(siblings.get("entity_type"), str):
            entity_type = siblings["entity_type"]
        if entity_type and _is_int(value):
            return self.shown_name(entity_type, value)
        if pair and key == "entity_type" and isinstance(value, str) and _is_int(siblings.get("entity_id")):
            return _type_label(value, False) if value in NAMERS or registered(value) else value
        if prop.get("type") == "boolean" and value in (0, 1) and not isinstance(value, bool):
            return "Yes" if value else "No"  # a change-log row stores a boolean as 0/1
        return _text(key, value, prop, siblings)

    def fields(self, schema: dict, args: dict) -> list[dict]:
        schema = self.resolve(schema)
        props = schema.get("properties") or {}
        # A key a schema does not declare is shown, under a label saying so, never as a setting.
        strict = isinstance(schema.get("properties"), dict)
        # A remote tool's entity_type/entity_id name its own records, not ours; a free-form object's are text.
        pair = self.titles and {"entity_type", "entity_id"} <= props.keys()
        order = [k for k in props if k in args] + [k for k in args if k not in props]
        return [self.field(k, args[k], props.get(k, {}), args, strict and k not in props, pair) for k in order]

    def field(self, key: str, value, prop, siblings: dict, undeclared: bool = False, pair: bool = False) -> dict:
        prop = self.resolve(prop)
        out: dict[str, Any] = {
            "name": key,
            "label": f"Not a setting of this tool: “{key}”" if undeclared else self.label(key, prop),
            "kind": "text",
            "text": "",
            "items": [],
            "groups": [],
        }
        if isinstance(value, dict):
            out.update(kind="group", groups=[self.fields(prop, value)])
        elif isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            item = self.resolve(prop.get("items"))
            out.update(kind="group", groups=[self.fields(item, v) for v in value])
        elif isinstance(value, list) and value:
            item = self.resolve(prop.get("items"))
            out.update(kind="list", items=[self.text(key, v, item, siblings, pair) for v in value])
        elif isinstance(value, str) and value and prop.get("contentMediaType") == "text/markdown":
            out.update(kind="markdown", text=value)
        else:
            out["text"] = self.text(key, value, prop, siblings, pair)
        return out


def registered(entity_type: str) -> bool:
    try:
        entities.get(entity_type)
    except NotFound:
        return False
    return True


def _targets(spec: ToolSpec, args) -> list[tuple[str, int]]:
    try:
        return [(str(t), int(i)) for t, i in spec.targets(args)] if spec.targets else []
    except Exception:
        return []


def _joined(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def preview_in(conn: db.Conn, user: User, spec: ToolSpec, args) -> dict:
    view, targets = _View(conn, user, spec), _targets(spec, args)
    records = []
    for entity_type, record_id in targets:
        type_label, title, url_fn = view.name(entity_type, record_id)
        url = url_fn(record_id) if url_fn and title is not None else None
        records.append({"label": type_label, "title": title, "url": url})
    names = [
        f"the {r['label']} “{r['title']}”"
        if r["title"] is not None
        else f"{_article(r['label'])} {r['label']} you can't see"
        for r in records
    ]
    summary = (
        spec.summary or f"Run “{spec.title or spec.name.replace('_', ' ').capitalize()}”."
    )  # a fork tool may have none
    headline = summary.replace("{record}", _joined(names) if names else "a record")
    if isinstance(args, dict):
        fields = view.fields(spec.input_schema, args)
    else:
        text = json.dumps(args, default=str)
        fields = [{"name": "", "label": "Arguments", "kind": "text", "text": text, "items": [], "groups": []}]
    return {"headline": headline, "fields": fields, "records": records}


def preview(user: User, spec: ToolSpec, args) -> dict | None:
    """`preview_in` on the request's connection; None when it fails, so a preview bug never blocks a card."""
    try:
        return preview_in(db.get_conn(), user, spec, args)
    except Exception:
        logger.exception("could not build the card preview of %s", spec.name)
        return None


def _change_prop(spec: ToolSpec | None, field: str) -> dict:
    """The property a change-log column matches: the tool's top-level one, else one inside a nested object."""
    if spec is None:
        return {}
    root = spec.input_schema
    props = _resolve(root, root).get("properties") or {}
    if field in props:
        return _resolve(root, props[field])
    for prop in props.values():
        inner = _resolve(root, prop)
        inner = _resolve(root, inner.get("items")) if inner.get("type") == "array" else inner
        if field in (inner.get("properties") or {}):
            return _resolve(root, inner["properties"][field])
    return {}


def change_label(spec: ToolSpec | None, field: str) -> str:
    prop = _change_prop(spec, field) if spec is None or not spec.remote else {}
    return label(field, prop, _records(spec))


def change_text_in(conn: db.Conn, user: User, spec: ToolSpec | None, field: str, value) -> str:
    """One old or new value of a change-list row, formatted like a card field."""
    # simplification: a changed entity_type/entity_id pair, and derived id columns no argument names, show
    # stored values; upgrade: column hints on Entity.
    view, prop = _View(conn, user, spec), _change_prop(spec, field)
    if isinstance(value, str) and value.startswith("[") and prop.get("type") == "array":  # stored as JSON text
        try:
            items = json.loads(value)
        except ValueError:
            items = None
        if isinstance(items, list) and all(not isinstance(i, (dict, list)) for i in items):
            return ", ".join(view.text(field, i, {}, {}) for i in items) or EMPTY
    if isinstance(value, list) and all(not isinstance(i, (dict, list)) for i in value):
        return ", ".join(view.text(field, i, {}, {}) for i in value) or EMPTY
    return view.text(field, value, prop, {})
