"""Run one tool call as a user and record it in `core_agent_tool_runs`: the one execution path for
the chat loop's ungated calls, the approval step (`engine.confirm`) and inbound MCP.

- A local write (`handler_in`) runs in ONE transaction: start the run, authorize every
  `targets(args)` record for write, run `handler_in`, resolve the run `done`. A failure rolls all
  of it back and records `error`.
- Everything else (`handler`: reads, external effects) is started (`executing`, targets
  authorized) in one transaction, run outside any transaction with a timeout, and resolved in
  another. An external effect that fails is `uncertain`, since it may have happened; a crash
  leaves `executing`, which startup turns into `interrupted`.

Given `run_id` (an approved pending run), the run is claimed (pending -> executing) instead of
inserted, and one somebody else claimed first comes back `already_resolved` without running.

A change-list tool (`spec.change_list`) run from chat also records the change-log rows its handler
wrote (`change_lists.record_applied_in`); `dry_run` reads them without keeping the write.

A `done` run also stores `records`, what its result names (the tool's `reads`), which
`history.recheck` checks against the user's current read access whenever the result is shown again.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import json
import logging

from backend.core import db, entities
from backend.core.agent import change_lists, deferred, delimiters, history, registry
from backend.core.agent.spec import ToolSpec, calling_conversation, tool_def_sha256
from backend.core.auth.deps import User
from backend.core.errors import AppError

TOOL_TIMEOUT = 30  # seconds for a handler that runs outside a transaction
logger = logging.getLogger(__name__)


def error_text(e: Exception) -> str:
    if isinstance(e, AppError):
        return e.detail
    if isinstance(e, concurrent.futures.TimeoutError):
        return f"Timed out after {TOOL_TIMEOUT}s."
    return f"{type(e).__name__}: {e}"[:500]


def dump(spec: ToolSpec, result) -> tuple[str, bool]:
    """(stored result JSON, tainted). An untrusted result is stored fenced, as a JSON string."""
    text = json.dumps(result, default=str)
    if spec.untrusted_source:
        return json.dumps(delimiters.wrap_untrusted_external(spec.name, text)), True
    return text, False


def records(spec: ToolSpec, args: dict, result) -> str:
    """The JSON of the records `result` names, and history.UNKNOWN (always withheld) when `reads`
    fails, so a provenance bug neither rolls back a write nor skips the recheck. Without `reads`, a
    core tool (each one classified by the registry guard test) or a remote one (external text) names
    none, and an app's is unknown: a fork's tool written before `reads` existed fails closed."""
    if spec.reads is None:
        return "[]" if spec.app == "core" or spec.remote else history.UNKNOWN
    try:
        return json.dumps(sorted({(str(t), int(i)) for t, i in spec.reads(args, result)}))
    except Exception:
        logger.exception("%s: reads failed; its result will be withheld on replay", spec.name)
        return history.UNKNOWN


# Before #181 these tools and pages of their results named no protected context files.
# simplification: revisit their '[]' rows each start; upgrade: a one-time marker.
REREAD = ("core_memory_search", "core_context_file_read", "core_read_result")


def backfill_records() -> int:
    """Give every done chat run stored before `records` existed a deliberate state (startup): what
    the live tool's `reads` names, else history.UNKNOWN, so no older result escapes the recheck.
    Also recheck the '[]' runs of REREAD. Pages (core_read_result) copy their source's records, so
    they go last and are repeated until nothing changes: a page of a page, or one whose source has a
    higher id, still ends with its source's records. Rows load one at a time (bodies can be large).
    Write only changed rows and return how many changed."""
    live = registry.current()
    changed: set[int] = set()
    with db.transaction() as conn:

        def fill(run_id: int) -> bool:
            row = conn.execute(
                "SELECT id, tool, args, result, records FROM core_agent_tool_runs WHERE id = ?", (run_id,)
            ).fetchone()
            spec = live.get(row["tool"])
            try:
                result = json.loads(row["result"] or "null")
                if spec is not None:
                    named = records(spec, json.loads(row["args"] or "{}"), result)
                elif row["tool"] in REREAD:
                    named = history.UNKNOWN  # even a fenced page needs its source's records
                elif row["tool"] == deferred.FIND_TOOLS:
                    named = "[]"  # loads tool definitions, names no record (not a registry spec)
                elif isinstance(result, str) and result.startswith(delimiters.UNTRUSTED_EXTERNAL_MARKER):
                    named = "[]"  # a remote tool (registered later, by its server's refresh): external text only
                else:
                    named = history.UNKNOWN  # its tool is gone, so what it named is unknown
            except ValueError:
                named = history.UNKNOWN
            if named == row["records"]:
                return False
            conn.execute("UPDATE core_agent_tool_runs SET records = ? WHERE id = ?", (named, run_id))
            changed.add(run_id)
            return True

        rows = conn.execute(
            """SELECT id, tool FROM core_agent_tool_runs
                WHERE status = 'done' AND conversation_id IS NOT NULL
                  AND (records IS NULL OR (records = '[]' AND tool IN (?, ?, ?))) ORDER BY id""",
            REREAD,
        ).fetchall()
        pages = [r["id"] for r in rows if r["tool"] == "core_read_result"]
        for r in rows:
            if r["tool"] != "core_read_result":
                fill(r["id"])
        for _ in pages:  # each pass settles at least one more link of a page chain
            if not [run_id for run_id in pages if fill(run_id)]:
                break
    return len(changed)


def _authorize_targets_in(conn: db.Conn, spec: ToolSpec, user: User, args: dict) -> None:
    for entity_type, entity_id in spec.targets(args) if spec.targets else []:
        entities.authorize(user, conn, entity_type, int(entity_id), "write")


def _call_with_timeout(spec: ToolSpec, user: User, args: dict):
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        # the handler sees the caller's context variables (calling_client, calling_conversation)
        ctx = contextvars.copy_context()
        return pool.submit(ctx.run, db.must(spec.handler), user, args).result(timeout=TOOL_TIMEOUT)
    finally:
        pool.shutdown(wait=False)  # a timed-out handler keeps its thread; its result is dropped


def _outcome(
    run_id: int, status: str, result=None, stored: str | None = None, error: str | None = None, tainted: bool = False
) -> dict:
    return {
        "id": run_id,
        "status": status,
        "result": {"error": error} if error else result,
        "stored": stored,
        "error": error,
        "tainted": tainted,
    }


def run_tool(user: User, spec: ToolSpec, args: dict, *, source: str, run_id: int | None = None, **record) -> dict:
    """Run `spec` with `args` as `user`. `record` carries the chat columns (conversation_id,
    message_id, tool_use_id) or the MCP `client` of a new run. Sync (call through asyncio.to_thread from async code).
    Returns {id, status, result, stored, error, tainted}; status is done, error, uncertain, or
    already_resolved (only with run_id)."""

    def start_in(conn: db.Conn) -> int | None:
        if run_id is not None:
            return run_id if history.claim_in(conn, run_id) else None
        return history.insert_tool_run_in(
            conn,
            **record,
            tool=spec.name,
            args=args,
            user_id=user.id,
            source=source,
            tool_def_sha256=tool_def_sha256(spec),
            status="executing",
        )

    def refused(e: Exception) -> dict:  # nothing ran, or it rolled back
        error = error_text(e)
        if run_id is None:
            rid = history.insert_tool_run(
                **record,
                tool=spec.name,
                args=args,
                user_id=user.id,
                source=source,
                tool_def_sha256=tool_def_sha256(spec),
                status="error",
                error=error,
            )
            return _outcome(rid, "error", error=error)
        if history.resolve(run_id, "error", error=error, resolved_by=user.id):
            return _outcome(run_id, "error", error=error)
        return _outcome(run_id, "already_resolved")

    try:
        with db.transaction() as conn:
            rid = start_in(conn)
            if rid is not None:
                _authorize_targets_in(conn, spec, user, args)
                if spec.handler_in is not None:
                    mark = change_lists.mark_in(conn) if spec.change_list and source == "chat" else None
                    result = spec.handler_in(conn, user, args)
                    if mark is not None:  # a Conflict here rolls the run back like a handler error
                        change_lists.record_applied_in(conn, rid, user.id, mark, result)
                    stored, tainted = dump(spec, result)
                    history.resolve_in(
                        conn,
                        rid,
                        "done",
                        result=stored,
                        resolved_by=user.id,
                        expect="executing",
                        records=records(spec, args, result),
                    )
                    return _outcome(rid, "done", result, stored, tainted=tainted)
    except Exception as e:
        return refused(e)
    if rid is None:  # start_in found run_id already claimed
        return _outcome(db.must(run_id), "already_resolved")

    conversation = calling_conversation.set(record.get("conversation_id"))
    try:
        result = _call_with_timeout(spec, user, args)
        stored, tainted = dump(spec, result)
    except Exception as e:
        status = "uncertain" if spec.external_effect else "error"
        history.resolve(rid, status, error=error_text(e), resolved_by=user.id, expect="executing")
        # an untrusted source's error may carry its text too, so it taints like a result
        return _outcome(rid, status, error=error_text(e), tainted=spec.untrusted_source)
    finally:
        calling_conversation.reset(conversation)
    history.resolve(
        rid, "done", result=stored, resolved_by=user.id, expect="executing", records=records(spec, args, result)
    )
    return _outcome(rid, "done", result, stored, tainted=tainted)


class _DryRun(Exception):
    pass


def dry_run(user: User, spec: ToolSpec, args: dict) -> tuple[list[dict], list[str], int]:
    """What a change-list call would change, without keeping it: authorize the targets, run
    `handler_in` for real, read the change-log rows it wrote, roll the transaction back.
    (rows, the result's notes, the change-log mark it started from); raises what the run would."""
    # simplification: staging holds the write lock for one extra run of the handler; upgrade: a
    # read-only preview seam per tool if a bulk tool is ever slow.
    out: tuple[list[dict], list[str], int] = ([], [], 0)
    try:
        with db.transaction() as conn:
            mark = change_lists.mark_in(conn)
            _authorize_targets_in(conn, spec, user, args)
            result = db.must(spec.handler_in)(conn, user, args)
            out = (change_lists.rows_since_in(conn, mark), change_lists.notes_of(result), mark)
            raise _DryRun
    except _DryRun:
        pass
    return out
