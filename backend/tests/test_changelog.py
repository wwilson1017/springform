"""Changelog entries live one per PR in changelog.d/ (scripts/changelog.py); this guards the format."""

import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("changelog", ROOT / "scripts" / "changelog.py")
assert _spec and _spec.loader
changelog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(changelog)

HEAD = "# Changelog\n\nConventions.\n\n## [Unreleased]\n\n"
UNRELEASED_MSG = (
    "## [Unreleased] in CHANGELOG.md holds entries: put each PR's entry in its own file in changelog.d/ "
    "(see changelog.d/README.md)"
)
OLD = "## [0.1.0] - 2026-01-01\n\n### Fixed\n\n- Old fix.\n"


def problems(root: pathlib.Path) -> list[str]:
    out = []
    if changelog.unreleased_body((root / "CHANGELOG.md").read_text()):
        out.append(UNRELEASED_MSG)
    for f in changelog.pending(root):
        try:
            changelog.parse(f.read_text())
        except ValueError as e:
            out.append(f"changelog.d/{f.name} {e}")
    return out


def tree(tmp_path: pathlib.Path, text: str, **files: str) -> pathlib.Path:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text(text)
    for name, body in files.items():
        (tmp_path / "changelog.d" / f"{name}.md").write_text(body)
    return tmp_path


def test_real_changelog_and_pending_files_pass():
    text = (ROOT / "CHANGELOG.md").read_text()
    assert changelog.UNRELEASED in text and "\n## [0.4.1] - " in text  # reached the real file
    assert problems(ROOT) == []


def test_flags_a_line_under_unreleased(tmp_path):
    root = tree(tmp_path, HEAD + "### Fixed\n\n- Added the old way.\n\n" + OLD)
    assert problems(root) == [UNRELEASED_MSG]


@pytest.mark.parametrize(
    "body",
    ["", "- no heading\n", "### Fixes\n\n- typo\n", "### Fixed\n\n", "### Fixed\n\n- a\n\n### Fixed\n\n- b\n"],
)
def test_flags_a_malformed_pending_file(tmp_path, body):
    root = tree(tmp_path, HEAD + OLD, bad=body)
    assert [p.split(" ")[0] for p in problems(root)] == ["changelog.d/bad.md"]


def test_fold_writes_todays_format_and_rerun_is_a_no_op(tmp_path):
    root = tree(
        tmp_path,
        HEAD + OLD,
        **{
            "README": "Not an entry.\n",
            "12-b": "### Fixed\n\n- Second fix,\n  wrapped.\n",
            "11-a": "### Schema\n\n- Deprecated: core_x.y (since 0.2.0)\n\n### Fixed\n\n- First fix.\n",
            "13-c": "### Added\n\n- A feature.\n",
        },
    )
    assert problems(root) == []
    assert changelog.fold(root, "0.2.0", "2026-02-02") == "folded 3 file(s) into 0.2.0"
    after = (root / "CHANGELOG.md").read_text()
    folded = (
        "## [0.2.0] - 2026-02-02\n\n"
        "### Added\n\n- A feature.\n\n"
        "### Fixed\n\n- First fix.\n- Second fix,\n  wrapped.\n\n"
        "### Schema\n\n- Deprecated: core_x.y (since 0.2.0)\n\n"
    )
    assert after == HEAD + folded + OLD
    assert [p.name for p in (root / "changelog.d").iterdir()] == ["README.md"]
    assert changelog.fold(root, "0.2.0", "2026-02-02") == "0.2.0 already folded; nothing to do"
    assert (root / "CHANGELOG.md").read_text() == after
