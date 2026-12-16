/**
 * Studio conversation API mirrors: durable crew test threads over
 * `/api/conversations` (session auth, same contract as `/v1`).
 */

import { api } from './api';

export type HumanDecision = 'approve' | 'edit' | 'reject' | 'respond';

export interface Conversation {
  id: string;
  flow_id: string;
  current_workflow_id: string | null;
  created_at: string;
}

export interface MessageAccepted {
  run_id: string;
  /** Chat midturn message: absent from an older server. */
  message_id?: string;
  /** `started`, `resumed` or `queued` — an open set: anything unknown is
   *  treated as `queued`, a message that waits behind the running turn. */
  disposition?: string;
}

/** A message sent while the crew was still answering, waiting behind that
 *  turn under a run of its own. */
export interface QueuedMessage {
  messageId: string;
  runId: string;
  content: string;
}

/** One key per send, so a retried POST is the same message to the server. */
export const newClientMessageId = (): string =>
  typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `msg-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export const createConversation = (flowId: string, simulateUntrusted = false) =>
  api<Conversation>('/api/conversations', {
    method: 'POST',
    body: { flow_id: flowId, simulate_untrusted: simulateUntrusted },
  });

export const postConversationMessage = (
  conversationId: string,
  body: {
    content?: string;
    decision?: HumanDecision;
    edited_args?: Record<string, unknown>;
    client_message_id?: string;
  },
) =>
  api<MessageAccepted>(`/api/conversations/${conversationId}/message`, {
    method: 'POST',
    body,
  });

/** Answer delivery: "Retry from where it failed". A new run resumes the
 *  failed latest turn's last checkpoint; only its unfinished work runs again. */
export const retryConversationTurn = (conversationId: string, runId: string) =>
  api<{ run_id: string; replay_of_run_id: string }>(
    `/api/conversations/${conversationId}/turns/${runId}/retry`,
    { method: 'POST' },
  );
