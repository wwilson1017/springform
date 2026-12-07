/**
 * The approval card's state machine. The server is the authority (POST /api/agent/confirm is
 * idempotent and says what really happened), so the card only ever moves:
 *
 *   pending --decide--> sending --response--> resolved
 *                          \-----failed-----> pending (with the failure, so it can be retried)
 *
 * A second click while sending is ignored, and nothing leaves `resolved`.
 */

import type { ConfirmOutcome, ConfirmResponse, ToolStatus } from './types';

export type Decision = 'approve' | 'deny';

/** Sent with a decision: a deny's reason (told to the model), an approve's "Always allow". */
export interface DecideOptions {
  reason?: string;
  alwaysAllow?: boolean;
}

export type ConfirmState =
  | { phase: 'pending'; failure?: string }
  | { phase: 'sending'; decision: Decision }
  | {
      phase: 'resolved';
      decision: Decision;
      outcome: ConfirmOutcome;
      result?: unknown;
      error?: string;
      current?: ToolStatus;
      /** Present when the approve asked for Always allow: whether the rule was saved. */
      ruleSaved?: boolean;
      /** With `done`: the record the call saved, when the user can open it. */
      record?: ConfirmResponse['record'];
    };

export type ConfirmEvent =
  | { type: 'decide'; decision: Decision }
  | { type: 'response'; body: ConfirmResponse }
  | { type: 'failed'; message: string };

const OUTCOMES: ConfirmOutcome[] = ['done', 'error', 'uncertain', 'stale', 'denied', 'already_resolved'];

export function confirmReducer(state: ConfirmState, event: ConfirmEvent): ConfirmState {
  switch (event.type) {
    case 'decide':
      return state.phase === 'pending' ? { phase: 'sending', decision: event.decision } : state;
    case 'failed':
      return state.phase === 'sending' ? { phase: 'pending', failure: event.message } : state;
    case 'response': {
      if (state.phase !== 'sending') return state;
      const { status, result, error, current, rule_saved, record } = event.body;
      // An answer this client does not know is shown as an error, never as success.
      const outcome = OUTCOMES.includes(status) ? status : 'error';
      return {
        phase: 'resolved',
        decision: state.decision,
        outcome,
        result,
        error: error ?? undefined,
        current: current ?? undefined,
        ...(rule_saved != null ? { ruleSaved: rule_saved } : {}),
        ...(record ? { record } : {}),
      };
    }
  }
}

/** The tool run's status once the card resolved, for the tool bubble beside it. */
export function runStatusOf(state: ConfirmState): ToolStatus {
  if (state.phase !== 'resolved') return 'pending';
  if (state.outcome === 'already_resolved') return state.current ?? 'done';
  return state.outcome;
}

/**
 * Resume the turn (POST /chat with only the conversation id) once every card of a message has
 * resolved, so the model hears every outcome at once, and only if this client resolved at
 * least one: `already_resolved` everywhere means another tab decided and resumed it.
 */
export function shouldResume(cards: ConfirmState[]): boolean {
  return (
    cards.length > 0 &&
    cards.every((c) => c.phase === 'resolved') &&
    cards.some((c) => c.phase === 'resolved' && c.outcome !== 'already_resolved')
  );
}

/** What the card knows beyond the state: the agent's name, the reason the user typed, and
 * whether the call acts outside the app (then "Done.", not "Saved."). */
export interface OutcomeContext {
  agentName: string;
  reason?: string;
  outside?: boolean;
}

/** A done result that saved nothing new (`created: false` with a `reason`, as a contact create that
 * found the record already there returns): that reason. */
export function nothingNew(state: ConfirmState): string | undefined {
  const r = state.phase === 'resolved' && state.outcome === 'done' ? state.result : undefined;
  if (r == null || typeof r !== 'object') return undefined;
  const { created, reason } = r as { created?: unknown; reason?: unknown };
  return created === false && typeof reason === 'string' ? reason : undefined;
}

/** The plain-words explanation each outcome gets on the card. */
export function outcomeText(state: ConfirmState & { phase: 'resolved' }, ctx: OutcomeContext): string {
  const { agentName } = ctx;
  switch (state.outcome) {
    case 'done': {
      const noop = nothingNew(state);
      return `${noop != null ? `Nothing new was saved: ${noop}` : ctx.outside ? 'Done.' : 'Saved.'}${
        state.ruleSaved === true
          ? ` ${agentName} won't ask again for this kind of change; change that in Settings › Account › Saved approvals.`
          : state.ruleSaved === false
            ? " “Don't ask me again” was not saved."
            : ''
      }`;
    }
    case 'denied':
      return `Nothing was changed.${ctx.reason ? ` ${agentName} was told: “${ctx.reason}”` : ''}`;
    case 'error':
      return `That didn't work. Nothing was changed${state.error ? `: ${state.error}` : '.'}`;
    case 'uncertain':
      return `Not sure it happened${state.error ? ` (${state.error})` : ''}. Check before asking ${agentName} again.`;
    case 'stale':
      return `Nothing ran: the app was updated after ${agentName} suggested this. Ask again.`;
    case 'already_resolved':
      return `Already handled${state.current ? ` (${state.current})` : ''}.`;
  }
}
