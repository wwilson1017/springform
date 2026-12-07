"""The app contract (docs/agents/apps-and-contracts.md), checked for every installed app and
falsified against fixtures/bad_app, which breaks each rule once."""

import ast
import importlib
import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError, create_model
from starlette.routing import BaseRoute

from backend.core import db as core_db, entities, registry
from backend.core.auth.deps import require_roles
from backend.core.fields import service as fields_service
from backend.core.fields.api import FieldSpec
from backend.core.registry import AppContractError, AppManifest

FIXTURES = Path(__file__).parent / "fixtures"
INSTALLED = core_db.app_dirs(core_db.APPS_DIR)
_SQLITE_INTERNAL = re.compile(r"^(sqlite_autoindex_|sqlite_sequence$|sqlite_stat\d)")
_FTS_SHADOW = ("_data", "_idx", "_content", "_docsize", "_config")


def _schema(data_dir: Path, app_dirs: list[Path]) -> list[dict]:
    core_db.init(data_dir)
    try:
        core_db.migrate(app_dirs)
        objects = core_db.rows("SELECT type, name, tbl_name, sql FROM sqlite_master")
        for o in objects:
            o["fks"] = (
                [r["table"] for r in core_db.rows(f"PRAGMA foreign_key_list('{o['name']}')")]
                if o["type"] == "table"
                else []
            )
            o["columns"] = (
                {r["name"] for r in core_db.rows(f"PRAGMA table_info('{o['name']}')")}
                if o["type"] == "table"
                else set()
            )
        return objects
    finally:
        core_db.close()


def _cross_app_imports(app_dir: Path, slug: str) -> list[str]:
    found = []
    for path in app_dir.rglob("*.py"):
        rel = path.relative_to(app_dir)
        allowed = {"api", "seed"} if rel.parts[0] == "tests" else {"api"}
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    if node.level > len(rel.parts):
                        found.append(f"{rel.as_posix()}: relative import leaves the app package")
                    continue
                module = node.module or ""
                names = [module] if len(module.split(".")) >= 4 else [f"{module}.{a.name}" for a in node.names]
            for name in names:
                parts = name.split(".")
                if (
                    parts[:2] == ["backend", "apps"]
                    and len(parts) > 2
                    and parts[2] != slug
                    and parts[3:] not in [[m] for m in allowed]
                ):
                    found.append(f"{rel.as_posix()}: imports {name}; other apps are reachable only through <app>.api")
    return found


REPO_ROOT = registry.CORE_DIR.parents[1]

# Apps may import these modules plus every backend.core.<pkg>.api (docs/agents/apps-and-contracts.md).
CORE_FOR_APPS = frozenset(
    {
        "backend.core.agent.spec",
        "backend.core.auth.deps",
        "backend.core.clock",
        "backend.core.db",
        "backend.core.entities",
        "backend.core.errors",
        "backend.core.localtime",
        "backend.core.pagination",
        "backend.core.reports.registry",
        "backend.core.responses",
        "backend.core.scheduler",
        "backend.core.settings",
    }
)

# Today's internals. The list only shrinks: new pairs fail the app contract and gone pairs
# fail test_core_import_exceptions_are_current.
CORE_IMPORT_EXCEPTIONS = frozenset(
    {
        ("crm/meta.py", "backend.core.registry"),
        ("crm/smart_import.py", "backend.core.agent.llm"),
        ("crm/touch_count.py", "backend.core.agent.llm"),
        ("crm/touch_count.py", "backend.core.agent.providers"),
        ("example/tests/test_example.py", "backend.core.agent.registry"),
        ("todos/tools.py", "backend.core.agent.history"),
    }
)


def _bound_module(module: str, name: str) -> str:
    """The module `from <module> import <name>` reaches: a submodule, a module re-exported by
    `module` (`from backend.core.contacts.api import service`), else `module` itself."""
    try:
        return importlib.import_module(f"{module}.{name}").__name__
    except ImportError:
        pass
    try:
        obj = getattr(importlib.import_module(module), name, None)
    except ImportError:
        return module
    return obj.__name__ if isinstance(obj, ModuleType) else module


def _core_imports(app_dir: Path) -> set[tuple[str, str]]:
    found = set()
    for path in app_dir.rglob("*.py"):
        rel = path.relative_to(app_dir)
        package = ".".join(("backend", "apps", app_dir.name, *rel.parent.parts))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                try:
                    module = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                except ImportError:  # Relative import beyond the top-level package.
                    continue
                if module != "backend" and module != "backend.core" and not module.startswith("backend.core."):
                    continue
                names = [_bound_module(module, alias.name) for alias in node.names]
            else:
                continue
            for name in names:
                if name == "backend.core" or name.startswith("backend.core."):
                    found.add((f"{app_dir.name}/{rel.as_posix()}", name))
    return found


def _core_allowed(module: str) -> bool:
    parts = module.split(".")
    return module in CORE_FOR_APPS or (len(parts) == 4 and parts[:2] == ["backend", "core"] and parts[3] == "api")


def contract_problems(app_dir: Path, tmp_path: Path) -> list[str]:
    slug, p = app_dir.name, []
    raw = json.loads((app_dir / "app.json").read_text(encoding="utf-8"))
    try:
        manifest = registry.load_manifest(app_dir)
    except ValidationError as e:
        p += [f"manifest: {'.'.join(map(str, err['loc'])) or 'app.json'}: {err['msg']}" for err in e.errors()]
        manifest = None
    except AppContractError as e:
        p.append(f"manifest: {e}")
        manifest = None

    for f in ("router.py", "seed.py", manifest.docs if manifest else "docs/index.md"):
        if not (app_dir / f).is_file():
            p.append(f"missing {f}")
    migrations = sorted((app_dir / "migrations").glob("*.sql"))
    if not migrations:
        p.append("missing migrations/*.sql")
    for m in migrations:
        if not re.match(rf"^\d{{14}}_{slug}_\w+\.sql$", m.name):
            p.append(f"migration {m.name} must be named <timestamp>_{slug}_<name>.sql")
        if m.name[:14] < "20261101000000":
            p.append(f"migration {m.name}: app migrations are stamped 20261101000000 or later")

    package = registry.package_for(app_dir)
    mods = {n: importlib.import_module(f"{package}.{n}") for n in registry.MODULES if (app_dir / f"{n}.py").is_file()}

    # Ownership by name prefix, for every object the app's migrations create.
    core_names = {o["name"] for o in _schema(tmp_path / "core-only", [])}
    objects = _schema(tmp_path / slug, [app_dir])
    virtual = {o["name"] for o in objects if (o["sql"] or "").upper().startswith("CREATE VIRTUAL")}

    def owner(name: str) -> str | None:
        if name == "_migrations_applied" or _SQLITE_INTERNAL.match(name):
            return "sqlite"
        for v in virtual:
            if name.startswith(v) and name[len(v) :] in _FTS_SHADOW:
                return owner(v)
        if name.startswith("core_"):
            return "core"
        return slug if name.startswith(f"{slug}_") else None

    owned_tables = set()
    for o in objects:
        if o["name"] in core_names:
            continue
        own = owner(o["name"])
        if own == "sqlite" and o["type"] == "index":  # sqlite_autoindex_*: a UNIQUE constraint's, owned with its table
            own = slug  # the tbl_name check below attributes it
        if own != slug:
            p.append(f"{o['type']} {o['name']!r} is not named {slug}_*")
            continue
        if o["type"] in ("index", "trigger") and owner(o["tbl_name"]) != slug:
            p.append(f"{o['type']} {o['name']!r} targets {o['tbl_name']!r}, which {slug} does not own")
        if o["type"] == "view":
            for t in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_]\w*)", o["sql"], re.IGNORECASE):
                if owner(t) not in (slug, "core"):
                    p.append(f"view {o['name']!r} reads {t!r}")
        if o["type"] == "table" and o["name"] not in virtual and not o["name"].endswith(_FTS_SHADOW):
            owned_tables.add(o["name"])
        for target in o["fks"]:
            if owner(target) not in (slug, "core"):
                p.append(
                    f"table {o['name']!r} REFERENCES {target!r}; only {slug}_* and core_* tables may be referenced"
                )
    columns = {o["name"]: o["columns"] for o in objects}

    app_entities = getattr(mods.get("entities"), "ENTITIES", [])
    entity_types = {e.type for e in app_entities}
    for e in app_entities:
        if not e.type.startswith(f"{slug}.") or e.table not in owned_tables:
            p.append(f"entity {e.type!r} on {e.table!r} must be {slug}.<name> on a table {slug} owns")

    if "fields" in mods:
        allowed = {e.type for e in (*entities.CORE_ENTITIES, *app_entities) if e.record_services}
        declared = getattr(mods["fields"], "FIELDS", None)
        p += [f"fields.py: {x}" for x in fields_service.spec_problems(slug, declared, allowed)]

    seed = mods.get("seed")
    if seed is not None:
        for name in ("seed", "sample", "RESET_TABLES"):
            if not hasattr(seed, name):
                p.append(f"seed.py must export {name}")
        reset = set(getattr(seed, "RESET_TABLES", []))
        if reset != owned_tables:
            p.append(f"RESET_TABLES {sorted(reset)} must equal the owned tables {sorted(owned_tables)}")
        for table, spec in getattr(seed, "EXPORT", {}).items():
            if table not in owned_tables:
                p.append(f"EXPORT names {table!r}, which {slug} does not own")
            elif missing := set(spec.get("columns", [])) - columns[table]:
                p.append(f"EXPORT {table!r} names columns that do not exist: {sorted(missing)}")
            if "entity" not in spec:
                p.append(f"EXPORT {table!r} needs an entity (an entity type of {slug}, or None)")
            elif spec["entity"] is not None and spec["entity"] not in entity_types:
                p.append(f"EXPORT {table!r} names entity {spec['entity']!r}, which {slug} does not register")
            for key in ("id_column", "owner_column"):  # optional keys that name a column of the table
                if key in spec and spec[key] not in columns.get(table, set()):
                    p.append(f"EXPORT {table!r} {key} {spec[key]!r} is not a column")

    for job in getattr(mods.get("jobs"), "JOBS", []):
        if not job.name.startswith(f"{slug}."):
            p.append(f"job {job.name!r} must be named {slug}.<job>")
    for tool in mods["tools"].get_tools() if "tools" in mods else []:
        if not tool.name.startswith(f"{slug}_"):
            p.append(f"tool {tool.name!r} must be named {slug}_<tool>")
        if tool.reads is None:  # else its results replay as withheld (execute.records)
            p.append(f"tool {tool.name!r} declares no reads (agent.md §4)")
    for hook in getattr(mods.get("hooks"), "HOOKS", {}):
        if hook not in entities.HOOKS:
            p.append(f"unknown hook {hook!r}")
    for key in getattr(mods.get("settings"), "DEFAULTS", {}):
        if not key.startswith(f"{slug}."):
            p.append(f"setting {key!r} must be named {slug}.<key>")
    for name in raw.get("publishes", []):
        for fn in (name, f"{name}_in"):
            if not hasattr(mods.get("api"), fn):
                p.append(f"publishes {name!r} but api.py has no {fn}")
    p += _cross_app_imports(app_dir, slug)
    for rel, module in sorted(_core_imports(app_dir) - CORE_IMPORT_EXCEPTIONS):
        if not _core_allowed(module):
            p.append(
                f"{rel}: imports {module}; apps may import from core only CORE_FOR_APPS "
                "and backend.core.<pkg>.api (test_app_contract.py)"
            )
    return p


@pytest.mark.parametrize("app_dir", INSTALLED, ids=[d.name for d in INSTALLED])
def test_installed_app_meets_the_contract(app_dir, tmp_path):
    assert contract_problems(app_dir, tmp_path) == []


def test_core_import_exceptions_are_current():
    imports = {pair for app_dir in INSTALLED for pair in _core_imports(app_dir)}
    # simplification: forks can drop an app or an internal import but cannot edit this list.
    if not (REPO_ROOT / "FORK.md").exists():
        assert imports, "found no core imports in installed apps"
        gone = CORE_IMPORT_EXCEPTIONS - imports
        assert not gone, f"delete these gone core import exceptions: {sorted(gone)}"


def test_bad_app_breaks_every_rule(tmp_path):
    problems = "\n".join(contract_problems(FIXTURES / "bad_app", tmp_path))
    expected = [
        r"manifest: .*slug 'api' is reserved",
        r"manifest: .*roles",
        r"manifest: .*not a version",
        r"manifest: name: ",
        r"manifest: colour: ",  # unknown keys are refused
        r"missing router\.py",
        r"missing docs/index\.md",
        r"migration 20261001000000_other_thing\.sql must be named",
        r"migration 20261001000000_other_thing\.sql: app migrations are stamped",
        r"table 'widgets' is not named bad_app_\*",
        r"table 'core_hack' is not named bad_app_\*",
        r"index 'bad_app_users_name' targets 'core_users'",
        r"index 'sqlite_autoindex_widgets_1' targets 'widgets'",
        r"view 'bad_app_peek' reads 'example_widgets'",
        r"table 'bad_app_things' REFERENCES 'example_widgets'",
        r"entity 'example\.thing'",
        r"seed\.py must export seed",
        r"seed\.py must export sample",
        r"RESET_TABLES .* must equal",
        r"EXPORT names 'core_users'",
        r"EXPORT 'bad_app_things' names columns that do not exist: \['nope'\]",
        r"EXPORT 'bad_app_things' names entity 'bad_app\.nothing'",
        r"EXPORT 'bad_app_things' id_column 'thing_ref' is not a column",
        r"EXPORT 'bad_app_things' owner_column 'owner' is not a column",
        r"job 'tidy' must be named bad_app\.<job>",
        r"tool 'make_thing' must be named bad_app_<tool>",
        r"tool 'make_thing' declares no reads",
        r"unknown hook 'on_saved'",
        r"setting 'color' must be named bad_app\.<key>",
        r"publishes 'get_thing' but api\.py has no get_thing_in",
        r"service\.py: imports backend\.apps\.example\.service",
        r"service\.py: imports backend\.core\.agent\.history",
        r"fields\.py: field 'tier' on 'core\.person' must be keyed bad_app_<name>",
        r"fields\.py: field 'bad_app_size': entity type 'example\.widget' is not a core entity or one of bad_app's entities that take custom fields",
        r"fields\.py: field 'bad_app_size': type must be one of",
        r"fields\.py: field 'bad_app_level': entity_type, key, label and type are text",
        r"fields\.py: field 'bad_app_tier': options: 1 to",
        r"fields\.py: field 'bad_app_tier' on 'core\.person' is declared twice",
    ]
    for pattern in expected:
        assert re.search(pattern, problems), f"rule not caught: {pattern}\n---\n{problems}"
    assert "sqlite_autoindex_bad_app_things" not in problems  # a UNIQUE column on an owned table is fine


def test_cross_app_import_forms(tmp_path):
    app_dir = tmp_path / "shop"
    (app_dir / "tests").mkdir(parents=True)
    runtime = app_dir / "service.py"
    tests = app_dir / "tests" / "test_x.py"
    runtime.write_text(
        "\n".join(
            [
                "from backend.apps.crm import api",
                "from backend.apps.crm import api as crm",
                "import backend.apps.crm.api as crm",
                "import backend.apps.crm.api",
                "from backend.apps.crm.api import get_deal",
            ]
        ),
        encoding="utf-8",
    )
    tests.write_text(
        "\n".join(
            [
                "from backend.apps.crm import seed",
                "import backend.apps.crm.seed",
                "from backend.apps.crm.seed import sample",
                "from .. import api",
                "from .backend.apps.crm import service",
            ]
        ),
        encoding="utf-8",
    )
    assert _cross_app_imports(app_dir, "shop") == []

    runtime.write_text("", encoding="utf-8")
    tests.write_text("", encoding="utf-8")
    for path, source, name in [
        (runtime, "from backend.apps.crm import seed", "backend.apps.crm.seed"),
        (runtime, "import backend.apps.crm.seed", "backend.apps.crm.seed"),
        (runtime, "from backend.apps.crm.seed import sample", "backend.apps.crm.seed"),
        (runtime, "from backend.apps.crm import service", "backend.apps.crm.service"),
        (runtime, "from backend.apps.crm import api, service", "backend.apps.crm.service"),
        (runtime, "from backend.apps import crm", "backend.apps.crm"),
        (runtime, "import backend.apps.crm", "backend.apps.crm"),
        (runtime, "import backend.apps.crm.api.internal", "backend.apps.crm.api.internal"),
        (runtime, "from backend.apps.crm.api.internal import fn", "backend.apps.crm.api.internal"),
        (runtime, "from .. import x", None),
        (tests, "from backend.apps.crm import service", "backend.apps.crm.service"),
        (tests, "from backend.apps import crm", "backend.apps.crm"),
        (tests, "from ... import x", None),
    ]:
        path.write_text(source, encoding="utf-8")
        message = (
            f"imports {name}; other apps are reachable only through <app>.api"
            if name
            else "relative import leaves the app package"
        )
        assert _cross_app_imports(app_dir, "shop") == [f"{path.relative_to(app_dir).as_posix()}: {message}"], source
        path.write_text("", encoding="utf-8")


def test_core_import_forms(tmp_path):
    app_dir = tmp_path / "shop"
    app_dir.mkdir()
    runtime = app_dir / "service.py"

    def disallowed(source: str) -> set[tuple[str, str]]:
        runtime.write_text(source, encoding="utf-8")
        return {(rel, module) for rel, module in _core_imports(app_dir) if not _core_allowed(module)}

    assert not disallowed(
        """from backend.core import db, clock
from backend.core.errors import NotFound
from backend.core.timeline import api
import backend.core.contacts.api
from backend.core.agent.spec import ToolSpec
from backend.core.fields.api import FieldSpec
from .. import x
"""
    )
    for source, module in [
        ("from backend.core.agent import history", "backend.core.agent.history"),
        ("import backend.core.agent.llm", "backend.core.agent.llm"),
        ("from backend.core import registry", "backend.core.registry"),
        ("from backend.core.agent.history import READERS", "backend.core.agent.history"),
        ("from backend.core import db, registry", "backend.core.registry"),
        ("from backend import core", "backend.core"),
        ("import backend.core.timeline.service", "backend.core.timeline.service"),
        ("import backend.core.contacts.api.internal", "backend.core.contacts.api.internal"),
        ("from backend.core.contacts.api.internal import fn", "backend.core.contacts.api.internal"),
        ("from ...core.agent import history", "backend.core.agent.history"),
        ("from backend.core.contacts.api import service", "backend.core.contacts.service"),
    ]:
        assert disallowed(source) == {("shop/service.py", module)}, source


def _manifest(**overrides) -> dict:
    return {
        "slug": "widgets",
        "name": "Widgets",
        "path": "/widgets",
        "roles": ["member"],
        "version": "0.1.0",
        "requires_core": ">=0.1,<1",
        **overrides,
    }


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"slug": "Widgets", "path": "/Widgets"}, "pattern"),
        ({"slug": "auth", "path": "/auth"}, "reserved"),
        ({"slug": "docs", "path": "/docs"}, "reserved"),
        ({"slug": "redoc", "path": "/redoc"}, "reserved"),
        ({"slug": "token", "path": "/token"}, "reserved"),
        ({"slug": "people", "path": "/people"}, "reserved"),
        ({"slug": "core_tools", "path": "/core_tools"}, "core_"),
        ({"path": "/other"}, "path must be '/widgets'"),
        ({"roles": ["admin", "owner"]}, "roles"),
        ({"roles": []}, "roles"),
        ({"requires_core": "0.1"}, "requires_core"),
        ({"badge": "/api/other/badge"}, "badge"),
        ({"agent_guidance": "x" * 4001}, "at most 4000"),
    ],
)
def test_manifest_rules(overrides, message):
    with pytest.raises(ValidationError, match=message):
        AppManifest.model_validate(_manifest(**overrides))


def test_slug_must_equal_its_folder(tmp_path):
    (tmp_path / "gadgets").mkdir()
    (tmp_path / "gadgets" / "app.json").write_text(json.dumps(_manifest()))
    with pytest.raises(AppContractError, match="must match"):
        registry.load_manifest(tmp_path / "gadgets")


def test_core_migrations_reference_only_core(tmp_path):
    for o in _schema(tmp_path / "core", []):
        assert o["name"].startswith("core_") or o["name"] == "_migrations_applied" or _SQLITE_INTERNAL.match(o["name"])
        assert all(t.startswith("core_") for t in o["fks"]), o["name"]


def unreserved_routes(routes: list[BaseRoute]) -> set[str]:
    conflicts = set()
    for route in iter_route_contexts(routes):
        path = route.path
        # The MCP router's /link alias matches only a 43-character token, leaving app pages reachable.
        if path is None or path == "/link/{token:linktoken}":
            continue
        segment = path.lstrip("/").partition("/")[0]
        if segment != "api" and re.fullmatch(registry.SLUG_PATTERN, segment) and segment not in registry.RESERVED_SLUGS:
            conflicts.add(path)
    return conflicts


def test_unreserved_routes_checks_hidden_routes_in_included_routers():
    router = APIRouter()
    router.add_api_route("/apiary", lambda: None, include_in_schema=False)
    router.add_api_route("/docs", lambda: None)
    app = FastAPI(openapi_url=None)
    app.include_router(router)
    assert unreserved_routes(app.routes) == {"/apiary"}


def test_core_routes_reserve_their_first_segment(app):
    paths = {route.path for route in iter_route_contexts(app.routes)}
    assert {"/docs", "/redoc", "/openapi.json", "/up", "/register"} <= paths
    assert unreserved_routes(app.routes) == set()


# The only /api routes that answer without a session; every other one, core and app, must 401.
# Sign-in flows from the login package; /api/auth/google/stub is out of the schema (PREVIEW_MODE only).
ALLOW_UNAUTHENTICATED = {
    "GET /api/health",
    "GET /api/auth/status",
    "POST /api/auth/setup",
    "POST /api/auth/login",
    "POST /api/auth/login/totp",
    "POST /api/auth/logout",
    "POST /api/auth/preview",
    "GET /api/auth/google/start",
    "GET /api/auth/google/callback",
    "GET /api/auth/invite/{token}",
    "POST /api/auth/invite/{token}",
    "POST /api/auth/forgot",
    "POST /api/auth/reset",
}


def anonymous_reachable(fastapi_app: FastAPI, slug: str | None = None) -> list[str]:
    """/api routes (only `/api/<slug>/` when given) outside ALLOW_UNAUTHENTICATED that answer
    something other than 401 without a session."""
    prefix = f"/api/{slug}/" if slug else "/api/"
    client, found = TestClient(fastapi_app), []
    for path, ops in fastapi_app.openapi()["paths"].items():
        for method in ops:
            route = f"{method.upper()} {path}"
            if path.startswith(prefix) and route not in ALLOW_UNAUTHENTICATED:
                status = client.request(method.upper(), re.sub(r"\{[^}]+\}", "1", path)).status_code
                if status != 401:
                    found.append(f"{route} -> {status}")
    return found


def test_every_api_route_needs_a_session_unless_allow_listed(app):
    assert anonymous_reachable(app) == []
    routes = {f"{m.upper()} {p}" for p, ops in app.openapi()["paths"].items() for m in ops}
    assert ALLOW_UNAUTHENTICATED <= routes, f"stale entries: {sorted(ALLOW_UNAUTHENTICATED - routes)}"


def test_guard_check_catches_an_unguarded_route(db):
    router = APIRouter()

    @router.get("/open")
    def open_route() -> dict:
        return {}

    bare = FastAPI()
    bare.include_router(router, prefix="/api/demo")
    assert anonymous_reachable(bare) == ["GET /api/demo/open -> 200"]

    guarded = FastAPI()
    guarded.include_router(router, prefix="/api/demo", dependencies=[Depends(require_roles(["member"]))])
    assert anonymous_reachable(guarded) == []


def test_no_slug_extends_another_slugs_prefix():
    registry.check_slug_prefixes([d.name for d in INSTALLED])
    with pytest.raises(AppContractError, match="start with 'shop_'"):
        registry.check_slug_prefixes(["shop", "shop_extras"])


def test_publishes_is_checked_at_boot(tmp_path):
    manifest = AppManifest.model_validate(_manifest(publishes=["get_widget"]))
    api = SimpleNamespace(get_widget=lambda: None)  # no get_widget_in
    modules: dict[str, Any] = {"router": SimpleNamespace(router=APIRouter()), "api": api}  # stand-in modules
    with pytest.raises(AppContractError, match="no get_widget_in"):
        registry.mount_app(FastAPI(), registry.App(manifest, tmp_path, modules))


def test_fields_are_checked_at_boot(tmp_path, monkeypatch):
    monkeypatch.setattr(entities, "_ENTITIES", dict(entities._ENTITIES))
    manifest = AppManifest.model_validate(_manifest())
    router = SimpleNamespace(router=APIRouter())
    bad: dict[str, Any] = {
        "router": router,
        "fields": SimpleNamespace(FIELDS=[FieldSpec("core.person", "tier", "Tier", "text")]),
    }
    with pytest.raises(AppContractError, match="must be keyed widgets_<name>"):
        registry.mount_app(FastAPI(), registry.App(manifest, tmp_path, bad))
    no_list: dict[str, Any] = {"router": router, "fields": SimpleNamespace()}  # a fields.py without FIELDS
    with pytest.raises(AppContractError, match="FIELDS must be a list"):
        registry.mount_app(FastAPI(), registry.App(manifest, tmp_path, no_list))
    thing = entities.Entity(
        "widgets.thing", "widgets_things", "Thing", "Things", str, lambda conn, ids: {}, record_services=False
    )
    opted_out: dict[str, Any] = {
        "router": router,
        "entities": SimpleNamespace(ENTITIES=[thing]),
        "fields": SimpleNamespace(FIELDS=[FieldSpec(thing.type, "widgets_size", "Size", "text")]),
    }
    with pytest.raises(
        AppContractError, match="is not a core entity or one of widgets's entities that take custom fields"
    ):
        registry.mount_app(FastAPI(), registry.App(manifest, tmp_path, opted_out))


def app_models(app_dir: Path) -> dict[str, type[BaseModel]]:
    """The Pydantic models an app's modules (outside tests/) define, by class name."""
    package, found = registry.package_for(app_dir), {}
    for path in sorted(app_dir.rglob("*.py")):
        parts = path.relative_to(app_dir).with_suffix("").parts
        if parts[0] == "tests":
            continue
        module = importlib.import_module(".".join([package, *parts]).removesuffix(".__init__"))
        for obj in vars(module).values():
            if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == module.__name__:
                found[obj.__name__] = obj
    return found


def model_name_collisions(models_by_app: dict[str, dict[str, type[BaseModel]]]) -> list[str]:
    """OpenAPI schema names are global: two apps' same-named models with different schemas make
    FastAPI rename both apps' generated types, so any class name two apps define fails."""
    first: dict[str, str] = {}
    problems = []
    for slug, models in models_by_app.items():
        for name in models:
            if name in first:
                problems.append(
                    f"model {name!r} is defined by apps {first[name]} and {slug}; schema names are global, "
                    f"so prefix one with its app (as scripts/new-app.sh does) or share a core model"
                )
            else:
                first[name] = slug
    return problems


def test_no_two_apps_share_a_model_name():
    models = {d.name: app_models(d) for d in INSTALLED}
    assert any(models.values()), "found no app models; the walk is broken"
    assert model_name_collisions(models) == []


def test_model_name_check_catches_what_openapi_renames():
    def models(slug: str, badge_field: str) -> dict[str, type[BaseModel]]:
        module = f"backend.apps.{slug}.models"
        badge: dict[str, Any] = {badge_field: (int, ...)}
        return {
            "Badge": create_model("Badge", __module__=module, **badge),
            "Deleted": create_model("Deleted", __module__=module, deleted=(int, ...)),
        }

    by_app = {"alpha": models("alpha", "count"), "beta": models("beta", "total")}
    hint = "schema names are global, so prefix one with its app (as scripts/new-app.sh does) or share a core model"
    assert model_name_collisions(by_app) == [
        f"model 'Badge' is defined by apps alpha and beta; {hint}",
        f"model 'Deleted' is defined by apps alpha and beta; {hint}",
    ]
    assert (
        model_name_collisions(
            {"alpha": {"AlphaBadge": by_app["alpha"]["Badge"]}, "beta": {"BetaBadge": by_app["beta"]["Badge"]}}
        )
        == []
    )

    # The harm the rule prevents: FastAPI renames both differing Badges.
    router = APIRouter()
    for slug, ms in by_app.items():
        for name, model in ms.items():
            router.add_api_route(f"/{slug}/{name}", lambda: None, response_model=model)
    api = FastAPI()
    api.include_router(router)
    names = set(api.openapi()["components"]["schemas"])
    assert {"backend__apps__alpha__models__Badge", "backend__apps__beta__models__Badge"} <= names
    assert "Badge" not in names


def renamed_schemas(schema: dict) -> list[str]:
    """Schema names are global across core, apps and forks. When two differing models share a class
    name, FastAPI renames them `backend__<module>__<Class>`, or `<Class>-Input`/`-Output` when one is
    only read and the other only returned (as it does for one model that reads and returns different
    shapes). Either way the generated type under the plain name disappears, so both fail."""
    renamed: dict[str, list[str]] = {}
    for name in schema.get("components", {}).get("schemas", {}):
        if name.startswith("backend__"):
            renamed.setdefault(name.rpartition("__")[2], []).append(name)
        elif m := re.fullmatch(r"(.+)-(Input|Output)", name):
            renamed.setdefault(m[1], []).append(name)

    def modules(cls: str, names: list[str]) -> list[str]:
        # simplification: Input/Output modules come from BaseModel subclasses, so a dataclass is
        # missed; upgrade path: record the classes behind each ref in FastAPI's schema generator.
        found = {n.removeprefix("backend__").rpartition("__")[0].replace("__", ".") for n in names if "__" in n}
        found = {f"backend.{m}" for m in found}
        todo: list[type] = [BaseModel]
        while todo:
            for sub in todo.pop().__subclasses__():
                todo.append(sub)
                if sub.__name__ == cls and sub.__module__.startswith("backend."):
                    found.add(sub.__module__)
        return sorted(found)

    return [
        f"model {cls!r} became {' and '.join(sorted(names))}: two models share the name, or one reads and"
        f" returns different shapes (defined in {' and '.join(modules(cls, names)) or 'unknown modules'});"
        " schema names are global, so rename one"
        for cls, names in sorted(renamed.items())
    ]


def test_no_two_api_models_share_a_name(app):
    schema = app.openapi()
    assert len(schema["components"]["schemas"]) > 100, "the check missed the live app's models"
    assert renamed_schemas(schema) == []


def test_renamed_schema_check_names_both_models():
    def model(module: str, name: str, field: str) -> type[BaseModel]:
        fields: dict[str, Any] = {field: (int, ...)}
        return create_model(name, __module__=module, **fields)

    def read(body):
        pass

    read.__annotations__ = {"body": model("backend.apps.widgets.models", "ThingIn", "b"), "return": None}
    router = APIRouter()
    router.post("/in")(read)
    router.get("/out", response_model=model("backend.core.thing.router", "ThingIn", "a"))(lambda: None)
    router.get("/a", response_model=model("backend.core.thing.router", "ThingOut", "a"))(lambda: None)
    router.get("/b", response_model=model("backend.apps.widgets.models", "ThingOut", "b"))(lambda: None)
    router.get("/c", response_model=model("backend.apps.widgets.models", "WidgetOut", "c"))(lambda: None)
    router.get("/d", response_model=create_model("Fancy", __config__={"title": "Custom"}, c=(int, ...)))(lambda: None)
    api = FastAPI()
    api.include_router(router)
    both, hint = "backend.apps.widgets.models and backend.core.thing.router", "schema names are global, so rename one"
    why = "two models share the name, or one reads and returns different shapes"
    assert renamed_schemas(api.openapi()) == [
        f"model 'ThingIn' became ThingIn-Input and ThingIn-Output: {why} (defined in {both}); {hint}",
        "model 'ThingOut' became backend__apps__widgets__models__ThingOut and backend__core__thing__router__ThingOut:"
        f" {why} (defined in {both}); {hint}",
    ]
