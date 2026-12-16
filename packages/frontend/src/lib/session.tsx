/**
 * Session state over `/api/auth/*`: `useSession` caches the current
 * user; `RequireSession` gates every studio route behind `/login`.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router';

import type { Avatar, Preferences } from './api/account';
import { api, ApiError } from './api/api';
import { checkAccess, type ResourceTarget } from './api/authz-check';
import { startPath } from './start-pages';

export interface SessionUser {
  id: string;
  email: string;
  name: string;
  workspace_id: string;
  workspace_name: string;
  role: string; // for display only: decide from `permissions` (useCan)
  // Every permission the caller holds in this workspace, sorted (authz).
  // Every response written into the ['session'] cache carries it.
  permissions: string[];
  // The policy grants per project, so a permission may hold on some only.
  resource_scoped: boolean;
  // Instance capability flags; present on the /me + login/register
  // responses, absent on the re-mint responses (which trigger a /me refetch).
  capabilities?: { can_create_workspace: boolean; can_change_email?: boolean };
  // The personal profile (user-profile). Optional: the re-mint responses and
  // sessions cached by an older build do not carry it.
  timezone?: string | null;
  job_title?: string | null;
  phone?: string | null;
  avatar?: Avatar;
  preferences?: Preferences;
}

type RemintResponse = SessionUser | { workspaces_remaining: number };

/** What the password step answers: a session, or a second factor to ask for. */
export type LoginResult = { user: SessionUser } | { mfaRequired: true };

export interface WorkspaceMembership {
  id: string; // the workspace id
  name: string;
  slug: string;
  role: string; // the caller's role in that workspace
}

interface WorkspaceMembershipList {
  items: WorkspaceMembership[];
  current_workspace_id: string;
}

/* A deliberate sign-out is not a deep link. Without this, signing out on
   `/settings` made `RequireSession` record `/settings` as the page to return
   to, so the next sign-in went there instead of the account's start page.
   Set by `logout`, cleared by the next sign-in. */
let signedOutOnPurpose = false;

export function useSession() {
  return useQuery<SessionUser | null>({
    queryKey: ['session'],
    retry: false,
    staleTime: 60_000,
    queryFn: async () => {
      try {
        return await api<SessionUser>('/api/auth/me');
      } catch (error) {
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          return null;
        }
        throw error;
      }
    },
  });
}

/**
 * authz: whether the caller holds `permission` in this workspace, from the
 * list the server sent. False while the session is loading or signed out. The
 * studio decides its controls with this, never by comparing role names.
 *
 * authz: with a `resource`, whether it holds on that resource. Under the
 * core's role table every grant is workspace-wide, so the list answers and no
 * request is made. Under a `resource_scoped` policy the server is asked
 * (`POST /api/authz/check`, batched and cached); false until it answers.
 */
export function useCan(permission: string, resource?: ResourceTarget): boolean {
  const { data: user } = useSession();
  const held = user?.permissions?.includes(permission) ?? false;
  const scoped = !!user?.resource_scoped && !!resource && held;
  const { data: allowed } = useQuery({
    queryKey: ['authz-check', user?.workspace_id, permission, resource?.type, resource?.id],
    enabled: scoped,
    staleTime: 60_000,
    queryFn: () => checkAccess(permission, resource as ResourceTarget),
  });
  return scoped ? (allowed ?? false) : held;
}

/** The workspaces this account can switch between (sidebar switcher). */
export function useWorkspaces() {
  const { data: user } = useSession();
  return useQuery<WorkspaceMembership[]>({
    queryKey: ['workspaces'],
    enabled: !!user,
    staleTime: 60_000,
    queryFn: async () =>
      (await api<WorkspaceMembershipList>('/api/auth/workspaces')).items,
  });
}

/**
 * Multi-tab guard: the session cookie is shared across tabs, so a switch in
 * one tab silently re-scopes this tab's next requests. When the session's
 * workspace changes from one value to another (never the initial load or a
 * logout to null), wipe the workspace-scoped cache and land on /dashboard — the
 * same reset a deliberate switch performs. The session query's 60s staleTime +
 * react-query's refetch-on-focus re-checks a backgrounded tab with no polling.
 */
export function useWorkspaceGuard(): void {
  const { data: user } = useSession();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const previous = useRef<string | null>(null);
  const workspaceId = user?.workspace_id ?? null;

  useEffect(() => {
    const prior = previous.current;
    previous.current = workspaceId;
    if (prior !== null && workspaceId !== null && prior !== workspaceId) {
      queryClient.clear();
      navigate(startPath(user));
    }
    // `user` is read at the moment the workspace changes; it is deliberately
    // not a dependency, so its other fields changing do not re-run this.
  }, [workspaceId, queryClient, navigate]);
}

export function useSessionActions() {
  const queryClient = useQueryClient();
  return {
    /** The password step. An account with a second factor gets no session
     *  yet: the result says so, and `verifySecondFactor` finishes it. */
    async login(email: string, password: string, inviteToken?: string): Promise<LoginResult> {
      const result = await api<SessionUser | { mfa_required: true }>('/api/auth/login', {
        method: 'POST',
        body: { email, password, ...(inviteToken ? { invite_token: inviteToken } : {}) },
      });
      if ('mfa_required' in result) return { mfaRequired: true };
      // Seed the cache directly: invalidateQueries only refetches *active*
      // queries, and the session query isn't mounted on /login — navigating
      // would race the redirect guard against a stale cached null.
      signedOutOnPurpose = false;
      queryClient.setQueryData(['session'], result);
      return { user: result };
    },
    /** The second sign-in step: a code from the authenticator app, or one of
     *  the recovery codes. Carries the invite the sign-in started with. */
    async verifySecondFactor(
      proof: { code: string } | { recoveryCode: string },
      inviteToken?: string,
    ): Promise<SessionUser> {
      const user = await api<SessionUser>('/api/auth/mfa/verify', {
        method: 'POST',
        body: {
          ...('code' in proof ? { code: proof.code } : { recovery_code: proof.recoveryCode }),
          ...(inviteToken ? { invite_token: inviteToken } : {}),
        },
      });
      signedOutOnPurpose = false;
      queryClient.setQueryData(['session'], user);
      return user;
    },
    async register(
      name: string,
      email: string,
      password: string,
      inviteToken?: string,
    ): Promise<void> {
      const user = await api<SessionUser>('/api/auth/register', {
        method: 'POST',
        body: { name, email, password, ...(inviteToken ? { invite_token: inviteToken } : {}) },
      });
      queryClient.setQueryData(['session'], user);
    },
    async logout(): Promise<void> {
      await api('/api/auth/logout', { method: 'POST' });
      signedOutOnPurpose = true;
      queryClient.setQueryData(['session'], null);
    },
    async switchWorkspace(workspaceId: string): Promise<void> {
      // Re-mints the one session cookie into the target workspace. Every cached
      // query in the studio is workspace-scoped (flows, runs, members,
      // insights…), so clear the whole cache rather than retrofit a
      // workspace_id into every query key — the no-bleed guarantee. The
      // caller then navigates to /dashboard; a fresh session refetch (cleared)
      // rescopes everything. A 404 (membership revoked since the menu rendered)
      // propagates for the caller to surface.
      await api<SessionUser>('/api/auth/workspaces/switch', {
        method: 'POST',
        body: { workspace_id: workspaceId },
      });
      queryClient.clear();
    },
    async createWorkspace(name: string): Promise<void> {
      // Re-mints into the new workspace as owner; the caller navigates to
      // /dashboard and the cleared cache refetches under the new workspace.
      await api<SessionUser>('/api/workspaces', { method: 'POST', body: { name } });
      queryClient.clear();
    },
    async leaveWorkspace(): Promise<boolean> {
      // Returns true when the account still has a workspace (re-minted into
      // it → /dashboard), false when none remain (cookie cleared → /login).
      const result = await api<RemintResponse>('/api/workspaces/leave', { method: 'POST' });
      queryClient.clear();
      return !('workspaces_remaining' in result);
    },
    async deleteWorkspace(confirmName: string): Promise<boolean> {
      // same landing contract as leave.
      const result = await api<RemintResponse>('/api/workspaces', {
        method: 'DELETE',
        body: { confirm_name: confirmName },
      });
      queryClient.clear();
      return !('workspaces_remaining' in result);
    },
  };
}

export function RequireSession() {
  const { data: user, isLoading } = useSession();
  const location = useLocation();

  if (isLoading) {
    return (
      <div className="flex h-screen items-center justify-center text-ink-3">Loading…</div>
    );
  }
  if (!user) {
    return (
      <Navigate
        to="/login"
        replace
        state={signedOutOnPurpose ? null : { from: location.pathname + location.search }}
      />
    );
  }
  return <Outlet />;
}
