/**
 * Pure, unit-tested derivations for a catalog `EntityCard` — readiness copy
 * and the category's plain-language label (catalog spec: "copy lives in
 * the frontend, not in the manifest"). No JSX, per the listing skill's rule
 * that derived card logic lives in `lib/`.
 */

import type { CatalogEntry, CatalogReadiness } from '../api/templates';

/** The closed vocabulary, labelled for display. */
export const CATEGORY_LABEL: Record<string, string> = {
  'customer-support': 'Customer support',
  sales: 'Sales',
  marketing: 'Marketing',
  finance: 'Finance',
  operations: 'Operations',
  engineering: 'Engineering',
  data: 'Data',
  hr: 'HR',
  research: 'Research',
  content: 'Content',
  personal: 'Personal',
  uncategorised: 'Uncategorised',
};

export function categoryLabel(category: string): string {
  return CATEGORY_LABEL[category] ?? category;
}

/** The three states, mapped onto `EntityCard`'s status edge. Never the sole
 *  signal — `readinessLine` below carries the reason in words. */
export function readinessTone(readiness: CatalogReadiness): 'good' | 'warn' | 'danger' {
  switch (readiness) {
    case 'ready':
      return 'good';
    case 'needs-setup':
      return 'warn';
    case 'blocked':
      return 'danger';
  }
}

/** The short form of the three states — a rail `StatusDot`'s label, where
 *  `readinessLine` below is the full sentence next to it. */
export function readinessLabel(readiness: CatalogReadiness): string {
  switch (readiness) {
    case 'ready':
      return 'Ready';
    case 'needs-setup':
      return 'Needs setup';
    case 'blocked':
      return 'Blocked';
  }
}

/** One line of text, never colour-alone, from `missing[].detail` — already
 *  plain language server-side (`templates_api._compute_readiness`). */
export function readinessLine(entry: Pick<CatalogEntry, 'readiness' | 'missing'>): string {
  if (entry.readiness === 'ready') return 'Ready to install';
  const reasons = entry.missing.map((m) => m.detail).join('; ');
  return entry.readiness === 'blocked' ? `Blocked — ${reasons}` : `Needs setup — ${reasons}`;
}

/** "about N minutes to set up" — never presented as a guarantee. */
export function setupMinutesLabel(minutes: number): string {
  return `About ${minutes} min${minutes === 1 ? '' : 's'} to set up`;
}

/* ---------- tiers, stats and the copy the spec makes normative --------- */

/** The fixed tab order and labels. `all` is a view over the other four,
 *  not a `trust` value — the catalog never labels an entry "all". */
export const TIER_LABEL: Record<string, string> = {
  all: 'All',
  official: 'By Tamtree',
  workspace: 'From your workspace',
  vendor: 'Verified vendors',
  community: 'Community',
};

/** The badge that floats on the card's cover. Shorter than the tab
 *  label, because it sits on 160px of artwork rather than in a tab strip. */
export function tierBadgeLabel(entry: Pick<CatalogEntry, 'trust' | 'author'>): string {
  switch (entry.trust) {
    case 'official':
      return 'By Tamtree';
    case 'workspace':
      return 'Your workspace';
    case 'vendor':
      return entry.author.verified_domain
        ? `Verified · ${entry.author.verified_domain}`
        : 'Verified vendor';
    default:
      return 'Community';
  }
}

const DAY_MS = 86_400_000;

/** "2 hours ago" · "3 weeks ago" · "5 months ago".
 *
 *  Deliberately coarser than `relativeTime` in `lib/ui/format`, which falls back
 *  to a locale date past 24 hours. Every string that carries an age is
 *  making a point about *staleness*, and "12/03/2026" makes the reader do the
 *  subtraction the sentence exists to do for them.
 */
export function coarseAge(iso: string, now = Date.now()): string {
  const ms = Math.max(0, now - new Date(iso).getTime());
  if (Number.isNaN(ms)) return '';
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? '' : 's'} ago`;
  const hours = Math.floor(ms / 3_600_000);
  if (hours < 24) return `${hours} hour${hours === 1 ? '' : 's'} ago`;
  const days = Math.floor(ms / DAY_MS);
  if (days < 7) return `${days} day${days === 1 ? '' : 's'} ago`;
  if (days < 60) {
    const weeks = Math.floor(days / 7);
    return `${weeks} week${weeks === 1 ? '' : 's'} ago`;
  }
  if (days < 365) {
    const months = Math.floor(days / 30);
    return `${months} month${months === 1 ? '' : 's'} ago`;
  }
  const years = Math.floor(days / 365);
  return `${years} year${years === 1 ? '' : 's'} ago`;
}

/** The suppression threshold. Below this the number is *not shown at
 *  all*: "a small number is noise and inviting comparison at that scale is
 *  misleading". Not a display minimum to soften — a normative one. */
const DOWNLOADS_FLOOR = 50;

/** The "New" window, in days. */
const NEW_WINDOW_DAYS = 60;

const downloadFormat = new Intl.NumberFormat('en-US');

/**
 * The stats line, in full:
 *
 * - The label is **"Downloads"**. Never "installs", "used by", "N companies",
 *   "popular with" — the number counts package fetches, and every other phrase
 *   claims something we did not measure.
 * - Under ~50 downloads the number is not shown. "New" takes its place when
 *   the template was published inside 60 days; otherwise nothing at all.
 * - Local tiers (`stats: null`) show no stats. A workspace template shows
 *   "Published by Priya · 3 weeks ago" instead — see `publisherLine`.
 *
 * Returns `null` when there is honestly nothing to say, so the caller renders
 * no element rather than an empty one.
 */
export function downloadsLabel(
  entry: Pick<CatalogEntry, 'stats' | 'published_at'>,
  now = Date.now(),
): string | null {
  const downloads = entry.stats?.downloads ?? null;
  if (downloads !== null && downloads >= DOWNLOADS_FLOOR) {
    return `${downloadFormat.format(downloads)} downloads`;
  }
  if (entry.published_at) {
    const age = now - new Date(entry.published_at).getTime();
    if (!Number.isNaN(age) && age >= 0 && age < NEW_WINDOW_DAYS * DAY_MS) return 'New';
  }
  return null;
}

/** "as of 2 hours ago" — "Every stat display carries the age of the
 *  data, because the index is cached and may be stale, and because staleness
 *  is honest." `null` when the registry published no `measured_at`. */
export function statsAgeLabel(
  entry: Pick<CatalogEntry, 'stats'>,
  now = Date.now(),
): string | null {
  const measured = entry.stats?.measured_at;
  if (!measured) return null;
  const age = coarseAge(measured, now);
  return age ? `as of ${age}` : null;
}

/** The server's stand-in when a template names no publisher (`templates_api.py`). */
const UNKNOWN_AUTHOR = 'Unknown author';

/**
 * The card's footer line under the readiness row: publisher plus
 * stat on a registry tier, "Published by Priya · 3 weeks ago" on the workspace
 * tier — "the socially useful signal at that scale".
 */
export function publisherLine(
  entry: Pick<CatalogEntry, 'trust' | 'author' | 'stats' | 'published_at'>,
  now = Date.now(),
): string | null {
  if (entry.trust === 'workspace') {
    const who = entry.author.name && entry.author.name !== UNKNOWN_AUTHOR ? entry.author.name : null;
    const when = entry.published_at ? coarseAge(entry.published_at, now) : null;
    if (who && when) return `Published by ${who} · ${when}`;
    if (who) return `Published by ${who}`;
    return when ? `Published ${when}` : null;
  }
  // "Unknown author" is the server's placeholder, not a name: beside a tier
  // badge that already says who published it ("By Tamtree") it reads as a
  // contradiction, so it never reaches the line.
  const author = entry.author.name === UNKNOWN_AUTHOR ? null : entry.author.name;
  const parts = [author, downloadsLabel(entry, now)].filter((part): part is string => Boolean(part));
  return parts.length > 0 ? parts.join(' · ') : null;
}
