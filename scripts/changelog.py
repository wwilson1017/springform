#!/usr/bin/env python3
"""Pending changelog entries: one file per PR in changelog.d/, folded into CHANGELOG.md at release.

A pending file holds exactly what would sit under a version heading, e.g.

    ### Fixed

    - The CRM activity list refuses a page size above 200.

The release PR runs `scripts/changelog.py X.Y.Z [--date YYYY-MM-DD]`: it writes `## [X.Y.Z] - date`
under `## [Unreleased]` with every pending entry, sections in SECTIONS order and files in name order,
and deletes the files. Run again, it changes nothing. backend/tests/test_changelog.py checks the files.
"""

import argparse
import datetime
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SECTIONS = ("Added", "Changed", "Fixed", "Removed", "Schema")
UNRELEASED = "## [Unreleased]\n"


UNRELEASED_MSG = (
    "## [Unreleased] in CHANGELOG.md holds entries: put each PR's entry in its own file in changelog.d/ "
    "(see changelog.d/README.md)"
)


def pending(root: pathlib.Path) -> list[pathlib.Path]:
    """Every file in changelog.d/ but its README, so a misnamed entry is flagged rather than skipped."""
    return sorted(p for p in (root / "changelog.d").iterdir() if p.name != "README.md")


def parse(text: str) -> dict[str, str]:
    """Split a pending file into {section: bullets}; ValueError says what is wrong."""
    parts = re.split(r"^### (.*)\n", text, flags=re.M)
    if parts[0].strip():
        raise ValueError("must start with a '### <Section>' heading")
    out: dict[str, str] = {}
    for name, body in zip(parts[1::2], parts[2::2], strict=True):
        name, body = name.strip(), body.strip()
        if name not in SECTIONS:
            raise ValueError(f"unknown section '{name}'; use one of {', '.join(SECTIONS)}")
        if name in out:
            raise ValueError(f"section '{name}' appears twice")
        # Each line is a "- " entry or its two-space continuation: no blank lines, headings or loose text.
        if not body.startswith("- ") or not all(re.match(r"(- |  )\S", ln) for ln in body.split("\n")):
            raise ValueError(f"section '{name}' needs '- ' entries, wrapped lines indented two spaces")
        out[name] = body
    if not out:
        raise ValueError("is empty")
    return out


def _unreleased(changelog: str) -> tuple[int, int]:
    """Start and end of what sits between `## [Unreleased]` and the next version heading."""
    start = changelog.index(UNRELEASED) + len(UNRELEASED)
    end = changelog.find("\n## [", start)
    return start, (end + 1 if end >= 0 else len(changelog))


def check(root: pathlib.Path) -> list[str]:
    """What CI and the fold refuse: entries under Unreleased, and pending files that do not parse."""
    changelog = (root / "CHANGELOG.md").read_text()
    start, end = _unreleased(changelog)
    out = [UNRELEASED_MSG] if changelog[start:end].strip() else []
    for f in pending(root):
        try:
            if f.suffix != ".md":
                raise ValueError("must end in .md")
            parse(f.read_text())
        except ValueError as e:
            out.append(f"changelog.d/{f.name} {e}")
    return out


def fold(root: pathlib.Path, version: str, date: str) -> str:
    path = root / "CHANGELOG.md"
    changelog = path.read_text()
    files = pending(root)
    if f"\n## [{version}] - " in changelog:
        if files:
            raise SystemExit(f"{version} is already in CHANGELOG.md but changelog.d/ has pending files")
        return f"{version} already folded; nothing to do"
    if not files:
        raise SystemExit("no pending entries in changelog.d/")
    if problems := check(root):
        raise SystemExit("\n".join(problems))
    merged: dict[str, list[str]] = {s: [] for s in SECTIONS}
    for f in files:
        for name, body in parse(f.read_text()).items():
            merged[name].append(body)
    section = f"## [{version}] - {date}\n\n" + "".join(
        f"### {name}\n\n" + "\n".join(bodies) + "\n\n" for name, bodies in merged.items() if bodies
    )
    start, end = _unreleased(changelog)
    path.write_text(changelog[:start] + "\n" + section + changelog[end:])
    for f in files:
        f.unlink()
    return f"folded {len(files)} file(s) into {version}"


def main() -> None:
    ap = argparse.ArgumentParser(description="Fold changelog.d/ into CHANGELOG.md for a release.")
    ap.add_argument("version", help="the release, e.g. 0.5.0")
    ap.add_argument("--date", default=datetime.date.today().isoformat())
    args = ap.parse_args()
    print(fold(ROOT, args.version, args.date))


if __name__ == "__main__":
    sys.exit(main())
