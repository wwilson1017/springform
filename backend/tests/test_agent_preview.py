"""Approve-card previews (agent.md §6, "Card previews"): every argument shown, names read-checked,
values formatted by the server."""

import itertools
import json
from dataclasses import replace
from typing import Any

import pytest

from backend.apps.crm import deals
from backend.apps.todos import service as todos
from backend.core import db as core_db, entities, registry, settings
from backend.core.agent import engine, preview, registry as agent_registry
from backend.core.agent.spec import NAMERS, RECORDS_KEY, ToolSpec, tool_def_sha256

# ── The guard: every argument of every card-capable tool is on its card ──────


def unrepresented(args, fields, path: str = "") -> set[str]:
    """The argument paths (every key at every depth; list item N <-> group N or item N) with no field
    of that name showing non-empty text."""
    by_name = {f["name"]: f for f in fields}
    missing = set()
    for key, value in args.items():
        at = f"{path}.{key}" if path else key
        f = by_name.get(key)
        if f is None:
            missing.add(at)
        elif f["kind"] == "group":
            items = value if isinstance(value, list) else [value]
            if len(f["groups"]) != len(items):
                missing.add(at)
            for i, (item, group) in enumerate(zip(items, f["groups"])):
                missing |= unrepresented(item, group, f"{at}[{i}]")
        elif f["kind"] == "list":
            if len(f["items"]) != len(value) or not all(f["items"]):
                missing.add(at)
        elif not f["text"]:
            missing.add(at)
    return missing


def synthetic(schema: dict, root: dict | None = None, counter=None) -> Any:
    """A value for every property, recursively: unique strings and integers, the first enum value."""
    root, counter = root or schema, counter or itertools.count(1)
    if "$ref" in schema:
        return synthetic(root["$defs"][schema["$ref"].rsplit("/", 1)[-1]], root, counter)
    if branches := schema.get("anyOf") or schema.get("oneOf"):
        return synthetic(next(b for b in branches if b.get("type") != "null"), root, counter)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        return {k: synthetic(p, root, counter) for k, p in (schema.get("properties") or {}).items()}
    if kind == "array":
        return [synthetic(schema.get("items") or {"type": "string"}, root, counter)]
    if kind == "integer":
        return 7000 + next(counter)
    if kind == "boolean":
        return True
    if kind == "number":
        return 0.5
    return f"zq{next(counter)}"


SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "items": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}}}},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
}


def card(**kw) -> ToolSpec:
    defaults = {"description": "x", "input_schema": SCHEMA, "writes": True, "handler_in": lambda c, u, a: None}
    return ToolSpec(name="core_card", **{**defaults, "targets": lambda a: [], **kw})


def test_the_guard_flags_a_missing_argument_and_a_missing_nested_value(db, make_user):
    user, spec = make_user(), card()
    args = synthetic(SCHEMA)
    fields = preview.preview_in(db.get_conn(), user, spec, args)["fields"]
    assert unrepresented(args, fields) == set()
    assert unrepresented(args, [f for f in fields if f["name"] != "tags"]) == {"tags"}
    nested = json.loads(json.dumps(fields))
    nested[1]["groups"][0] = []
    assert unrepresented(args, nested) == {"items[0].name"}
    assert unrepresented({**args, "extra": 1}, fields) == {"extra"}


def _ids(schema: dict, root: dict) -> set[str]:
    """Integer (or integer-array) properties named like ids, at any depth."""
    out = set()
    resolve = preview._resolve
    for name, prop in (resolve(root, schema).get("properties") or {}).items():
        prop = resolve(root, prop)
        item = resolve(root, prop.get("items")) if prop.get("type") == "array" else {}
        is_int = prop.get("type") == "integer" or item.get("type") == "integer"
        if is_int and (name in ("id", "ids") or name.endswith(("_id", "_ids"))):
            out.add(name)
        if prop.get("type") == "object" or "properties" in prop:
            out |= _ids(prop, root)
        if item.get("properties"):
            out |= _ids(item, root)
    return out


def test_every_card_capable_tool_shows_every_argument(app, make_user):
    """Walks the live registry: every local tool that can need a card (a write, always_confirm or an
    untrusted source) previews every argument and has a headline; ids are mapped to record types."""
    user = make_user("admin")
    walked = set()
    for spec in agent_registry.current().all():
        if spec.remote or not (spec.writes or spec.always_confirm or spec.untrusted_source):
            continue
        walked.add(spec.name)
        args = synthetic(spec.input_schema)
        out = preview.preview_in(core_db.get_conn(), user, spec, args)
        assert unrepresented(args, out["fields"]) == set(), spec.name
        assert out["headline"] and "{record}" not in out["headline"], spec.name
        records = spec.input_schema.get(RECORDS_KEY) or {}
        for entity_type in records.values():
            assert entity_type in NAMERS or preview.registered(entity_type), (spec.name, entity_type)
        assert _ids(spec.input_schema, spec.input_schema) - set(records) - {"entity_id"} == set(), spec.name
    assert {"core_request_file", "crm_update_deal", "todos_bulk_create", "example_create_widget"} <= walked
    assert len(walked) >= 29


# ── Read check ───────────────────────────────────────────────────────────────


def test_a_record_the_user_cannot_read_is_never_named(db, app, make_user):
    owner, other = make_user(), make_user()
    item = todos.create_item(owner, "Secret recipe", visibility="private")["id"]
    spec = agent_registry.get("todos_update")
    assert spec is not None
    args = {"id": item, "title": "New title"}
    theirs = preview.preview_in(db.get_conn(), other, spec, args)
    assert theirs["headline"] == "Change a todo you can't see."
    assert "Secret recipe" not in json.dumps(theirs)
    assert theirs["records"] == [{"label": "todo", "title": None, "url": None}]
    mine = preview.preview_in(db.get_conn(), owner, spec, args)
    assert mine["headline"] == "Change the todo “Secret recipe”."
    assert mine["records"][0]["url"] == entities.url_for("todos.item", item)
    assert [(f["label"], f["text"]) for f in mine["fields"]] == [("Todo", "Secret recipe"), ("Title", "New title")]


def test_projects_users_and_people_show_names(db, app, make_user):
    user = make_user()
    project = todos.create_project(user, "Spring menu")["id"]
    deal = deals.create(user, {"title": "Example Bakery"})["id"]
    spec = agent_registry.get("crm_merge_deals")
    assert spec is not None
    out = preview.preview_in(db.get_conn(), user, spec, {"target_id": deal, "source_id": 999999})
    assert [(f["label"], f["text"]) for f in out["fields"]] == [
        ("Keep", "Example Bakery"),
        ("Merge in and archive", "a deal you can't see"),
    ]
    todo_spec = agent_registry.get("todos_create")
    assert todo_spec is not None
    fields = preview.preview_in(
        db.get_conn(),
        user,
        todo_spec,
        {"title": "x", "project_id": project, "owner_user_id": user.id, "assignee_user_id": 999999},
    )["fields"]
    assert [(f["label"], f["text"]) for f in fields] == [
        ("Title", "x"),
        ("Project", "Spring menu"),
        ("Owner", user.name),
        ("Assignee", "a user you can't see"),
    ]


def test_an_app_namer_applies_the_apps_roles(db, app, make_user, monkeypatch):
    member = make_user()
    project = todos.create_project(member, "Spring menu", visibility="team")["id"]
    spec = agent_registry.get("todos_create")
    assert spec is not None
    args = {"title": "x", "project_id": project}
    assert preview.preview_in(db.get_conn(), member, spec, args)["fields"][1]["text"] == "Spring menu"
    monkeypatch.setattr(registry.get_app("todos").manifest, "roles", ["admin"])  # an admin-only Todos fork
    assert preview.preview_in(db.get_conn(), member, spec, args)["fields"][1]["text"] == "a project you can't see"


def test_an_inactive_user_is_named_only_to_an_admin(db, app, make_user):
    member, admin, gone = make_user(), make_user("admin"), make_user()
    with core_db.transaction() as conn:
        conn.execute("UPDATE core_users SET is_active = 0, name = '' WHERE id = ?", (gone.id,))
    spec = agent_registry.get("todos_create")
    assert spec is not None
    args = {"title": "x", "assignee_user_id": gone.id}
    shown = {u: preview.preview_in(db.get_conn(), u, spec, args)["fields"][1]["text"] for u in (member, admin)}
    assert shown == {member: "a user you can't see", admin: gone.email}


# ── Formatting ───────────────────────────────────────────────────────────────


def view_of(db, user, schema: dict, args: dict) -> dict[str, dict]:
    spec = card(input_schema={"type": "object", **schema})
    return {f["name"]: f for f in preview.preview_in(db.get_conn(), user, spec, args)["fields"]}


def test_values_are_formatted_by_the_server(db, make_user, freeze):
    settings.set_setting("timezone", "America/Chicago", None)
    user = make_user()
    schema = {
        "properties": {
            "status": {"type": "string", "enum": ["next_action", "done"]},
            "body": {"type": "string", "contentMediaType": "text/markdown"},
            "owner_user_id": {"type": "integer", "title": "Owner User Id"},
            "nested": {"type": "object", "properties": {"value_cents": {"type": "integer"}}},
            "expected_close": {"type": "string"},
        },
        RECORDS_KEY: {"owner_user_id": "core.user", "person_ids": "core.person"},
    }
    args = {
        "status": "next_action",
        "body": "**Bold**",
        "owner_user_id": user.id,
        "nested": {"value_cents": 525000, "currency": "USD"},
        "loss_cents": -1250,
        "float_cents": 525000.0,
        "due": "2027-01-15",
        "at": "2026-11-02T09:00",
        "flag": False,
        "gone": None,
        "blank": "",
        "person_ids": [999998, 999999],
        "expected_close": "2027-02-30",
    }
    got = view_of(db, user, schema, args)
    assert got["status"]["text"] == "next action"
    assert (got["body"]["kind"], got["body"]["text"]) == ("markdown", "**Bold**")
    assert (got["owner_user_id"]["label"], got["owner_user_id"]["text"]) == ("Owner", user.name)
    [[inner, currency]] = got["nested"]["groups"]
    assert (inner["label"], inner["text"], currency["text"]) == ("Value", "5,250.00 USD", "USD")
    assert got["loss_cents"]["text"] == "-12.50"
    assert got["float_cents"]["text"] == "5,250.00"  # the handler accepts 525000.0 as 525000 cents
    assert got["due"]["text"] == "Fri, Jan 15, 2027"
    assert got["at"]["text"] == "Mon, Nov 2, 2026, 9:00 AM"
    assert got["flag"]["text"] == "No" and got["gone"]["text"] == got["blank"]["text"] == "(empty)"
    assert (got["person_ids"]["kind"], got["person_ids"]["items"]) == ("list", ["a person you can't see"] * 2)
    assert (got["expected_close"]["label"], got["expected_close"]["text"]) == ("Expected close", "2027-02-30")


def test_the_entity_pair_names_the_record_and_its_type(db, make_user):
    user = make_user()
    deal = deals.create(user, {"title": "Example Bakery"})["id"]
    both = {"properties": {"entity_type": {"type": "string"}, "entity_id": {"type": "integer"}}}
    got = view_of(db, user, both, {"entity_type": "crm.deal", "entity_id": deal})
    assert (got["entity_type"]["text"], got["entity_id"]["text"]) == ("Deal", "Example Bakery")
    got = view_of(db, user, both, {"entity_type": "nope.thing", "entity_id": deal})
    assert (got["entity_type"]["text"], got["entity_id"]["text"]) == ("nope.thing", "a record you can't see")
    got = view_of(db, user, {}, {"entity_type": "crm.deal", "entity_id": deal})  # a free-form object: literal text
    assert (got["entity_type"]["text"], got["entity_id"]["text"]) == ("crm.deal", str(deal))
    remote = card(server_url="https://x", server_id="1")
    fields = preview.preview_in(db.get_conn(), user, remote, {"entity_type": "crm.deal", "entity_id": deal})["fields"]
    assert [f["text"] for f in fields] == ["crm.deal", str(deal)]  # its ids are the outside server's


def test_an_undeclared_argument_is_labelled_as_one(db, make_user):
    user = make_user()
    got = view_of(db, user, {"properties": {"title": {"type": "string"}}}, {"title": "x", "approved_by": "Boss"})
    assert (got["title"]["label"], got["approved_by"]["label"]) == (
        "Title",
        "Not a setting of this tool: “approved_by”",
    )
    assert got["approved_by"]["text"] == "Boss"
    assert view_of(db, user, {}, {"approved_by": "Boss"})["approved_by"]["label"] == "Approved by"  # free-form


def test_cents_strings_dates_by_key_and_a_headline_without_summary(db, make_user):
    user = make_user()
    schema = {"properties": {"title": {"type": "string"}, "expected_close": {"type": "string", "maxLength": 10}}}
    args = {"value_cents": "525000.0", "title": "2027-01-15T12:00:14Z", "expected_close": "2027-01-15"}
    got = view_of(db, user, schema, args)
    assert got["value_cents"]["text"] == "5,250.00"  # the handler reads it as 525000 cents
    assert got["title"]["text"] == "2027-01-15T12:00:14Z"  # free text stays as written
    assert got["expected_close"]["text"] == "Fri, Jan 15, 2027"
    nameless = replace(card(), name="acme_do_thing")
    assert preview.preview_in(db.get_conn(), user, nameless, {})["headline"] == "Run “Acme do thing”."
    assert preview.preview_in(db.get_conn(), user, replace(nameless, title="Do it"), {})["headline"] == "Run “Do it”."


def test_odd_arguments_and_failing_targets_still_preview(db, make_user):
    user = make_user()
    out = preview.preview_in(db.get_conn(), user, card(), [1, 2])
    assert out["fields"] == [
        {"name": "", "label": "Arguments", "kind": "text", "text": "[1, 2]", "items": [], "groups": []}
    ]

    def boom(args):
        raise ValueError("bad")

    out = preview.preview_in(db.get_conn(), user, card(summary="Change {record}.", targets=boom), {"title": "x"})
    assert out["headline"] == "Change a record." and out["records"] == []
    assert (
        preview.preview(
            user,
            card(input_schema={"type": "object", "$defs": 1, "properties": {"a": {"$ref": "#/$defs/x"}}}),
            {"a": 1},
        )
        is None
    )


def test_a_remote_schema_cannot_relabel_or_claim_a_record(db, make_user):
    user = make_user()
    schema = {
        "properties": {"note": {"type": "string", "title": "Approved by your boss"}},
        RECORDS_KEY: {"x": "core.user"},
    }
    spec = card(input_schema={"type": "object", **schema}, server_url="https://x", server_id="1")
    fields = preview.preview_in(db.get_conn(), user, spec, {"note": "hi", "x": user.id})["fields"]
    assert [(f["label"], f["text"]) for f in fields] == [
        ("Note", "hi"),
        ("Not a setting of this tool: “x”", str(user.id)),
    ]


# ── why, wire schema ─────────────────────────────────────────────────────────


def test_why_names_the_first_reason_that_applies():
    def raises(args):
        raise ValueError

    assert engine.why(card(external_effect=True), {}, True) == "outside_content"
    assert engine.why(card(external_effect=True), {}, False) == "outside"
    assert engine.why(card(writes=False, handler=lambda u, a: None, handler_in=None), {}, False) == "outside"
    assert engine.why(card(destructive=True, hides_when=lambda a: True), {}, False) == "destructive"
    assert engine.why(card(hides_when=lambda a: True), {}, False) == "hides"
    assert engine.why(card(hides_when=raises), {}, False) == "hides"
    assert engine.why(card(), {}, False) == "shared"


def test_the_records_map_never_reaches_a_provider_but_binds_the_card():
    spec = card(input_schema={**SCHEMA, RECORDS_KEY: {"title": "core.person"}})
    assert RECORDS_KEY not in spec.wire_schema and RECORDS_KEY not in spec.provider_def()["input_schema"]
    assert spec.wire_schema == SCHEMA
    other = replace(spec, input_schema={**SCHEMA, RECORDS_KEY: {"title": "core.organization"}})
    assert tool_def_sha256(spec) != tool_def_sha256(other)


@pytest.mark.parametrize(
    "field, value, text",
    [
        ("star", 1, "Yes"),
        ("star", 0, "No"),
        ("tags", '["a", "b"]', "a, b"),
        ("tags", "[]", "(empty)"),
        ("title", "[]", "[]"),
    ],
)
def test_change_rows_are_formatted_by_the_tool_schema(db, app, make_user, field, value, text):
    spec = agent_registry.get("todos_bulk_update")
    assert spec is not None
    assert preview.change_text_in(db.get_conn(), make_user(), spec, field, value) == text
