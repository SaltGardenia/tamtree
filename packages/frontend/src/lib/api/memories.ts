/**
 * Long-term memory API mirrors: `/api/memories` inspect/edit/delete over
 * the workspace's durable facts (the pgvector `MemoryStore`). Field names match
 * the server's Pydantic models — the JSON is the contract.
 */

import { api } from './api';

export interface Memory {
  id: string;
  scope: string;
  scope_key: string;
  text: string;
  embed_profile: string;
  has_embedding: boolean;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface MemoryFilters {
  scope?: string;
  scope_key?: string;
  q?: string;
}

export interface MemoryUpdate {
  text?: string;
  metadata?: Record<string, unknown>;
}

export const listMemories = (filters: MemoryFilters = {}) => {
  const params = new URLSearchParams();
  if (filters.scope) params.set('scope', filters.scope);
  if (filters.scope_key) params.set('scope_key', filters.scope_key);
  if (filters.q) params.set('q', filters.q);
  const qs = params.toString();
  return api<{ items: Memory[] }>(`/api/memories${qs ? `?${qs}` : ''}`);
};

export const updateMemory = (id: string, body: MemoryUpdate) =>
  api<Memory>(`/api/memories/${id}`, { method: 'PATCH', body });

export const deleteMemory = (id: string) =>
  api<void>(`/api/memories/${id}`, { method: 'DELETE' });

/** Plain-language memory-scope names (no raw enum values). */
export const MEMORY_SCOPE_LABEL: Record<string, string> = {
  user: 'Person',
  entity: 'Entity',
  agent: 'Agent',
};

export function memoryScopeLabel(scope: string): string {
  return MEMORY_SCOPE_LABEL[scope] ?? scope;
}

/**
 * Agent long-term-memory modes (`agent_versions.memory_mode`). Recall +
 * post-conversation extraction run only in `summary`/`long_term`; the other two
 * turn long-term memory off. Shared with the agent editor's mode control.
 */
export const MEMORY_MODES = ['none', 'conversation', 'summary', 'long_term'] as const;
export type MemoryMode = (typeof MEMORY_MODES)[number];

export const MEMORY_MODE_LABEL: Record<MemoryMode, string> = {
  none: 'No memory',
  conversation: 'This conversation only',
  summary: 'Summary + long-term',
  long_term: 'Full long-term memory',
};

export const MEMORY_MODE_HINT: Record<MemoryMode, string> = {
  none: 'The agent starts fresh every message.',
  conversation: 'Remembers within a chat, but keeps no lasting memory of the person.',
  summary: 'Keeps a running summary and remembers durable facts across chats.',
  long_term: 'Remembers durable facts about each person across every chat.',
};
