import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from backend.core import REPO_ROOT, clock, db as core_db
from backend.core.db import MigrationError, NestedTransaction


def _app(root: Path, slug: str, migrations: dict[str, str], requires_core: str = ">=0.1,<1") -> Path:
    app_dir = root / slug
    (app_dir / "migrations").mkdir(parents=True)
    (app_dir / "app.json").write_text(json.dumps({"slug": slug, "requires_core": requires_core}))
    for name, sql in migrations.items():
        (app_dir / "migrations" / name).write_text(sql)
    return app_dir


def _tables() -> set[str]:
    return {r["name"] for r in core_db.rows("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_nested_transaction_raises(db):
    with db.transaction():
        with pytest.raises(NestedTransaction):
            with db.transaction():
                pass


def test_exception_rolls_the_whole_transaction_back(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO core_apps_state (slug, hidden) VALUES ('x', 1)")
            raise RuntimeError("boom")
    assert db.one("SELECT count(*) AS n FROM core_apps_state")["n"] == 0
    assert not db.in_transaction()


def test_second_process_on_the_data_dir_is_refused(db, tmp_path):
    with pytest.raises(RuntimeError, match="Another Springform process"):
        core_db._acquire_lock(tmp_path / "data")


def test_unwritable_data_dir_is_refused(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    with pytest.raises(RuntimeError, match="not writable"):
        core_db.init(blocker / "data")


def test_migrations_order_core_first_then_timestamp(tmp_path):
    b = _app(tmp_path, "bbb", {"20261101000000_bbb_init.sql": ""})
    a = _app(tmp_path, "aaa", {"20261102000000_aaa_init.sql": "", "20261101000000_aaa_init.sql": ""})
    names = [f.name for f in core_db.migration_files([b, a])]
    core = _core_migration_names()
    assert names[: len(core)] == core  # every core migration first, in stamp order
    assert all("_core_" in n for n in core)  # the stamps themselves: test_core_migrations_match_the_pinned_list
    assert names[len(core) :] == [
        "20261101000000_aaa_init.sql",
        "20261101000000_bbb_init.sql",
        "20261102000000_aaa_init.sql",
    ]


def _core_migration_names() -> list[str]:
    return sorted(p.name for p in core_db.CORE_MIGRATIONS.glob("*.sql"))


# Every install records these names in _migrations_applied, so they are never renamed or deleted.
# They predate real stamps: all carry the made-up date 20261020 and a hand-picked counter.
_LEGACY_CORE_MIGRATIONS: tuple[str, ...] = (
    "20261020000100_core_init.sql",
    "20261020000200_core_files.sql",
    "20261020000300_core_contacts.sql",
    "20261020000310_core_fields_views.sql",
    "20261020000320_core_notify.sql",
    "20261020000500_core_agent.sql",
    "20261020000510_core_agent_memory.sql",
    "20261020000520_core_mcp_links.sql",
    "20261020000530_core_mcp_servers.sql",
    "20261020000540_core_mcp_client.sql",
    "20261020000600_core_sheets.sql",
    "20261020000810_core_agent_turns.sql",
    "20261020000890_core_agent_usage.sql",
    "20261020000900_core_agent_tool_run_records.sql",
    "20261020000910_core_agent_approval_rules.sql",
    "20261020000920_core_agent_uploads.sql",
    "20261020000960_core_agent_intents.sql",
    "20261020000970_core_agent_checkins.sql",
    "20261020000975_core_agent_change_lists.sql",
    "20261020000985_core_agent_skills.sql",
    "20261020000990_core_gtd_connect.sql",
    "20261020001000_core_users_self_signup.sql",
    "20261020001010_core_field_owners.sql",
    "20261020001020_core_apps_folder.sql",
)
# A new core migration is stamped with the real UTC time it was written (`date -u +%Y%m%d%H%M%S`)
# and appended here. Two PRs that each add one conflict here on purpose: the second re-stamps.
_CORE_MIGRATIONS = _LEGACY_CORE_MIGRATIONS + ()


def _core_migration_problems(on_disk: list[str], pinned: tuple[str, ...], now: datetime) -> list[str]:
    """Why the core migrations on disk break the pin; empty when they don't.

    The runner applies any unrecorded core file in name order, so a new file that sorts before one an
    install has already applied would run in a different order on that install than on a fresh one.
    """
    problems = [f"{n} was renamed or deleted; landed core migrations never change" for n in pinned if n not in on_disk]
    last = max((n[:14] for n in pinned), default="")
    for n in on_disk:
        if n not in pinned:
            fix = "re-stamp it with `date -u +%Y%m%d%H%M%S`, then append it" if n[:14] <= last else "append it"
            problems.append(f"{n} is not in _CORE_MIGRATIONS in test_db.py; {fix}")
    previous = _LEGACY_CORE_MIGRATIONS[-1][:14]
    for n in pinned[len(_LEGACY_CORE_MIGRATIONS) :]:
        try:
            stamp = datetime.strptime(n[:14], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        except ValueError:
            stamp = None
        if not re.fullmatch(r"\d{14}_core_[a-z0-9_]+\.sql", n) or stamp is None or stamp > now:
            problems.append(f"{n} needs a real UTC stamp, YYYYMMDDHHMMSS_core_<name>.sql")
        elif n[:14] <= previous:
            problems.append(f"{n} sorts before {previous}; re-stamp it with the current UTC time so it sorts last")
        previous = max(previous, n[:14])
    return problems


def test_core_migrations_match_the_pinned_list():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    legacy = list(_LEGACY_CORE_MIGRATIONS)
    ok = (*legacy, "20261128093000_core_new.sql")
    assert _core_migration_problems(sorted(ok), ok, now) == []
    early = (*legacy, "20261020001015_core_new.sql")
    assert "re-stamp" in _core_migration_problems(sorted(early), early, now)[0]
    out_of_order = (*legacy, "20261128093000_core_b.sql", "20261127093000_core_a.sql")
    assert "re-stamp" in _core_migration_problems(sorted(out_of_order), out_of_order, now)[0]
    for bad in ("20261399000000_core_new.sql", "20271128093000_core_new.sql", "2026112809300_core_new.sql"):
        assert "real UTC stamp" in _core_migration_problems(sorted((*legacy, bad)), (*legacy, bad), now)[0]
    renamed = [n.replace("core_init", "core_start") for n in legacy]
    assert "renamed or deleted" in _core_migration_problems(renamed, _LEGACY_CORE_MIGRATIONS, now)[0]
    assert "renamed or deleted" in _core_migration_problems(legacy[1:], _LEGACY_CORE_MIGRATIONS, now)[0]
    assert "append it" in _core_migration_problems(sorted(ok), _LEGACY_CORE_MIGRATIONS, now)[0]
    assert "re-stamp" not in _core_migration_problems(sorted(ok), _LEGACY_CORE_MIGRATIONS, now)[0]
    assert "re-stamp" in _core_migration_problems(sorted(early), _LEGACY_CORE_MIGRATIONS, now)[0]

    # The legacy list is closed: a new name goes after it, never into it.
    assert len(_LEGACY_CORE_MIGRATIONS) == 24 and _LEGACY_CORE_MIGRATIONS[-1] == "20261020001020_core_apps_folder.sql"
    assert all(n.startswith("20261020") for n in _LEGACY_CORE_MIGRATIONS)
    names = _core_migration_names()
    assert "20261020000100_core_init.sql" in names  # reached the real files
    assert _core_migration_problems(names, _CORE_MIGRATIONS, datetime.now(UTC)) == []
    assert names == list(_CORE_MIGRATIONS)  # sorted on disk is the pinned order


def _shared_stamps(names: list[str]) -> list[str]:
    stamps = [n[:14] for n in names]
    return sorted({s for s in stamps if stamps.count(s) > 1})


def test_no_two_core_migrations_share_a_stamp():
    """Core files sort by name, so a shared stamp orders by the rest of the name, by accident."""
    assert _shared_stamps(["20261020000100_core_a.sql", "20261020000100_core_b.sql", "20261020000200_core_c.sql"]) == [
        "20261020000100"
    ]
    assert _shared_stamps(["20261020000100_core_a.sql", "20261020000200_core_b.sql"]) == []
    names = _core_migration_names()
    assert "20261020000100_core_init.sql" in names  # reached the real files
    assert _shared_stamps(names) == []


def test_changed_applied_migration_fails_startup(tmp_path):
    app_dir = _app(tmp_path / "apps", "fx", {"20261101000000_fx_init.sql": "CREATE TABLE fx_a (id INTEGER);"})
    core_db.init(tmp_path / "data")
    core_db.migrate([app_dir])
    assert core_db.migrate([app_dir]) == []  # idempotent
    (app_dir / "migrations" / "20261101000000_fx_init.sql").write_text("CREATE TABLE fx_a (id INTEGER, b TEXT);")
    with pytest.raises(MigrationError, match="changed after it was applied"):
        core_db.migrate([app_dir])


def test_failing_migration_leaves_no_partial_ddl(tmp_path):
    app_dir = _app(
        tmp_path / "apps",
        "fx",
        {
            "20261101000000_fx_init.sql": "CREATE TABLE fx_a (id INTEGER); INSERT INTO fx_missing VALUES (1);",
        },
    )
    core_db.init(tmp_path / "data")
    with pytest.raises(MigrationError, match="fx_init.sql failed"):
        core_db.migrate([app_dir])
    assert "fx_a" not in _tables()
    applied = sorted(r["filename"] for r in core_db.rows("SELECT filename FROM _migrations_applied"))
    assert applied == _core_migration_names()
    assert not core_db.get_conn().in_transaction


def test_requires_core_refusal_names_the_app_before_applying_anything(tmp_path):
    app_dir = _app(
        tmp_path / "apps", "oldapp", {"20261101000000_oldapp_init.sql": "CREATE TABLE oldapp_a (id INTEGER);"}, "<0.1"
    )
    core_db.init(tmp_path / "data")
    with pytest.raises(MigrationError, match="App 'oldapp' requires core '<0.1'"):
        core_db.migrate([app_dir])
    assert _tables() == set()


def test_a_version_that_is_not_pep_440_stops_the_boot_with_a_clear_message(tmp_path):
    app_dir = _app(tmp_path / "apps", "fx", {"20261101000000_fx_init.sql": ""})
    with pytest.raises(MigrationError, match=r"refuses to start: springform-version holds '0\.1\.0-dryrun-b'"):
        core_db.check_requires_core([app_dir], "0.1.0-dryrun-b")
    with pytest.raises(MigrationError, match="springform-version"):
        core_db.check_requires_core([], "0.1.0-dryrun-b")  # even with no app to check
    core_db.check_requires_core([app_dir], "0.1.0+fork.1")


def test_core_migration_may_not_drop_or_rename(tmp_path):
    assert core_db.lint_core_migration("ALTER TABLE core_x DROP COLUMN y;") == ["DROP COLUMN"]
    assert core_db.lint_core_migration("DROP TABLE core_x;\nALTER TABLE a RENAME TO b;") == ["DROP TABLE", "RENAME"]
    assert core_db.lint_core_migration("-- we never DROP TABLE or RENAME here\nDROP INDEX core_i;") == []
    core_dir = tmp_path / "core"
    shutil.copytree(core_db.CORE_MIGRATIONS, core_dir)
    (core_dir / "20261020000200_core_bad.sql").write_text("ALTER TABLE core_settings RENAME TO core_prefs;")
    core_db.init(tmp_path / "data")
    with pytest.raises(MigrationError, match="core_bad.sql uses RENAME"):
        core_db.migrate([], core_dir)
    assert "core_settings" in _tables()
    (core_dir / "20261020000200_core_bad.sql").unlink()
    (core_dir / "20261020999900_core_v1_baseline.sql").write_text("DROP TABLE core_requests;")  # a major's baseline
    core_db.migrate([], core_dir)
    assert "core_requests" not in _tables()


def test_no_sql_reads_the_database_clock():
    pattern = re.compile(
        r"CURRENT_(TIMESTAMP|DATE|TIME)\b|\b(datetime|date|time|julianday|strftime|unixepoch)\([^)]*'now'", re.I
    )
    this_file = Path(__file__).resolve()
    offenders = [
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / "backend").rglob("*")
        if p.suffix in (".sql", ".py") and p.resolve() != this_file and pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], "timestamps come from core.clock.now_iso(), never SQL"


def test_network_inside_a_transaction_is_refused(db):
    with db.transaction():
        with pytest.raises(AssertionError, match="network call inside transaction"):
            httpx.Client().get("http://127.0.0.1:9/")


def test_the_guard_covers_requests_and_httpx2(db):
    """The AI SDKs use httpx2 and pywebpush uses requests. Outside a transaction the call reaches
    the real client (and fails to connect); inside one the guard refuses it first."""
    import httpx2
    import requests

    calls = [
        (lambda: requests.get("http://127.0.0.1:9/", timeout=2), requests.ConnectionError),
        (lambda: httpx2.Client().get("http://127.0.0.1:9/"), httpx2.ConnectError),
    ]
    for call, refused in calls:
        with pytest.raises(refused):
            call()
        with db.transaction(), pytest.raises(AssertionError, match="network call inside transaction"):
            call()


def test_sqlite_assertion(db, monkeypatch, caplog):
    conn = core_db.get_conn()
    assert core_db.fts5_enabled(conn)
    monkeypatch.setattr(core_db, "MIN_SQLITE", (99, 0, 0))
    core_db.assert_sqlite(conn)
    assert "older than 99.0.0" in caplog.text
    monkeypatch.setenv("SPRINGFORM_REQUIRE_SQLITE", "1")
    with pytest.raises(RuntimeError, match="older than 99.0.0"):
        core_db.assert_sqlite(conn)


def test_clock_canonical_and_normalize(freeze):
    freeze("2026-11-02T09:00:00Z")
    assert clock.now_iso() == "2026-11-02T09:00:00Z"
    assert clock.ago(3600) == "2026-11-02T08:00:00Z"
    assert clock.normalize("2026-03-08T02:30:00", "America/Chicago") == "2026-03-08T08:30:00Z"  # DST gap
    assert clock.normalize("2026-07-01T12:00:00.123456+02:00") == "2026-07-01T10:00:00Z"
    assert clock.normalize("2026-07-01T12:00:00Z") == "2026-07-01T12:00:00Z"
    with pytest.raises(ValueError):
        clock.normalize("next tuesday")


@pytest.mark.parametrize("preview", [True, False])
def test_freeze_clock_env_is_honoured_only_in_preview_mode(preview):
    """A fresh interpreter, so the import-time read of SPRINGFORM_FREEZE_CLOCK is what runs."""
    env = {**os.environ, "SPRINGFORM_FREEZE_CLOCK": "2026-11-02T09:00:00Z"} | ({"PREVIEW_MODE": "1"} if preview else {})
    out = subprocess.run(
        [sys.executable, "-c", "from backend.core import clock; print(clock.now_iso())"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (out.stdout.strip() == "2026-11-02T09:00:00Z") is preview
    assert ("ignored outside PREVIEW_MODE" in out.stderr) is not preview
