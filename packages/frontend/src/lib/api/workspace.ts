/**
 * Workspace admin API mirrors (settings): workspace settings,
 * members, invite links, and the audit read surface. Field names match
 * the server's Pydantic models (`workspace_api.py`) — the JSON is the contract.
 */

import type { Avatar } from './account';
import { api } from './api';

export type Role = 'viewer' | 'editor' | 'admin' | 'owner';
/** A stored membership may also be `none` (authz): no
 *  workspace role, access only through what an application extension's
 *  policy grants (project grants, or the extension's own permissions). Set by
 *  the extension's screens; the core's member screen shows it but never
 *  offers it. */
export type MemberRole = Role | 'none';

export const ROLE_LABELS: Record<MemberRole, string> = {
  none: 'No workspace role',
  viewer: 'Viewer',
  editor: 'Editor',
  admin: 'Admin',
  owner: 'Owner',
};

export interface Workspace {
  id: string;
  name: string;
  slug: string;
  /** The admin's "Agents may run code" switch for the `code_run` tool. */
  agents_may_run_code?: boolean;
  created_at: string;
}

export interface Member {
  user_id: string;
  email: string;
  name: string;
  role: MemberRole;
  created_at: string;
  job_title?: string | null;
  avatar?: Avatar;
}

export interface Invite {
  id: string;
  email: string;
  role: Role;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

/** The create response carries `token` exactly once — never persisted server-side. */
export interface InviteCreated extends Invite {
  token: string;
}

export interface AuditEntry {
  id: string;
  action: string;
  actor_user_id: string | null;
  actor_name: string | null;
  actor_role: string | null;
  target_type: string;
  target_id: string | null;
  outcome: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface AuditPage {
  items: AuditEntry[];
  /** Pass back as `before` for the next page; `null` when the list is exhausted. */
  next_before: string | null;
}

export const getWorkspace = () => api<Workspace>('/api/workspaces');

export const updateWorkspace = (body: { name?: string; agents_may_run_code?: boolean }) =>
  api<Workspace>('/api/workspaces', { method: 'PATCH', body });

export const listMembers = () => api<{ items: Member[] }>('/api/workspaces/members');

/** One catalogue permission and the fixed roles that hold it (authz). */
export interface RolePermission {
  name: string;
  area: string;
  description: string;
  roles: Role[];
  /** Also offered as an API-key scope. */
  api_scope?: boolean;
}

/** The fixed-role reference behind "Compare roles": the same for every
 *  member, because it describes the role table, not the caller. */
export const listRolePermissions = () =>
  api<{ roles: Role[]; permissions: RolePermission[] }>('/api/authz/roles');

export const addMember = (body: { email: string; role: Role }) =>
  api<Member>('/api/workspaces/members', { method: 'POST', body });

export const changeMemberRole = (userId: string, role: Role) =>
  api<Member>(`/api/workspaces/members/${userId}`, { method: 'PATCH', body: { role } });

export const removeMember = (userId: string) =>
  api<void>(`/api/workspaces/members/${userId}`, { method: 'DELETE' });

export const listInvites = () => api<{ items: Invite[] }>('/api/workspaces/invites');

export const createInvite = (body: {
  email: string;
  role: Role;
  expires_in_hours?: number;
}) => api<InviteCreated>('/api/workspaces/invites', { method: 'POST', body });

export const revokeInvite = (inviteId: string) =>
  api<void>(`/api/workspaces/invites/${inviteId}`, { method: 'DELETE' });

export const listAudit = (
  options: { limit?: number; before?: string; targetType?: string[] } = {},
) => {
  const params = new URLSearchParams();
  if (options.limit) params.set('limit', String(options.limit));
  if (options.before) params.set('before', options.before);
  for (const type of options.targetType ?? []) params.append('target_type', type);
  const query = params.toString();
  return api<AuditPage>(`/api/audit${query ? `?${query}` : ''}`);
};
