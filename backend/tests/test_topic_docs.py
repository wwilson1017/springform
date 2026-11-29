"""Topic docs stay small: every `docs/agents/*.md` is at most CEILING_BYTES.

A topic doc keeps decisions, reasons, rules and a short map of which file owns what (AGENTS.md,
"Topic docs"); how a mechanism works goes in its module's docstring. A doc that outgrows the
ceiling is restating code: move that text into the module it describes. Raise the ceiling only
on purpose, in the PR that needs it.
"""

from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs" / "agents"
CEILING_BYTES = 72_000  # just above the largest doc (agent.md) when the rule was narrowed


def oversized(docs: list[Path], ceiling: int = CEILING_BYTES) -> list[str]:
    return [f"{p.name}: {p.stat().st_size:,} bytes" for p in docs if p.stat().st_size > ceiling]


def test_every_topic_doc_stays_under_the_ceiling():
    docs = sorted(DOCS.glob("*.md"))
    assert "agent.md" in {p.name for p in docs}, f"no topic docs found under {DOCS}"
    assert oversized(docs) == [], (
        f"topic docs over {CEILING_BYTES:,} bytes; move mechanism detail into module docstrings"
    )


def test_the_guard_flags_an_oversized_doc_and_passes_a_small_one(tmp_path):
    big, small = tmp_path / "big.md", tmp_path / "small.md"
    big.write_text("x" * 101)
    small.write_text("x" * 100)
    assert oversized([big, small], ceiling=100) == ["big.md: 101 bytes"]
