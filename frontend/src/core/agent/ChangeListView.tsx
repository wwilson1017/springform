import { useEffect, useState } from 'react';
import { ApiError, postJson } from '../api/client';
import { useJson } from '../api/useJson';
import type { ChangeList } from './types';

const SHOWN = 20;

type Row = ChangeList['rows'][number];

/** Consecutive rows of one record together (the server lists a record's rows side by side). */
function byRecord(rows: Row[]): Row[][] {
  const out: Row[][] = [];
  for (const r of rows) {
    const last = out[out.length - 1];
    if (last && last[0].entity_type === r.entity_type && last[0].entity_id === r.entity_id) last.push(r);
    else out.push([r]);
  }
  return out;
}

/**
 * The changes of one run as the server read them (GET /api/agent/change-lists/{runId}): each
 * field's label with its old value struck through and the new one in bold (texts the server
 * formatted), under the record's title when several records change, what the tool said beyond
 * them, and, once applied, an Undo that
 * puts back every record nobody edited since. The parent remounts it (a `key`) when the run's
 * status changes, so a staged list reads again once applied. `onReady` fires when the list loaded.
 */
export function ChangeListView({ runId, onReady }: { runId: number; onReady?: () => void }) {
  const { data, error, setData } = useJson<ChangeList>(`/api/agent/change-lists/${runId}`);
  const [all, setAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    if (data) onReady?.();
  }, [data, onReady]);

  if (error) return <p className="mb-0 mt-2 text-sm text-sf-red-text">Could not load the changes.</p>;
  if (!data) return <p className="mb-0 mt-2 text-sm text-sf-ink-dim">Loading the changes…</p>;

  async function undo() {
    setBusy(true);
    setFailure(null);
    try {
      setData(await postJson<ChangeList>(`/api/agent/change-lists/${runId}/undo`));
    } catch (e) {
      setFailure(e instanceof ApiError ? `Undo failed: ${e.detail.replace(/_/g, ' ')}` : 'Undo failed; try again.');
    } finally {
      setBusy(false);
    }
  }

  const records = new Set(data.rows.map((r) => `${r.entity_type}:${r.entity_id}`)).size;
  const rows = all ? data.rows : data.rows.slice(0, SHOWN);
  return (
    <div className="mt-2 text-sm" data-testid="change-list">
      <p className="m-0 text-sf-ink">
        {data.rows.length} {data.rows.length === 1 ? 'change' : 'changes'} on {records}{' '}
        {records === 1 ? 'record' : 'records'}
        {data.hidden > 0 && `, and ${data.hidden} on records you can no longer see`}
      </p>
      {data.notes.length > 0 && (
        <ul className="mb-0 mt-1 pl-4 text-sf-amber-text">
          {data.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
      <div className="mt-1 max-h-72 overflow-auto rounded-md border border-solid border-sf-line bg-sf-card px-2.5 py-1.5">
        {byRecord(rows).map((group, g) => (
          <div key={g} className={g ? 'mt-2' : undefined}>
            {records > 1 && <p className="m-0 font-semibold text-sf-ink">{group[0].title}</p>}
            <ul className="m-0 list-none p-0">
              {group.map((r, i) => (
                <li key={i} className="whitespace-pre-wrap break-words py-0.5 text-sf-ink">
                  <span className="text-sf-ink-dim">{r.label}:</span> <s className="text-sf-ink-dim">{r.old_text}</s> →{' '}
                  <strong>{r.new_text}</strong>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      {!all && data.rows.length > SHOWN && (
        <button
          type="button"
          onClick={() => setAll(true)}
          className="mt-1 cursor-pointer border-0 bg-transparent p-0 text-xs text-sf-accent"
        >
          Show all {data.rows.length}
        </button>
      )}
      {data.status === 'applied' && (
        <div className="mt-2 flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void undo()}
            className="cursor-pointer rounded border border-solid border-sf-line-strong bg-transparent px-3 py-1 text-sm text-sf-ink-mute disabled:cursor-default disabled:opacity-60"
          >
            {busy ? 'Undoing…' : 'Undo'}
          </button>
          {failure && (
            <span role="alert" className="text-sf-red-text">
              {failure}
            </span>
          )}
        </div>
      )}
      {data.status === 'undone' && (
        <div className="mt-2">
          <p className="m-0 text-sf-ink">Undone: {data.reverted} put back.</p>
          {data.skipped.length > 0 && (
            <ul className="mb-0 mt-1 pl-4 text-sf-ink-mute">
              {data.skipped.map((s) => (
                <li key={`${s.entity_type}:${s.entity_id}`}>
                  {s.title}: left as it is ({s.reason})
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
