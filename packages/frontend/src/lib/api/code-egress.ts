/**
 * Workspace Code-node egress policy: `/api/code-egress-policy`.
 *
 * The admin bound each Code node's own `network` choice must fit inside — which
 * hosts a node may list, and whether `full` internet access is available at all.
 * Admin-only; field names match the server's Pydantic models.
 */

import { api } from './api';

export interface EgressPolicy {
  /** False before anyone sets a policy: any host may be listed and `full` is
   *  available — the pre-policy default. */
  restricted: boolean;
  allowed_hosts: string[];
  allow_full: boolean;
  updated_at: string | null;
  updated_by: string | null;
}

export const getCodeEgressPolicy = () => api<EgressPolicy>('/api/code-egress-policy');

export const setCodeEgressPolicy = (body: { allowed_hosts: string[]; allow_full: boolean }) =>
  api<EgressPolicy>('/api/code-egress-policy', { method: 'PUT', body });

export const clearCodeEgressPolicy = () =>
  api<void>('/api/code-egress-policy', { method: 'DELETE' });
