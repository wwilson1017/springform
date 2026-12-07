import { useCallback, useState } from 'react';
import { ChangeListView } from './ChangeListView';
import type { CardPart } from './chatModel';
import { outcomeText, type DecideOptions, type Decision } from './confirmState';
import { AlwaysAllowBox, FieldList, OutsideNotice, ReasonBox, WhyChip } from './PreviewFields';
import { useAgentName } from './useAgentName';

/**
 * One Approve card for several same-shape calls of one step (the server's `batch` key): one line
 * per member with its sentence, its labelled values, its change list when it has one and its own
 * outcome, with Approve all and Deny all. Every member's raw arguments are in a table under
 * "Show details". Each pending member is still confirmed on its own, in order (POST
 * /api/agent/confirm per run), so a stale or failed one does not stop the rest.
 */
export function BatchConfirmCard({
  members,
  disabled,
  onDecide,
}: {
  members: CardPart[];
  disabled?: boolean;
  onDecide: (toolUseId: string, decision: Decision, opts?: DecideOptions) => Promise<void> | void;
}) {
  const agentName = useAgentName();
  const [reason, setReason] = useState('');
  const [alwaysAllow, setAlwaysAllow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [listed, setListed] = useState<ReadonlySet<number>>(new Set()); // runs whose change list loaded
  const onReady = useCallback((runId: number) => setListed((s) => (s.has(runId) ? s : new Set(s).add(runId))), []);
  const names = [...new Set(members.flatMap((m) => Object.keys(m.args ?? {})))].sort();
  const pending = members.filter((m) => m.confirm.phase === 'pending');
  const first = members[0];
  const sameWhy = members.every((m) => m.why === first.why);
  const waiting = pending.some((m) => m.changeList && m.runId != null && !listed.has(m.runId));

  async function decideAll(decision: Decision) {
    setBusy(true);
    try {
      for (const m of pending)
        await onDecide(m.toolUseId, decision, decision === 'deny' ? { reason } : { alwaysAllow });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="rounded-md border border-solid border-sf-amber/40 bg-sf-amber/8 p-3"
      data-testid="batch-confirm-card"
    >
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="text-xs font-semibold uppercase tracking-wider text-sf-amber-text">
          {pending.length ? `${agentName} needs your OK` : 'Decided'} · {members.length} changes
        </span>
        {pending.length > 0 && sameWhy && <WhyChip why={first.why} />}
      </div>
      <ul className="m-0 mt-2 flex list-none flex-col gap-2 p-0">
        {members.map((m) => (
          <li
            key={m.toolUseId}
            className="border-0 border-t border-solid border-sf-line pt-2 first:border-t-0 first:pt-0"
          >
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="text-sm font-semibold text-sf-ink">{m.preview?.headline || m.summary || m.tool}</span>
              {!sameWhy && m.confirm.phase !== 'resolved' && <WhyChip why={m.why} />}
            </div>
            {m.preview && <FieldList fields={m.preview.fields} />}
            {m.changeList && m.runId != null && (
              <ChangeListView
                key={m.confirm.phase === 'resolved' ? m.confirm.outcome : 'pending'}
                runId={m.runId}
                onReady={() => onReady(m.runId!)}
              />
            )}
            <p className="mb-0 mt-1 text-sm text-sf-ink-mute">
              {m.confirm.phase === 'resolved'
                ? outcomeText(m.confirm, { agentName, reason: reason.trim(), outside: m.why === 'outside' })
                : m.confirm.phase === 'sending'
                  ? 'Sending…'
                  : (m.confirm.failure ?? 'Waiting')}
            </p>
          </li>
        ))}
      </ul>
      {pending.length > 0 && members.some((m) => m.why === 'outside_content') && (
        <OutsideNotice agentName={agentName} />
      )}
      {pending.length > 0 && (
        <>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              disabled={disabled || busy || waiting}
              onClick={() => void decideAll('approve')}
              className="cursor-pointer rounded border-0 bg-sf-accent px-3.5 py-1.5 text-sm font-medium text-sf-accent-ink disabled:cursor-default disabled:opacity-60"
            >
              Approve all {pending.length}
            </button>
            <button
              type="button"
              disabled={disabled || busy}
              onClick={() => void decideAll('deny')}
              className="cursor-pointer rounded border border-solid border-sf-line-strong bg-transparent px-3.5 py-1.5 text-sm text-sf-ink-mute disabled:cursor-default disabled:opacity-60"
            >
              Deny all
            </button>
          </div>
          <div className="mt-2 flex flex-col gap-2">
            <ReasonBox agentName={agentName} reason={reason} onChange={setReason} disabled={disabled || busy} />
            {members.every((m) => m.canAlwaysAllow) && (
              <AlwaysAllowBox
                agentName={agentName}
                checked={alwaysAllow}
                onChange={setAlwaysAllow}
                disabled={disabled || busy}
              />
            )}
          </div>
        </>
      )}
      <details className="mt-2" open={members.some((m) => !m.preview)}>
        <summary className="cursor-pointer text-xs text-sf-ink-dim">Show details</summary>
        <div className="mt-1 text-xs text-sf-ink-dim">
          Tool: <code className="break-all font-mono">{first.tool}</code>. Exactly what each one runs with:
        </div>
        <div className="mt-1 max-h-72 overflow-auto rounded bg-sf-card">
          <table className="w-full border-collapse font-mono text-xs text-sf-ink-mute">
            <thead>
              <tr>
                {names.map((n) => (
                  <th key={n} className="px-2 py-1 text-left font-medium text-sf-ink-soft">
                    {n}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {members.map((m) => (
                <tr key={m.toolUseId} className="border-0 border-t border-solid border-sf-line">
                  {names.map((n) => (
                    <td key={n} className="break-all px-2 py-1 align-top">
                      {/* JSON, so "1" and 1 read differently; never truncated */}
                      {JSON.stringify((m.args ?? {})[n])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}
