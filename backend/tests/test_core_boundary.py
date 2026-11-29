"""The hard line "core never references app tables or imports app code" (AGENTS.md), checked over
backend/core. Each guard is falsified on a made-up tree first, then run on the real code."""

import ast
import re
from pathlib import Path

from backend.core import db as core_db

CORE = core_db.REPO_ROOT / "backend" / "core"
# The one place core loads app code: registry.discover imports each app's modules by name.
DYNAMIC_LOADER = "registry.py"


def _package(root: Path, path: Path) -> list[str]:
    """The package a file under `root` (the backend/core folder) belongs to, as dotted parts."""
    return ["backend", root.name, *path.relative_to(root).parent.parts]


def _is_app(module: str) -> bool:
    return module == "backend.apps" or module.startswith("backend.apps.")


def core_app_imports(root: Path) -> list[str]:
    """Every import of backend.apps under `root`, relative imports resolved. A dynamic import may
    name a literal module that is not an app (nor relative); only the registry imports a computed name."""
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # The names a dynamic importer goes by in this file, aliases included.
        loaders = {"import_module", "__import__"} | {
            a.asname
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom) and n.module in ("importlib", "builtins")
            for a in n.names
            if a.asname and a.name in ("import_module", "__import__")
        }
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                pkg = _package(root, path)
                base = pkg[: len(pkg) - node.level + 1] if node.level else []
                module = ".".join([*base, *([node.module] if node.module else [])])
                modules = [module] + [f"{module}.{a.name}" for a in node.names]
            elif (
                isinstance(node, ast.Call)
                and (getattr(node.func, "attr", None) or getattr(node.func, "id", None)) in loaders
            ):
                target = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "name"), None)
                if isinstance(target, ast.Constant) and isinstance(target.value, str):
                    if _is_app(target.value) or target.value.startswith("."):
                        found.append(f"{rel}:{node.lineno}: dynamic import of {target.value}")
                elif rel != DYNAMIC_LOADER:
                    found.append(f"{rel}:{node.lineno}: dynamic import; only {DYNAMIC_LOADER} imports a computed name")
            hits = [m for m in modules if _is_app(m)]
            if hits and isinstance(node, (ast.Import, ast.ImportFrom)):
                found.append(f"{rel}:{node.lineno}: imports {hits[0]}; core never imports an app")
    return found


def table_mentions(root: Path, names: set[str]) -> list[str]:
    """Every place a string literal in core Python, or core's .sql, names one of `names` where SQL
    takes a table (after FROM, JOIN, INTO, UPDATE, TABLE, REFERENCES, EXISTS, in a FROM list, or as
    the ON table of an index or trigger),
    matched case-insensitively as SQLite resolves identifiers. A column or dictionary key that
    happens to equal an app table's name is not a reference."""
    if not names:
        return []
    name = "|".join(map(re.escape, sorted(names)))
    q = r"[\"`\[]?"
    tables = rf"\b(?:FROM|JOIN|INTO|UPDATE|TABLE|REFERENCES|EXISTS)\s+(?:OR\s+\w+\s+)?(?:{q}\w+{q}\s*(?:(?:AS\s+)?\w+\s*)?,\s*)*"
    index = rf"\bON\s+(?=(?:{q}\w+{q}\.)?{q}(?:{name}){q}\s*\()"  # CREATE INDEX … ON t(…); a join's ON is not followed by "("
    trigger = r"\b(?:INSERT|DELETE|UPDATE)(?:\s+OF\s+[\w\s,\"]+?)?\s+ON\s+"  # CREATE TRIGGER … AFTER UPDATE OF c ON t
    schema = rf"(?:{q}\w+{q}\.)?"  # main.t, "temp".t
    pattern = re.compile(rf"(?:{tables}|{index}|{trigger}){schema}{q}({name})\b", re.I)
    found = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found += [
                    f"{path.relative_to(root).as_posix()}:{node.lineno}: {m}" for m in pattern.findall(node.value)
                ]
    for path in sorted(root.rglob("*.sql")):
        found += [
            f"{path.relative_to(root).as_posix()}: {m}" for m in pattern.findall(path.read_text(encoding="utf-8"))
        ]
    return found


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def test_import_guard_flags_a_made_up_violation(tmp_path):
    core = _tree(
        tmp_path / "core",
        {
            "ok.py": "from backend.core import db\nfrom . import clock\nfrom .agent import tools\nimport json\n"
            "import importlib\nimportlib.import_module('json')\nimportlib.import_module(name='json')\n",
            "registry.py": "import importlib\nimportlib.import_module(f'{package}.router')\n",
            "sub/registry.py": "import importlib\nimportlib.import_module('backend.apps.crm.router')\n",
            "g.py": "import importlib\nimportlib.import_module('..apps.crm.api', __package__)\n",
            "a.py": "from backend.apps.crm import api\n",
            "b.py": "import backend.apps.todos.service\n",
            "sub/c.py": "from ...apps.crm import api\n",
            "d.py": "from backend import apps\n",
            "e.py": "import importlib\nimportlib.import_module('backend.apps.crm')\n",
            "f.py": "import importlib\nimportlib.import_module(name)\n",
            "h.py": "from importlib import import_module as load\nload('backend.apps.crm.service')\n",
        },
    )
    flagged = sorted(p.split(":")[0] for p in core_app_imports(core))
    assert flagged == ["a.py", "b.py", "d.py", "e.py", "f.py", "g.py", "h.py", "sub/c.py", "sub/registry.py"]


def test_core_never_imports_an_app():
    assert (CORE / DYNAMIC_LOADER).is_file()
    assert len(list(CORE.rglob("*.py"))) > 50, "the guard must reach the real core"
    assert core_app_imports(CORE) == []


def test_table_guard_flags_a_made_up_violation(tmp_path):
    core = _tree(
        tmp_path / "core",
        {
            "ok.py": 'q = "SELECT * FROM core_users"\nn = "crm_dealsx"\nk = body["crm_deals"]\n'
            'c = "SELECT 1 FROM core_users WHERE crm_deals = ?"\n',
            "bad.py": 'def f(t):\n    return f"SELECT * FROM crm_deals WHERE id = {t}"\nq = "delete from CRM_DEALS"\n'
            'j = "SELECT 1 FROM core_users u, \\"crm_deals\\" d"\n'
            'u = "UPDATE OR IGNORE crm_deals SET x = 1"\nc = "CREATE TABLE IF NOT EXISTS crm_deals (id)"\n'
            's = "SELECT * FROM main.crm_deals"\n',
            "migrations/1_core_view.sql": "CREATE VIEW core_deal_count AS SELECT count(*) FROM crm_deals;\n",
            "migrations/2_core_index.sql": "CREATE INDEX core_deal_owner ON crm_deals(owner_id);\n",
            "migrations/3_core_trigger.sql": "CREATE TRIGGER core_t AFTER UPDATE OF stage ON crm_deals BEGIN SELECT 1; END;\n",
            "migrations/4_core_ok.sql": "SELECT 1 FROM core_users u JOIN core_people p ON crm_deals = p.id;\n",
        },
    )
    assert sorted(table_mentions(core, {"crm_deals"})) == [
        "bad.py:2: crm_deals",
        "bad.py:3: CRM_DEALS",
        "bad.py:4: crm_deals",
        "bad.py:5: crm_deals",
        "bad.py:6: crm_deals",
        "bad.py:7: crm_deals",
        "migrations/1_core_view.sql: crm_deals",
        "migrations/2_core_index.sql: crm_deals",
        "migrations/3_core_trigger.sql: crm_deals",
    ]


def test_core_sql_never_names_an_app_table(db):
    slugs = [d.name for d in core_db.app_dirs(core_db.APPS_DIR)]
    names = {r["name"] for r in db.rows("SELECT name FROM sqlite_master")}
    app_objects = {n for n in names if any(n.startswith(f"{s}_") for s in slugs)}
    assert app_objects, "the installed apps' migrations must have created objects"
    reach = table_mentions(CORE, {"core_users"})
    assert any(".py:" in m for m in reach) and any(".sql:" in m for m in reach), "the guard must reach core's SQL"
    assert table_mentions(CORE, app_objects) == []
