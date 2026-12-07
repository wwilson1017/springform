import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { ChangeListView } from './ChangeListView';
import type { ToolPart } from './chatModel';
import { nothingNew, outcomeText, type ConfirmState, type DecideOptions, type Decision } from './confirmState';
import { AlwaysAllowBox, CardDetails, FieldList, FieldValue, OutsideNotice, ReasonBox, WhyChip } from './PreviewFields';
import type { PreviewField } from './types';
import { useAgentName } from './useAgentName';

const TONE: Record<string, string> = {
  pending: 'border-sf-amber/40 bg-sf-amber/8',
  done: 'border-sf-green/40 bg-sf-green/8',
  error: 'border-sf-red/40 bg-sf-red/8',
  uncertain: 'border-sf-amber/40 bg-sf-amber/8',
  stale: 'border-sf-amber/40 bg-sf-amber/8',
  denied: 'border-sf-line-strong bg-sf-raised',
  already_resolved: 'border-sf-line-strong bg-sf-raised',
};

const OUTCOME_TEXT_COLOR: Record<string, string> = {
  done: 'text-sf-green-text',
  error: 'text-sf-red-text',
  uncertain: 'text-sf-amber-text',
  stale: 'text-sf-amber-text',
  denied: 'text-sf-ink-soft',
  already_resolved: 'text-sf-ink-soft',
};

const TITLE: Record<string, string> = {
  done: 'Done',
  error: "That didn't work",
  uncertain: 'Not sure it happened',
  stale: 'Nothing ran',
  denied: 'You said no',
  already_resolved: 'Already handled',
};

/**
 * The approval card for a call the agent proposed (`confirm` event, or a pending run in a saved
 * thread). It shows what the server built (agent.md §6, card previews): a plain sentence, every
 * argument as a labelled value and, for a change list, "was → will be". The tool name and exact
 * arguments sit under a closed "Show details"; without a preview the raw arguments show instead.
 * Approve and Deny go to POST /api/agent/confirm, and the server's answer is what the card shows.
 * Deny may carry a reason the model is told; Approve may save an "Always allow" rule when the
 * server offered one (`canAlwaysAllow`).
 */
export function ToolConfirmCard({
  part,
  disabled,
  onDecide,
}: {
  part: ToolPart & { confirm: ConfirmState };
  disabled?: boolean;
  onDecide: (decision: Decision, opts?: DecideOptions) => void;
}) {
  const agentName = useAgentName();
  const [reason, setReason] = useState('');
  const [alwaysAllow, setAlwaysAllow] = useState(false);
  const [listed, setListed] = useState(false); // a change list's rows loaded: Approve waits for them
  const onReady = useCallback(() => setListed(true), []);
  const state = part.confirm;
  const key = state.phase === 'resolved' ? state.outcome : 'pending';
  const changeList = part.changeList && part.runId != null;
  const { preview } = part;
  const headline = preview?.headline || part.summary;
  const details = (
    <CardDetails
      tool={part.tool}
      args={part.args}
      result={state.phase === 'resolved' ? state.result : undefined}
      error={state.phase === 'resolved' ? state.error : undefined}
      pending={state.phase !== 'resolved'}
      open={!preview}
    />
  );
  return (
    <div className={`rounded-md border border-solid p-3 ${TONE[key]}`} data-testid="tool-confirm-card">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span
          className={`text-xs font-semibold uppercase tracking-wider ${state.phase === 'resolved' ? OUTCOME_TEXT_COLOR[key] : 'text-sf-amber-text'}`}
        >
          {state.phase === 'resolved' ? TITLE[key] : `${agentName} needs your OK`}
        </span>
        {state.phase !== 'resolved' && <WhyChip why={part.why} />}
      </div>
      {headline && <p className="mb-0 mt-1.5 text-base font-semibold leading-snug text-sf-ink">{headline}</p>}
      {preview ? (
        part.tool === 'core_request_file' ? (
          <RequestFileBody fields={preview.fields} agentName={agentName} />
        ) : (
          <FieldList fields={preview.fields} />
        )
      ) : (
        details
      )}
      {changeList && <ChangeListView key={key} runId={part.runId!} onReady={onReady} />}
      {state.phase !== 'resolved' && part.why === 'outside_content' && <OutsideNotice agentName={agentName} />}

      {state.phase !== 'resolved' && (
        <>
          {state.phase === 'pending' && state.failure && (
            <p role="alert" className="mb-0 mt-2 text-sm text-sf-red-text">
              {state.failure}
            </p>
          )}
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              disabled={disabled || state.phase === 'sending' || (changeList && !listed)}
              onClick={() => onDecide('approve', { alwaysAllow })}
              className="cursor-pointer rounded border-0 bg-sf-accent px-3.5 py-1.5 text-sm font-medium text-sf-accent-ink disabled:cursor-default disabled:opacity-60"
            >
              {state.phase === 'sending' && state.decision === 'approve' ? 'Approving…' : 'Approve'}
            </button>
            <button
              type="button"
              disabled={disabled || state.phase === 'sending'}
              onClick={() => onDecide('deny', { reason })}
              className="cursor-pointer rounded border border-solid border-sf-line-strong bg-transparent px-3.5 py-1.5 text-sm text-sf-ink-mute disabled:cursor-default disabled:opacity-60"
            >
              {state.phase === 'sending' && state.decision === 'deny' ? 'Denying…' : 'Deny'}
            </button>
          </div>
          <div className="mt-2 flex flex-col gap-2">
            <ReasonBox
              agentName={agentName}
              reason={reason}
              onChange={setReason}
              disabled={disabled || state.phase === 'sending'}
            />
            {part.canAlwaysAllow && (
              <AlwaysAllowBox
                agentName={agentName}
                checked={alwaysAllow}
                onChange={setAlwaysAllow}
                disabled={disabled || state.phase === 'sending'}
              />
            )}
          </div>
        </>
      )}

      {state.phase === 'resolved' && (
        <p className={`mb-0 mt-2 text-sm ${OUTCOME_TEXT_COLOR[key]}`}>
          {outcomeText(state, {
            agentName,
            reason: reason.trim(),
            outside: part.why === 'outside' || part.why === 'outside_content', // a tainted read saves nothing
          })}
          {state.outcome === 'done' && state.record && (
            <>
              {' '}
              <Link to={state.record.url} className="text-sf-accent-text underline">
                {nothingNew(state) != null ? 'Open the existing record: ' : 'Open '}
                {state.record.title}
              </Link>
            </>
          )}
        </p>
      )}
      {preview && details}
    </div>
  );
}

/** The named field when its value has one of the expected kinds (a model can send any JSON). */
const field = (fields: PreviewField[], name: string, kinds: PreviewField['kind'][] = ['text']) =>
  fields.find((f) => f.name === name && kinds.includes(f.kind));

/**
 * `core_request_file` drawn as the GitHub issue it becomes. Fields it does not place itself
 * (anything beyond title, kind, app, description and open questions, or one of those with an
 * unexpected shape) still show in a field list.
 */
function RequestFileBody({ fields, agentName }: { fields: PreviewField[]; agentName: string }) {
  const title = field(fields, 'title');
  const description = field(fields, 'description', ['text', 'markdown']);
  const questions = field(fields, 'open_questions', ['list']);
  const badges = ['kind', 'app'].flatMap((n) => field(fields, n) ?? []);
  const placed = new Set([title, description, ...badges, questions]);
  const rest = fields.filter((f) => !placed.has(f));
  return (
    <>
      <div className="mt-2.5 overflow-hidden rounded-md border border-solid border-sf-line bg-sf-card text-sm text-sf-ink">
        <div className="border-0 border-b border-solid border-sf-line px-3 py-2.5">
          {title && <p className="m-0 whitespace-pre-wrap break-words text-base font-semibold">{title.text}</p>}
          <div className="mt-1 flex flex-wrap gap-1">
            {badges.map((b) => (
              <span
                key={b.name}
                className="rounded-full border border-solid border-sf-line-strong px-2 text-xs text-sf-ink-soft"
              >
                {b.label}: {b.text}
              </span>
            ))}
          </div>
        </div>
        {description && (
          <div className="max-h-72 overflow-auto whitespace-pre-wrap break-words px-3 py-2">{description.text}</div>
        )}
        {questions && (
          <div className="px-3 pb-2">
            <p className="m-0 font-semibold">Still to decide</p>
            <FieldValue field={questions} />
          </div>
        )}
        <div className="border-0 border-t border-solid border-sf-line bg-sf-raised px-3 py-2 text-xs text-sf-ink-dim">
          Added for you when it's sent: your name (your sign-in email if you have no name set), “via {agentName}” and
          the app version. It goes on GitHub and can't be unsent from here.
        </div>
      </div>
      <FieldList fields={rest} />
    </>
  );
}
