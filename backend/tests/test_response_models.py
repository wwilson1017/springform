"""Every core route that answers with a response model, called through the real app as admin and as
member. Each answers with exactly the key paths it answered with before it had a model:
`fixtures/response_shapes.json` was recorded from the untyped routes, and a change that reshapes a
route on purpose re-records it with `RECORD_SHAPES=1 uv run pytest backend/tests/test_response_models.py`
and reviews the diff (off by default: CI only compares). The file holds one key path per line, and the
core settings' paths once, under "core settings". App setting keys and report params are app data, checked against their
declarations rather than pinned. The models forbid extra keys, so a key a service adds without adding
it to the model answers 500 here instead of silently vanishing from the response."""

import itertools
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, FastAPI, Response
from pydantic import BaseModel

from backend.apps.todos import service as todos_service
from backend.core import clock, db as core_db, settings
from backend.core.agent import deferred, providers, registry as tool_registry
from backend.core.agent.providers import fake
from backend.core.gtd import service as gtd_service
from backend.core.platform import keys
from backend.core.reports import registry
from backend.core.reports.registry import Report
from backend.core.requests import github
from backend.core.sheets import google, startup as sheets_startup
from backend.tests.fixtures import gtd_stub, mcp_stub
from backend.tests.test_routes_are_typed import in_scope

SHAPES = Path(__file__).parent / "fixtures" / "response_shapes.json"
OK = (200, 201, 202)
UNPINNED = {  # "METHOD /path": why exercise() does not call this typed route yet
    "GET /api/agent/intents": "not pinned yet: a gap when this check landed (#172), to pin in a follow-up",
    "DELETE /api/agent/intents/{intent_id}": "not pinned yet: a gap when this check landed (#172), to pin in a follow-up",
    "POST /api/agent/turns/{turn_id}/cancel": "not pinned yet: needs a turn still running",
    "POST /api/core/backups/destination/test": "not pinned yet: needs a reachable S3 endpoint",
    "GET /api/core/files": "not pinned yet: a gap when this check landed (#172), to pin in a follow-up",
    "POST /api/core/files": "not pinned yet: a multipart upload",
    "GET /api/core/notifications": "not pinned yet: a gap when this check landed (#172), to pin in a follow-up",
    "POST /api/core/notifications/{notification_id}/read": "not pinned yet: a gap when this check landed (#172), to pin in a follow-up",
}
SETTINGS_ROUTES = ("/api/core/settings", "/api/core/settings/{key}")  # bodies keyed by every setting, app keys included
CORE_SETTINGS = "core settings"  # the fixture entry holding each core setting's key paths, stated once
SETTINGS_FIELDS = ("defaults", "values")


def pinnable(spec: dict) -> set[str]:
    """In-scope routes with a success body that names a schema; a 204 has no body to pin."""
    return {
        route
        for route, op in in_scope(spec).items()
        if any(
            code.startswith("2") and code != "204" and "$ref" in json.dumps(response.get("content", {}))
            for code, response in op["responses"].items()
        )
    }


def pinned_routes(labels) -> set[str]:
    """ "GET /api/core/apps admin note" -> "GET /api/core/apps"."""
    return {" ".join(label.split()[:2]) for label in labels}


def core_only(label, body):
    """Keep core's envelope, without pinning app-owned settings or report schemas."""
    if label.split()[1] in SETTINGS_ROUTES:
        return {
            **body,
            **{
                field: {k: v for k, v in body[field].items() if k in keys.CORE_KEYS} for field in ("defaults", "values")
            },
        }
    if label.startswith("GET /api/core/reports "):
        return [{**report, "params": None} for report in body]
    return body


def shape(body, prefix: str = "") -> list[str]:
    """Every key path in a JSON body, sorted: `items[].owner.id`."""
    paths: set[str] = set()
    if isinstance(body, dict):
        for key, value in body.items():
            paths.add(prefix + key)
            paths.update(shape(value, f"{prefix}{key}."))
    elif isinstance(body, list):
        for item in body:
            paths.update(shape(item, prefix.removesuffix(".") + "[]."))
    return sorted(paths)


def _is_settings(label: str) -> bool:
    return label != CORE_SETTINGS and label.split()[1] in SETTINGS_ROUTES


def _under(paths: list[str], field: str) -> list[str]:
    return sorted(p.removeprefix(f"{field}.") for p in paths if p.startswith(f"{field}."))


def compact(seen: dict[str, list[str]]) -> dict[str, list[str]]:
    """For the fixture: a settings route's `defaults.*` and `values.*` paths become
    `defaults.{core settings}` when they match the one "core settings" list exactly; anything else
    stays spelled out, so expand(compact(seen)) == seen."""
    labels = [label for label in seen if _is_settings(label)]
    if not labels:
        return dict(seen)
    core = _under(seen[labels[0]], SETTINGS_FIELDS[0])
    out = {CORE_SETTINGS: core, **seen}
    for label in labels:
        paths = seen[label]
        for field in SETTINGS_FIELDS:
            if _under(paths, field) == core:
                paths = sorted({p for p in paths if not p.startswith(f"{field}.")} | {f"{field}.{{{CORE_SETTINGS}}}"})
        out[label] = paths
    return out


def expand(stored: dict[str, list[str]]) -> dict[str, list[str]]:
    """The fixture as full key paths per label: `defaults.{core settings}` spelled out."""
    core = stored.get(CORE_SETTINGS, [])
    out = {}
    for label, paths in stored.items():
        if label == CORE_SETTINGS:
            continue
        full: set[str] = set()
        for path in paths:
            field, _, rest = path.partition(".")
            if rest == f"{{{CORE_SETTINGS}}}":
                full.update(f"{field}.{p}" for p in core)
            else:
                full.add(path)
        out[label] = sorted(full)
    return out


def dump(stored: dict[str, list[str]]) -> str:
    """One key path per line, sorted, so two changes to different routes touch different lines."""
    return json.dumps(stored, indent=1, sort_keys=True) + "\n"


class Recorder(dict):
    """hit(client, method, route, note, json=, params=, **path_params) -> body; keeps each response
    under "<METHOD> <route> <role> [note]"."""

    def __call__(self, who, method: str, route: str, note: str = "", *, json=None, params=None, **path):
        r = who.request(method, route.format(**path), json=json, params=params)
        label = " ".join(filter(None, (method, route, who.user["role"], note)))
        assert label not in self, label
        assert r.status_code in OK, (label, r.status_code, r.text)
        self[label] = r
        return r.json()


def _github() -> httpx.MockTransport:
    numbers = itertools.count(1)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body, n = json.loads(request.content), next(numbers)
            return httpx.Response(201, json={
                "number": n, "html_url": f"https://github.com/acme/ops/issues/{n}", "title": body["title"],
                "state": "open", "labels": [{"name": label} for label in body["labels"]], "updated_at": clock.now_iso(),
            })  # fmt: skip
        return httpx.Response(200, json=[])

    return httpx.MockTransport(handler)


def _service_account() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return json.dumps(
        {"type": "service_account", "client_email": "sheets@demo.iam.gserviceaccount.com", "private_key": pem.decode()}
    )


async def _started(name: str) -> bool:
    return True


def exercise(app, login_as, monkeypatch) -> dict[str, httpx.Response]:
    """Call every typed route once per role that may call it, in an order that gives each body
    something to show (links, channels, tool calls, change-log rows)."""
    monkeypatch.setenv("AGENT_FAKE_PROVIDER", "1")
    # Response shapes, not the prompt budget: a fork whose apps fill the budget defers
    # example_create_widget to the catalog, and the confirm below never comes (test_prompt_budget owns that).
    monkeypatch.setattr(deferred, "BUDGET_TOKENS", 10**9)
    monkeypatch.setenv("MCP_ALLOW_PRIVATE", "1")
    monkeypatch.setattr(github, "transport", _github())
    sheet = SimpleNamespace(read=lambda spreadsheet_id, a1: [["name", "color"], ["Sprocket", "teal"], ["Gear"]])
    monkeypatch.setattr(google, "make_client", lambda info: sheet)
    monkeypatch.setattr(providers, "make", lambda provider, key, model: fake.FakeProvider(model))
    app.state.scheduler = SimpleNamespace(jobs={"core.backup": None}, run_now=_started)
    fake.reset()
    sheets_startup.on_startup()
    admin, member = login_as("admin"), login_as("member")
    monkeypatch.setitem(settings.DEFAULTS, "zz_fork.color", "teal")
    monkeypatch.setitem(
        registry._REPORTS,
        "zz_fork.sales",
        Report(
            key="zz_fork.sales",
            label="Fork sales",
            app="zz_fork",
            params={"type": "object", "properties": {"region": {"type": "string"}}, "required": ["region"]},
            run=lambda params, user: (["region"], [[params["region"]]]),
        ),
    )
    both, hit = (admin, member), Recorder()

    # ── Platform: health, apps, workspace, settings, jobs ──
    hit(member, "GET", "/api/health")
    for c in both:
        hit(c, "GET", "/api/core/apps")
        hit(c, "GET", "/api/core/workspace")
    hit(admin, "GET", "/api/core/settings")
    hit(admin, "PUT", "/api/core/settings", json={
        "values": {"workspace.name": "Acme Bakery", "github.repo": "acme/ops", "github.token": "tok3n"},
    })  # fmt: skip
    hit(admin, "DELETE", "/api/core/settings/{key}", key="workspace.name")
    hit(admin, "PATCH", "/api/core/apps/{slug}", slug="example", json={"hidden": False})
    slugs = [a["slug"] for a in admin.get("/api/core/apps").json()]
    hit(admin, "PUT", "/api/core/apps/order", json={"slugs": slugs[::-1]})
    with core_db.transaction() as conn:
        now = clock.now_iso()
        conn.execute(
            """INSERT INTO core_job_runs (job, app, trigger, status, started_at, finished_at)
               VALUES ('core.backup', 'core', 'manual', 'ok', ?, ?)""",
            (now, now),
        )
        conn.execute(
            """INSERT INTO core_outbox (hook, payload, created_at, available_at, attempts, last_error, dead_at)
               VALUES ('core.example', '{}', ?, ?, 5, 'gave up', ?)""",
            (now, now, now),
        )
    hit(admin, "GET", "/api/core/jobs")
    hit(admin, "GET", "/api/core/jobs/runs")
    hit(admin, "GET", "/api/core/jobs/outbox/dead")
    hit(admin, "POST", "/api/core/jobs/{name}/run", name="core.backup")

    # ── Guide and requests ──
    for c in both:
        slug = hit(c, "GET", "/api/core/guide")[0]["slug"]
        hit(c, "GET", "/api/core/guide/search", params={"q": "backup"})
        hit(c, "GET", "/api/core/guide/{slug}", slug=slug)
        hit(c, "POST", "/api/core/requests", json={"title": f"Request from {c.user['role']}", "description": "Please."})
        hit(c, "GET", "/api/core/requests")
        hit(c, "GET", "/api/core/requests/config")
    hit(admin, "POST", "/api/core/requests/refresh")

    # ── Backups and sheets ──
    run = hit(admin, "POST", "/api/core/backups/run")
    hit(admin, "GET", "/api/core/backups")
    hit(admin, "POST", "/api/core/backups/key")
    hit(admin, "GET", "/api/core/backups/{stamp}/manifest", stamp=run["snapshot"].split(".")[0])
    destination = {"endpoint": "https://s3.example.com", "bucket": "b", "access_key_id": "id", "secret_key": "s"}
    hit(admin, "PUT", "/api/core/backups/destination", json=destination)  # no network: nothing uploads until a run
    hit(admin, "PUT", "/api/core/backups/passphrase", json={"passphrase": "a long passphrase"})
    hit(admin, "DELETE", "/api/core/backups/passphrase")
    hit(admin, "DELETE", "/api/core/backups/destination")
    hit(admin, "PUT", "/api/core/sheets/credentials", json={"service_account_json": _service_account()})
    hit(admin, "GET", "/api/core/sheets/credentials")
    sheets = hit(admin, "GET", "/api/core/sheets")
    sheet_id = next(s["id"] for s in sheets if (s["app"], s["name"]) == ("example", "widgets"))
    hit(
        admin,
        "PATCH",
        "/api/core/sheets/{sheet_id}",
        sheet_id=sheet_id,
        json={"spreadsheet_id": "abc123", "range": "A1:B"},
    )
    hit(admin, "POST", "/api/core/sheets/{sheet_id}/refresh", sheet_id=sheet_id)
    hit(admin, "GET", "/api/core/sheets/{sheet_id}/preview", sheet_id=sheet_id)

    # ── Contacts ──
    people = {}
    for c in both:
        role = c.user["role"]
        pid = hit(
            c,
            "POST",
            "/api/core/contacts/people",
            json={"name": f"Pat {role}", "email": f"pat.{role}@example.com", "tags": ["vip"]},
        )["id"]
        oid = hit(
            c,
            "POST",
            "/api/core/contacts/organizations",
            json={"name": f"Acme {role}", "domain": f"{role}.example.com"},
        )["id"]
        people[role] = pid
        link = {"person_id": pid, "organization_id": oid, "role": "Owner"}
        hit(c, "POST", "/api/core/contacts/links", json={**link, "is_primary": True, "started_on": "2026-01-05"})
        hit(c, "PATCH", "/api/core/contacts/links", json={**link, "new_role": "Founder"})
        channel = hit(
            c,
            "POST",
            "/api/core/contacts/channels",
            json={"owner_type": "person", "owner_id": pid, "kind": "url", "value": "https://example.com/pat"},
        )
        hit(c, "PATCH", "/api/core/contacts/channels/{part_id}", part_id=channel["id"], json={"label": "Site"})
        address = hit(
            c,
            "POST",
            "/api/core/contacts/addresses",
            json={
                "owner_type": "organization",
                "owner_id": oid,
                "kind": "office",
                "line1": "1 Main St",
                "city": "Springfield",
            },
        )
        hit(c, "PATCH", "/api/core/contacts/addresses/{part_id}", part_id=address["id"], json={"postal_code": "00000"})
        hit(c, "PATCH", "/api/core/contacts/people/{record_id}", record_id=pid, json={"title": "Baker"})
        hit(c, "PATCH", "/api/core/contacts/organizations/{record_id}", record_id=oid, json={"industry": "Food"})
        hit(c, "GET", "/api/core/contacts/people/{record_id}", record_id=pid)
        hit(c, "GET", "/api/core/contacts/organizations/{record_id}", record_id=oid)
        hit(c, "GET", "/api/core/contacts/people")
        hit(c, "GET", "/api/core/contacts/organizations")
        hit(c, "GET", "/api/core/contacts/search", params={"q": "pat"})
        twin = hit(c, "POST", "/api/core/contacts/people", "twin", json={"name": f"Pat {role}"})["id"]
        org_twin = hit(
            c,
            "POST",
            "/api/core/contacts/organizations",
            "twin",
            json={"name": f"Acme {role} Two", "domain": f"{role}.example.com"},
        )["id"]
        hit(c, "GET", "/api/core/contacts/people/duplicates")
        hit(c, "GET", "/api/core/contacts/organizations/duplicates")
        hit(c, "POST", "/api/core/contacts/people/merge", json={"target_id": pid, "source_id": twin})
        hit(c, "POST", "/api/core/contacts/organizations/merge", json={"target_id": oid, "source_id": org_twin})
        hit(c, "GET", "/api/core/contacts/people/{record_id}", "merged", record_id=twin)
        hit(c, "GET", "/api/core/contacts/organizations/{record_id}", "merged", record_id=org_twin)
        for kind, record_id in (("people", pid), ("organizations", oid)):
            hit(c, "DELETE", f"/api/core/contacts/{kind}/{{record_id}}", record_id=record_id)
            hit(c, "POST", f"/api/core/contacts/{kind}/{{record_id}}/restore", record_id=record_id)
        hit(c, "DELETE", "/api/core/contacts/channels/{part_id}", part_id=channel["id"])
        hit(c, "DELETE", "/api/core/contacts/addresses/{part_id}", part_id=address["id"])
        hit(c, "DELETE", "/api/core/contacts/links", json={**link, "role": "Founder"})

    # ── Records: timeline, fields, views, reports, notifications, change log ──
    for c, other in ((admin, member), (member, admin)):
        mention = f"@[{other.user['name']}](user:{other.user['id']})"
        target = {"entity_type": "core.person", "entity_id": people["admin"]}
        hit(c, "POST", "/api/core/timeline", json={**target, "body": f"Call back {mention}"})
        hit(c, "GET", "/api/core/timeline", params=target)
        hit(c, "GET", "/api/core/timeline/mentionable")
    definition = hit(admin, "POST", "/api/core/fields/definitions", json={
        "entity_type": "core.person", "label": "Shoe size", "type": "select", "options": ["S", "M"],
    })  # fmt: skip
    hit(
        admin,
        "PATCH",
        "/api/core/fields/definitions/{definition_id}",
        definition_id=definition["id"],
        json={"label": "Size"},
    )
    for c in both:
        hit(c, "GET", "/api/core/fields/entity-types")
        hit(c, "GET", "/api/core/fields/definitions", params={"entity_type": "core.person"})
        view = hit(
            c,
            "POST",
            "/api/core/views",
            json={
                "surface": "core.people",
                "name": f"Mine {c.user['role']}",
                "payload": {"q": "pat", "sort": ["name"]},
            },
        )
        hit(c, "PATCH", "/api/core/views/{view_id}", view_id=view["id"], json={"version": 1, "name": "Renamed"})
        hit(c, "POST", "/api/core/views/{view_id}/share", view_id=view["id"], json={"is_shared": True})
        hit(c, "GET", "/api/core/views", params={"surface": "core.people"})
        listed = hit(c, "GET", "/api/core/reports")
        assert {r["key"]: r["params"] for r in listed} == {r.key: r.params for r in registry.for_user(c.principal)}
        hit(c, "GET", "/api/core/reports/{key}", key="zz_fork.sales", params={"region": "north"})
        hit(c, "GET", "/api/core/notifications/unread-count")
        hit(c, "POST", "/api/core/notifications/read-all")
        hit(c, "GET", "/api/core/notifications/push/public-key")
        endpoint = f"https://push.example.com/{c.user['role']}"
        hit(
            c,
            "POST",
            "/api/core/notifications/push/subscribe",
            json={"endpoint": endpoint, "keys": {"p256dh": "k", "auth": "a"}},
        )
        hit(c, "DELETE", "/api/core/notifications/push/subscribe", json={"endpoint": endpoint})
        hit(c, "GET", "/api/core/changelog")

    # ── Reminders ──
    for c in both:
        target = {"entity_type": "core.person", "entity_id": people[c.user["role"]]}
        made = hit(c, "POST", "/api/core/reminders", json={
            "title": "Call Pat", "due_at": "2026-11-05T09:00:00Z", "repeat": {"freq": "weekly"}, **target,
        })  # fmt: skip
        hit(c, "GET", "/api/core/reminders")
        hit(c, "GET", "/api/core/reminders/for", params=target)
        hit(c, "PATCH", "/api/core/reminders/{reminder_id}", reminder_id=made["id"], json={"note": "About the order"})
        hit(c, "POST", "/api/core/reminders/{reminder_id}/snooze", reminder_id=made["id"], json={
            "until": "2026-11-06T09:00:00Z",
        })  # fmt: skip
        hit(c, "POST", "/api/core/reminders/{reminder_id}/done", reminder_id=made["id"])

    # ── Whisk ──
    for c in both:
        hit(c, "GET", "/api/agent/status")
        hit(c, "GET", "/api/agent/agents")
    hit(admin, "PATCH", "/api/agent/agents/{slug}", slug="whisk", json={"personality": "Be brief."})
    hit(admin, "GET", "/api/agent/providers")
    hit(admin, "PUT", "/api/agent/providers/{provider}", provider="openai", json={"api_key": "sk-test"})
    hit(admin, "POST", "/api/agent/providers/{provider}/test", provider="openai")
    for c, decision in ((admin, "approve"), (member, "deny")):
        cid = hit(c, "POST", "/api/agent/conversations", json={})["id"]
        hit(c, "PATCH", "/api/agent/conversations/{conversation_id}", conversation_id=cid, json={"title": "Widgets"})
        fake.script(
            {"tool": "example_create_widget", "args": {"name": f"Gizmo {decision}"}}, "I'd like to create that widget."
        )
        stream = c.post("/api/agent/chat", json={"conversation_id": cid, "message": "make a widget"}).text
        events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
        run_id = next(e["tool_run_id"] for e in events if e["type"] == "confirm")
        hit(c, "GET", "/api/agent/conversations/{conversation_id}", "pending", conversation_id=cid)
        extra = {"always_allow": True} if decision == "approve" else {"reason": "Not that one."}
        hit(c, "POST", "/api/agent/confirm", decision, json={"tool_run_id": run_id, "decision": decision, **extra})
        hit(c, "POST", "/api/agent/confirm", "again", json={"tool_run_id": run_id, "decision": decision})
        hit(c, "GET", "/api/agent/conversations/{conversation_id}", "resolved", conversation_id=cid)
        hit(c, "GET", "/api/agent/conversations")
        hit(c, "DELETE", "/api/agent/conversations/{conversation_id}", conversation_id=cid)
    hit(admin, "GET", "/api/agent/usage")  # after the chats above, so its rows are not empty
    rule_id = hit(admin, "GET", "/api/agent/approval-rules")[0]["id"]  # saved by the approve above
    hit(admin, "DELETE", "/api/agent/approval-rules/{rule_id}", rule_id=rule_id)
    hit(member, "GET", "/api/agent/approval-rules", "none")
    for c in both:
        made = hit(
            c, "POST", "/api/agent/checkins", json={"name": "Look", "prompt": "Overdue?", "schedule": "every:60"}
        )
        hit(c, "GET", "/api/agent/checkins")
        hit(c, "POST", "/api/agent/checkins/{checkin_id}/run", checkin_id=made["id"])
        hit(c, "PATCH", "/api/agent/checkins/{checkin_id}", checkin_id=made["id"], json={"enabled": False})
    skill = hit(admin, "POST", "/api/core/skills", json={
        "name": "weekly-count", "description": "Count the stock every Monday", "body": "1. Count each shelf.",
    })  # fmt: skip
    hit(admin, "PATCH", "/api/core/skills/{skill_id}", skill_id=skill["id"], json={"pinned": True})
    hit(admin, "POST", "/api/core/skills/{skill_id}/{action}", skill_id=skill["id"], action="archive")
    hit(admin, "GET", "/api/core/skills", params={"status": "archived"})
    ids = [todos_service.create_item(member.principal, t, visibility="team")["id"] for t in ("Flour", "Sugar")]
    fake.script({"tool": "todos_bulk_update", "args": {"ids": ids, "fields": {"visibility": "private"}}}, "Waiting.")
    stream = member.post("/api/agent/chat", json={"message": "make them private"}).text  # it hides them: a card
    events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
    run_id = next(e["tool_run_id"] for e in events if e["type"] == "confirm")
    hit(member, "GET", "/api/agent/change-lists/{tool_run_id}", "staged", tool_run_id=run_id)
    hit(member, "POST", "/api/agent/confirm", "change list", json={"tool_run_id": run_id, "decision": "approve"})
    hit(member, "POST", "/api/agent/change-lists/{tool_run_id}/undo", tool_run_id=run_id)

    # ── MCP: inbound links and outbound servers ──
    for c in both:
        hit(c, "POST", "/api/core/mcp/links", json={"label": f"Laptop {c.user['role']}"})
        hit(c, "GET", "/api/core/mcp/links")
    hit(admin, "GET", "/api/core/mcp/links", "all", params={"all": "true"})
    with mcp_stub.serve("stub-token") as (url, _):
        before = tool_registry.current()
        try:
            server_id = hit(
                admin,
                "POST",
                "/api/core/mcp/servers",
                json={"name": "Stub", "url": url, "token": "stub-token", "prefix": "stub"},
            )["id"]
            hit(admin, "GET", "/api/core/mcp/servers")
            hit(admin, "PATCH", "/api/core/mcp/servers/{server_id}", server_id=server_id, json={"name": "Stub todos"})
            hit(admin, "POST", "/api/core/mcp/servers/{server_id}/refresh", server_id=server_id)
            hit(admin, "POST", "/api/core/mcp/servers/{server_id}/test", server_id=server_id)
        finally:
            tool_registry.set_current(before)
            fake.reset()

    # ── GTD suite connect and launcher links ──
    with gtd_stub.serve() as (base, state, _):
        before = tool_registry.current()
        try:
            assert admin.put("/api/core/settings", json={"values": {"mcp.gtd_base_url": base}}).status_code == 200
            hit(admin, "GET", "/api/core/gtd")
            hit(admin, "POST", "/api/core/gtd/connect")
            state.approved = True
            gtd_service._pending["next_poll"] = 0
            hit(admin, "POST", "/api/core/gtd/connect/poll", "approved")
            link_id = hit(admin, "GET", "/api/core/launcher/links")[0]["id"]
            hit(member, "GET", "/api/core/launcher/links")
            hit(admin, "PATCH", "/api/core/launcher/links/{link_id}", link_id=link_id, json={"hidden": True})
            hit(admin, "DELETE", "/api/core/gtd")
        finally:
            tool_registry.set_current(before)
            gtd_service._pending = None

    # Admin-only routers refuse members before any model is involved.
    for method, path in (
        ("GET", "/api/core/settings"), ("GET", "/api/core/jobs"), ("GET", "/api/core/backups"), ("GET", "/api/core/sheets"),
        ("GET", "/api/agent/providers"), ("GET", "/api/core/mcp/servers"), ("POST", "/api/core/requests/refresh"),
        ("GET", "/api/agent/usage"), ("GET", "/api/core/skills"), ("GET", "/api/core/gtd"),
    ):  # fmt: skip
        assert member.request(method, path).status_code == 403, path
    return hit


def test_typed_routes_answer_with_their_recorded_keys(app, login_as, monkeypatch, freeze):
    freeze("2026-11-02T15:00:00Z")
    responses = exercise(app, login_as, monkeypatch)
    app_keys = {k for k in settings.DEFAULTS if k not in keys.CORE_KEYS}
    for label, r in responses.items():
        if label.split()[1] in SETTINGS_ROUTES:
            for field in ("defaults", "values"):
                assert set(r.json()[field]) - keys.CORE_KEYS.keys() == app_keys, (label, field)
    seen = {label: shape(core_only(label, r.json())) for label, r in responses.items()}
    if os.environ.get("RECORD_SHAPES") == "1":  # opt-in: rewrite the fixture, then review its diff
        SHAPES.write_text(dump(compact(seen)))
    assert compact(seen) == json.loads(SHAPES.read_text())  # exact: order and duplicates count, as written


def test_every_typed_route_has_a_pinned_shape(app):
    typed = pinnable(app.openapi())
    assert {"GET /api/health", "GET /api/core/reminders", "POST /api/agent/conversations"} <= typed
    # What exercise() hit: the test above holds them equal.
    pinned = pinned_routes(expand(json.loads(SHAPES.read_text())))
    assert sorted(typed - pinned - UNPINNED.keys()) == [], "exercise() the typed route, or list it in UNPINNED"
    assert sorted(UNPINNED.keys() & pinned) == [], "stale UNPINNED entries: the route is pinned now"
    assert sorted(UNPINNED.keys() - typed) == [], "stale UNPINNED entries: the route is untyped now, or gone"


def test_the_coverage_check_flags_an_unpinned_typed_route():
    class Thing(BaseModel):
        id: int

    router = APIRouter(prefix="/api/core/demo")

    @router.get("/pinned", response_model=Thing)
    def pinned() -> dict:
        return {"id": 1}

    @router.get("/unpinned", response_model=list[Thing])
    def unpinned() -> list[dict]:
        return []

    @router.get("/untyped")
    def bare() -> dict:
        return {}

    @router.delete("/thing", status_code=204)
    def delete_thing() -> Response:
        return Response(status_code=204)

    demo = FastAPI()
    demo.include_router(router)
    typed = pinnable(demo.openapi())
    assert typed == {"GET /api/core/demo/pinned", "GET /api/core/demo/unpinned"}
    assert typed - pinned_routes(["GET /api/core/demo/pinned admin note"]) == {"GET /api/core/demo/unpinned"}


def test_the_fixture_states_core_settings_once_and_round_trips():
    core = ["timezone", "workspace.name"]
    settings_body = ["defaults", *[f"defaults.{k}" for k in core], "secrets", "values", *[f"values.{k}" for k in core]]
    seen = {
        "GET /api/core/settings admin": settings_body,
        "PUT /api/core/settings admin": ["defaults", "defaults.timezone", "values"],  # differs: stays spelled out
        "GET /api/health member": ["ok"],
    }
    stored = compact(seen)
    assert stored[CORE_SETTINGS] == core
    assert stored["GET /api/core/settings admin"] == [
        "defaults", "defaults.{core settings}", "secrets", "values", "values.{core settings}",
    ]  # fmt: skip
    assert stored["PUT /api/core/settings admin"] == seen["PUT /api/core/settings admin"]
    assert expand(stored) == seen
    assert max(len(line) for line in dump(stored).splitlines()) < 40  # one key path per line
