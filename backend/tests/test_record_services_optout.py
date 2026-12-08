"""An entity with record_services=False keeps the change log, change lists and Undo.
Notes, files, custom fields and reminders refuse it."""

from dataclasses import replace

import pytest

from backend.core import db as core_db, entities, outbox
from backend.core.agent.providers import fake
from backend.core.contacts import api as contacts
from backend.core.errors import NotFound
from backend.core.timeline import api as timeline
from backend.tests.test_agent_change_lists import bulk, of, row, todo
from backend.tests.test_core_contact_tools import Refused, call

T = "todos.item"


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    monkeypatch.setenv("AGENT_FAKE_PROVIDER", "1")
    fake.reset()
    yield
    fake.reset()


@pytest.fixture
def opted_out(login_as, monkeypatch):
    client = login_as("admin")
    item = todo(client.principal, "Order flour")
    monkeypatch.setitem(entities._ENTITIES, T, replace(entities.get(T), record_services=False))
    return client, item


def test_the_flag_defaults_on_and_only_the_serviced_checkpoints_refuse(opted_out):
    client, item = opted_out
    user = client.principal
    person = entities.get("core.person")
    assert person.record_services is True
    entity = entities.get(T)
    assert entity.record_services is False
    with core_db.transaction() as conn:
        assert entities.authorize(user, conn, T, item, "write") is entity
        with pytest.raises(NotFound, match="does not take notes"):
            entities.get_serviced(T)
        for record_id in (item, item + 1):
            with pytest.raises(NotFound, match="does not take notes"):
                entities.authorize_serviced(user, conn, T, record_id)
        person_id = contacts.create_person_in(conn, user, name="Pat Example")["id"]
        assert entities.authorize_serviced(user, conn, "core.person", person_id) is person
    with pytest.raises(NotFound, match="unknown entity type"):
        entities.get_serviced("nope.thing")


def test_notes_files_fields_and_reminders_refuse_the_type(opted_out):
    client, item = opted_out
    target = {"entity_type": T, "entity_id": item}
    fields = "/api/core/fields"
    responses = [
        client.get("/api/core/timeline", params=target),
        client.post("/api/core/timeline", json={**target, "body": f"@[A](user:{client.principal.id}) hi"}),
        client.get("/api/core/files", params=target),
        client.post("/api/core/files", data=target, files={"file": ("note.txt", b"note")}),
        client.get(f"{fields}/values", params=target),
        client.put(f"{fields}/values", json={**target, "values": {}}),
        client.get(f"{fields}/definitions", params={"entity_type": T}),
        client.post(f"{fields}/definitions", json={"entity_type": T, "label": "Size", "type": "text"}),
        client.post("/api/core/reminders", json={**target, "title": "Reorder", "due_at": "2026-12-30T09:00"}),
        client.get("/api/core/reminders/for", params=target),
    ]
    for response in responses:
        assert response.status_code == 404, (response.request.method, response.url, response.text)
        assert response.json()["detail"] == f"{T} does not take notes, files, custom fields or reminders"
    for table in ("core_timeline", "core_files", "core_field_definitions", "core_reminders"):
        assert core_db.one(f"SELECT id FROM {table} WHERE entity_type = ?", (T,)) is None, table
    assert core_db.one("SELECT timeline_id FROM core_timeline_mentions") is None


def test_whisk_note_and_reminder_tools_refuse_the_type(opted_out):
    client, item = opted_out
    for tool, args in (("core_add_note", {"body": "x"}), ("core_set_reminder", {"due_at": "2026-12-30T09:00"})):
        with pytest.raises(Refused, match="entity_type must be one of: ") as excinfo:
            call(client.principal, tool, entity_type=T, entity_id=item, **args)
        assert T not in str(excinfo.value)
        assert "core.person" in str(excinfo.value)


def change_count(field):
    return core_db.one("SELECT count(*) AS n FROM core_change_log WHERE entity = ? AND field = ?", (T, field))["n"]


def test_an_edit_is_logged_and_undone_without_a_timeline_row(opted_out):
    client, one = opted_out
    two = todo(client.principal, "Call the plumber")
    _, events = bulk(client, [one, two], {"star": True})
    [end] = of(events, "tool_end")
    assert end["status"] == "done" and end["change_list"] is True
    assert row(one)["star"] == row(two)["star"] == 1
    assert change_count("star") == 2
    assert core_db.one("SELECT id FROM core_timeline WHERE entity_type = ?", (T,)) is None

    result = client.post(f"/api/agent/change-lists/{end['tool_run_id']}/undo").json()
    assert result["status"] == "undone" and result["reverted"] == 2 and result["skipped"] == []
    assert row(one)["star"] == row(two)["star"] == 0
    assert change_count("star") == 4
    assert core_db.one("SELECT id FROM core_timeline WHERE entity_type = ?", (T,)) is None


def test_record_changes_in_still_fires_the_hooks(opted_out, monkeypatch):
    client, item = opted_out
    user_id = client.principal.id
    sync, durable = [], []
    monkeypatch.setitem(entities._SUBSCRIBERS, "on_record_changed", list(entities._SUBSCRIBERS["on_record_changed"]))
    monkeypatch.setattr(entities, "_AFTER_HOOKS", list(entities._AFTER_HOOKS))
    monkeypatch.setattr(outbox, "_CONSUMERS", dict(outbox._CONSUMERS))
    entities.subscribe("on_record_changed", lambda conn, kind, id, changes, user_id: sync.append(changes))
    entities.subscribe("after_record_changed", lambda conn, payload: durable.append(payload))

    changes = [{"field": "title", "old": "a", "new": "b"}]
    with core_db.transaction() as conn:
        assert timeline.record_changes_in(conn, T, item, {"title": "a"}, {"title": "b"}, user_id) is None
        assert sync == [changes]
        assert durable == []
    assert change_count("title") == 1
    assert core_db.one("SELECT id FROM core_timeline WHERE entity_type = ?", (T,)) is None
    outbox.drain()
    assert durable == [{"entity_type": T, "entity_id": item, "changes": changes, "user_id": user_id}]


def test_add_system_in_writes_nothing(opted_out):
    _, item = opted_out
    with core_db.transaction() as conn:
        assert timeline.add_system_in(conn, T, item, "Merged #9 into this record.") is None
    assert core_db.one("SELECT id FROM core_timeline WHERE entity_type = ?", (T,)) is None
