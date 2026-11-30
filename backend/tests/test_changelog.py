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
OLD = "## [0.1.0] - 2026-01-01\n\n### Fixed\n\n- Old fix.\n"


def tree(tmp_path: pathlib.Path, text: str, **files: str) -> pathlib.Path:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text(text)
    for name, body in files.items():
        (tmp_path / "changelog.d" / f"{name}.md").write_text(body)
    return tmp_path


def test_real_changelog_and_pending_files_pass():
    text = (ROOT / "CHANGELOG.md").read_text()
    assert changelog.UNRELEASED in text and "\n## [0.4.1] - " in text  # reached the real file
    assert changelog.check(ROOT) == []


def test_flags_a_line_under_unreleased(tmp_path):
    root = tree(tmp_path, HEAD + "### Fixed\n\n- Added the old way.\n\n" + OLD)
    assert changelog.check(root) == [changelog.UNRELEASED_MSG]


@pytest.mark.parametrize(
    "body",
    [
        "",
        "- no heading\n",
        "### Fixes\n\n- typo\n",
        "### Fixed\n\n",
        "### Fixed\n\n- a\n\n### Fixed\n\n- b\n",
        "### Fixed\n\n- a\n\nA loose paragraph.\n",
        "### Fixed\n\n- a\n- \n- b\n",
    ],
)
def test_flags_a_malformed_pending_file(tmp_path, body):
    root = tree(tmp_path, HEAD + OLD, bad=body)
    assert [p.split(" ")[0] for p in changelog.check(root)] == ["changelog.d/bad.md"]


def test_flags_an_entry_without_the_md_extension(tmp_path):
    root = tree(tmp_path, HEAD + OLD)
    (root / "changelog.d" / "196-fix.m").write_text("### Fixed\n\n- a\n")
    assert changelog.check(root) == ["changelog.d/196-fix.m must end in .md"]


def test_fold_tolerates_stray_whitespace_under_unreleased(tmp_path):
    root = tree(tmp_path, HEAD.replace("]\n\n", "]\n  \n") + OLD, a="### Fixed\n\n- A fix.\n")
    changelog.fold(root, "0.2.0", "2026-02-02")
    assert (
        "## [Unreleased]\n\n## [0.2.0] - 2026-02-02\n\n### Fixed\n\n- A fix.\n\n## [0.1.0]"
        in (root / "CHANGELOG.md").read_text()
    )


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
    assert changelog.check(root) == []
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
