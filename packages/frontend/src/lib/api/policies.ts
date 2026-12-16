/**
 * Policies API mirrors: `/api/policies` CRUD. Versioned governance
 * documents compiled into prompt-assembly slot ①. Field names match the
 * server's Pydantic models — the JSON is the contract.
 */

import { api } from './api';

export type PolicyEnforcement = 'advisory' | 'mandatory';

export interface Policy {
  id: string;
  name: string;
  content_md: string;
  enforcement: PolicyEnforcement;
  /** Off keeps the document and its whole version history — it only takes the
   * rule off the enforcement path: no prompt injection, no compliance check. */
  enabled: boolean;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface PolicyCreate {
  name: string;
  content_md: string;
  enforcement?: PolicyEnforcement;
}

export interface PolicyUpdate {
  name?: string;
  content_md?: string;
  enforcement?: PolicyEnforcement;
  enabled?: boolean;
}

export const listPolicies = () => api<{ items: Policy[] }>('/api/policies');

export const createPolicy = (body: PolicyCreate) =>
  api<Policy>('/api/policies', { method: 'POST', body });

export const updatePolicy = (id: string, body: PolicyUpdate) =>
  api<Policy>(`/api/policies/${id}`, { method: 'PATCH', body });

export const deletePolicy = (id: string) =>
  api<void>(`/api/policies/${id}`, { method: 'DELETE' });

/**
 * One entry in a policy's history. Versions are append-only — an edit writes
 * a new row rather than rewriting an old one — so "restore" means carrying an
 * old body forward as the next version, never rewinding to it.
 */
export interface PolicyVersion {
  id: string;
  version: number;
  created_at: string;
  is_active: boolean;
  /** Only the single-version read carries the body; the list omits it. */
  content_md: string | null;
}

export const listPolicyVersions = (id: string) =>
  api<{ items: PolicyVersion[] }>(`/api/policies/${id}/versions`);

export const getPolicyVersion = (id: string, version: number) =>
  api<PolicyVersion>(`/api/policies/${id}/versions/${version}`);
