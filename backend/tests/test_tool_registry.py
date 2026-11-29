from dataclasses import fields
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from backend.core import db
from backend.core.agent import registry as agent_registry
from backend.core.agent.engine import needs_confirmation
from backend.core.agent.registry import ToolSpecError, build_registry
from backend.core.agent.spec import ToolSpec, tool_def_sha256
from backend.core.registry import CORE_DIR, core_packages, installed, package_for

SCHEMA = {"type": "object", "properties": {}}
NOT_A_BOOL: Any = "yes"  # the wrong type on purpose


def read(name="core_read", **kw) -> ToolSpec:
    defaults = {"description": "r", "input_schema": SCHEMA, "writes": False, "handler": lambda u, a: None}
    return ToolSpec(name=name, **{**defaults, **kw})


def write(name="core_write", **kw) -> ToolSpec:
    defaults = {
        "description": "w",
        "input_schema": SCHEMA,
        "writes": True,
        "handler_in": lambda c, u, a: None,
        "targets": lambda a: [],
    }
    return ToolSpec(name=name, **{**defaults, **kw})


@pytest.mark.parametrize(
    "specs, message",
    [
        ([read(), read()], "duplicate name"),
        ([read(name="read_things")], "must start with 'core_'"),
        ([read(name="core_bad name")], "1-64"),
        ([read(confirm_tier="routine")], "only valid on a write"),
        ([write(confirm_tier="always")], "confirm_tier must be 'routine'"),
        ([write(targets=None)], "needs handler_in and targets"),
        ([write(handler=lambda u, a: None, handler_in=None)], "needs handler_in and targets"),
        ([read(handler_in=lambda c, u, a: None)], "exactly one of handler and handler_in"),
        (
            [ToolSpec("core_x", "x", SCHEMA, writes=False, handler_in=lambda c, u, a: None)],
            "a read runs through handler",
        ),
        ([read(input_schema={"type": "string"})], "input_schema"),
        ([ToolSpec("core_x", "x", SCHEMA, writes=NOT_A_BOOL, handler=lambda u, a: None)], "writes must be a bool"),
    ],
)
def test_invalid_specs_fail_the_build(specs, message):
    with pytest.raises(ToolSpecError, match=message):
        build_registry(specs)


REMOTE = {"untrusted_source": True, "external_effect": True, "server_id": "1", "server_url": "https://x"}


@pytest.mark.parametrize(
    "specs, message",
    [
        ([read(trusted=True)], "trusted is only valid on a remote tool"),
        ([read(**REMOTE)], "only a trusted server's read may skip always_confirm"),
        (
            [ToolSpec("core_x", "x", SCHEMA, writes=True, handler=lambda u, a: None, trusted=True, **REMOTE)],
            "only a trusted server's read may skip always_confirm",
        ),
    ],
)
def test_only_a_trusted_servers_read_skips_always_confirm(specs, message):
    with pytest.raises(ToolSpecError, match=message):
        build_registry(specs)
    trusted_read = read(trusted=True, **REMOTE)
    assert build_registry([trusted_read]).get("core_read") is trusted_read
    assert needs_confirmation(trusted_read, {}, tainted=True) is False  # the one condition in the gate
    assert needs_confirmation(read(untrusted_source=True), {}, tainted=True) is True


def test_valid_shapes():
    reg = build_registry(
        [
            read(),
            write(confirm_tier="routine"),
            write(name="core_send", handler_in=None, targets=None, handler=lambda u, a: None, external_effect=True),
            read(name="core_anything", always_confirm=True),
        ]
    )
    assert reg.get("core_write").confirm_tier == "routine" and reg.get("nope") is None


def test_sources_apply_their_exclusions():
    reg = build_registry(
        [
            read(),
            write(),
            read(name="core_careful", always_confirm=True),
            read(name="core_web", untrusted_source=True),
            read(name="core_protected", mcp_exposed=False),
            read(
                name="core_remote",
                always_confirm=True,
                untrusted_source=True,
                external_effect=True,
                server_id="1",
                server_url="https://x",
            ),
        ]
    )
    names = lambda specs: sorted(s.name for s in specs)  # noqa: E731
    assert names(reg.for_source("job")) == ["core_protected", "core_read"]
    assert names(reg.for_source("mcp")) == ["core_careful", "core_read", "core_web", "core_write"]
    assert len(reg.for_source("chat")) == 6
    email: Any = "email"  # not a Source, on purpose
    with pytest.raises(ValueError):
        reg.for_source(email)


def test_for_user_applies_enabled():
    reg = build_registry([read(), read(name="core_admin", enabled=lambda u: u.role == "admin")])

    member: Any = SimpleNamespace(role="member")  # enabled() reads only the role
    assert [s.name for s in reg.for_user(member)] == ["core_read"]


def test_tool_def_sha256_binds_what_was_shown_and_where_it_runs():
    base = read()
    digest = tool_def_sha256(base)
    assert digest == "481988952a0d1e504cd236e2bc31966dd0eb8b84bb483566f99b3fa58bb26995"
    assert digest == tool_def_sha256(read(summary=""))
    assert digest == tool_def_sha256(read(reads=lambda args, result: []))  # provenance is not what was shown
    assert len({digest, tool_def_sha256(read(summary="x")), tool_def_sha256(read(summary="y"))}) == 3
    for changed in (
        read(description="other"),
        read(input_schema={"type": "object", "properties": {"a": {}}}),
        read(revision="0.2.0"),
        read(always_confirm=True),
        read(server_url="https://elsewhere"),
    ):
        assert tool_def_sha256(changed) != digest


SHIPPED = [
    "backend.core.contacts.tools",
    "backend.core.memory.tools",
    "backend.core.timeline.tools",
    "backend.core.reminders.tools",
    "backend.apps.crm.tools",
    "backend.apps.todos.tools",
    "backend.apps.example.tools",
]


def unclassified(specs) -> set[str]:
    """Local tools that declare no `reads`. `execute.records` stores '[]' for such a core tool, so a
    result naming a record would escape the replay recheck (authorization.md §5). A tool whose result
    names none, untrusted sources included, says so with `reads=lambda args, result: []`."""
    return {s.name for s in specs if s.reads is None and not s.remote}


def test_the_reads_guard_catches_a_tool_that_names_nothing():
    assert unclassified([read(reads=lambda args, result: []), read(name="core_remote", **REMOTE)]) == set()
    assert unclassified([read(), read(name="core_web", untrusted_source=True)]) == {"core_read", "core_web"}


def test_every_live_tool_names_the_records_it_returns(app):
    """Walks the registry `registry.install` built, so a new tools.py is checked without editing this test."""
    specs = agent_registry.current().all()
    names = {s.name for s in specs}
    assert {"core_code_read", "core_request_file", "core_web_fetch", "crm_get_deal", "todos_list"} <= names
    walked = {
        mods["tools"] for mods in [*core_packages().values(), *(a.modules for a in installed())] if "tools" in mods
    }
    for module in walked:
        assert {t.name for t in module.get_tools()} <= names, module.__name__
    # contribution level, as discovery reads it: a nested tools.py is a helper module, not a contribution
    on_disk = {f"{package_for(f.parent)}.tools" for d in (CORE_DIR, db.APPS_DIR) for f in d.glob("*/tools.py")}
    assert {m.__name__ for m in walked} == on_disk
    assert unclassified(specs) == set()


@pytest.mark.parametrize("module", SHIPPED)
def test_shipped_write_tools_have_user_facing_summaries(module):
    writes = [spec for spec in import_module(module).get_tools() if spec.writes]
    assert writes
    for spec in writes:
        assert spec.summary and spec.summary != spec.description
        assert len(spec.summary.split()) <= 12
        assert "summary" not in spec.provider_def()


def test_toolspec_fields_only_grow_at_the_end():
    # fork apps may build ToolSpec positionally, so a new field goes last
    assert [f.name for f in fields(ToolSpec)] == [
        "name",
        "description",
        "input_schema",
        "writes",
        "handler",
        "handler_in",
        "targets",
        "confirm_tier",
        "always_confirm",
        "hides_when",
        "enabled",
        "untrusted_source",
        "external_effect",
        "mcp_exposed",
        "app",
        "revision",
        "server_id",
        "server_url",
        "summary",
        "title",
        "destructive",
        "reads",
        "change_list",
        "trusted",
    ]
