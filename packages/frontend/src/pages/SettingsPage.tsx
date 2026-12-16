/**
 * /settings — workspace admin surface (demo/v2.0/settings.html).
 * Four tabs behind an admin+ gate: Workspace (rename), Members (roles, removal,
 * add-by-email, and invite links), API keys (mint/revoke `/v1` Bearer keys), and
 * the Audit log (keyset-paginated read). Privileged roles (admin/owner) are only
 * offered to an owner — the server enforces the same rule, this just hides it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { Button, CardGrid, LIST_PAGE_FRAME, Checkbox, ConfirmDialog, EmptyState, Field, Input, Label, NavCard, Notice, PageHeader, RowActionButton, RowActions, Section, Table, TableFrame, Textarea, Td, Th, Tr, fieldClass, Timestamp, TdDate } from '../components/ui';
import { PricingPanel } from '../components/models/PricingPanel';
import { UserAvatar } from '../components/UserAvatar';
import { ApiError } from '../lib/api/api';
import {
  clearCodeEgressPolicy,
  getCodeEgressPolicy,
  setCodeEgressPolicy,
} from '../lib/api/code-egress';
import { formatTimestamp, relativeTime } from '../lib/ui/format';
import {
  DEFAULT_KEY_SCOPES,
  KEY_SCOPES,
  MCP_PRESET_EXPIRY_DAYS,
  MCP_PRESET_SCOPES,
  SCOPE_LABELS,
  createKey,
  extraScopeGroups,
  isExpired,
  listKeys,
  revokeKey,
  scopeLabel,
  type ApiKey,
  type ApiKeyCreated,
} from '../lib/api/keys';
import { useSession, useSessionActions, useCan } from '../lib/session';
import { getRegistryConfig, putRegistryConfig } from '../lib/api/templates';
import {
  Building2,
  CircleDollarSign,
  KeyRound,
  Mail,
  LibraryBig,
  List,
  Lock,
  LogOut,
  Palette,
  ScrollText,
  Settings2,
  ShieldCheck,
  SquarePen,
  UserMinus,
  Users,
  Wallet,
  type LucideIcon,
} from 'lucide-react';
import { usePageHeader } from '../layouts/AppShell';
import { EmailSection } from './settings/EmailSection';
import { RoleGuideDialog } from './RoleGuideDialog';
import { extensionSettingsSections } from '../ext/registry';
// Side-effect import: registers the editor's own settings sections.
import './builtin-sections';
import {
  ROLE_LABELS,
  addMember,
  changeMemberRole,
  createInvite,
  getWorkspace,
  listAudit,
  listInvites,
  listMembers,
  listRolePermissions,
  removeMember,
  revokeInvite,
  updateWorkspace,
  type AuditEntry,
  type Invite,
  type InviteCreated,
  type Member,
  type MemberRole,
  type Role,
} from '../lib/api/workspace';

const SETTINGS_ROOT = '/settings';

/** A settings section: its own URL under `/settings`, its heading, and what it
 *  renders. `isOwner` is threaded through because only Members needs it. */
interface SettingsSectionDef {
  title: string;
  lede: string;
  /** The docs slug `PageHeader` turns into this section's "Learn more" link. */
  docs: string;
  render: (isOwner: boolean) => ReactNode;
}

type SectionSlug =
  | 'workspace'
  | 'members'
  | 'keys'
  | 'email'
  | 'pricing'
  | 'code'
  | 'catalog'
  | 'audit';

const SECTIONS: Record<SectionSlug, SettingsSectionDef> = {
  workspace: {
    title: 'Workspace',
    lede: 'What this workspace is called, and the one control that removes it.',
    docs: 'user-guide/workspace/settings',
    render: () => <WorkspacePanel />,
  },
  members: {
    title: 'Members',
    lede: 'Who is in this workspace, what they may do, and who is invited.',
    docs: 'user-guide/workspace/members-and-access',
    render: (isOwner) => <MembersPanel isOwner={isOwner} />,
  },
  keys: {
    title: 'API keys',
    lede: 'The Bearer keys that call /v1 for this workspace, each shown once.',
    docs: 'developer-guide/connect/api',
    render: () => <KeysPanel />,
  },
  email: {
    title: 'Email',
    lede: 'The mail server Tamtree sends through for this workspace. It is yours; Tamtree has none of its own.',
    docs: 'user-guide/workspace/settings',
    render: () => <EmailSection />,
  },
  pricing: {
    title: 'Model pricing',
    lede: 'What each model costs per 1,000 tokens, and which ones Tamtree cannot price.',
    docs: 'user-guide/models/model-prices',
    render: () => <PricingPanel />,
  },
  code: {
    title: 'Code security',
    lede: 'Which websites code steps may reach, and whether agents may run code.',
    docs: 'user-guide/workspace/settings',
    render: () => (
      <>
        <CodeSecurityPanel />
        <AgentCodePanel />
      </>
    ),
  },
  catalog: {
    title: 'Community catalog',
    lede: 'Whether this workspace browses templates published by vendors and the community.',
    docs: 'user-guide/workspace/install-a-template',
    render: () => <CommunityCatalogPanel />,
  },
  audit: {
    title: 'Audit log',
    lede: 'Every privileged change here: what changed, who changed it, and when.',
    docs: 'user-guide/runs/watching-runs',
    render: () => <AuditPanel />,
  },
};

/** `/settings/members` → `members`. Anything else — the hub itself, a typo, or
 *  `/settings/observability`, which is its own route in `App.tsx` — is undefined. */
function sectionSlug(pathname: string): SectionSlug | undefined {
  const slug = pathname.replace(/^\/settings\/?/, '').replace(/\/.*$/, '');
  return slug in SECTIONS ? (slug as SectionSlug) : undefined;
}

interface HubCard {
  to: string;
  title: string;
  description: string;
  icon: LucideIcon;
  /** Hidden from viewers and editors, who get `AdminOnly` if they type the URL. */
  adminOnly?: boolean;
}

/* Budgets and Observability are the two cards that leave `/settings` — they are
   full pages of their own (`/budgets`, `/settings/observability`) that used to
   sit in the sidebar. Neither is admin-only: a viewer may read what this
   workspace spends and what it records, they just cannot change it.
   Observability is not in this list: it is a registered settings section
   (`builtin-sections`), and `hubCards` appends every registered one. */
const HUB_CARDS: HubCard[] = [
  {
    to: '/settings/workspace',
    title: 'Workspace',
    description: 'Rename this workspace, or delete it and everything in it.',
    icon: Building2,
    adminOnly: true,
  },
  {
    to: '/settings/members',
    title: 'Members',
    description: 'Invite people, set their roles, and manage invite links.',
    icon: Users,
    adminOnly: true,
  },
  {
    to: '/settings/keys',
    title: 'API keys',
    description: 'Mint and revoke the keys that call the /v1 API.',
    icon: KeyRound,
    adminOnly: true,
  },
  {
    to: '/settings/email',
    title: 'Email',
    description: 'Connect your mail server, so people can change their email address.',
    icon: Mail,
    adminOnly: true,
  },
  {
    to: '/budgets',
    title: 'Budgets',
    description: 'This month’s AI spend, and the cap that pauses new runs.',
    icon: Wallet,
  },
  {
    to: '/settings/pricing',
    title: 'Model pricing',
    description: 'Set what models cost, and see which ones have no price at all.',
    icon: CircleDollarSign,
    adminOnly: true,
  },
  {
    to: '/settings/code',
    title: 'Code security',
    description: 'Bound which websites code steps are allowed to reach.',
    icon: ShieldCheck,
    adminOnly: true,
  },
  {
    to: '/settings/catalog',
    title: 'Community catalog',
    description: 'Browse vendor and community templates — off until you turn it on.',
    icon: LibraryBig,
    adminOnly: true,
  },
  {
    to: '/settings/audit',
    title: 'Audit log',
    description: 'Every privileged change, with who made it and when.',
    icon: ScrollText,
    adminOnly: true,
  },
];

/** The hub's cards for this session: the editor's own, then one per registered
 *  settings section. A registered section gates itself, so its card is shown
 *  to everyone. */
function hubCards(isAdmin: boolean): HubCard[] {
  return [
    ...HUB_CARDS.filter((card) => isAdmin || !card.adminOnly),
    ...extensionSettingsSections().map((section) => ({
      to: `/settings/${section.path}`,
      title: section.label,
      description: section.description ?? '',
      icon: section.icon ?? Settings2,
    })),
  ];
}


/** Roles this session may assign: an admin stops at editor; only an owner
 *  may grant admin/owner. Mirrors the server's owner rule. */
function assignableRoles(isOwner: boolean): Role[] {
  return isOwner ? ['viewer', 'editor', 'admin', 'owner'] : ['viewer', 'editor'];
}

function errorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError && cause.status !== 500) return cause.message;
  return fallback;
}

async function copyToClipboard(value: string): Promise<void> {
  try {
    await navigator.clipboard?.writeText(value);
  } catch {
    // clipboard unavailable (insecure context / tests) — the value stays visible
  }
}

/** The copy-now-shown-once reveal used for both invite links and API keys. */
function SecretReveal({
  label,
  value,
  hint,
  onDismiss,
}: {
  label: string;
  value: string;
  hint: string;
  onDismiss: () => void;
}) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="mt-4 rounded border border-good-ink/40 bg-good-soft/40 p-4">
      <p className="text-sm font-semibold text-ink">{label}</p>
      <p className="mt-0.5 text-sm text-ink-2">{hint}</p>
      <div className="mt-2 flex items-center gap-2">
        <code className="min-w-0 flex-1 truncate rounded border border-line-2 bg-surface px-2.5 py-1.5 font-mono text-sm text-ink">
          {value}
        </code>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          onClick={() => {
            void copyToClipboard(value).then(() => setCopied(true));
          }}
        >
          {copied ? 'Copied' : 'Copy'}
        </Button>
        <Button type="button" variant="ghost" size="sm" onClick={onDismiss}>
          Done
        </Button>
      </div>
    </div>
  );
}

function RoleBadge({ role }: { role: MemberRole }) {
  // A member's role, coloured for display: not an access decision.
  const tone =
    // eslint-disable-next-line no-restricted-syntax -- describes a member's role
    role === 'owner'
      ? 'bg-brand-soft text-brand-ink'
      : // eslint-disable-next-line no-restricted-syntax -- describes a member's role
        role === 'admin'
        ? 'bg-running-soft text-running-ink'
        : 'bg-neutral-soft text-ink-2';
  return (
    <span className={`rounded-full px-2 py-0.5 text-sm font-semibold ${tone}`}>
      {ROLE_LABELS[role]}
    </span>
  );
}

// -- Workspace tab ------------------------------------------------------------

function WorkspacePanel() {
  const queryClient = useQueryClient();
  const canDeleteWorkspace = useCan('delete:workspace');
  const workspace = useQuery({ queryKey: ['workspace'], queryFn: getWorkspace });
  const [name, setName] = useState('');
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (workspace.data && !dirty) setName(workspace.data.name);
  }, [workspace.data, dirty]);

  const save = useMutation({
    mutationFn: () => updateWorkspace({ name: name.trim() }),
    onSuccess: (updated) => {
      setDirty(false);
      queryClient.setQueryData(['workspace'], updated);
      void queryClient.invalidateQueries({ queryKey: ['session'] });
    },
  });

  if (workspace.isLoading) return <p className="text-sm text-ink-3">Loading…</p>;
  if (workspace.isError || !workspace.data)
    return <p className="text-sm text-danger-ink">Couldn’t load the workspace.</p>;

  const canSave = name.trim() !== '' && name.trim() !== workspace.data.name;

  return (
    <Section title="Workspace" description="The name your team sees across Tamtree.">
      <div className="p-5">
        <form
          className="mt-4 max-w-md space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (canSave) save.mutate();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="workspace-name">Name</Label>
            <Input
              id="workspace-name"
              value={name}
              onChange={(event) => {
                setName(event.target.value);
                setDirty(true);
              }}
            />
          </div>
          {save.isError && (
            <p className="text-sm text-danger-ink">
              {errorMessage(save.error, 'Could not rename the workspace.')}
            </p>
          )}
          {save.isSuccess && !dirty && <p className="text-sm text-good-ink">Saved.</p>}
          <div className="flex justify-end">
            <Button type="submit" disabled={!canSave || save.isPending}>
              {save.isPending ? 'Saving…' : 'Save changes'}
            </Button>
          </div>
        </form>
        {canDeleteWorkspace && <DeleteWorkspaceZone name={workspace.data.name} />}
      </div>
    </Section>
  );
}

/** Danger zone — owner-only, type-the-name confirm, irreversible. */
function DeleteWorkspaceZone({ name }: { name: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-8 max-w-md rounded border border-danger-ink/30 bg-danger-soft/40 p-4">
      <div className="text-sm font-semibold text-ink">Delete this workspace</div>
      <p className="mt-1 text-sm text-ink-3">
        Permanently deletes all flows, runs, credentials and history. There is no export and no
        undo.
      </p>
      <div className="mt-3">
        <Button variant="danger" size="sm" onClick={() => setOpen(true)}>
          Delete workspace…
        </Button>
      </div>
      {open && <DeleteWorkspaceDialog name={name} onClose={() => setOpen(false)} />}
    </div>
  );
}

function DeleteWorkspaceDialog({ name, onClose }: { name: string; onClose: () => void }) {
  const { deleteWorkspace } = useSessionActions();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      // `requireTypedConfirmation` has already checked the typed value against
      // this exact string — Confirm cannot fire until they match.
      const hasRemaining = await deleteWorkspace(name);
      navigate(hasRemaining ? '/dashboard' : '/login');
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : 'Could not delete the workspace.');
      setBusy(false);
    }
  }

  return (
    <ConfirmDialog
      isOpen
      onClose={onClose}
      onConfirm={() => void submit()}
      title="Delete workspace"
      description="This permanently removes everything."
      confirmLabel="Delete workspace"
      danger
      isConfirming={busy}
      error={error}
      requireTypedConfirmation={name}
    >
      <p className="text-sm text-ink-2">
        This deletes all flows, runs, credentials and history — no export, no undo.
      </p>
    </ConfirmDialog>
  );
}

// -- Members tab --------------------------------------------------------------

function RoleSelect({
  value,
  roles,
  disabled,
  onChange,
  label,
}: {
  value: MemberRole;
  roles: Role[];
  disabled?: boolean;
  onChange: (role: Role) => void;
  label: string;
}) {
  return (
    <select
      className={fieldClass}
      aria-label={label}
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value as Role)}
    >
      {/* `none` is shown for the member who has it, never offered. */}
      {value === 'none' && (
        <option value="none" disabled>
          {ROLE_LABELS.none}
        </option>
      )}
      {roles.map((role) => (
        <option key={role} value={role}>
          {ROLE_LABELS[role]}
        </option>
      ))}
    </select>
  );
}

function MembersList({ members, isOwner }: { members: Member[]; isOwner: boolean }) {
  const queryClient = useQueryClient();
  const { data: me } = useSession();
  const { leaveWorkspace } = useSessionActions();
  const navigate = useNavigate();
  const roles = assignableRoles(isOwner);
  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['members'] });

  const changeRole = useMutation({
    mutationFn: (vars: { userId: string; role: Role }) =>
      changeMemberRole(vars.userId, vars.role),
    onSuccess: invalidate,
  });
  const remove = useMutation({
    mutationFn: (userId: string) => removeMember(userId),
    onSuccess: invalidate,
  });
  const leave = useMutation({
    mutationFn: () => leaveWorkspace(),
    onSuccess: (hasRemaining) => navigate(hasRemaining ? '/dashboard' : '/login'),
  });

  return (
    <TableFrame className="mt-4">
      <Table>
        <thead>
          <Tr>
            <Th>Person</Th>
            <Th fit>Role</Th>
            <Th fit>Joined</Th>
            <Th fit />
          </Tr>
        </thead>
        <tbody>
          {members.map((member) => {
            // The *target* member's role (data), against the caller's `grant:admin`.
            // eslint-disable-next-line no-restricted-syntax -- reads another member's role
            const privileged = member.role === 'admin' || member.role === 'owner';
            const canManage = isOwner || !privileged;
            return (
              <Tr key={member.user_id}>
                <Td>
                  <div className="flex items-center gap-2.5">
                    <UserAvatar
                      id={member.user_id}
                      label={member.name || member.email}
                      avatar={member.avatar}
                    />
                    <div className="min-w-0">
                      <div className="font-medium text-ink">
                        {member.name || member.email}
                        {member.job_title && (
                          <span className="font-normal text-ink-3"> · {member.job_title}</span>
                        )}
                      </div>
                      <div className="text-sm text-ink-3">{member.email}</div>
                    </div>
                  </div>
                </Td>
                <Td fit>
                  {canManage ? (
                    <div className="max-w-[140px]">
                      <RoleSelect
                        label={`Role for ${member.email}`}
                        value={member.role}
                        roles={roles}
                        disabled={changeRole.isPending}
                        onChange={(role) =>
                          changeRole.mutate({ userId: member.user_id, role })
                        }
                      />
                    </div>
                  ) : (
                    <RoleBadge role={member.role} />
                  )}
                </Td>
                <TdDate iso={member.created_at} />
                <RowActions>
                  {member.user_id === me?.id ? (
                    <RowActionButton
                      danger
                      label="Leave workspace"
                      icon={<LogOut size={15} aria-hidden />}
                      loading={leave.isPending}
                      disabled={leave.isPending}
                      onClick={() => leave.mutate()}
                    />
                  ) : (
                    canManage && (
                      <RowActionButton
                        danger
                        label={`Remove ${member.email} from the workspace`}
                        icon={<UserMinus size={15} aria-hidden />}
                        loading={remove.isPending && remove.variables === member.user_id}
                        disabled={remove.isPending}
                        onClick={() => remove.mutate(member.user_id)}
                      />
                    )
                  )}
                </RowActions>
              </Tr>
            );
          })}
        </tbody>
      </Table>
      {(changeRole.isError || remove.isError || leave.isError) && (
        <p className="border-t border-line px-4 py-2 text-sm text-danger-ink">
          {errorMessage(
            changeRole.error ?? remove.error ?? leave.error,
            'That change wasn’t allowed.',
          )}
        </p>
      )}
    </TableFrame>
  );
}

function AddMemberForm({ isOwner }: { isOwner: boolean }) {
  const queryClient = useQueryClient();
  const roles = assignableRoles(isOwner);
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<Role>('editor');

  const add = useMutation({
    mutationFn: () => addMember({ email: email.trim(), role }),
    onSuccess: () => {
      setEmail('');
      setRole('editor');
      void queryClient.invalidateQueries({ queryKey: ['members'] });
    },
  });

  return (
    <form
      className="mt-4 flex flex-wrap items-end gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (email.trim()) add.mutate();
      }}
    >
      <div className="flex flex-1 flex-col gap-1.5" style={{ minWidth: 200 }}>
        <Label htmlFor="add-member-email">Email of an existing account</Label>
        <Input
          id="add-member-email"
          type="email"
          placeholder="teammate@company.com"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="add-member-role">Role</Label>
        <div className="w-[140px]">
          <RoleSelect
            label="Role for the new member"
            value={role}
            roles={roles}
            onChange={setRole}
          />
        </div>
      </div>
      <Button type="submit" disabled={add.isPending || !email.trim()}>
        Add member
      </Button>
      {add.isError && (
        <p className="w-full text-sm text-danger-ink">
          {errorMessage(add.error, 'Could not add that member.')}
        </p>
      )}
    </form>
  );
}

function InvitesPanel({ isOwner }: { isOwner: boolean }) {
  const queryClient = useQueryClient();
  const roles = assignableRoles(isOwner);
  const invites = useQuery({ queryKey: ['invites'], queryFn: listInvites });
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<Role>('editor');
  const [created, setCreated] = useState<InviteCreated | null>(null);

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['invites'] });

  const create = useMutation({
    mutationFn: () => createInvite({ email: email.trim(), role }),
    onSuccess: (invite) => {
      setCreated(invite);
      setEmail('');
      setRole('editor');
      invalidate();
    },
  });
  const revoke = useMutation({
    mutationFn: (inviteId: string) => revokeInvite(inviteId),
    onSuccess: invalidate,
  });

  const inviteLink = created
    ? `${window.location.origin}/register?invite=${created.token}`
    : '';

  const pending = (invites.data?.items ?? []).filter(
    (invite) => !invite.accepted_at && !invite.revoked_at,
  );

  const inviteStatus = (invite: Invite): string => {
    if (invite.accepted_at) return 'Accepted';
    if (invite.revoked_at) return 'Revoked';
    if (new Date(invite.expires_at).getTime() < Date.now()) return 'Expired';
    return 'Pending';
  };

  return (
    <Section
      title="Invite links"
      description="Send a one-time link that lets someone create an account and join this workspace."
    >
      <div className="p-5">
        <form
          className="mt-4 flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (email.trim()) create.mutate();
          }}
        >
          <div className="flex flex-1 flex-col gap-1.5" style={{ minWidth: 200 }}>
            <Label htmlFor="invite-email">Email</Label>
            <Input
              id="invite-email"
              type="email"
              placeholder="new.teammate@company.com"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="invite-role">Role</Label>
            <div className="w-[140px]">
              <RoleSelect label="Role for the invite" value={role} roles={roles} onChange={setRole} />
            </div>
          </div>
          <Button type="submit" disabled={create.isPending || !email.trim()}>
            Create invite
          </Button>
          {create.isError && (
            <p className="w-full text-sm text-danger-ink">
              {errorMessage(create.error, 'Could not create the invite.')}
            </p>
          )}
        </form>

        {created && (
          <SecretReveal
            label={`Invite link for ${created.email}`}
            value={inviteLink}
            hint="Copy it now — this link is shown only once. It expires and can be used a single time."
            onDismiss={() => setCreated(null)}
          />
        )}

        <div className="mt-5">
          <h3 className="text-sm font-semibold text-ink-2">Pending invites</h3>
          {invites.isLoading && <p className="mt-2 text-sm text-ink-3">Loading…</p>}
          {!invites.isLoading && pending.length === 0 && (
            <p className="mt-2 text-sm text-ink-3">No pending invites.</p>
          )}
          {pending.length > 0 && (
            <ul className="mt-2 divide-y divide-line rounded border border-line">
              {pending.map((invite) => (
                <li key={invite.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
                  <div>
                    <span className="text-sm font-medium text-ink">{invite.email}</span>
                    <span className="ml-2 text-sm text-ink-3">
                      {ROLE_LABELS[invite.role]} · {inviteStatus(invite)} · expires{' '}
                      <Timestamp iso={invite.expires_at} format="date" />
                    </span>
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={revoke.isPending}
                    onClick={() => revoke.mutate(invite.id)}
                  >
                    Revoke
                  </Button>
                </li>
              ))}
            </ul>
          )}
      </div>
      </div>
    </Section>
  );
}

function MembersPanel({ isOwner }: { isOwner: boolean }) {
  const members = useQuery({ queryKey: ['members'], queryFn: listMembers });
  const [comparingRoles, setComparingRoles] = useState(false);

  return (
    <div className="space-y-6">
      <RoleGuideDialog isOpen={comparingRoles} onClose={() => setComparingRoles(false)} />
      <Section
        title="Members"
        description="Who can see and change things in this workspace, and what they’re allowed to do."
        actions={
          <Button variant="secondary" size="sm" onClick={() => setComparingRoles(true)}>
            Compare roles
          </Button>
        }
      >
        <div className="p-5">
          {members.isLoading && <p className="mt-4 text-sm text-ink-3">Loading…</p>}
          {members.isError && (
            <p className="mt-4 text-sm text-danger-ink">Couldn’t load members.</p>
          )}
          {members.data && <MembersList members={members.data.items} isOwner={isOwner} />}
          <div className="mt-6 border-t border-line pt-4">
            <h3 className="text-sm font-semibold text-ink-2">Add an existing account</h3>
            <p className="mt-0.5 text-sm text-ink-3">
              Already has a Tamtree account on this instance? Add them straight away. Otherwise, send
              an invite link below.
            </p>
            <AddMemberForm isOwner={isOwner} />
        </div>
        </div>
      </Section>
      <InvitesPanel isOwner={isOwner} />
    </div>
  );
}

// -- API keys tab -------------------------------------------------------------

const KEY_EXPIRY_CHOICES: { label: string; days: number | null }[] = [
  { label: 'Never', days: null },
  { label: '7 days', days: 7 },
  { label: '30 days', days: 30 },
  { label: '90 days', days: 90 },
];

type KeyPreset = 'custom' | 'mcp';

function CreateKeyForm({ onCreated }: { onCreated: (key: ApiKeyCreated) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState('');
  const [scopes, setScopes] = useState<string[]>(DEFAULT_KEY_SCOPES);
  const catalogue = useQuery({
    queryKey: ['authz-roles'],
    queryFn: listRolePermissions,
    staleTime: Infinity,
  });
  const extraGroups = extraScopeGroups(catalogue.data?.permissions ?? []);
  const [preset, setPreset] = useState<KeyPreset>('custom');
  const [expiryDays, setExpiryDays] = useState<number | null>(null);

  const choosePreset = (next: KeyPreset) => {
    setPreset(next);
    if (next === 'mcp') {
      setScopes(MCP_PRESET_SCOPES);
      setExpiryDays(MCP_PRESET_EXPIRY_DAYS);
      if (!name.trim()) setName('Claude (MCP)');
    } else {
      setScopes(DEFAULT_KEY_SCOPES);
      setExpiryDays(null);
    }
  };

  const create = useMutation({
    mutationFn: () =>
      createKey({
        name: name.trim(),
        scopes,
        expires_in_days: expiryDays,
      }),
    onSuccess: (key) => {
      onCreated(key);
      setName('');
      setScopes(DEFAULT_KEY_SCOPES);
      setPreset('custom');
      setExpiryDays(null);
      void queryClient.invalidateQueries({ queryKey: ['api-keys'] });
    },
  });

  const toggleScope = (scope: string) =>
    setScopes((current) =>
      current.includes(scope) ? current.filter((s) => s !== scope) : [...current, scope],
    );

  return (
    <form
      className="mt-4 space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (name.trim() && scopes.length) create.mutate();
      }}
    >
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Key preset">
        <span className="text-sm font-semibold text-ink">Start from</span>
        <Button
          type="button"
          size="sm"
          variant={preset === 'custom' ? 'secondary' : 'ghost'}
          aria-pressed={preset === 'custom'}
          onClick={() => choosePreset('custom')}
        >
          Custom
        </Button>
        <Button
          type="button"
          size="sm"
          variant={preset === 'mcp' ? 'secondary' : 'ghost'}
          aria-pressed={preset === 'mcp'}
          onClick={() => choosePreset('mcp')}
        >
          Claude / MCP
        </Button>
      </div>
      {preset === 'mcp' && (
        <p className="max-w-xl text-sm text-ink-3">
          For an AI agent on <code className="font-mono">/v1/mcp</code>: it can build and test
          drafts, run workflows and ask you for credentials. It cannot publish, change
          settings or manage keys unless you tick those below, and it never sees a secret.
        </p>
      )}
      <div className="flex max-w-md flex-col gap-1.5">
        <Label htmlFor="key-name">Name</Label>
        <Input
          id="key-name"
          placeholder="Zapier integration"
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
      </div>
      <fieldset>
        <legend className="text-sm font-semibold text-ink">What can this key do?</legend>
        <div className="mt-2 grid gap-2 sm:grid-cols-2">
          {KEY_SCOPES.map((scope) => (
            <Checkbox
              key={scope}
              className="rounded border border-line px-3 py-2"
              checked={scopes.includes(scope)}
              onChange={() => toggleScope(scope)}
              aria-label={SCOPE_LABELS[scope]}
              label={
                <>
                  {SCOPE_LABELS[scope]}{' '}
                  <code className="font-mono text-sm text-ink-3">{scope}</code>
                </>
              }
            />
          ))}
        </div>
      </fieldset>
      {extraGroups.map(([area, permissions]) => (
        <fieldset key={area}>
          <legend className="text-sm font-semibold text-ink">{area}</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            {permissions.map((permission) => (
              <Checkbox
                key={permission.name}
                className="rounded border border-line px-3 py-2"
                checked={scopes.includes(permission.name)}
                onChange={() => toggleScope(permission.name)}
                aria-label={permission.description}
                label={
                  <>
                    {permission.description}{' '}
                    <code className="font-mono text-sm text-ink-3">{permission.name}</code>
                  </>
                }
              />
            ))}
          </div>
        </fieldset>
      ))}
      <div className="flex max-w-xs flex-col gap-1.5">
        <Label htmlFor="key-expiry">Expires</Label>
        <select
          id="key-expiry"
          className={fieldClass}
          value={expiryDays ?? ''}
          onChange={(event) =>
            setExpiryDays(event.target.value === '' ? null : Number(event.target.value))
          }
        >
          {KEY_EXPIRY_CHOICES.map((choice) => (
            <option key={choice.label} value={choice.days ?? ''}>
              {choice.label}
            </option>
          ))}
        </select>
      </div>
      {create.isError && (
        <p className="text-sm text-danger-ink">
          {errorMessage(create.error, 'Could not create the key.')}
        </p>
      )}
      <div className="flex justify-end">
        <Button type="submit" disabled={create.isPending || !name.trim() || !scopes.length}>
          Create key
        </Button>
      </div>
    </form>
  );
}

function KeysPanel() {
  const queryClient = useQueryClient();
  const keys = useQuery({ queryKey: ['api-keys'], queryFn: listKeys });
  const catalogue = useQuery({
    queryKey: ['authz-roles'],
    queryFn: listRolePermissions,
    staleTime: Infinity,
  });
  const [created, setCreated] = useState<ApiKeyCreated | null>(null);

  const revoke = useMutation({
    mutationFn: (keyId: string) => revokeKey(keyId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['api-keys'] }),
  });

  const keyLine = (key: ApiKey) => {
    const permissions = catalogue.data?.permissions ?? [];
    const scopes = key.scopes.map((s) => scopeLabel(s, permissions)).join(', ');
    const used = key.last_used_at
      ? `last used ${relativeTime(key.last_used_at)}`
      : 'never used';
    const expiry = key.expires_at
      ? isExpired(key)
        ? `expired ${relativeTime(key.expires_at)}`
        : `expires ${formatTimestamp(key.expires_at)}`
      : null;
    return [scopes, used, expiry].filter(Boolean).join(' · ');
  };

  return (
    <Section
      title="API keys"
      description="Keys authenticate your own apps and scripts against the Tamtree API. Each key is shown once at creation and scoped to exactly what it needs."
    >
      <div className="p-5">
        {created && (
          <SecretReveal
            label={`Key “${created.name}” created`}
            value={created.key}
            hint="Copy it now — the full key is shown only once and can’t be retrieved later."
            onDismiss={() => setCreated(null)}
          />
        )}

        {keys.isLoading && <p className="mt-4 text-sm text-ink-3">Loading…</p>}
        {keys.isError && <p className="mt-4 text-sm text-danger-ink">Couldn’t load keys.</p>}
        {keys.data && keys.data.items.length === 0 && (
          <p className="mt-4 text-sm text-ink-3">No API keys yet.</p>
        )}
        {keys.data && keys.data.items.length > 0 && (
          <ul className="mt-4 divide-y divide-line rounded border border-line">
            {keys.data.items.map((key) => {
              const revoked = key.revoked_at !== null;
              const expired = !revoked && isExpired(key);
              return (
                <li key={key.id} className="flex items-center justify-between gap-3 px-4 py-3">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium text-ink">{key.name}</span>
                      <code className="font-mono text-sm text-ink-3">{key.prefix}…</code>
                      {revoked ? (
                        <span className="rounded-full bg-neutral-soft px-2 py-0.5 text-sm font-semibold text-ink-2">
                          Revoked
                        </span>
                      ) : expired ? (
                        <span className="rounded-full bg-warn-soft px-2 py-0.5 text-sm font-semibold text-warn-ink">
                          Expired
                        </span>
                      ) : (
                        <span className="rounded-full bg-good-soft px-2 py-0.5 text-sm font-semibold text-good-ink">
                          Active
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 text-sm text-ink-3">{keyLine(key)}</div>
                  </div>
                  {!revoked && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={revoke.isPending}
                      onClick={() => revoke.mutate(key.id)}
                    >
                      Revoke
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}

        <div className="mt-6 border-t border-line pt-4">
          <h3 className="text-sm font-semibold text-ink-2">Create a key</h3>
          <CreateKeyForm onCreated={setCreated} />
      </div>
      </div>
    </Section>
  );
}

// -- Code security tab (egress policy) ----------------------------------

/**
 * The workspace bound on Code-node internet access. Admin-only, and framed as a
 * tightening: the default is "no restriction", and turning the bound on is what
 * closes the accepted risk at `network: full`. A node still picks its own level;
 * this caps what that choice is allowed to be.
 */
function CodeSecurityPanel() {
  const queryClient = useQueryClient();
  const policy = useQuery({ queryKey: ['code-egress-policy'], queryFn: getCodeEgressPolicy });

  // Local edit state, seeded from the server and only while the user hasn't
  // started editing — the same dirty-guard the Workspace tab uses.
  const [allowFull, setAllowFull] = useState(true);
  const [hosts, setHosts] = useState('');
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (policy.data && !dirty) {
      setAllowFull(policy.data.allow_full);
      setHosts(policy.data.allowed_hosts.join('\n'));
    }
  }, [policy.data, dirty]);

  const parsedHosts = () =>
    hosts
      .split(/[\n,]/)
      .map((h) => h.trim())
      .filter(Boolean);

  const save = useMutation({
    mutationFn: () => setCodeEgressPolicy({ allowed_hosts: parsedHosts(), allow_full: allowFull }),
    onSuccess: (updated) => {
      setDirty(false);
      queryClient.setQueryData(['code-egress-policy'], updated);
    },
  });

  const clear = useMutation({
    mutationFn: clearCodeEgressPolicy,
    onSuccess: () => {
      setDirty(false);
      void queryClient.invalidateQueries({ queryKey: ['code-egress-policy'] });
    },
  });

  if (policy.isLoading) return <p className="text-sm text-ink-3">Loading…</p>;
  if (policy.isError || !policy.data)
    return <p className="text-sm text-danger-ink">Couldn’t load the policy.</p>;

  const restricted = policy.data.restricted;

  return (
    <Section
      title="Code internet access"
      description="Limit what the internet a Code step can reach across this workspace. A step still chooses its own level — this caps what it’s allowed to pick."
    >
      <div className="p-5">
        <div className="mt-4 max-w-xl space-y-5">
          <div
            className={`rounded border px-3 py-2 text-sm ${
              restricted
                ? 'border-line bg-surface-2 text-ink-2'
                : 'border-warn bg-warn-soft text-ink-2'
            }`}
          >
            {restricted
              ? 'A bound is set. New or edited steps must stay within it.'
              : 'No bound is set yet — steps may request full internet access. Set one below to restrict them.'}
          </div>

          {/* `accent-brand` on a raw box hands the drawing to the browser and
              gives up the border, radius and focus halo the rest of the form
              uses — the exact case `Checkbox` was extracted for. */}
          <Checkbox
            label="Allow full internet access"
            description="When off, a step can only reach the websites you list below — the “Full access” option is refused when a flow is saved or run."
            checked={allowFull}
            onChange={(event) => {
              setAllowFull(event.target.checked);
              setDirty(true);
            }}
          />

          <Field
            htmlFor="egress-hosts"
            label="Allowed websites"
            hint="One host per line. A step’s allow-list may only use these (a subdomain of a listed domain counts). Leave empty to allow any host a step lists."
          >
            {(field) => (
              <Textarea
                {...field}
                rows={4}
                value={hosts}
                onChange={(event) => {
                  setHosts(event.target.value);
                  setDirty(true);
                }}
                placeholder={'api.example.com\nhooks.slack.com'}
                className="font-mono"
              />
            )}
          </Field>

          {save.isError && (
            <p className="text-sm text-danger-ink">
              {errorMessage(save.error, 'Could not save the policy.')}
            </p>
          )}
          {save.isSuccess && !dirty && <p className="text-sm text-good-ink">Saved.</p>}

          <div className="flex items-center justify-between">
            {restricted ? (
              <Button
                type="button"
                variant="ghost"
                onClick={() => clear.mutate()}
                disabled={clear.isPending}
              >
                {clear.isPending ? 'Removing…' : 'Remove restriction'}
              </Button>
            ) : (
              <span />
            )}
            <Button type="button" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
              {save.isPending ? 'Saving…' : 'Save policy'}
            </Button>
          </div>
      </div>
      </div>
    </Section>
  );
}

/**
 * The workspace switch for the `code_run` built-in. On by default (code
 * execution is built in); with it off, no agent can switch `code_run` on, and agents that already have it
 * stop running code at their next call. Saved as soon as it is changed, and
 * audited as `workspace.update`.
 */
function AgentCodePanel() {
  const queryClient = useQueryClient();
  const workspace = useQuery({ queryKey: ['workspace'], queryFn: getWorkspace });
  const save = useMutation({
    mutationFn: (allowed: boolean) => updateWorkspace({ agents_may_run_code: allowed }),
    onSuccess: (updated) => {
      queryClient.setQueryData(['workspace'], updated);
      void queryClient.invalidateQueries({ queryKey: ['agents', 'builtin-tools'] });
    },
  });

  if (workspace.isLoading || !workspace.data) return null;
  const allowed = Boolean(workspace.data.agents_may_run_code);

  return (
    <Section
      title="Agents running code"
      description="Whether agents may use Run code: short Python programs for exact sums and reshaping data."
    >
      <div className="max-w-xl space-y-3 p-5">
        <Checkbox
          label="Agents may run code"
          description="Lets an agent’s author switch on Run code. The code runs in a sandbox with no internet access, no stored secrets and no package installs, and every run is recorded on the run."
          checked={allowed}
          disabled={save.isPending}
          onChange={(event) => save.mutate(event.target.checked)}
        />
        {save.isError && (
          <p className="text-sm text-danger-ink">
            {errorMessage(save.error, 'Could not change the setting.')}
          </p>
        )}
      </div>
    </Section>
  );
}

// -- Community catalog tab (Wave C) ---------------------------------------

/**
 * The setting, and its copy is a **product commitment**: the spec says in
 * as many words not to paraphrase it into something vaguer. The privacy
 * sentence is the reason the feature is allowed to exist at all — the index is
 * fetched with a bare GET carrying no query string, no headers and nothing
 * derived from this workspace (asserted by a test that may not be
 * weakened), and readiness is computed here rather than asked for. Every
 * clause below is a claim the code keeps. If you change the code so one stops
 * being true, change the code back.
 *
 * The registry host is read from the configuration rather than hard-coded into
 * the sentence: an enterprise pointing at its own mirror must not be told
 * Tamtree is fetching from `registry.tamtree.dev`, because it is not.
 */
function CommunityCatalogPanel() {
  const queryClient = useQueryClient();
  const config = useQuery({ queryKey: ['registry-config'], queryFn: getRegistryConfig });

  const [url, setUrl] = useState('');
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (config.data && !dirty) setUrl(config.data.url_is_override ? config.data.url : '');
  }, [config.data, dirty]);

  const save = useMutation({
    mutationFn: (next: { enabled: boolean; url?: string | null }) => putRegistryConfig(next),
    onSuccess: (updated) => {
      setDirty(false);
      queryClient.setQueryData(['registry-config'], updated);
      // The catalog page renders a different set of tabs either way, and the
      // server only fetches an index once the flag is on.
      void queryClient.invalidateQueries({ queryKey: ['template-catalog'] });
    },
  });

  if (config.isLoading) return <p className="text-sm text-ink-3">Loading…</p>;
  if (config.isError || !config.data)
    return <p className="text-sm text-danger-ink">Couldn’t load the community catalog setting.</p>;

  const { enabled, default_url: defaultUrl } = config.data;
  const host = registryHost(config.data.url) ?? registryHost(defaultUrl) ?? 'the registry';

  return (
    <Section
      title="Community catalog"
      description="Templates published by verified vendors and the community, browsed from this instance."
    >
      <div className="max-w-xl space-y-5 p-5">
        <div className="flex items-center gap-2 text-sm">
          <span className="font-semibold text-ink">Community catalog</span>
          <span className="text-ink-3">—</span>
          <span className={enabled ? 'font-medium text-good-ink' : 'text-ink-2'}>
            {enabled ? 'on' : 'off'}
          </span>
        </div>

        {/* verbatim but for the host. Do not soften "Nothing about
            your workspace is sent" into "we don't collect personal data" or
            any other hedge — the specific list is the promise. */}
        <p className="text-sm text-ink-2">
          Browse templates published by verified vendors and the community. When this is on,
          Tamtree fetches a public catalog file from <code className="font-mono">{host}</code>.{' '}
          <strong className="font-semibold text-ink">Nothing about your workspace is sent</strong> —
          not what you install, not what you search for, not that you exist. Whether a template
          fits your workspace is worked out here, on this instance.
        </p>

        <Field
          htmlFor="registry-url"
          label="Registry URL (advanced)"
          hint={`Point this workspace at your own mirror — which is also how an air-gapped organisation gets a private catalog. Leave it empty to use ${defaultUrl}.`}
        >
          {(field) => (
            <Input
              {...field}
              value={url}
              onChange={(event) => {
                setUrl(event.target.value);
                setDirty(true);
              }}
              placeholder={defaultUrl}
              className="font-mono"
            />
          )}
        </Field>

        {save.isError && (
          <p className="text-sm text-danger-ink">
            {errorMessage(save.error, 'Could not save the setting.')}
          </p>
        )}
        {save.isSuccess && !dirty && <p className="text-sm text-good-ink">Saved.</p>}

        <div className="flex items-center justify-between gap-3">
          <Button
            type="button"
            variant={enabled ? 'secondary' : 'primary'}
            onClick={() => save.mutate({ enabled: !enabled, url: url.trim() || null })}
            disabled={save.isPending}
          >
            {save.isPending ? 'Saving…' : enabled ? 'Turn off' : 'Turn on'}
          </Button>
          <Button
            type="button"
            variant="ghost"
            onClick={() => save.mutate({ enabled, url: url.trim() || null })}
            disabled={!dirty || save.isPending}
          >
            Save registry URL
          </Button>
        </div>
      </div>
    </Section>
  );
}

/** The host out of a registry URL, for the sentence above. Returns `null`
 *  rather than throwing on a malformed stored value — the setting is editable
 *  and a half-typed URL must not blank the page. */
function registryHost(value: string): string | null {
  try {
    return new URL(value).host;
  } catch {
    return null;
  }
}

// -- Audit tab ----------------------------------------------------------------

function AuditPanel() {
  const first = useQuery({ queryKey: ['audit'], queryFn: () => listAudit() });
  const [extra, setExtra] = useState<AuditEntry[]>([]);
  const [before, setBefore] = useState<string | null | undefined>(undefined);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState(false);

  useEffect(() => {
    if (first.data) setBefore(first.data.next_before);
  }, [first.data]);

  const entries = [...(first.data?.items ?? []), ...extra];

  const loadMore = async () => {
    if (!before) return;
    setLoadingMore(true);
    setMoreError(false);
    try {
      const page = await listAudit({ before });
      setExtra((current) => [...current, ...page.items]);
      setBefore(page.next_before);
    } catch {
      setMoreError(true);
    } finally {
      setLoadingMore(false);
    }
  };

  return (
    <Section
      title="Audit log"
      description="Every configuration change and approval in this workspace, newest first."
    >
      <div className="p-5">
        {first.isLoading && <p className="mt-4 text-sm text-ink-3">Loading…</p>}
        {first.isError && <p className="mt-4 text-sm text-danger-ink">Couldn’t load the audit log.</p>}
        {first.data && entries.length === 0 && (
          <p className="mt-4 text-sm text-ink-3">Nothing recorded yet.</p>
        )}
        {entries.length > 0 && (
          <TableFrame className="mt-4">
            <Table>
              <thead>
                <Tr>
                  <Th>Action</Th>
                  <Th>Who</Th>
                  <Th>Target</Th>
                  <Th fit>Outcome</Th>
                  <Th fit>When</Th>
                </Tr>
              </thead>
              <tbody>
                {entries.map((entry) => (
                  <Tr key={entry.id}>
                    <Td className="font-mono text-ink">{entry.action}</Td>
                    <Td className="text-ink-2">
                      {entry.actor_name || entry.actor_user_id || 'System'}
                      {entry.actor_role && (
                        <span className="ml-1 text-sm text-ink-3">({entry.actor_role})</span>
                      )}
                    </Td>
                    <Td>
                      {entry.target_type}
                      {entry.target_id ? ` · ${entry.target_id.slice(0, 8)}` : ''}
                    </Td>
                    <Td fit>
                      <span
                        className={
                          entry.outcome === 'denied' || entry.outcome === 'error'
                            ? 'text-danger-ink'
                            : 'text-ink-2'
                        }
                      >
                        {entry.outcome}
                      </span>
                    </Td>
                    <TdDate iso={entry.created_at} />
                  </Tr>
                ))}
              </tbody>
            </Table>
          </TableFrame>
        )}
        {moreError && (
          <p className="mt-3 text-sm text-danger-ink">Couldn’t load more — try again.</p>
        )}
        {before && (
          <div className="mt-4">
            <Button variant="ghost" size="sm" disabled={loadingMore} onClick={() => void loadMore()}>
              {loadingMore ? 'Loading…' : 'Load more'}
            </Button>
          </div>
        )}
      </div>
    </Section>
  );
}

// -- Page ---------------------------------------------------------------------

function AdminOnly() {
  return (
    <div className={LIST_PAGE_FRAME}>
      <EmptyState
        icon={Lock}
        title="This setting is admin-only"
        detail="Ask a workspace admin or owner to change members, API keys, or workspace details for you."
      />
    </div>
  );
}

/* Meridian's reference pages, moved off the sidebar. Same static
   `import.meta.env.DEV` guard as their routes in `App.tsx`, so neither the cards
   nor the pages exist in a production build. They are design reference, not
   workspace configuration, so they get their own band on the hub rather than
   sitting between Members and Budgets. */
const DEV_CARDS: HubCard[] = [
  {
    to: '/foundations',
    title: 'Foundations',
    description: 'The colour, type, spacing and component reference this UI is built from.',
    icon: Palette,
  },
  {
    to: '/foundations/list',
    title: 'Sample listing',
    description: 'The benchmark every listing page is measured against.',
    icon: List,
  },
  {
    to: '/foundations/form',
    title: 'Sample form',
    description: 'The benchmark every detail and edit page is measured against.',
    icon: SquarePen,
  },
];

/**
 * One hub card. `NavCard` is the base component for exactly this — a card that
 * says "go here" — so the hub composes it rather than dressing up a record card.
 * See `components/ui/nav-card.tsx` for why it is not `EntityCard`.
 */
function SettingsCard({ card }: { card: HubCard }) {
  return (
    <NavCard to={card.to} icon={card.icon} title={card.title} description={card.description} />
  );
}

/**
 * The hub reads as a listing, so it is built like one: its own `PageHeader`
 * carries the <h1>, and it hands the shell no header state at all — which is
 * what makes the bar render the plain route trail every listing gets,
 * "Home › Settings", rather than a second copy of the title.
 */
function SettingsHub({ cards, isAdmin }: { cards: HubCard[]; isAdmin: boolean }) {
  return (
    /* `LIST_PAGE_FRAME`, the frame every listing uses: centred, capped at
       1344px. A bare `p-8` plus a `max-w-6xl` grid left the hub hugging the
       left edge on a wide screen while every other page sat centred. */
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Settings"
        lede="Workspace, people, keys, spend and traces."
        docs="user-guide/workspace/settings"
      />

      <CardGrid className="mt-7" minWidth="20rem">
        {cards.map((card) => (
          <SettingsCard key={card.to} card={card} />
        ))}
      </CardGrid>

      {import.meta.env.DEV && (
        <>
          <h2 className="mt-9 text-sm font-medium text-ink-3">Design reference</h2>
          <CardGrid className="mt-3" minWidth="20rem">
            {DEV_CARDS.map((card) => (
              <SettingsCard key={card.to} card={card} />
            ))}
          </CardGrid>
        </>
      )}

      {!isAdmin && (
        <Notice
          className="mt-6 max-w-2xl"
          tone="info"
          title="The rest of Settings is admin-only"
        >
          Spend and traces are readable by everyone in the workspace. Members, API keys, code
          security and workspace details need an admin or owner.
        </Notice>
      )}
    </div>
  );
}

/** One section, opened at its own URL under `/settings`. */
function SettingsSection({
  section,
  isOwner,
}: {
  section: SettingsSectionDef;
  isOwner: boolean;
}) {
  /* The hero below carries the <h1>, so the bar shows the trail rather than a
     second title: "Home › Settings › Members". */
  usePageHeader({ title: section.title, back: SETTINGS_ROOT });

  return (
    /* The same centred frame as the hub, so moving between Settings and a
       section does not shift the header sideways. The body takes the frame's
       width like a listing's does; a form inside a section caps its own
       measure (`max-w-md`), so only tables use the extra width. */
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        back={{ to: SETTINGS_ROOT, label: 'Settings' }}
        title={section.title}
        lede={section.lede}
        docs={section.docs}
      />
      <div className="mt-6">{section.render(isOwner)}</div>
    </div>
  );
}

export function SettingsPage() {
  const { isLoading } = useSession();
  const isAdmin = useCan('write:settings');
  const isOwner = useCan('grant:admin'); // assigning admin and owner
  const { pathname } = useLocation();

  /* Each branch below owns its own heading — `usePageHeader` lives in
     `SettingsSection`, so it stays an unconditional hook call there rather than
     a conditional one here. */
  const slug = sectionSlug(pathname);
  const section = slug ? SECTIONS[slug] : undefined;

  if (isLoading) return <p className={`${LIST_PAGE_FRAME} text-sm text-ink-3`}>Loading…</p>;

  /* An unknown slug is the hub, not a 404: `/settings/anything` is a URL people
     type and edit, and the hub is the honest answer to "not that". */
  if (!section) {
    return <SettingsHub cards={hubCards(isAdmin)} isAdmin={isAdmin} />;
  }
  if (!isAdmin) return <AdminOnly />;

  return <SettingsSection section={section} isOwner={isOwner} />;
}
