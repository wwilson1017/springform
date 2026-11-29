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


def core_app_imports(root: Path) -> list[str]:
    """Every static import of backend.apps under `root`, relative imports resolved, plus any
    dynamic import outside the registry."""
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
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
                and rel != DYNAMIC_LOADER
                and (getattr(node.func, "attr", None) or getattr(node.func, "id", None))
                in ("import_module", "__import__")
            ):
                found.append(f"{rel}:{node.lineno}: dynamic import; only {DYNAMIC_LOADER} loads modules by name")
            hits = [m for m in modules if m == "backend.apps" or m.startswith("backend.apps.")]
            if hits and isinstance(node, (ast.Import, ast.ImportFrom)):
                found.append(f"{rel}:{node.lineno}: imports {hits[0]}; core never imports an app")
    return found


def table_mentions(root: Path, names: set[str]) -> list[str]:
    """Every string literal under `root` (f-string parts and docstrings included) naming one of `names`."""
    if not names:
        return []
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, sorted(names))) + r")\b")
    found = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found += [
                    f"{path.relative_to(root).as_posix()}:{node.lineno}: {m}" for m in pattern.findall(node.value)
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
            "ok.py": "from backend.core import db\nfrom . import clock\nfrom .agent import tools\nimport json\n",
            "registry.py": "import importlib\nimportlib.import_module('backend.apps.crm.router')\n",
            "a.py": "from backend.apps.crm import api\n",
            "b.py": "import backend.apps.todos.service\n",
            "sub/c.py": "from ...apps.crm import api\n",
            "d.py": "from backend import apps\n",
            "e.py": "import importlib\nimportlib.import_module('backend.apps.crm')\n",
        },
    )
    flagged = sorted(p.split(":")[0] for p in core_app_imports(core))
    assert flagged == ["a.py", "b.py", "d.py", "e.py", "sub/c.py"]


def test_core_never_imports_an_app():
    assert (CORE / DYNAMIC_LOADER).is_file()
    assert len(list(CORE.rglob("*.py"))) > 50, "the guard must reach the real core"
    assert core_app_imports(CORE) == []


def test_table_guard_flags_a_made_up_violation(tmp_path):
    core = _tree(
        tmp_path / "core",
        {
            "ok.py": 'q = "SELECT * FROM core_users"\nn = "crm_dealsx"\n',
            "bad.py": 'def f(t):\n    return f"SELECT * FROM crm_deals WHERE id = {t}"\n',
        },
    )
    assert table_mentions(core, {"crm_deals"}) == ["bad.py:2: crm_deals"]


def test_core_sql_never_names_an_app_table(db):
    slugs = [d.name for d in core_db.app_dirs(core_db.APPS_DIR)]
    names = {r["name"] for r in db.rows("SELECT name FROM sqlite_master")}
    app_objects = {n for n in names if any(n.startswith(f"{s}_") for s in slugs)}
    assert app_objects, "the installed apps' migrations must have created objects"
    assert table_mentions(CORE, {"core_users"}), "the guard must reach core's SQL"
    assert table_mentions(CORE, app_objects) == []
