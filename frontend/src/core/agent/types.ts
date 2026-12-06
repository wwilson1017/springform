/**
 * Shapes of the /api/agent and memory routes. Response shapes are the generated schemas; the chat
 * stream's frames, context files and facts keep hand-written shapes (no response model).
 */
import type { components } from '../api/types.gen';

type S = components['schemas'];

export type ProviderInfo = S['ProviderInfo'];
/** GET /api/agent/status */
export type AgentStatus = S['AgentStatus'];
export type Conversation = S['Conversation'];
/** A tool-run row's status (agent.md §7), plus `running` while the call streams. */
export type ToolStatus = NonNullable<ServerToolCall['status']> | 'running';
export type ServerToolCall = S['ServerToolCall'];
/** What an Approve card shows, built by the server (agent.md §6, card previews). */
export type ToolPreview = S['ToolPreview'];
export type PreviewField = S['PreviewField'];
/** Why a card asks: the card's reason chip. */
export type Why = NonNullable<ServerToolCall['why']>;
export type ServerMessage = S['ServerMessage'];
/** GET /api/agent/conversations/{id} */
export type ConversationDetail = S['ConversationDetail'];
/** What the user has open, sent with every chat turn (POST /api/agent/chat `page`, `record`). */
export type ChatContext = Pick<S['ChatIn'], 'page' | 'record'>;
export type AgentRow = S['AgentRow'];
/** POST /api/agent/providers/{provider}/test */
export type ProviderTest = S['ProviderTest'];
/** GET /api/agent/usage */
export type UsageMonth = S['UsageMonth'];

/** One `data:` frame of POST /api/agent/chat (and GET /api/agent/turns/{id}/events). Every
 * frame of a server-owned turn has a `seq`; the first also carries `turn_id`. */
export type ChatEvent = { seq?: number; turn_id?: number } & (
  | { type: 'conversation_id'; id: number }
  | { type: 'title_update'; conversation_id: number; title: string }
  | { type: 'compacted'; conversation_id?: number }
  | { type: 'text'; text: string }
  | { type: 'tool_start'; tool: string; tool_use_id: string }
  | { type: 'tool_args'; tool: string; tool_use_id: string; args: Record<string, unknown>; description: string }
  | {
      type: 'tool_end';
      tool: string;
      tool_use_id: string;
      tool_run_id: number | null; // null: a cut-off call that never ran
      status: ToolStatus;
      result: unknown;
      elapsed_ms: number;
      /** The run has a change list with an Undo (GET /api/agent/change-lists/{tool_run_id}). */
      change_list?: boolean;
    }
  | { type: 'usage'; input_tokens: number; output_tokens: number; context_tokens: number; context_window: number }
  | {
      type: 'confirm';
      tool_run_id: number;
      tool: string;
      tool_use_id: string;
      msg_id: number | null;
      args: Record<string, unknown>;
      summary: string;
      /** The card may offer "Always allow" (a local write in a clean conversation). */
      can_always_allow?: boolean;
      /** Pending cards with the same key share one card (same step, tool and argument names). */
      batch?: string | null;
      /** The card lists the changes the server read (GET /api/agent/change-lists/{tool_run_id}). */
      change_list?: { changes: number; records: number };
      /** Added at delivery while the run is pending: the server-built card and why it asks. */
      preview?: ToolPreview;
      why?: Why;
    }
  | { type: 'steer'; text: string } // a message sent while the turn ran, now shown to the model
  | { type: 'done'; model?: string; stopped?: boolean }
  | { type: 'error'; error: string; interrupted?: boolean }
);

/** POST /api/agent/confirm. With `already_resolved`, `current` is the run's status now. */
export type ConfirmResponse = S['ConfirmResponse'];
export type ConfirmOutcome = ConfirmResponse['status'];
/** GET /api/core/skills */
export type SkillsPage = S['SkillsPage'];
export type Skill = S['Skill'];
/** GET /api/agent/approval-rules */
export type ApprovalRule = S['ApprovalRule'];
/** GET /api/agent/checkins */
export type Checkin = S['Checkin'];
/** GET /api/agent/change-lists/{tool_run_id}, and its Undo */
export type ChangeList = S['ChangeList'];

/** GET /api/core/context-files */
export interface ContextFileMeta {
  filename: string;
  is_protected: boolean;
  updated_at: string | null;
  updated_by: number | null;
  size_chars: number;
  can_read: boolean;
  can_edit: boolean;
}

export interface ContextFile extends ContextFileMeta {
  content: string;
}

/** GET /api/core/memory/facts (admins also receive the provenance fields). */
export interface Fact {
  id: number;
  text: string;
  tags: string[];
  valid_from: string;
  invalid_from: string | null;
  source_conversation_id?: number | null;
  author_user_id?: number | null;
  author_name?: string | null;
  created_at?: string;
  invalidated_by?: number | null;
  superseded_by?: number | null;
}
