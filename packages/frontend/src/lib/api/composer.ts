/**
 * Workflow-composer API mirrors: post a turn, then tail it.
 *
 * A composer turn is deliberately not a run — it writes no `runs` row
 * and appears in no history — so it gets its own routes and its own stream
 * rather than riding `/api/runs`. The stream is otherwise an ordinary
 * SSE stream, which is why `useRunStream` can follow it with nothing more than
 * a URL override.
 *
 * Field names match the server's `ComposerMessageIn` — the JSON is the
 * contract (`packages/server/tamtree_server/composer_api.py`).
 */

import { MEMBERS_PARAM, NEW_AGENT_PARAM } from '../../editor/members/members-projection';
import type { FlowDefinition } from '../../editor/types';
import { api } from './api';

/** One prior turn of the panel's local transcript (not persisted). */
export interface ComposerChatTurn {
  role: 'user' | 'assistant';
  content: string;
}

export interface ComposerMessageBody {
  content: string;
  /** The canvas draft as it stands — sent unvalidated on purpose; a draft
   *  mid-edit legitimately carries advisory gaps the worker tolerates. */
  definition: FlowDefinition;
  messages: ComposerChatTurn[];
  /** The context chips — the steps this turn is about, `[]` meaning the whole
   *  flow. Supersedes `selected_node_id`, which the server still accepts as the
   *  one-node shorthand for clients that predate the chips. */
  context_node_ids?: string[];
  selected_node_id?: string | null;
  /** Omitted / null → the workspace default profile. */
  model_profile_id?: string | null;
}

export interface ComposerTurnAccepted {
  turn_id: string;
}

/** Wire mirror of `FlowEditEvent` — advisory chip UI, ordered by `revision`. */
export interface FlowEditPayload {
  event: 'flow_edit';
  op:
    | 'add_node'
    | 'update_node'
    | 'remove_node'
    | 'add_connection'
    | 'remove_connection'
    | 'set_flow_settings';
  node_id: string | null;
  summary: string;
  detail: Record<string, unknown>;
  revision: number;
}

/** Wire mirror of `ComposerDoneEvent` — `definition` is the authoritative
 *  result of the turn and is applied as one undo step. */
export interface ComposerDonePayload {
  event: 'composer_done';
  status: 'applied' | 'no_changes' | 'failed';
  definition: FlowDefinition | null;
  open_items: string[];
  revision: number;
}

/** 202 + a turn id; the panel then follows `composerStreamUrl`. Throws the
 *  usual `ApiError` — the panel handles 409 `no_model_profiles`, 402
 *  `budget_exceeded`, 413 `payload_too_large` and 503 by code. */
export const postComposerMessage = (flowId: string, body: ComposerMessageBody) =>
  api<ComposerTurnAccepted>(`/api/flows/${flowId}/composer/message`, {
    method: 'POST',
    body,
  });

export interface ComposerAgentsCreated {
  definition: FlowDefinition;
  agent_ids: string[];
}

/** Whether a turn's definition asks for new agents — a `new_agent`
 *  record on a crew lead or on one of its members. */
export function hasNewAgents(definition: FlowDefinition): boolean {
  const marked = (value: unknown) =>
    typeof value === 'object' && value !== null && NEW_AGENT_PARAM in value;
  return definition.nodes.some((node) => {
    const members = node.params[MEMBERS_PARAM];
    return marked(node.params) || (Array.isArray(members) && members.some(marked));
  });
}

/** Create the agents a turn asked for, as its change is applied. The
 *  worker can't write rows, so the turn leaves `new_agent` records; the
 *  server creates the agents and returns the definition pointing at them.
 *  Called only on Apply, so a discarded proposal leaves no agent behind. */
export const createComposerAgents = (flowId: string, definition: FlowDefinition) =>
  api<ComposerAgentsCreated>(`/api/flows/${flowId}/composer/agents`, {
    method: 'POST',
    body: { definition },
  });

export const composerStreamUrl = (flowId: string, turnId: string, after?: string) => {
  const base = `/api/flows/${flowId}/composer/turns/${turnId}/stream`;
  return after ? `${base}?after=${encodeURIComponent(after)}` : base;
};

/** Plain-language copy for the codes the composer panel can actually hit.
 *  Anything else falls through to the server's own message. */
export function composerErrorMessage(cause: unknown): string {
  const code = (cause as { code?: string } | null)?.code;
  switch (code) {
    case 'no_model_profiles':
      return 'Add a model profile to use the Composer.';
    case 'budget_exceeded':
      return 'Monthly budget reached — the Composer runs on your own models.';
    case 'payload_too_large':
      return 'This flow is too large for the Composer to work on.';
    case 'unavailable':
      return 'The Composer is unavailable right now. Try again in a moment.';
    default:
      return cause instanceof Error ? cause.message : 'Something went wrong.';
  }
}
