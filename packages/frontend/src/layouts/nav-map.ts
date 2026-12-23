/**
 * The route map the sidebar is built from — and the one the page hero reads.
 *
 * It used to live inside `AppShell`, which was fine while the rail was the only
 * thing that knew a destination had an icon. A listing's hero draws that same
 * icon beside its title now, and a second copy of this list is a copy that goes
 * stale the first time a section is renamed or moved — so the list moved out
 * here, to a module that imports no page or component and can be read by both.
 *
 * `NAV_GROUPS` is the editor's own list. `navGroups()` is what gets drawn: the
 * same list plus whatever an editor extension registered (`ext/registry`).
 */

import {
  BookOpen,
  Bot,
  Boxes,
  Brain,
  Cpu,
  Crosshair,
  Gauge,
  GitBranch,
  Home,
  Images,
  KeyRound,
  LayoutTemplate,
  ListChecks,
  MessageCircle,
  MessageSquareHeart,
  ShieldCheck,
  Sparkles,
  Theater,
  Wrench,
  type LucideIcon,
} from 'lucide-react';

import { extensionNav } from '../ext/registry';

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  /**
   * Paths that live under `to` but belong to another nav entry — NavLink
   * matches by prefix, so `/settings` would otherwise light up alongside
   * `/settings/observability`. Same precedence `crumbFor` applies.
   */
  excludes?: string[];
  /**
   * Paths outside `to` that this entry still owns. Merged pages keep their old
   * detail routes (`/model-collections/:id` is a record inside Models now), and
   * the rail must light the entry you are *in*, not the one the URL spells.
   */
  alsoActive?: string[];
  /**
   * The ACL permission key (`verb:resource`) the caller must hold for this line
   * to show. Absent: shown to every member. This is the only hiding the rail
   * does — there is no "advanced" switch. A hidden line is a courtesy, never the
   * guard: the server still refuses the request.
   */
  requires?: string;
}

export interface NavGroup {
  label: string;
  /**
   * Foldable, and folded on a first visit. Library, Set up and Improve are the
   * parts you open for a reason and then leave; `lib/nav-groups` remembers what
   * you fold, opens one at a time, and never folds the group you are standing in.
   *
   * The always-open core loop (Home, Runs, Workflows, Agents, Trust) is
   * deliberately **not** foldable: it is where the work is, and a control whose
   * only use is to hide what you need gets pressed once by accident. No toggle,
   * no chevron, no remembered state.
   */
  collapsible?: boolean;
  /** Draw no heading for this group (the core loop has nothing to be called). */
  headless?: boolean;
  items: NavItem[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    label: 'Main',
    headless: true,
    items: [
      { to: '/dashboard', label: 'Home', icon: Home },
      { to: '/runs', label: 'Runs', icon: Gauge },
      { to: '/flows', label: 'Workflows', icon: GitBranch },
      { to: '/agents', label: 'Agents', icon: Bot },
      // Trust sits beside what it governs: the policies and guardrails a
      // workflow runs under are authored alongside it, not reviewed after it.
      { to: '/trust', label: 'Trust', icon: ShieldCheck },
      // Assets: the files runs make and use, checked as often as runs themselves.
      { to: '/assets', label: 'Assets', icon: Images },
    ],
  },
  {
    /* Shared records you make once and plug into many agents or workflows. */
    label: 'Library',
    collapsible: true,
    items: [
      // Ready-made starting points: reached here as well as from New workflow.
      { to: '/templates', label: 'Templates', icon: LayoutTemplate },
      { to: '/skills', label: 'Skills', icon: Sparkles },
      { to: '/knowledge', label: 'Knowledge', icon: BookOpen },
      { to: '/personas', label: 'Personas', icon: Theater },
      { to: '/memories', label: 'Memory', icon: Brain },
    ],
  },
  {
    /* Done once, then rarely opened. */
    label: 'Set up',
    collapsible: true,
    items: [
      { to: '/tools', label: 'Tools & MCP', icon: Wrench },
      { to: '/credentials', label: 'Credentials', icon: KeyRound },
      // Domains and addresses proved owned: what scanning steps may touch.
      { to: '/targets', label: 'Targets', icon: Crosshair },
      { to: '/models', label: 'Models', icon: Cpu, alsoActive: ['/model-collections'] },
      { to: '/extensions', label: 'Extensions', icon: Boxes },
      { to: '/widgets', label: 'Widgets', icon: MessageCircle },
    ],
  },
  {
    /* Looking back: only useful once there are runs to look at. */
    label: 'Improve',
    collapsible: true,
    items: [
      {
        to: '/feedback',
        label: 'Feedback',
        icon: MessageSquareHeart,
        alsoActive: ['/proposals'],
      },
      { to: '/evals', label: 'Evaluations', icon: ListChecks },
    ],
  },
];

/** The editor's groups with every registered item added: into the group it
 *  names, or into a new group after the editor's own. */
export function navGroups(): NavGroup[] {
  const added = extensionNav();
  if (added.length === 0) return NAV_GROUPS;
  const groups = NAV_GROUPS.map((group) => ({ ...group, items: [...group.items] }));
  for (const { group, item } of added) {
    const existing = groups.find((candidate) => candidate.label === group);
    if (existing) existing.items.push(item);
    else groups.push({ label: group, items: [item] });
  }
  return groups;
}

/** The groups as this caller sees them: lines they lack `requires` for are
 *  dropped, and a group left empty is dropped with them. */
export function visibleGroups(permissions: readonly string[] | undefined): NavGroup[] {
  const held = new Set(permissions ?? []);
  return navGroups().map((group) => ({
    ...group,
    items: group.items.filter((item) => !item.requires || held.has(item.requires)),
  })).filter((group) => group.items.length > 0);
}

export function matchesPath(pathname: string, path: string): boolean {
  return pathname === path || pathname.startsWith(`${path}/`);
}

/**
 * Active state is computed here rather than left to NavLink so `excludes` can
 * veto it — NavLink's own `isActive` (and the `aria-current` it sets) is
 * prefix-only, with no way to carve a nested route back out.
 */
export function isItemActive(pathname: string, item: NavItem): boolean {
  if ((item.alsoActive ?? []).some((path) => matchesPath(pathname, path))) return true;
  return (
    matchesPath(pathname, item.to) &&
    !(item.excludes ?? []).some((path) => matchesPath(pathname, path))
  );
}

/** The foldable group holding `pathname`, or null (core loop, Settings, elsewhere). */
export function activeGroupLabel(pathname: string): string | null {
  for (const group of NAV_GROUPS) {
    if (group.collapsible && group.items.some((item) => isItemActive(pathname, item))) {
      return group.label;
    }
  }
  return null;
}

/**
 * The icon of the nav destination a page **is**, or null.
 *
 * Exact match, where `isItemActive` matches by prefix, and the difference is
 * the point: `/agents` is the Agents destination and wears its icon in the
 * hero, while `/agents/:id` is one record inside it and wears that record's
 * own `IdentityTile` instead. A detail page is not a second copy of the
 * listing, and two identical Bot tiles one click apart would say it is.
 */
export function navIconFor(pathname: string): LucideIcon | null {
  const at = pathname.replace(/\/+$/, '') || '/';
  for (const group of navGroups()) {
    for (const item of group.items) {
      if (item.to === at) return item.icon;
    }
  }
  return null;
}
