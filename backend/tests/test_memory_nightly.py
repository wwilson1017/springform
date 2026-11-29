import json
import sys
import types
from typing import Any

import pytest

from backend.core import db as core_db, memory, scheduler, settings
from backend.core.memory import dreaming, facts, jobs, observer

LLM = "backend.core.agent.llm"
NOW = "2026-10-24T09:00:00Z"
# Stand-ins with the engine's NOT NULL columns, created only where its migration has not run.
# Message content is JSON {"text": ...}, as the engine stores it.
CONVERSATION_TABLES = """
CREATE TABLE IF NOT EXISTS core_agents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_agent_conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, agent_id INTEGER NOT NULL,
    is_private INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL, created_at TEXT NOT NULL);
INSERT OR IGNORE INTO core_agents (slug, name, created_at) VALUES ('whisk', 'Whisk', '2026-10-20T00:00:00Z');
"""


@pytest.fixture
def llm(db, monkeypatch):
    """A fake backend.core.agent.llm: records calls, returns `.reply`, or raises when it is None."""
    mod: Any = types.ModuleType(LLM)  # a stand-in module: its attributes are set below
    mod.NoProviderConfigured = type("NoProviderConfigured", (Exception,), {})
    mod.calls, mod.reply, mod.during_call = [], '{"facts": []}', None

    def complete(system, prompt, *, tier="standard", max_tokens=1024, source="app"):
        assert not core_db.in_transaction(), "LLM call inside transaction()"
        mod.calls.append({"system": system, "prompt": prompt, "tier": tier, "max_tokens": max_tokens})
        if mod.during_call:
            mod.during_call()
        if mod.reply is None:
            raise mod.NoProviderConfigured()
        return mod.reply

    mod.complete = complete
    monkeypatch.setitem(sys.modules, LLM, mod)
    core_db.get_conn().executescript(CONVERSATION_TABLES)
    settings.set_setting(jobs.ENABLED_SETTING, True, None)
    return mod


def conversation(user_id: int, messages: list[tuple[str, str]], private: bool = False) -> int:
    with core_db.transaction() as conn:
        cid = core_db.insert_in(
            conn,
            """INSERT INTO core_agent_conversations (user_id, agent_id, is_private, created_at, updated_at)
               VALUES (?, (SELECT id FROM core_agents WHERE slug = 'whisk'), ?, ?, ?)""",
            (user_id, int(private), NOW, NOW),
        )
        say(conn, cid, messages)
    return cid


def say(conn, cid: int, messages: list[tuple[str, str]]) -> None:
    for role, content in messages:
        conn.execute(
            "INSERT INTO core_agent_messages (conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (cid, role, json.dumps({"text": content}), NOW),
        )
    memory.after_turn(conn, cid)


def pending() -> dict[int, int]:
    return {r["conversation_id"]: r["pending"] for r in core_db.rows("SELECT * FROM core_agent_observations")}


def test_job_is_registered_nightly(app):
    job = scheduler.jobs()["core.agent_nightly"]
    assert job.at == "02:00" and job.fn is jobs.nightly


def test_skips_when_disabled_or_without_a_provider_and_fails_loudly_without_llm(llm, make_user, monkeypatch):
    cid = conversation(make_user().id, [("user", "Our wholesale price is 30 dollars a cake, every order.")])
    llm.reply = None
    assert jobs.nightly() == {"status": "skipped", "reason": "no_provider"}
    settings.set_setting(jobs.ENABLED_SETTING, False, None)
    assert jobs.nightly() == {"status": "skipped", "reason": "disabled"}
    settings.set_setting(jobs.ENABLED_SETTING, True, None)
    monkeypatch.setitem(sys.modules, LLM, None)  # a broken install: the engine is core, so this is an error
    with pytest.raises(ImportError):
        jobs.nightly()
    assert len(llm.calls) == 1 and facts.list_facts() == [] and pending() == {cid: 1}
    assert observer.conversation_tables_exist(core_db.sqlite3.connect(":memory:")) is False


def test_extracts_business_facts_as_the_system_user_and_never_reads_private(llm, make_user):
    alice, bob = make_user(), make_user()
    open_c = conversation(alice.id, [
        ("user", "Note that our wholesale price is 30 dollars per cake."),
        ("assistant", "ASSISTANT-ROW tool output from an email"),
        ("user", "Also the farmers market stall runs every Saturday morning."),
    ])  # fmt: skip
    private_c = conversation(
        bob.id, [("user", "PRIVATE-ROW my hearing is on Friday; the flour supplier changed")], private=True
    )
    llm.reply = '```json\n{"facts": ["Wholesale price is 30 dollars per cake.", "The market stall runs every Saturday.", 7, "ok"]}\n```'

    result = jobs.nightly()
    assert result["observer"] == {"status": "ok", "conversations": 1, "facts": 2}
    assert result["dreaming"] == {"facts": 2, "merged": 0}
    assert len(llm.calls) == 1 and llm.calls[0]["tier"] == "light" and llm.calls[0]["max_tokens"] == jobs.MAX_TOKENS
    assert "personal" in llm.calls[0]["system"] and "wholesale price" in llm.calls[0]["prompt"]
    assert "PRIVATE-ROW" not in llm.calls[0]["prompt"] and "ASSISTANT-ROW" not in llm.calls[0]["prompt"]
    stored = facts.list_facts()
    assert {(f["author_user_id"], f["source_conversation_id"]) for f in stored} == {(0, open_c)}
    assert all(f["tags"] == ["observed"] for f in stored)
    assert pending() == {open_c: 0, private_c: 0}

    llm.calls.clear()
    assert jobs.nightly()["observer"]["conversations"] == 0 and llm.calls == []  # nothing new
    with core_db.transaction() as conn:
        say(conn, open_c, [("user", "From next month the cafe opens at 8 on Sundays.")])
    jobs.nightly()
    assert len(llm.calls) == 1 and "Sundays" in llm.calls[0]["prompt"] and "wholesale" not in llm.calls[0]["prompt"]


def test_observed_facts_are_blanked_and_held_ones_are_not_counted(llm, make_user):
    u = make_user()
    facts.remember("The market stall runs every Saturday.", author_user_id=u.id)
    conversation(u.id, [("user", "The till password: Cake2026! and the stall is on Saturdays.")])
    llm.reply = (
        '{"facts": ["The till password: Cake2026!, kept by the manager.", "The market stall runs every Saturday."]}'
    )
    assert jobs.nightly()["observer"] == {"status": "ok", "conversations": 1, "facts": 1}
    assert sorted(f["text"] for f in facts.list_facts()) == [
        "The market stall runs every Saturday.",
        "The till password: [removed: password], kept by the manager.",
    ]


def test_a_conversation_made_private_during_the_call_yields_nothing(llm, make_user):
    cid = conversation(make_user().id, [("user", "Our catering minimum is twelve cakes per order.")])

    def go_private():
        with core_db.transaction() as conn:
            conn.execute("UPDATE core_agent_conversations SET is_private = 1 WHERE id = ?", (cid,))

    llm.during_call, llm.reply = go_private, '{"facts": ["Catering minimum is twelve cakes."]}'
    assert jobs.nightly()["observer"]["facts"] == 0 and facts.list_facts() == []


def test_rows_a_compaction_flush_read_meanwhile_are_not_recorded_twice(llm, make_user):
    cid = conversation(make_user().id, [("user", "Our catering minimum is twelve cakes per order.")])

    def flushed():  # compaction's flush recorded these rows while the nightly call ran
        assert observer.record_flush(cid, ["Catering minimum is twelve cakes."], 10_000, 0, "compaction") == 1

    llm.during_call, llm.reply = flushed, '{"facts": ["Catering minimum is twelve cakes."]}'
    assert jobs.nightly()["observer"]["facts"] == 0
    assert [f["text"] for f in facts.list_facts()] == ["Catering minimum is twelve cakes."]


def test_a_failed_or_garbled_reply_writes_nothing(llm, make_user):
    cid = conversation(make_user().id, [("user", "Our catering minimum is twelve cakes per order.")])
    llm.reply = "Sure! Here are the facts: catering minimum is twelve."
    assert jobs.nightly()["observer"]["facts"] == 0 and facts.list_facts() == [] and pending() == {cid: 0}

    def boom():
        raise RuntimeError("provider down")

    with core_db.transaction() as conn:
        say(conn, cid, [("user", "And we deliver within ten miles of the bakery.")])
    llm.during_call = boom
    assert jobs.nightly()["observer"]["conversations"] == 0 and pending() == {cid: 1}  # retried next night


def test_dreaming_merges_duplicates_into_the_oldest(db, make_user):
    u = make_user()
    keep = facts.remember("Deliveries go out on Tuesdays.", author_user_id=u.id, tags=["delivery"])
    other = facts.remember("Deliveries go out on Fridays", author_user_id=u.id)
    # remember() skips a fact already held, so these stand for rows written before it did
    sql = "INSERT INTO core_agent_facts (text, tags, valid_from, author_user_id, created_at) VALUES (?, ?, ?, 0, ?)"
    with db.transaction() as conn:
        dup, reordered = (
            {"id": db.insert_in(conn, sql, (text, tags, keep["valid_from"], keep["valid_from"]))}
            for text, tags in (
                ("deliveries go out on tuesdays", '["observed"]'),
                ("On Tuesdays, deliveries go out", "[]"),
            )
        )

    assert dreaming.consolidate() == {"facts": 4, "merged": 2}
    assert {f["id"] for f in facts.list_facts()} == {keep["id"], other["id"]}
    assert facts.get(keep["id"])["tags"] == ["delivery", "observed"]
    assert facts.get(dup["id"])["superseded_by"] == keep["id"] == facts.get(reordered["id"])["superseded_by"]
    assert facts.get(dup["id"])["invalidated_by"] == 0
    assert dreaming.consolidate() == {"facts": 2, "merged": 0}
