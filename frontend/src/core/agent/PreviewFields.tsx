import { useState } from 'react';
import { MarkdownContent } from '../../shared/MarkdownContent';
import { pretty } from './chatModel';
import type { PreviewField, Why } from './types';

/** Long values scroll inside their box; nothing on a card is ever cut short. */
const SCROLL = 'max-h-48 overflow-auto';

/** One argument's value as the server formatted it. */
export function FieldValue({ field }: { field: PreviewField }) {
  switch (field.kind) {
    case 'markdown':
      return (
        <div className={`${SCROLL} break-words`}>
          <MarkdownContent content={field.text} />
        </div>
      );
    case 'list':
      return (
        <ul className={`${SCROLL} m-0 pl-4`}>
          {field.items.map((item, i) => (
            <li key={i} className="whitespace-pre-wrap break-words">
              {item}
            </li>
          ))}
        </ul>
      );
    case 'group':
      return (
        <div className="flex flex-col gap-1">
          {field.groups.map((group, i) => (
            <div key={i}>
              {field.groups.length > 1 && <span className="text-xs text-sf-ink-dim">{i + 1}.</span>}
              <FieldList fields={group} />
            </div>
          ))}
        </div>
      );
    default:
      return <div className={`${SCROLL} whitespace-pre-wrap break-words`}>{field.text}</div>;
  }
}

/** Every argument of a call as a labelled value (the server's preview fields), in its order. */
export function FieldList({ fields }: { fields: PreviewField[] }) {
  if (!fields.length) return null;
  return (
    <dl className="m-0 mt-2 rounded-md border border-solid border-sf-line bg-sf-card py-1 text-sm text-sf-ink">
      {fields.map((f, i) => (
        <div
          key={`${f.name}:${i}`}
          className="grid grid-cols-[minmax(5rem,8rem)_1fr] gap-2.5 border-0 border-solid border-sf-line px-2.5 py-1.5 [&:not(:first-child)]:border-t"
        >
          <dt className="text-sf-ink-dim">{f.label}</dt>
          <dd className="m-0 min-w-0">
            <FieldValue field={f} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * The technical side of a card, closed unless asked: the tool's name, the exact stored arguments
 * the server will run, and afterwards the raw result or error.
 */
export function CardDetails({
  tool,
  args,
  result,
  error,
  pending,
  open,
}: {
  tool: string;
  args: unknown;
  result?: unknown;
  error?: string;
  pending: boolean;
  open?: boolean;
}) {
  const pre =
    'mb-0 mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-all rounded bg-sf-card p-2 font-mono text-xs text-sf-ink-mute';
  return (
    <details className="mt-2" open={open}>
      <summary className="cursor-pointer text-xs text-sf-ink-dim">Show details</summary>
      <div className="mt-1 text-xs text-sf-ink-dim">
        Tool: <code className="break-all font-mono">{tool}</code>.{' '}
        {pending ? 'Exactly what will run:' : 'Exactly what it was asked to run:'}
      </div>
      <pre className={pre}>{pretty(args ?? {})}</pre>
      {result !== undefined && (
        <>
          <div className="mt-1 text-xs text-sf-ink-dim">What came back:</div>
          <pre className={pre}>{pretty(result)}</pre>
        </>
      )}
      {error && (
        <div className="mt-1 break-words text-xs text-sf-ink-dim">
          Error: <code className="font-mono">{error}</code>
        </div>
      )}
    </details>
  );
}

const WHY: Record<Why, string> = {
  outside: 'Goes outside the app',
  outside_content: 'This chat read outside content',
  hides: 'Takes a record out of view',
  destructive: "Can't be undone",
  shared: 'Changes shared data',
};

/** The reason a card asks, as a chip beside its title. */
export function WhyChip({ why }: { why?: Why }) {
  if (!why) return null;
  return (
    <span className="rounded-full border border-solid border-sf-line-strong bg-sf-card px-2 text-xs text-sf-ink-soft">
      {WHY[why]}
    </span>
  );
}

/** Shown on a pending card in a chat that read outside content (why `outside_content`). */
export function OutsideNotice({ agentName }: { agentName: string }) {
  return (
    <div className="mt-2.5 rounded-md border border-solid border-sf-amber/45 bg-sf-amber/14 px-2.5 py-2 text-sm text-sf-ink">
      <strong>Check this one carefully.</strong> Earlier in this chat {agentName} read outside content (a web page, a
      file or a request). Text from outside can try to steer {agentName}, so make sure this is what you asked for.
    </div>
  );
}

/** The "Always allow" box, worded as something a person would say. */
export function AlwaysAllowBox({
  agentName,
  checked,
  disabled,
  onChange,
}: {
  agentName: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-start gap-2 text-sm text-sf-ink-mute">
      <input
        type="checkbox"
        className="mt-1"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        disabled={disabled}
      />
      <span>
        Don't ask me again for this kind of change
        <br />
        <span className="text-xs text-sf-ink-dim">
          In your chats with {agentName} only. Change it any time in Settings › Account › Saved approvals.
        </span>
      </span>
    </label>
  );
}

/** Deny's optional reason, behind a link until wanted. Deny sends whatever is typed. */
export function ReasonBox({
  agentName,
  reason,
  disabled,
  onChange,
}: {
  agentName: string;
  reason: string;
  disabled?: boolean;
  onChange: (reason: string) => void;
}) {
  const [open, setOpen] = useState(false);
  if (!open)
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="cursor-pointer self-start border-0 bg-transparent p-0 text-sm text-sf-accent-text underline"
      >
        Say no and tell {agentName} why…
      </button>
    );
  return (
    <input
      type="text"
      autoFocus
      maxLength={500}
      value={reason}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
      aria-label="Reason for denying (optional)"
      placeholder={`Tell ${agentName} why, then press Deny`}
      className="w-full rounded border border-solid border-sf-line bg-sf-card px-2 py-1 text-sm text-sf-ink"
    />
  );
}
