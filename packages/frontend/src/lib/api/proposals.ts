/**
 * Change proposals client (trace-to-fix): raise an instruction fix from
 * a run step, then apply it into the workflow draft — the fix only reaches
 * production through the normal publish + eval-gate path.
 */

import { api } from './api';
import { editSessionHeaders } from '../edit-session';

export interface ChangeProposal {
  id: string;
  flow_id: string;
  node_id: string;
  param: string;
  member_name: string | null;
  /** Set when the crew lead's instructions live on a standalone agent —
   *  those are applied by hand on the agent page, never machine-applied. */
  agent_id: string | null;
  run_id: string | null;
  current_value: string;
  proposed_value: string;
  rationale: string;
  status: 'open' | 'applied' | 'dismissed';
  applied_at: string | null;
  created_at: string;
}

export interface CreateProposalBody {
  run_id: string;
  /** Omit to target the flow's Agent (crew) root node. */
  node_id?: string;
  member_name?: string;
  param?: string;
  proposed_value: string;
  rationale?: string;
}

export const createProposal = (body: CreateProposalBody) =>
  api<ChangeProposal>('/api/change-proposals', { method: 'POST', body });

export const listProposals = (filters: { status?: string; flow_id?: string } = {}) => {
  const query = new URLSearchParams(
    Object.entries(filters).filter((entry): entry is [string, string] => entry[1] != null),
  ).toString();
  return api<{ items: ChangeProposal[] }>(`/api/change-proposals${query ? `?${query}` : ''}`);
};

/** A draft write: it carries this tab's edit session, and is refused (423)
 *  while another tab holds the flow's edit lock. */
export const applyProposal = (id: string, force = false) =>
  api<ChangeProposal>(`/api/change-proposals/${id}/apply`, {
    method: 'POST',
    body: { force },
    headers: editSessionHeaders(),
  });

export const dismissProposal = (id: string) =>
  api<ChangeProposal>(`/api/change-proposals/${id}/dismiss`, { method: 'POST' });
