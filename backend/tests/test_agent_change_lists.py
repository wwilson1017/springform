"""Change lists and Undo (agent.md §6), end to end over HTTP with the FakeProvider."""

import dataclasses
import json
from datetime import timedelta

import pytest

from backend.apps.crm import deals
from backend.apps.todos import service as todos
from backend.apps.todos.tools import REPEATS_NOTE
from backend.core import clock, db as core_db, entities
from backend.core.agent import assembly, change_lists, execute, history, registry
from backend.core.agent.providers import fake
from backend.core.agent.providers.fake import FakeProvider
from backend.core.agent.spec import ToolSpec
from backend.core.contacts import api as contacts
from backend.core.errors import Invalid


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    monkeypatch.setenv("AGENT_FAKE_PROVIDER", "1")
    fake.reset()
    yield
    fake.reset()


def chat(client, **body) -> list[dict]:
    r = client.post("/api/agent/chat", json=body)
    assert r.status_code == 200, r.text
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


def bulk(client, ids, fields, cid=None, tool="todos_bulk_update") -> tuple[int, list[dict]]:
    args = {"ids": ids, "fields": fields} if tool == "todos_bulk_update" else {"deal_ids": ids, "stage": fields}
    fake.script({"tool": tool, "args": args}, "Done or waiting.")
    evs = chat(client, message="bulk edit", **({"conversation_id": cid} if cid else {}))
    return evs[0]["id"], evs


def of(evs, kind) -> list[dict]:
    return [e for e in evs if e["type"] == kind]


def tainted_chat(client) -> int:
    fake.script("Hello.")
    cid = chat(client, message="hi")[0]["id"]
    history.mark_tainted(cid)  # so a routine bulk edit needs its card
    return cid


def todo(user, title, **fields) -> int:
    return todos.create_item(user, title, visibility="team", **fields)["id"]


def row(item_id) -> dict:
    return core_db.must(core_db.one("SELECT * FROM todos_items WHERE id = ?", (item_id,)))


def log_count() -> int:
    return core_db.one("SELECT count(*) AS n FROM core_change_log")["n"]


def confirm(client, run_id, decision="approve") -> dict:
    r = client.post("/api/agent/confirm", json={"tool_run_id": run_id, "decision": decision})
    assert r.status_code == 200, r.text
    return r.json()


def test_card_rows_are_read_by_the_server_and_nothing_is_written(login_as):
    a = login_as("member")
    one, two = todo(a.principal, "Order flour"), todo(a.principal, "Call the plumber")
    before = log_count()
    _, evs = bulk(a, [one, two], {"visibility": "private"})  # it hides them, so it asks
    [card] = of(evs, "confirm")
    assert card["change_list"] == {"changes": 2, "records": 2}
    got = a.get(f"/api/agent/change-lists/{card['tool_run_id']}").json()
    assert got["status"] == "staged" and got["hidden"] == 0
    assert [(r["title"], r["field"], r["old"], r["new"]) for r in got["rows"]] == [
        ("Order flour", "visibility", "team", "private"),
        ("Call the plumber", "visibility", "team", "private"),
    ]
    assert log_count() == before and row(one)["visibility"] == row(two)["visibility"] == "team"


def test_approve_applies_all_or_refuses_a_list_that_changed(login_as):
    a = login_as("member")
    one, two = todo(a.principal, "Order flour"), todo(a.principal, "Call the plumber")
    _, evs = bulk(a, [one, two], {"visibility": "private"})
    run_id = of(evs, "confirm")[0]["tool_run_id"]
    todos.update_item(a.principal, one, {"title": "Order rye flour"})  # while the card waits
    out = confirm(a, run_id)
    assert out == {"status": "error", "error": change_lists.CHANGED_BEFORE_APPLY}
    assert row(one)["visibility"] == row(two)["visibility"] == "team" and row(one)["title"] == "Order rye flour"
    assert a.get(f"/api/agent/change-lists/{run_id}").json()["status"] == "not_applied"

    _, evs = bulk(a, [one, two], {"visibility": "private"})
    run_id = of(evs, "confirm")[0]["tool_run_id"]
    assert confirm(a, run_id)["status"] == "done"
    assert row(one)["visibility"] == row(two)["visibility"] == "private"
    assert a.get(f"/api/agent/change-lists/{run_id}").json()["status"] == "applied"


def test_a_routine_bulk_update_runs_at_once_and_can_be_undone(login_as):
    a = login_as("member")
    one, two = todo(a.principal, "Order flour"), todo(a.principal, "Call the plumber")
    cid, evs = bulk(a, [one, two], {"star": True})
    assert not of(evs, "confirm")
    [end] = of(evs, "tool_end")
    assert end["status"] == "done" and end["change_list"] is True
    calls = [c for m in a.get(f"/api/agent/conversations/{cid}").json()["messages"] for c in m["tool_calls"]]
    assert [c["change_list"] for c in calls] == [True]  # a reload shows it too
    assert a.get(f"/api/agent/change-lists/{end['tool_run_id']}").json()["status"] == "applied"
    out = a.post(f"/api/agent/change-lists/{end['tool_run_id']}/undo").json()
    assert out["status"] == "undone" and out["reverted"] == 2 and out["skipped"] == []
    assert row(one)["star"] == row(two)["star"] == 0


def test_undo_skips_a_record_edited_after_apply(login_as):
    a = login_as("member")
    one, two = todo(a.principal, "Order flour"), todo(a.principal, "Call the plumber")
    _, evs = bulk(a, [one, two], {"context": "@office"})
    run_id = of(evs, "tool_end")[0]["tool_run_id"]
    todos.update_item(a.principal, two, {"title": "Call the plumber today"})
    out = a.post(f"/api/agent/change-lists/{run_id}/undo").json()
    assert out["reverted"] == 1
    assert [(s["title"], s["reason"]) for s in out["skipped"]] == [
        ("Call the plumber today", change_lists.CHANGED_SINCE_APPLY)
    ]
    assert row(one)["context"] in ("", None) and row(two)["context"] == "@office"
    assert row(two)["title"] == "Call the plumber today"


def test_undo_skips_an_edit_the_change_log_did_not_see(login_as):
    a = login_as("member")
    one, two = todo(a.principal, "Order flour"), todo(a.principal, "Call the plumber")
    _, evs = bulk(a, [one, two], {"context": "@office"})
    todos.rename_context(a.principal, "@office", "@work")  # writes no change-log row
    out = a.post(f"/api/agent/change-lists/{of(evs, 'tool_end')[0]['tool_run_id']}/undo").json()
    assert out["reverted"] == 0 and [s["reason"] for s in out["skipped"]] == [change_lists.CHANGED_SINCE_APPLY] * 2
    assert row(one)["context"] == row(two)["context"] == "@work"


def test_hidden_counts_records_not_fields(login_as):
    a, b = login_as("member"), login_as("member")
    one = todo(b.principal, "Order flour")
    _, evs = bulk(a, [one], {"star": True, "context": "@office"})  # two fields of b's team todo
    todos.update_item(b.principal, one, {"visibility": "private"})  # now only b's
    got = a.get(f"/api/agent/change-lists/{of(evs, 'tool_end')[0]['tool_run_id']}").json()
    assert got["rows"] == [] and got["hidden"] == 1


def test_undo_is_once_and_owner_only(login_as):
    a, b = login_as("member"), login_as("member")
    one = todo(a.principal, "Order flour")
    _, evs = bulk(a, [one], {"star": True})
    run_id = of(evs, "tool_end")[0]["tool_run_id"]
    assert b.get(f"/api/agent/change-lists/{run_id}").status_code == 404
    assert b.post(f"/api/agent/change-lists/{run_id}/undo").json() == {"detail": "change_list_not_found"}
    assert a.post(f"/api/agent/change-lists/{run_id}/undo").status_code == 200
    again = a.post(f"/api/agent/change-lists/{run_id}/undo")
    assert again.status_code == 409 and again.json() == {"detail": "already_undone"}

    _, evs = bulk(a, [one], {"visibility": "private"})
    staged = a.post(f"/api/agent/change-lists/{of(evs, 'confirm')[0]['tool_run_id']}/undo")
    assert staged.status_code == 409 and staged.json() == {"detail": "not_applied"}
    assert not [s.name for s in registry.current().all() if "undo" in s.name]  # a user action, never a tool


def test_a_call_that_fails_or_changes_nothing_shows_no_card(login_as):
    a = login_as("member")
    one = todo(a.principal, "Order flour", star=True)
    cid = tainted_chat(a)
    for fields in ({"colour": "red"}, {"star": True}):  # an unknown field; a value it already holds
        _, evs = bulk(a, [one], fields, cid)
        [end] = of(evs, "tool_end")
        assert not of(evs, "confirm") and end["status"] == "error"
        assert not change_lists.exists(end["tool_run_id"])
    assert end["result"] == {"error": change_lists.NOTHING_TO_CHANGE}


def test_a_tainted_card_lists_what_the_tool_says_beyond_the_rows(login_as):
    a = login_as("member")
    daily = todo(a.principal, "Water the plants", repeat="daily")
    plain = todo(a.principal, "Order flour")
    cid = tainted_chat(a)
    _, evs = bulk(a, [daily, plain], {"status": "done"}, cid)
    run_id = of(evs, "confirm")[0]["tool_run_id"]
    assert a.get(f"/api/agent/change-lists/{run_id}").json()["notes"] == [
        "1 repeating todos get their next occurrence; Undo cannot take that back."
    ]


def test_the_repeat_note_counts_the_repeat_the_call_sets(login_as):
    a = login_as("member")
    daily, plain = todo(a.principal, "Water the plants", repeat="daily"), todo(a.principal, "Order flour")
    cid = tainted_chat(a)
    for fields, notes in (({"status": "done", "repeat": "daily"}, 2), ({"status": "done", "repeat": ""}, 0)):
        _, evs = bulk(a, [daily, plain], fields, cid)
        got = a.get(f"/api/agent/change-lists/{of(evs, 'confirm')[0]['tool_run_id']}").json()["notes"]
        assert got == (
            [f"{notes} repeating todos get their next occurrence; Undo cannot take that back."] if notes else []
        )


def test_the_repeat_note_counts_only_todos_the_caller_can_see(login_as):
    a, b = login_as("member"), login_as("member")
    hidden = todos.create_item(a.principal, "Water the plants", repeat="daily", visibility="private")["id"]
    daily, plain = todo(b.principal, "Feed the starter", repeat="daily"), todo(b.principal, "Order flour")
    _, evs = bulk(b, [hidden, plain], {"status": "done"})
    assert of(evs, "tool_end")[0]["result"] == {"error": "not_found"}  # dispatch refuses an unseen target first
    # The handler must not lean on that: its note counts only what it updated.
    handler = core_db.must(registry.current().get("todos_bulk_update")).handler_in
    for ids, notes in (([hidden, plain], 0), ([hidden, daily, plain], 1)):
        with core_db.transaction() as conn:
            out = core_db.must(handler)(conn, b.principal, {"ids": ids, "fields": {"status": "done"}})
            assert out.get("notes", []) == (
                [f"{notes} repeating todos get their next occurrence; Undo cannot take that back."] if notes else []
            )


def test_undo_refuses_a_status_that_would_repeat_once_put_back(login_as):
    a = login_as("member")
    daily = todo(a.principal, "Water the plants", repeat="daily")
    todos.update_item(a.principal, daily, {"status": "done"})  # its next occurrence exists
    count = core_db.one("SELECT count(*) AS n FROM todos_items")["n"]
    _, evs = bulk(a, [daily], {"repeat": "", "status": "next_action"})
    out = a.post(f"/api/agent/change-lists/{of(evs, 'tool_end')[0]['tool_run_id']}/undo").json()
    assert [s["reason"] for s in out["skipped"]] == [todos.REPEAT_UNDO]
    assert core_db.one("SELECT count(*) AS n FROM todos_items")["n"] == count  # no second occurrence


def test_undo_refuses_a_repeating_todo_status(login_as):
    a = login_as("member")
    daily = todo(a.principal, "Water the plants", repeat="daily")
    plain = todo(a.principal, "Order flour")
    _, evs = bulk(a, [daily, plain], {"status": "done"})
    out = a.post(f"/api/agent/change-lists/{of(evs, 'tool_end')[0]['tool_run_id']}/undo").json()
    assert out["reverted"] == 1 and [s["reason"] for s in out["skipped"]] == [todos.REPEAT_UNDO]
    assert row(daily)["status"] == "done" and row(plain)["status"] != "done"


def test_a_record_refused_mid_revert_keeps_none_of_its_writes(login_as, monkeypatch):
    a = login_as("member")
    one, two = todo(a.principal, "Order flour"), todo(a.principal, "Call the plumber")
    _, evs = bulk(a, [one, two], {"star": True, "context": "@office"})
    entity = entities.get("todos.item")

    def half(conn, user, item_id, old, new):
        todos.revert_in(conn, user, item_id, old, new)  # writes, then refuses
        if item_id == one:
            raise Invalid("refused after writing")

    monkeypatch.setitem(entities._ENTITIES, "todos.item", dataclasses.replace(entity, revert_in=half))
    out = a.post(f"/api/agent/change-lists/{of(evs, 'tool_end')[0]['tool_run_id']}/undo").json()
    assert out["reverted"] == 1 and [s["reason"] for s in out["skipped"]] == ["refused after writing"]
    assert (row(one)["star"], row(one)["context"]) == (1, "@office")  # rolled back to its savepoint
    assert row(two)["star"] == 0


def test_the_model_reads_an_undo_even_after_its_run_was_summarized(login_as):
    a = login_as("member")
    one = todo(a.principal, "Order flour")
    fake.script("Hello.")
    cid = chat(a, message="hi")[0]["id"]  # the opening exchange stays verbatim across compactions
    _, evs = bulk(a, [one], {"star": True}, cid)
    a.post(f"/api/agent/change-lists/{of(evs, 'tool_end')[0]['tool_run_id']}/undo")

    def notes() -> int:
        return json.dumps(assembly.assemble_messages(FakeProvider("fake"), cid)).count(
            "The user undid this change list"
        )

    assert notes() == 1
    for text in ("two", "three", "four"):
        fake.script(f"Reply {text}.")
        chat(a, message=text, conversation_id=cid)
    kept = core_db.one(
        "SELECT max(id) AS id FROM core_agent_messages WHERE conversation_id = ? AND role = 'user'", (cid,)
    )
    history.set_compaction(cid, "<gist>The user starred a todo.</gist>", kept["id"])
    assert notes() == 1  # its row is in the summarized middle now; the note rides on the gist


def test_crm_bulk_move_is_undone(login_as):
    a = login_as("member")
    with core_db.transaction() as conn:
        ids = [deals.create_in(conn, a.principal, {"title": t, "stage": "lead"})["id"] for t in ("Cakes", "Pies")]
    _, evs = bulk(a, ids, "qualified", tool="crm_bulk_move_deals")
    [end] = of(evs, "tool_end")
    assert end["change_list"] is True
    out = a.post(f"/api/agent/change-lists/{end['tool_run_id']}/undo").json()
    assert out["reverted"] == 2
    stages = core_db.rows("SELECT stage FROM crm_deals WHERE id IN (?, ?)", tuple(ids))
    assert [s["stage"] for s in stages] == ["lead", "lead"]
    events = core_db.rows("SELECT new_stage FROM crm_deal_stage_events WHERE deal_id = ? ORDER BY id", (ids[0],))
    assert [e["new_stage"] for e in events] == ["lead", "qualified", "lead"]


def test_a_bulk_move_of_several_deals_links_none(login_as):
    a = login_as("member")
    with core_db.transaction() as conn:
        lead = deals.create_in(conn, a.principal, {"title": "Cakes", "stage": "lead"})["id"]
        other = deals.create_in(conn, a.principal, {"title": "Pies", "stage": "qualified"})["id"]
    cid = tainted_chat(a)
    [card] = of(call(a, cid, "crm_bulk_move_deals", {"deal_ids": [lead, other], "stage": "lead"}), "confirm")
    out = confirm(a, card["tool_run_id"])
    assert out["status"] == "done" and out["record"] is None  # Cakes was already a lead: no link to it


def test_change_list_needs_a_local_write():
    spec = ToolSpec(
        name="core_t",
        description="t",
        input_schema={"type": "object", "properties": {}},
        writes=True,
        external_effect=True,
        handler=lambda user, args: None,
        change_list=True,
    )
    with pytest.raises(registry.ToolSpecError, match="change_list"):
        registry.build_registry([spec])


def test_mcp_runs_record_no_change_list(login_as):
    a = login_as("member")
    one = todo(a.principal, "Order flour")
    spec = core_db.must(registry.get("todos_bulk_update"))
    out = execute.run_tool(a.principal, spec, {"ids": [one], "fields": {"star": True}}, source="mcp", client="t")
    assert out["status"] == "done" and not change_lists.exists(out["id"])


# ── Single-record edits (issue #208): was -> will be on the card, and Undo ────


def call(client, cid, tool, args) -> list[dict]:
    fake.script({"tool": tool, "args": args}, "Waiting.")
    return chat(client, message="do it", conversation_id=cid)


def test_a_single_deal_edit_lists_its_changes_by_name_and_can_be_undone(login_as):
    a = login_as("member")
    with core_db.transaction() as conn:
        person = contacts.create_person_in(conn, a.principal, name="Ada Example")["id"]
    deal = deals.create(a.principal, {"title": "Example Bakery", "value_cents": 100000})["id"]
    cid = tainted_chat(a)
    [card] = of(
        call(a, cid, "crm_update_deal", {"deal_id": deal, "value_cents": 525000, "person_id": person}), "confirm"
    )
    assert card["change_list"] == {"changes": 2, "records": 1}
    assert card["preview"]["headline"] == "Change the deal “Example Bakery”."
    rows = a.get(f"/api/agent/change-lists/{card['tool_run_id']}").json()["rows"]
    assert sorted((r["label"], r["old_text"], r["new_text"]) for r in rows) == [
        ("Person", "(empty)", "Ada Example"),
        ("Value", "1,000.00", "5,250.00"),
    ]
    out = confirm(a, card["tool_run_id"])
    assert out["status"] == "done" and out["record"] == {"title": "Example Bakery", "url": f"/crm/deals/{deal}"}
    assert deals.get(a.principal, deal)["value_cents"] == 525000
    undone = a.post(f"/api/agent/change-lists/{card['tool_run_id']}/undo").json()
    assert undone["reverted"] == 1
    got = deals.get(a.principal, deal)
    assert (got["value_cents"], got["person_id"]) == (100000, None)


def test_undo_of_a_restore_archives_the_deal_again_with_its_reason(login_as, freeze):
    a = login_as("member")
    deal = deals.create(a.principal, {"title": "Example Bakery"})["id"]
    deals.archive(a.principal, deal, "a duplicate")
    cid = tainted_chat(a)
    [card] = of(call(a, cid, "crm_restore_deal", {"deal_id": deal}), "confirm")
    assert card["preview"]["headline"] == "Bring the deal “Example Bakery” back from the archive."
    assert confirm(a, card["tool_run_id"])["status"] == "done"
    restored = core_db.must(core_db.one("SELECT archived_at, updated_at FROM crm_deals WHERE id = ?", (deal,)))
    assert restored["archived_at"] is None
    freeze(clock.to_iso(clock.now() + timedelta(hours=1)))
    assert a.post(f"/api/agent/change-lists/{card['tool_run_id']}/undo").json()["reverted"] == 1
    back = core_db.must(core_db.one("SELECT * FROM crm_deals WHERE id = ?", (deal,)))
    assert back["archived_at"] is not None and back["archived_reason"] == "a duplicate"
    assert back["archived_by"] == a.principal.id
    assert back["updated_at"] == restored["updated_at"]  # putting the archive back is not a touch


def test_undo_of_a_close_date_edit_is_a_touch(login_as, freeze):
    freeze("2026-11-02T15:00:00Z")
    a = login_as("member")
    deal = deals.create(a.principal, {"title": "Example Bakery", "stage": "won", "closed_on": "2026-10-01"})["id"]
    [card] = of(call(a, tainted_chat(a), "crm_update_deal", {"deal_id": deal, "closed_on": "2026-10-05"}), "confirm")
    assert confirm(a, card["tool_run_id"])["status"] == "done"
    freeze("2026-11-04T15:00:00Z")
    assert a.post(f"/api/agent/change-lists/{card['tool_run_id']}/undo").json()["reverted"] == 1
    back = core_db.must(core_db.one("SELECT closed_on, updated_at FROM crm_deals WHERE id = ?", (deal,)))
    assert back["closed_on"] == "2026-10-01" and back["updated_at"].startswith("2026-11-04")


@pytest.mark.parametrize("repeat", ["none", ""])
def test_clearing_the_repeat_while_completing_announces_no_next_one(login_as, repeat):
    a = login_as("member")
    item = todo(a.principal, "Water the plants", repeat="weekly")
    [card] = of(call(a, tainted_chat(a), "todos_update", {"id": item, "status": "done", "repeat": repeat}), "confirm")
    assert a.get(f"/api/agent/change-lists/{card['tool_run_id']}").json()["notes"] == []


def test_a_win_approved_on_another_day_than_its_card_is_refused(login_as, freeze):
    freeze("2026-11-02T15:00:00Z")
    a = login_as("member")
    deal = deals.create(a.principal, {"title": "Example Bakery"})["id"]
    [card] = of(call(a, tainted_chat(a), "crm_mark_deal_won", {"deal_id": deal}), "confirm")
    rows = a.get(f"/api/agent/change-lists/{card['tool_run_id']}").json()["rows"]
    assert {"closed_on"} <= {r["field"] for r in rows}
    freeze("2026-11-03T15:00:00Z")  # the card's closed_on was yesterday's date
    out = confirm(a, card["tool_run_id"])
    assert (out["status"], out["error"]) == ("error", change_lists.CHANGED_BEFORE_APPLY)
    assert deals.get(a.principal, deal)["stage"] != "won"


def test_undo_never_hands_a_deal_back_to_a_deactivated_owner(login_as):
    a, former = login_as("member"), login_as("member")
    deal = deals.create(a.principal, {"title": "Example Bakery", "owner_user_id": former.principal.id})["id"]
    [card] = of(
        call(a, tainted_chat(a), "crm_update_deal", {"deal_id": deal, "owner_user_id": a.principal.id}), "confirm"
    )
    assert confirm(a, card["tool_run_id"])["status"] == "done"
    with core_db.transaction() as conn:
        conn.execute("UPDATE core_users SET is_active = 0 WHERE id = ?", (former.principal.id,))
    undone = a.post(f"/api/agent/change-lists/{card['tool_run_id']}/undo").json()
    assert undone["reverted"] == 0
    assert [s["reason"] for s in undone["skipped"]] == ["owner_user_id: no such active user"]
    assert deals.get(a.principal, deal)["owner_user_id"] == a.principal.id


def test_completing_a_done_todo_is_refused_before_any_card(login_as):
    a = login_as("member")
    item = todo(a.principal, "Order flour", status="done")
    evs = call(a, tainted_chat(a), "todos_complete", {"id": item})
    assert not of(evs, "confirm")
    assert of(evs, "tool_end")[0]["result"] == {"error": change_lists.NOTHING_TO_CHANGE}


@pytest.mark.parametrize("tool, args", [("todos_complete", {}), ("todos_update", {"status": "done"})])
def test_a_repeating_todo_says_on_its_card_that_it_comes_back(login_as, tool, args):
    a = login_as("member")
    item = todo(a.principal, "Water the plants", repeat="weekly", due_date="2026-11-02")
    [card] = of(call(a, tainted_chat(a), tool, {"id": item, **args}), "confirm")
    got = a.get(f"/api/agent/change-lists/{card['tool_run_id']}").json()
    assert got["notes"] == [REPEATS_NOTE.format(n=1)]


@pytest.mark.parametrize("kind,label", [("project", "project"), ("area", "area of focus")])
def test_a_project_or_area_edit_lists_its_changes_and_can_be_undone(login_as, kind, label):
    member = login_as("member")
    path = f"/api/todos/{kind}s"
    row_id = member.post(path, json={"name": "Spring menu"}).json()["id"]
    args = {"id": row_id, "name": "Summer menu"}
    [card] = of(call(member, tainted_chat(member), f"todos_update_{kind}", args), "confirm")
    assert card["change_list"] == {"changes": 1, "records": 1}
    assert card["preview"]["headline"] == f"Change the {label} “Spring menu”."
    changes = f"/api/agent/change-lists/{card['tool_run_id']}"
    staged = member.get(changes).json()
    assert staged["status"] == "staged"
    assert [(r["label"], r["old_text"], r["new_text"]) for r in staged["rows"]] == [
        ("Name", "Spring menu", "Summer menu")
    ]
    record = f"{path}/{row_id}"
    assert member.get(record).json()["name"] == "Spring menu"
    result = confirm(member, card["tool_run_id"])
    assert result["status"] == "done"
    assert result["record"] == {
        "title": "Summer menu",
        "url": f"/todos/projects/{row_id}" if kind == "project" else "/todos/areas",
    }
    assert member.get(record).json()["name"] == "Summer menu"
    assert member.post(f"{changes}/undo").json()["reverted"] == 1
    assert member.get(record).json()["name"] == "Spring menu"


@pytest.mark.parametrize("kind", ["project", "area"])
def test_a_container_made_private_hides_its_change_list_from_the_editor(login_as, kind):
    owner, editor = login_as("member"), login_as("member")
    path = f"/api/todos/{kind}s"
    row_id = owner.post(path, json={"name": "Spring menu", "visibility": "team"}).json()["id"]
    [end] = of(call(editor, None, f"todos_update_{kind}", {"id": row_id, "name": "Summer menu"}), "tool_end")
    assert end["status"] == "done" and end["change_list"] is True
    record = f"{path}/{row_id}"
    assert owner.patch(record, json={"visibility": "private"}).status_code == 200
    changes = f"/api/agent/change-lists/{end['tool_run_id']}"
    hidden = editor.get(changes).json()
    assert hidden["rows"] == [] and hidden["hidden"] == 1
    undone = editor.post(f"{changes}/undo").json()
    assert undone["reverted"] == 0 and undone["skipped"] == []
    assert owner.get(record).json()["name"] == "Summer menu"


def test_project_move_undo_skips_a_project_whose_new_area_was_deleted(login_as):
    member = login_as("member")
    old = todos.create_area(member.principal, "Kitchen")["id"]
    new = todos.create_area(member.principal, "Garden")["id"]
    project = todos.create_project(member.principal, "Spring menu", area_id=old)["id"]
    [end] = of(call(member, None, "todos_update_project", {"id": project, "area_id": new}), "tool_end")
    assert end["status"] == "done"
    assert todos.get_container(member.principal, "project", project)["area_id"] == new
    before_delete = log_count()
    todos.delete_container(member.principal, "area", new)
    assert log_count() == before_delete  # Detaching the project did not write another change.
    undone = member.post(f"/api/agent/change-lists/{end['tool_run_id']}/undo").json()
    assert undone["reverted"] == 0
    assert [s["reason"] for s in undone["skipped"]] == [entities.REVERT_CHANGED]
    assert todos.get_container(member.principal, "project", project)["area_id"] is None
