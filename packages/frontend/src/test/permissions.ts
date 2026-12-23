/**
 * The server's fixed-role permission table (`permissions.ROLE_PERMISSIONS`),
 * for session fixtures in tests. The studio decides from `permissions`, so a
 * stubbed `/api/auth/me` must carry the list the server would send for its
 * role. `test_frontend_role_fixture.py` keeps these lists equal to the server's.
 */

const VIEWER = [
  'read:apps',
  'read:assets',
  'read:end-users',
  'read:runs',
  'read:usage',
  'read:workspace',
];

const EDITOR_ADDS = [
  'draft:flows',
  'manage:end-users',
  'organize:workspace',
  'publish:app',
  'run:flow',
  'write:agents',
  'write:assets',
  'write:credentials',
  'write:evals',
  'write:flows',
  'write:knowledge',
  'write:policies',
  'write:skills',
  'write:templates',
];

const ADMIN_ADDS = [
  'admin',
  'enforce:policies',
  'erase:data',
  'manage:keys',
  'manage:members',
  'manage:templates',
  'override:edit-lock',
  'read:audit',
  'write:guardrails',
  'write:settings',
  'write:targets',
  'write:tools',
];

const OWNER_ADDS = ['declare:plugins', 'delete:workspace', 'grant:admin'];

const ROLE_PERMISSIONS: Record<string, string[]> = {
  viewer: VIEWER,
  editor: [...VIEWER, ...EDITOR_ADDS],
  admin: [...VIEWER, ...EDITOR_ADDS, ...ADMIN_ADDS],
  owner: [...VIEWER, ...EDITOR_ADDS, ...ADMIN_ADDS, ...OWNER_ADDS],
};

/** The sorted permission list a member with `role` holds; none for an unknown role. */
export function permissionsFor(role: string | undefined): string[] {
  return [...(ROLE_PERMISSIONS[role ?? ''] ?? [])].sort();
}

/** A stubbed `/me` body with the permission fields the server adds for its role. */
export function withPermissions<T extends { role?: string }>(
  me: T,
): T & { permissions: string[]; resource_scoped: boolean } {
  return { ...me, permissions: permissionsFor(me.role), resource_scoped: false };
}
