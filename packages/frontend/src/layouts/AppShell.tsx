/**
 * Studio chrome, matched to the demo shell (demo/v2.0/assets/shell.js):
 * sidebar with the tree logo + workspace name, grouped route-map nav, and a
 * footer user block; topbar with breadcrumb, ⌘K searchbox, theme toggle, and
 * help. Later routes (inbox, templates, feedback, credentials, widgets) join
 * their groups as their phases land.
 */

import {
  Check,
  ChevronDown,
  ChevronRight,
  ChevronsUpDown,
  CircleHelp,
  Loader2,
  LogOut,
  Menu,
  Moon,
  Plus,
  Search,
  Settings,
  Sun,
  type LucideIcon,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  Suspense,
  useRef,
  useState,
} from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router';

import { AskBubble } from '../ask/AskBubble';
import { AskDrawer } from '../ask/AskDrawer';
import type { AskRequest } from '../ask/request';
import { extensionSettingsSections } from '../ext/registry';
import { TamtreeMark } from '../components/brand/TamtreeMark';
import { UserAvatar } from '../components/UserAvatar';
import { saveThemeChoice } from '../lib/api/account';
import { ApiError } from '../lib/api/api';
import { DOCS_BASE, docsUrl } from '../lib/docs';
import { setDisplayPreferences } from '../lib/ui/format';
import { cn } from '../lib/ui/utils';
import { useSession, useSessionActions, useWorkspaceGuard, useWorkspaces, useCan } from '../lib/session';
import { useCollapsedGroups } from '../lib/nav-groups';
import { startPath } from '../lib/start-pages';
import {
  activeGroupLabel,
  isItemActive,
  matchesPath,
  navGroups,
  visibleGroups,
  type NavGroup,
  type NavItem,
} from './nav-map';
import { adoptAccountTheme, useTheme } from '../lib/ui/theme';
import { GlobalSearch } from './GlobalSearch';
import { OPEN_GLOBAL_SEARCH } from '../lib/api/search';
import { Button, Field, Input, Modal, Popover, PopoverContent, PopoverTrigger, SlidePanel } from '../components/ui';

const ROLE_LABEL: Record<string, string> = {
  owner: 'Owner',
  admin: 'Admin',
  editor: 'Editor',
  viewer: 'Viewer',
};

function roleLabel(role: string | undefined): string {
  return (role && ROLE_LABEL[role]) || role || '';
}

/* Every foldable group starts folded. Read when the shell mounts, not when this
   module loads, so a group an extension registered is counted. */
function defaultCollapsed(): string[] {
  return navGroups()
    .filter((g) => g.collapsible)
    .map((g) => g.label);
}

function initialsOf(name: string, email: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  if (parts.length === 1 && parts[0]) return parts[0].slice(0, 2).toUpperCase();
  return email.slice(0, 2).toUpperCase();
}

/** The workflow canvas, which owns ⌘K for its command palette. */
function isEditorRoute(pathname: string): boolean {
  return /^\/flows\/[^/]+\/edit\/?$/.test(pathname);
}

/**
 * How much application the shell shows (phase-4).
 *
 * The editor was the only route paying the full shell's price — a 232px rail of
 * twenty destinations and a 52px header of global search/theme/help — while the
 * thing you came for, the canvas, got what was left. Every comparable builder
 * (n8n, Zapier, Make) treats its editor as a **takeover**: app navigation goes
 * away, one slim bar stays, every panel is on demand.
 *
 * - `full` — every other route, unchanged.
 * - `editor` — 60px icon rail (`--rail-w-collapsed`, defined for this since the
 *   shell was written and referenced by nothing until now), no header row. The
 *   header's contents are not lost: the editor's own toolbar grows a back-crumb
 *   and folds theme/help into its ⋯ menu.
 * - `focus` — no rail and no header at all. The editor's landing state:
 *   chrome becomes floating pills over the canvas.
 *
 * Route-driven, with the page able to override — the same opt-in-context shape
 * as `usePageHeader`, deliberately not a per-page CSS hack. A page that never
 * calls `useShellMode` gets the route's answer, which for `/flows/:id/edit` is
 * `editor` and everywhere else is `full`.
 */
export type ShellMode = 'full' | 'editor' | 'focus';

function routeShellMode(pathname: string): ShellMode {
  return isEditorRoute(pathname) ? 'editor' : 'full';
}

export const ShellModeContext = createContext<(mode: ShellMode | null) => void>(() => {});

/** Override the route's shell mode for as long as the calling page is mounted.
 *  `null` hands it back. */
export function useShellMode(mode: ShellMode | null) {
  const setShellMode = useContext(ShellModeContext);
  useEffect(() => {
    setShellMode(mode);
    return () => setShellMode(null);
  }, [setShellMode, mode]);
}

/** The sidebar label a route sits under — the bar's own crumb when a page sets
 *  no header, and the listing crumb of every `back` page's breadcrumb. */
function crumbFor(pathname: string): string {
  // Before the `/settings` prefix, which would otherwise claim it.
  if (pathname.startsWith('/account')) return 'Your account';
  if (pathname.startsWith('/confirm-email')) return 'Confirm email';
  // A settings page of its own (Observability is one) is labelled as itself.
  for (const section of extensionSettingsSections()) {
    if (matchesPath(pathname, `/settings/${section.path}`)) return section.label;
  }
  if (pathname.startsWith('/settings')) return 'Settings';
  if (pathname.startsWith('/budgets')) return 'Budgets';
  if (pathname.startsWith('/credentials')) return 'Credentials';
  if (pathname.startsWith('/model-collections')) return 'Model collections';
  if (pathname.startsWith('/proposals')) return 'Suggested fixes';
  // The foundations pages carry their own in-page <h1> (they don't call
  // `usePageHeader`), so the bar shows where you are and nothing more.
  if (pathname.startsWith('/foundations')) return 'Foundations';
  for (const group of navGroups()) {
    for (const item of group.items) {
      if (pathname === item.to || pathname.startsWith(`${item.to}/`)) return item.label;
    }
  }
  return 'Tamtree';
}

export interface Crumb {
  to: string;
  label: string;
  /** Router state to hand the target. Used by the editor's drill-in trail,
   *  where going back to a parent restores the canvas viewport you left — that
   *  is about this tab's scroll position, so it travels in state rather than
   *  in the URL the way `?node=` does. */
  state?: unknown;
}

/** The route every trail starts from — the same entry as the sidebar's first
 *  nav item, by the same name. */
const HOME: Crumb = { to: '/dashboard', label: 'Home' };

/**
 * The crumbs *in front of* the page's own — Home, then the listing the page
 * hangs under. Every one of them is a link; the page's own crumb is not, and
 * is appended by whoever renders this.
 *
 * Home leads because a breadcrumb that starts at the listing says where you
 * came from but not where that sits, and the trail is the one place in the
 * shell that says so. A page whose `back` *is* Home stops at one crumb rather
 * than rendering "Home › Home".
 *
 * Exported because `test/header-harness` renders the same trail, and a harness
 * that builds its crumbs differently tests the harness.
 */
export function parentCrumbs(back: string): Crumb[] {
  if (back === HOME.to) return [HOME];
  return [HOME, { to: back, label: crumbFor(back) }];
}

/** The same, for a page the shell knows only by its URL — a listing. One crumb
 *  shorter, since the listing *is* the leaf. Home is already home, so it does
 *  not precede itself. */
function routeCrumbs(pathname: string): Crumb[] {
  return pathname.startsWith(HOME.to) ? [] : [HOME];
}

/**
 * The bar's trail, wherever it appears. Two branches of the header build the
 * crumbs differently — a detail page from its `back` route, a listing from the
 * URL — but both render *this*, so the two cannot drift into different-looking
 * breadcrumbs. `test/header-harness` renders it too, for the same reason.
 *
 * `current` is the page you are on and is never a link: a crumb that navigates
 * to where you already are is the one crumb nobody clicks.
 */
export function Breadcrumb({
  crumbs,
  current,
  onLeave,
}: {
  crumbs: Crumb[];
  current: string;
  /** A dirty form's confirm, fired by whichever crumb you leave by. */
  onLeave?: (event: React.MouseEvent) => void;
}) {
  return (
    <nav
      aria-label="Breadcrumb"
      className="flex min-w-0 items-center gap-1.5 text-sm text-ink-3"
    >
      {/* Below 640px only the nearest parent stays: a phone-width bar
          has room for one way back and the page you are on. */}
      {crumbs.map((crumb, index) => (
        <span
          key={`${index}:${crumb.to}`}
          className={cn(
            'items-center gap-1.5',
            index < crumbs.length - 1 ? 'hidden sm:inline-flex' : 'inline-flex',
          )}
        >
          <Link
            to={crumb.to}
            state={crumb.state}
            onClick={onLeave}
            className="shrink-0 hover:text-brand-ink pointer-coarse:py-2.5"
          >
            {crumb.label}
          </Link>
          <ChevronRight className="h-3.5 w-3.5 shrink-0" aria-hidden />
        </span>
      ))}
      <b className="truncate font-semibold text-ink">{current}</b>
    </nav>
  );
}

/**
 * Tells the shell header what to put in its **breadcrumb**.
 *
 * It used to do more: a page could hand the shell a title *and* a primary
 * action, and 21 of them did. Both came back in — a page's primary action is
 * not app chrome, and up there it shared a row with the global search and the
 * theme switch, which belong to every page equally. Every listing now renders
 * its own in-page `PageHeader` (the `/foundations/list` benchmark), and the
 * `listing-shell-header` rule in `pages/page-conformance.test.ts` keeps it
 * that way.
 *
 * So the remaining callers are detail and form pages, which set `back` and get
 * the trail `parentCrumbs` builds from it, ending in this `title` — `Home ›
 * Agents › New Agent`, the parents linked and the page itself bold. That replaced a title-sized "← Agents" link: at `text-xl` the
 * bar competed with the page's own `<h1>` one line below it, and an arrow says
 * only "there is a way out", not where out is. There is no `action` any more,
 * and with it went the `useMemo` every caller needed to satisfy its
 * stable-reference contract.
 */
interface PageHeaderState {
  title: string;
  /** Same icon as the page's own sidebar nav entry (e.g. `ShieldCheck` for
   * Trust) — ties the shell's title back to the nav item it came from. Only
   * the plain-title bar draws it; a `back` page's breadcrumb is text alone,
   * the way a trail of crumbs reads everywhere else. */
  icon?: LucideIcon;
  /** Follow-up: a detail page (e.g. `/agents/:id`) that already has
   *  its own in-page `<h1>` (the record's name) sets this instead of letting
   *  the shell title double as one — the route becomes the breadcrumb's parent
   *  crumb, labelled by `crumbFor` so it reads as the sidebar entry the page
   *  sits under, and the way back costs no extra line the way an in-page back
   *  link would. */
  back?: string;
  /** Extra crumbs between `back` and this page — the editor's drill-in trail
   *  ("Home › Workflows › Main flow › Enrich leads"). A page with no trail
   *  renders exactly what it did before. */
  trail?: Crumb[];
}

export const PageHeaderContext = createContext<(state: PageHeaderState | null) => void>(() => {});

export function usePageHeader(state: PageHeaderState) {
  const setPageHeader = useContext(PageHeaderContext);
  /* The trail is a fresh array on every render, so it cannot be a dependency
     directly without re-setting the header forever. Its identity is what it
     renders as, which is exactly what this key captures. */
  const trailKey = JSON.stringify(state.trail ?? null);
  useEffect(() => {
    setPageHeader(state);
    return () => setPageHeader(null);
  }, [setPageHeader, state.title, state.icon, state.back, trailKey]);
}

/**
 * Opens the `AskDrawer` mounted once at the bottom of `AppShell`. Any
 * page reaches it through this hook rather than rendering its own drawer,
 * the same opt-in-context shape as `usePageHeader` — Trust's summary chips
 * are the first caller, not the only one; the Ask sidebar adds
 * more entry points on top of this same context.
 */
export const AskDrawerContext = createContext<(request?: AskRequest) => void>(() => {});

export function useAskDrawer() {
  return useContext(AskDrawerContext);
}

/**
 * Lets a dirty-form detail page (e.g. `/agents/:id`) confirm before its shell
 * header "← back" link navigates away — the in-page back link this replaced
 * (follow-up) had the same guard. Backed by a `ref`, not `useState`:
 * the guard closure is rebuilt every render the page is dirty (it closes over
 * `dirty`/form state), and a `PageHeaderState`-style state update on every
 * such render would re-render the whole shell in a loop. A ref write during
 * effect cleanup/setup causes no re-render, so an unstable guard reference is
 * harmless here — read only at click time, in `AppShell`'s own handler.
 */
export const LeaveGuardContext = createContext<
  (guard: ((e: React.MouseEvent) => void) | null) => void
>(() => {});

export function useLeaveGuard(guard: ((e: React.MouseEvent) => void) | null) {
  const setLeaveGuard = useContext(LeaveGuardContext);
  useEffect(() => {
    setLeaveGuard(guard);
    return () => setLeaveGuard(null);
  }, [setLeaveGuard, guard]);
}

function SidebarLink({ item, collapsed }: { item: NavItem; collapsed?: boolean }) {
  const Icon = item.icon;
  const { pathname } = useLocation();
  const isActive = isItemActive(pathname, item);
  return (
    <Link
      to={item.to}
      aria-current={isActive ? 'page' : undefined}
      /* Collapsed, the label is the only thing that says where this goes, so it
         has to survive as both a pointer tooltip and an accessible name. */
      title={collapsed ? item.label : undefined}
      className={cn(
        'relative flex items-center rounded-sm text-sm font-medium text-ink-2',
        'transition-[background-color,color] hover:bg-surface-2 hover:text-ink',
        collapsed ? 'h-9 justify-center' : 'gap-2.5 px-3 py-[7px]',
        // The active item takes a brand wash, brand text, a brand icon *and* a
        // 2px edge in the rail's own padding. The wash alone is easy to lose
        // against a scrolled list of twenty destinations; the edge is what you
        // actually find your place by.
        isActive &&
          'bg-brand-soft font-semibold text-brand hover:bg-brand-soft ' +
            'before:absolute before:inset-y-1.5 before:-left-2 before:w-0.5 ' +
            'before:rounded-r-sm before:bg-brand before:content-[""]',
      )}
    >
      <Icon
        className={cn('h-4 w-4 shrink-0', isActive ? 'text-brand' : 'text-ink-3')}
        strokeWidth={1.6}
        aria-hidden
      />
      <span className={cn(collapsed && 'sr-only')}>{item.label}</span>
    </Link>
  );
}

/** The group heading's shared type treatment, worn by both a plain label and the
 *  foldable groups' button. Sentence case and untracked: uppercase
 *  letter-spaced labels are kept for table headers only. */
const GROUP_HEADING = 'px-3 pb-2 text-sm font-medium text-ink-3';

/**
 * One rail group. A foldable group's heading *is* the control — a whole-width
 * button carrying `aria-expanded` and pointing at the list it owns, so a screen
 * reader gets the same two facts the chevron gives everyone else. A group that
 * cannot fold renders a plain label and no chevron: an affordance that does
 * nothing is worse than no affordance.
 *
 * Collapsed groups are unmounted rather than hidden: their links must leave the
 * tab order, and `hidden` on a wrapper is one CSS rule away from failing to do
 * that.
 */
function NavGroupSection({
  group,
  open,
  onToggle,
  railCollapsed,
  locked,
}: {
  group: NavGroup;
  open: boolean;
  onToggle: () => void;
  railCollapsed?: boolean;
  /** The current page is in this group: it stays open and its heading is inert. */
  locked?: boolean;
}) {
  const listId = `nav-group-${group.label.toLowerCase().replace(/[^a-z]+/g, '-')}`;
  const items = (
    <div id={listId} className="space-y-0.5">
      {group.items.map((item) => (
        <SidebarLink key={item.to} item={item} collapsed={railCollapsed} />
      ))}
    </div>
  );

  /* The editor's 60px rail has no room for a heading, and therefore
     nowhere to put the chevron that would undo a fold — so folding is a
     full-rail affordance and the collapsed rail shows every group's icons,
     stored fold state included. Honouring it here would strand those
     destinations: unreachable, with no control left to bring them back. A rule
     between groups is what keeps twenty icons from running together; the first
     group needs none, sitting under the switcher already. */
  if (railCollapsed) {
    return (
      <div className="mt-3.5 border-t border-line pt-2.5 first:mt-0 first:border-0 first:pt-0">
        {items}
      </div>
    );
  }

  if (!group.collapsible) {
    return (
      <div className={group.headless ? undefined : 'mt-3.5'}>
        {!group.headless && <div className={GROUP_HEADING}>{group.label}</div>}
        {items}
      </div>
    );
  }

  return (
    <div className="mt-3.5">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-controls={listId}
        aria-disabled={locked || undefined}
        title={locked ? 'You are on a page in this group' : undefined}
        className={cn(
          GROUP_HEADING,
          'flex w-full items-center gap-1.5 rounded-sm text-left transition-colors',
          locked ? 'cursor-default' : 'hover:text-ink-2',
        )}
      >
        <span className="min-w-0 flex-1 truncate">{group.label}</span>
        {/* How much is inside, only while it is folded: open, the lines
            themselves say it. Quiet on purpose — a hint, not a badge. */}
        {!open && (
          <span
            aria-hidden
            className="text-sm font-medium tabular-nums text-ink-3/80 normal-case tracking-normal"
          >
            {group.items.length}
          </span>
        )}
        {!locked && (
          <ChevronDown
            aria-hidden
            className={cn('h-3.5 w-3.5 shrink-0 transition-transform', !open && '-rotate-90')}
          />
        )}
      </button>
      {open && items}
    </div>
  );
}

/**
 * A small modal to name and create a new workspace. On success the
 * session is re-minted into the new workspace and we land on /dashboard.
 */
function CreateWorkspaceDialog({ onClose }: { onClose: () => void }) {
  const { createWorkspace } = useSessionActions();
  const { data: user } = useSession();
  const navigate = useNavigate();
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await createWorkspace(name.trim());
      onClose(); // the shell stays mounted across this navigation — close explicitly
      navigate(startPath(user));
    } catch (cause) {
      setError(
        cause instanceof ApiError ? cause.message : 'Could not create the workspace. Try again.',
      );
      setBusy(false);
    }
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Create workspace"
      description="A fresh, separate space that you'll own."
      maxWidth={480}
    >
      <form className="space-y-4" onSubmit={submit}>
        <Field htmlFor="new-workspace-name" label="Name">
          {(field) => (
            <Input
              {...field}
              value={name}
              autoFocus
              placeholder="e.g. Acme Marketing"
              onChange={(event) => setName(event.target.value)}
            />
          )}
        </Field>
        {error && <p className="text-sm text-danger-ink">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={!name.trim() || busy}>
            {busy ? 'Creating…' : 'Create'}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

/**
 * Sidebar switcher: the brand block becomes a menu of the caller's
 * workspaces. Membership (not current-workspace role) is the gate, so a
 * single-membership user still gets the menu — consistency over cleverness.
 * "Create workspace" shows only when the instance allows it (capability).
 */
export function WorkspaceSwitcher({ collapsed }: { collapsed?: boolean } = {}) {
  const { data: user } = useSession();
  const workspaces = useWorkspaces();
  const { switchWorkspace, leaveWorkspace } = useSessionActions();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [leaving, setLeaving] = useState(false);

  const others = (workspaces.data ?? []).filter((w) => w.id !== user?.workspace_id);
  const canManage = useCan('write:settings');
  const canCreate = user?.capabilities?.can_create_workspace ?? false;

  async function onSwitch(id: string) {
    setError(null);
    setPendingId(id);
    try {
      await switchWorkspace(id);
      setOpen(false);
      navigate(startPath(user));
    } catch (cause) {
      // The membership vanished since the menu rendered (another session
      // removed it): drop the stale row and say so in plain language.
      if (cause instanceof ApiError && cause.status === 404) {
        setError('You no longer have access to that workspace.');
        void queryClient.invalidateQueries({ queryKey: ['workspaces'] });
      } else {
        setError('Could not switch workspace. Please try again.');
      }
    } finally {
      setPendingId(null);
    }
  }

  async function onLeave() {
    setError(null);
    setLeaving(true);
    try {
      const hasRemaining = await leaveWorkspace();
      navigate(hasRemaining ? '/dashboard' : '/login');
    } catch (cause) {
      // Sole owner (409) surfaces its copy verbatim; anything else is generic.
      setError(cause instanceof ApiError ? cause.message : 'Could not leave the workspace.');
      setLeaving(false);
    }
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="Switch workspace"
          /* Collapsed the wordmark goes and the logo stays: the mark is the
             identity, the name beside it is the thing 60px has no room for. */
          title={collapsed ? user?.workspace_name : undefined}
          className={cn(
            'flex w-full items-center rounded-sm text-left hover:bg-surface-2',
            collapsed ? 'justify-center py-1.5' : 'gap-2.5 px-2.5 pt-1.5 pb-4',
          )}
        >
          <TamtreeMark />
          {!collapsed && (
            <>
              <span className="min-w-0 flex-1">
                <span className="block text-lg font-bold tracking-[-.01em] text-ink">
                  Tamtree
                </span>
                <span className="-mt-0.5 block truncate text-xs text-ink-3">
                  {user?.workspace_name}
                </span>
              </span>
              <ChevronsUpDown className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
            </>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[248px] p-1.5">
        <div className="flex items-center gap-2 rounded-sm px-2.5 py-2">
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-semibold text-ink">
              {user?.workspace_name}
            </span>
            <span className="block text-xs text-ink-3">{roleLabel(user?.role)}</span>
          </span>
          <Check className="h-4 w-4 shrink-0 text-brand-ink" aria-hidden />
        </div>
        {others.map((w) => (
          <button
            key={w.id}
            type="button"
            disabled={pendingId !== null}
            onClick={() => void onSwitch(w.id)}
            className="flex w-full items-center gap-2 rounded-sm px-2.5 py-2 text-left hover:bg-surface-2 disabled:opacity-60"
          >
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium text-ink">{w.name}</span>
              <span className="block text-xs text-ink-3">{roleLabel(w.role)}</span>
            </span>
            {pendingId === w.id && (
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-ink-3" aria-hidden />
            )}
          </button>
        ))}
        {error && <p className="px-2.5 py-1.5 text-sm text-danger-ink">{error}</p>}
        <div className="my-1 border-t border-line" />
        <button
          type="button"
          disabled={leaving}
          onClick={() => void onLeave()}
          className="flex w-full items-center gap-2 rounded-sm px-2.5 py-2 text-left text-sm text-ink-2 hover:bg-surface-2 disabled:opacity-60"
        >
          <LogOut className="h-4 w-4 shrink-0" aria-hidden />
          {leaving ? 'Leaving…' : 'Leave workspace'}
        </button>
        {canCreate && (
          <button
            type="button"
            onClick={() => {
              setOpen(false);
              setCreateOpen(true);
            }}
            className="flex w-full items-center gap-2 rounded-sm px-2.5 py-2 text-left text-sm text-ink-2 hover:bg-surface-2"
          >
            <Plus className="h-4 w-4 shrink-0" aria-hidden />
            Create workspace
          </button>
        )}
        {canManage && (
          <button
            type="button"
            onClick={() => {
              setOpen(false);
              navigate('/settings');
            }}
            className="flex w-full items-center gap-2 rounded-sm px-2.5 py-2 text-left text-sm text-ink-2 hover:bg-surface-2"
          >
            <Settings className="h-4 w-4 shrink-0" aria-hidden />
            Workspace settings
          </button>
        )}
      </PopoverContent>
      {createOpen && <CreateWorkspaceDialog onClose={() => setCreateOpen(false)} />}
    </Popover>
  );
}

/**
 * Help is a small menu rather than one link to the docs root, so there is room
 * for the next thing without another button in the bar. Only destinations that
 * exist are listed — "Send feedback", "Keyboard shortcuts" and "What's new" have
 * no page or form to point at yet (docs has no changelog page), and a dead menu
 * line is worse than a missing one.
 */
function HelpMenu() {
  const items = [
    { label: 'Documentation', href: DOCS_BASE },
    { label: 'Getting started', href: docsUrl('get-started') },
  ];
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="flex items-center gap-[7px] rounded-btn border border-line-2 bg-surface px-2.5 py-[5px] text-sm font-semibold text-ink hover:bg-surface-2"
        >
          <CircleHelp className="h-4 w-4" aria-hidden />
          Help
          <ChevronDown className="h-3.5 w-3.5 text-ink-3" aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[200px] p-1.5">
        {items.map((item) => (
          <a
            key={item.label}
            href={item.href}
            target="_blank"
            rel="noreferrer"
            className="block rounded-sm px-2.5 py-2 text-sm text-ink hover:bg-surface-2"
          >
            {item.label}
          </a>
        ))}
      </PopoverContent>
    </Popover>
  );
}

export function AppShell() {
  const { data: user } = useSession();
  const queryClient = useQueryClient();
  const { logout } = useSessionActions();
  useWorkspaceGuard();
  const { theme, toggle } = useTheme();
  const navigate = useNavigate();
  const location = useLocation();
  // Times across the studio follow the account's timezone and clock. Set
  // during render, not in an effect, so the pages below format with the
  // right zone on their very first paint.
  setDisplayPreferences({
    timezone: user?.timezone,
    timeFormat: user?.preferences?.time_format,
  });
  // The account's stored theme wins over this browser's cached one, so the
  // choice follows the user to another device (user-profile).
  const accountTheme = user?.preferences?.theme;
  useEffect(() => {
    adoptAccountTheme(accountTheme);
  }, [accountTheme]);
  const ThemeIcon = theme === 'dark' ? Sun : Moon;
  const [pageHeader, setPageHeader] = useState<PageHeaderState | null>(null);
  const [askOpen, setAskOpen] = useState(false);
  const [askRequest, setAskRequest] = useState<AskRequest | undefined>(undefined);
  const [searchOpen, setSearchOpen] = useState(false);
  /* ⌘K / Ctrl-K opens global search everywhere but the canvas, which keeps
     the key for its own command palette. */
  useEffect(() => {
    if (isEditorRoute(location.pathname)) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setSearchOpen((open) => !open);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [location.pathname]);
  /* Opened with words already typed — the editor's "Search everywhere" row. */
  const [searchQuery, setSearchQuery] = useState('');
  useEffect(() => {
    const onOpen = (event: Event) => {
      const query = (event as CustomEvent<{ query?: string }>).detail?.query ?? '';
      setSearchQuery(query);
      setSearchOpen(true);
    };
    window.addEventListener(OPEN_GLOBAL_SEARCH, onOpen);
    return () => window.removeEventListener(OPEN_GLOBAL_SEARCH, onOpen);
  }, []);
  const activeGroup = activeGroupLabel(location.pathname);
  const { collapsed, toggle: toggleGroup } = useCollapsedGroups(
    defaultCollapsed(),
    activeGroup,
    location.pathname,
  );
  const shownGroups = visibleGroups(user?.permissions);
  /* A fresh object every open, so the drawer re-reads the question even
     when the same chip is clicked twice. */
  const openAsk = useCallback((request?: AskRequest) => {
    setAskRequest(request ? { ...request } : undefined);
    setAskOpen(true);
  }, []);
  const leaveGuardRef = useRef<((e: React.MouseEvent) => void) | null>(null);
  const setLeaveGuard = useCallback((guard: ((e: React.MouseEvent) => void) | null) => {
    leaveGuardRef.current = guard;
  }, []);
  const [requestedMode, setRequestedMode] = useState<ShellMode | null>(null);
  /* The route decides unless the page on it says otherwise. */
  const shellMode = requestedMode ?? routeShellMode(location.pathname);
  /* ⌘J / Ctrl-J toggles Ask wherever its bubble shows (⌘K is search). */
  useEffect(() => {
    if (shellMode !== 'full') return undefined;
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && !event.shiftKey && event.key.toLowerCase() === 'j') {
        event.preventDefault();
        setAskOpen((open) => {
          if (!open) setAskRequest(undefined);
          return !open;
        });
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [shellMode]);
  const railCollapsed = shellMode === 'editor';
  const showRail = shellMode !== 'focus';
  const showHeader = shellMode === 'full';
  /* Below 1024px the full rail is a drawer behind the bar's menu button.
     At 390px a 248px rail left a 142px page. The
     editor keeps its 60px icon rail at every width. */
  const [navOpen, setNavOpen] = useState(false);
  useEffect(() => {
    setNavOpen(false);
  }, [location.pathname]);

  const renderRail = (collapsedRail: boolean) => (
    <>
      <WorkspaceSwitcher collapsed={collapsedRail} />
      <nav className="flex-1" aria-label="Primary">
        {shownGroups.map((group) => (
          <NavGroupSection
            key={group.label}
            group={group}
            locked={group.label === activeGroup}
            open={!group.collapsible || !collapsed.has(group.label)}
            onToggle={() => toggleGroup(group.label)}
            railCollapsed={collapsedRail}
          />
        ))}
      </nav>
      <div className="mt-auto border-t border-line pt-3.5">
        {/* Budgets and Observability used to sit here as rail entries of their
            own. They are workspace configuration, so they now live on the
            Settings hub — one entry, and the rail stops growing a line per
            admin surface. Settings itself is not role-gated any more: the hub
            shows a viewer the two cards they may read and the page
            keeps gating the rest. */}
        <SidebarLink
          item={{ to: '/settings', label: 'Settings', icon: Settings }}
          collapsed={collapsedRail}
        />
        {/* Collapsed, the avatar *is* the user block and sign-out moves into
            its title — two 30px controls stacked in a 60px rail would be a
            column of anonymous circles. */}
        {collapsedRail ? (
          <div className="flex justify-center pt-2.5">
            <button
              type="button"
              /* An explicit label, not the initials plus an sr-only word:
                 the visible text is two letters, and "AD Sign out" is not a
                 name anybody would go looking for. */
              aria-label={`${user?.name || user?.email} — sign out`}
              title={`${user?.name || user?.email} — sign out`}
              className="flex h-[30px] w-[30px] shrink-0 items-center justify-center rounded-full bg-brand text-sm font-bold text-white hover:opacity-90"
              onClick={() => {
                void logout().then(() => navigate('/login'));
              }}
            >
              <span aria-hidden>{user ? initialsOf(user.name, user.email) : ''}</span>
            </button>
          </div>
        ) : (
          <div className="flex items-center gap-2.5 px-2.5 pt-2.5">
            {/* The user block is the way into the account page: the avatar
                and the name are one link, sign-out stays its own button. */}
            <Link
              to="/account"
              title="Your account"
              className="-m-1 flex min-w-0 flex-1 items-center gap-2.5 rounded-sm p-1 hover:bg-surface-2"
            >
              {user && (
                <UserAvatar id={user.id} label={user.name || user.email} avatar={user.avatar} />
              )}
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-semibold text-ink">
                  {user?.name || user?.email}
                </span>
                <span className="block text-xs text-ink-3 capitalize">{user?.role}</span>
              </span>
            </Link>
            <button
              type="button"
              title="Sign out"
              className="rounded-sm p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink"
              onClick={() => {
                void logout().then(() => navigate('/login'));
              }}
            >
              <LogOut className="h-4 w-4" aria-hidden />
              <span className="sr-only">Sign out</span>
            </button>
          </div>
        )}
      </div>
    </>
  );

  return (
    // overflow-hidden: the shell is exactly one viewport tall and owns every
    // scrollbar (sidebar, main) itself. Without it, an absolutely-positioned
    // descendant that escapes its own scroll container (see the `aside` note
    // below) can stretch the *document's* scroll height — then a wheel over
    // the header, which isn't a scroll container, drags the whole shell
    // off-screen instead of doing nothing.
    <div className="flex h-screen overflow-hidden">
      {/* The app's first tab stop. Invisible until focused, then pinned
       * top-left over everything else — lets a keyboard/screen-reader user
       * jump straight past the sidebar's ~20 links to the page content. */}
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-[100] focus:rounded-btn focus:bg-surface focus:px-3 focus:py-2 focus:text-sm focus:font-semibold focus:text-ink focus:shadow-pop focus:outline-2 focus:outline-brand"
      >
        Skip to main content
      </a>
      {/* relative: makes the sidebar the containing block for its own
       * absolutely-positioned descendants (Tailwind's `sr-only` is one). A
       * static aside leaves them anchored to #root (`position: relative` in
       * index.css), where its own overflow-y-auto can't clip them. */}
      {showRail && (
      <aside
        data-shell-mode={shellMode}
        className={cn(
          'relative shrink-0 flex-col overflow-y-auto border-r border-line bg-surface pt-3.5 pb-5',
          railCollapsed ? 'w-(--rail-w-collapsed) px-2' : 'w-(--rail-w) px-2.5',
          showHeader ? 'hidden lg:flex' : 'flex',
        )}
      >
        {renderRail(railCollapsed)}
      </aside>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {showHeader && (
        <header className="flex h-(--bar-h) shrink-0 items-center gap-3.5 border-b border-line bg-surface px-4 sm:px-6">
          <button
            type="button"
            aria-label="Open navigation"
            aria-expanded={navOpen}
            className="-ml-1 rounded-btn p-[6px] text-ink-2 hover:bg-surface-2 lg:hidden"
            onClick={() => setNavOpen(true)}
          >
            <Menu className="h-[18px] w-[18px]" aria-hidden />
          </button>
          {pageHeader?.back ? (
            /* A detail or form page: the trail runs to the record, through the
               listing it came from. Every crumb carries the leave guard, the
               role the old "← Agents" link played alone — a dirty form has to
               confirm whichever crumb you leave by. */
            <Breadcrumb
              crumbs={[...parentCrumbs(pageHeader.back), ...(pageHeader.trail ?? [])]}
              current={pageHeader.title}
              onLeave={(e) => leaveGuardRef.current?.(e)}
            />
          ) : pageHeader ? (
            <h1 className="flex items-center gap-2 text-xl font-[620] tracking-[-0.01em] text-ink">
              {pageHeader.icon && (
                <pageHeader.icon className="h-[18px] w-[18px] shrink-0 text-brand-ink" aria-hidden />
              )}
              {pageHeader.title}
            </h1>
          ) : (
            /* A listing, which hands the shell nothing because its own
               `PageHeader` is the heading (the `listing-shell-header` rule).
               The bar is pure orientation here, so it is the same trail a
               detail page gets, one level shorter — `Home › Agents`, and the
               listing itself is where you are, so it is not a link. */
            <Breadcrumb crumbs={routeCrumbs(location.pathname)} current={crumbFor(location.pathname)} />
          )}
          <span className="flex-1" />
          <button
            type="button"
            onClick={() => setSearchOpen(true)}
            aria-label="Search flows, agents, runs"
            className="flex h-8 w-8 shrink-0 items-center justify-center gap-2.5 rounded-md border border-line-2 bg-nested text-sm font-medium text-ink-3 hover:border-line hover:text-ink-2 sm:w-[300px] sm:justify-start sm:px-3"
          >
            <Search className="h-4 w-4" aria-hidden />
            <span className="hidden sm:inline">Search flows, agents, runs…</span>
            {/* On the canvas ⌘K is the editor's own command palette, so
                the hint comes off there rather than pointing at the wrong
                thing; the chip still opens global search on a click. */}
            {!isEditorRoute(location.pathname) && (
              <kbd className="ml-auto hidden rounded-sm border border-line-2 border-b-2 bg-surface px-[5px] font-mono text-xs sm:inline">
                ⌘K
              </kbd>
            )}
          </button>
          <button
            type="button"
            title={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            className="rounded-btn border border-line-2 bg-surface p-[6px] text-ink-2 hover:bg-surface-2"
            onClick={() => {
              // Flip this browser now; save to the account in the background.
              const next = toggle();
              void saveThemeChoice(next).then((saved) => {
                if (saved) queryClient.setQueryData(['session'], saved);
              });
            }}
          >
            <ThemeIcon className="h-4 w-4" aria-hidden />
            <span className="sr-only">Switch theme</span>
          </button>
          <HelpMenu />
        </header>
        )}
        <main
          id="main-content"
          tabIndex={-1}
          /* `overflow-x-hidden`: a page's sticky hero paints a full-bleed strip
             behind itself, and the only width it can name from inside a
             centred wrapper is `100vw` — wider than this column by whatever
             the shell rail takes. Nothing in the app scrolls this box sideways
             (wide tables and the canvas carry their own `overflow-x`
             scrollers). Hidden is not enough on its own, though: a hidden box
             still scrolls when something inside it is scrolled into view
             (focus, `scrollIntoView`), which slid the whole page left under the
             rail. So the excess is clipped by the wrapper below instead —
             `clip`, unlike `hidden`, can't be scrolled, and here, unlike on
             this box, it doesn't turn into `hidden` (this box scrolls in y). */
          className="relative min-h-0 flex-1 overflow-x-hidden overflow-y-auto outline-none"
        >
          {/* `h-full`: a page that fills the column (the editor) sizes against
              this, as it did against `<main>`. Not a scroller, so a sticky hero
              still sticks to `<main>`. */}
          <div className="h-full overflow-x-clip">
            <PageHeaderContext.Provider value={setPageHeader}>
              <AskDrawerContext.Provider value={openAsk}>
                <LeaveGuardContext.Provider value={setLeaveGuard}>
                  <ShellModeContext.Provider value={setRequestedMode}>
                    {/* Pages load as their own chunks (`App.tsx`). */}
                    <Suspense fallback={null}>
                      <Outlet />
                    </Suspense>
                  </ShellModeContext.Provider>
                </LeaveGuardContext.Provider>
              </AskDrawerContext.Provider>
            </PageHeaderContext.Provider>
          </div>
        </main>
      </div>

      {showRail && (
        <SlidePanel
          isOpen={navOpen}
          onClose={() => setNavOpen(false)}
          title="Navigation"
          side="left"
          width={280}
          flush
        >
          <div className="flex min-h-full flex-col px-2.5 pt-3.5 pb-5">{renderRail(false)}</div>
        </SlidePanel>
      )}
      {/* Only in the full shell: the canvas keeps the corner for its own
          controls, and a focus page has asked for nothing around it. */}
      {!askOpen && shellMode === 'full' && <AskBubble onOpen={() => openAsk()} />}
      <AskDrawer
        isOpen={askOpen}
        onClose={() => setAskOpen(false)}
        request={askRequest}
        page={{ path: location.pathname }}
      />
      <GlobalSearch
        open={searchOpen}
        onClose={() => {
          setSearchOpen(false);
          setSearchQuery('');
        }}
        permissions={user?.permissions}
        initialQuery={searchQuery}
      />
    </div>
  );
}
