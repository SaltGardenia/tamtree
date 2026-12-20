/**
 * Ask: the member's own assistant (`/api/assistant`). One per member per
 * workspace, created on first use. A session is one topic, a conversation on
 * the assistant's generated crew; its transcript is read through the ordinary
 * `/api/conversations/{id}` (`getConversation`).
 */

import { api } from './api';
import type { HumanDecision, MessageAccepted } from './conversations';

export interface RosterAgent {
  id: string;
  name: string;
  /** What to type after `@`. */
  handle: string;
  description: string;
}

export interface RosterFlow {
  tool_id: string;
  flow_id: string;
  name: string;
  description: string;
}

export interface Assistant {
  id: string;
  flow_id: string;
  instructions: string;
  model_profile: string | null;
  model_tier: string | null;
  /** null: every published agent (or flow) the member may use. */
  agent_ids: string[] | null;
  tool_ids: string[] | null;
  agents: RosterAgent[];
  flows: RosterFlow[];
}

export interface AssistantSession {
  id: string;
  conversation_id: string;
  title: string;
  status: 'open' | 'closed';
  created_at: string;
  last_active_at: string;
}

export interface PageHint {
  path: string;
  title?: string;
}

export interface AssistantMessageAccepted extends MessageAccepted {
  session: AssistantSession;
}

export const getAssistant = () => api<Assistant>('/api/assistant');

export const patchAssistant = (
  body: Partial<
    Pick<Assistant, 'instructions' | 'model_profile' | 'model_tier' | 'agent_ids' | 'tool_ids'>
  > & { all_agents?: boolean; all_flows?: boolean },
) => api<Assistant>('/api/assistant', { method: 'PATCH', body });

export interface AskReadiness {
  ready: boolean;
  chat: {
    status: 'ok' | 'no_model' | 'missing_profile' | 'missing_credential' | 'failing';
    profile: string | null;
    message: string | null;
  };
  moderation: {
    status: 'ok' | 'off' | 'missing_profile' | 'missing_credential';
    profile: string | null;
    message: string | null;
  };
  /** Chat models that would work now; picking one pins Ask's own model. */
  choices: { name: string; provider: string; model: string }[];
}

/** Whether Ask can answer now, asked when it opens. */
export const getAssistantReadiness = () => api<AskReadiness>('/api/assistant/readiness');

export interface AssistantResetResult {
  assistant: Assistant;
  topics_deleted: number;
}

/** Start Ask over: default settings, and every agent forgets its earlier work
 *  with you. `clear_topics` also deletes the topics (their runs stay). */
export const resetAssistant = (body: { clear_topics: boolean }) =>
  api<AssistantResetResult>('/api/assistant/reset', { method: 'POST', body });

export interface AssistantSessionPage {
  items: AssistantSession[];
  next_cursor: string | null;
}

/** The caller's topics, most recent first: `q` searches titles on the server,
 *  `cursor` is the previous page's `next_cursor`. */
export const listAssistantSessions = (params: { q?: string; cursor?: string; limit?: number } = {}) => {
  const query = new URLSearchParams();
  if (params.q) query.set('q', params.q);
  if (params.cursor) query.set('cursor', params.cursor);
  if (params.limit) query.set('limit', String(params.limit));
  const qs = query.toString();
  return api<AssistantSessionPage>(`/api/assistant/sessions${qs ? `?${qs}` : ''}`);
};

export const createAssistantSession = () =>
  api<AssistantSession>('/api/assistant/sessions', { method: 'POST' });

export const patchAssistantSession = (
  sessionId: string,
  body: { title?: string; status?: 'open' | 'closed' },
) => api<AssistantSession>(`/api/assistant/sessions/${sessionId}`, { method: 'PATCH', body });

export const postAssistantMessage = (
  sessionId: string,
  body: {
    content?: string;
    decision?: HumanDecision;
    edited_args?: Record<string, unknown>;
    client_message_id?: string;
    page?: PageHint;
  },
) =>
  api<AssistantMessageAccepted>(`/api/assistant/sessions/${sessionId}/message`, {
    method: 'POST',
    body,
  });

const CONTEXT_BLOCK = /\n*<ask-context>[\s\S]*?<\/ask-context>\s*$/;

/** A message as the person wrote it: the lines the server adds for the main
 *  agent (`<ask-context>`, routing and page) are not theirs to read back. */
export function stripAskContext(content: string): string {
  return content.replace(CONTEXT_BLOCK, '');
}

/** The `@handle` being typed at the caret, if any: the text after the `@`. */
export function mentionAtCaret(text: string, caret: number): string | null {
  const match = /(?:^|[^\w@])@([a-z0-9-]*)$/i.exec(text.slice(0, caret));
  return match ? match[1].toLowerCase() : null;
}

/** `text` with the `@partial` at the caret replaced by `@handle `, and the
 *  caret position after it. */
export function completeMention(
  text: string,
  caret: number,
  handle: string,
): { text: string; caret: number } {
  const before = text.slice(0, caret).replace(/@([a-z0-9-]*)$/i, `@${handle} `);
  return { text: before + text.slice(caret), caret: before.length };
}
