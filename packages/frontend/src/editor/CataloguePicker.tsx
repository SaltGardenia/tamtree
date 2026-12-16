/**
 * The picker shell — the room you browse a catalogue in.
 *
 * This is `AddStepDialog` with the *steps* taken out of it. That dialog was
 * built as the one and only way to add a step, and everything about its
 * frame was argued for there: 880px × 70vh over a scrim, a vertical category
 * panel with live counts, a recently-used row, cards with descriptions, and
 * ineligible entries disabled **with a reason** rather than hidden. None of
 * that reasoning is about steps. It is about choosing one thing from a list of
 * things you have not memorised, which is also what "who joins this crew?" is.
 *
 * So the shell moved here and the two catalogues became adapters over it:
 * `AddStepDialog` (manifests → sections) and `AddMemberDialog` (the crew lead,
 * a blank member, and your workspace agents). The alternative was a second
 * browsing UI for the second question, which is how you end up with two things
 * to learn, two keyboards, and two places for a bug to live — the exact trade
 * the own header refused when it deleted the node library rail.
 *
 * **What the shell does not know:** what an item *is*. It has a key, a title, a
 * description, a tile colour, an icon and optionally a reason it cannot be
 * picked; the adapter maps that back to whatever it means. Search matches the
 * title, the description and a `keywords` line the adapter fills with anything
 * else worth finding by (a step's type name, an agent's role).
 *
 * ## Categories, and collections
 *
 * A **section** is a category: it owns its items and every item is in exactly
 * one. A **collection** is a row in the same panel that regroups items which
 * already live in categories — the curated Agentic AI set spans four of them
 * and none can tell that story alone. Collections are why the panel is a list
 * of keys rather than a list of sections.
 */

import { Search, Sparkles } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import { useBodyScrollLock } from '../lib/ui/scroll-lock';
import { useDialogStack } from '../lib/ui/dialog-stack';
import { useFocusTrap } from '../lib/ui/focus-trap';
import { cn } from '../lib/ui/utils';
import { pushRecent, readRecent } from './editor-prefs';
import { tileStyle, type Tile } from './canvas/tiles';

const ALL = '__all__';
const RECENT = '__recent__';

/** One thing you can pick. `value` is the adapter's own object, handed back
 *  untouched on `onPick` — the shell never inspects it. */
export interface CatalogueItem<T = unknown> {
  /** Stable across renders and unique in this catalogue: the recents row and
   *  the card grid's React keys both address items by it. */
  key: string;
  title: string;
  description: string;
  tile: Tile;
  icon: ReactNode;
  /** Why it cannot be picked right now, or null/absent when it can. Disabled
   *  and explained, **never** hidden: "why can't I add this here?" has to have
   *  an answer on screen, and a silently shorter list makes you doubt the
   *  search instead. */
  disabledReason?: string | null;
  /** Provenance, not capability — the `YAML` mark a declarative node carries.
   *  It says where the thing came from, which is what you cannot tell by
   *  looking; it never says what the thing can do. */
  badge?: string;
  /** The curated-collection mark (✦). */
  starred?: boolean;
  /** Extra text search should match — a step's type name, an agent's role. */
  keywords?: string;
  value: T;
}

export interface CatalogueSection<T = unknown> {
  key: string;
  title: string;
  items: CatalogueItem<T>[];
}

/** A panel row that regroups items already living in sections — see the header. */
export interface CatalogueCollection<T = unknown> {
  key: string;
  label: string;
  /** Draws the row in brand ink with a ✦, for a curated set rather than a
   *  mechanical grouping. */
  accent?: boolean;
  sections: CatalogueSection<T>[];
}

export interface CataloguePickerProps<T> {
  open: boolean;
  onClose: () => void;
  sections: CatalogueSection<T>[];
  collections?: CatalogueCollection<T>[];
  onPick: (item: CatalogueItem<T>) => void;
  /** Replaces the default heading, e.g. "Insert a step between A and B". */
  title?: string;
  /** The heading when the caller supplies none. */
  defaultTitle: string;
  /** Accessible name of the search box. Fixed copy, never the title: a search
   *  box announced as "Insert a step between A and B" says nothing about what
   *  typing into it does. */
  searchLabel: string;
  /** Placeholder when the caller supplies no title. */
  searchPlaceholder: string;
  /** The first panel row — "All steps", "Everything". */
  allLabel: string;
  /** Singular noun for the running count: `8 steps`, `1 option`. */
  countNoun: string;
  testId: string;
  /** `localStorage` key for the recently-used row; omit for no recents. Each
   *  catalogue keeps its own — a crew's recents must not pollute a pipeline's. */
  recentKey?: string;
  /** Search text to open with, read once on the open transition. */
  initialQuery?: string;
}

function matches<T>(item: CatalogueItem<T>, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return (
    item.title.toLowerCase().includes(needle) ||
    item.description.toLowerCase().includes(needle) ||
    (item.keywords?.toLowerCase().includes(needle) ?? false)
  );
}

function filterSections<T>(
  sections: CatalogueSection<T>[],
  query: string,
): CatalogueSection<T>[] {
  return sections
    .map((section) => ({ ...section, items: section.items.filter((item) => matches(item, query)) }))
    .filter((section) => section.items.length > 0);
}

export function CataloguePicker<T>({
  open,
  onClose,
  sections,
  collections,
  onPick,
  title,
  defaultTitle,
  searchLabel,
  searchPlaceholder,
  allLabel,
  countNoun,
  testId,
  recentKey,
  initialQuery,
}: CataloguePickerProps<T>) {
  const [query, setQuery] = useState('');
  /* Read on the open transition only. Watching the prop instead would retype
     the search under the user's fingers whenever the caller re-rendered. */
  const opensWith = useRef(initialQuery);
  opensWith.current = initialQuery;
  const [category, setCategory] = useState<string>(ALL);
  const [cursor, setCursor] = useState(0);
  const [recent, setRecent] = useState<string[]>([]);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);

  useBodyScrollLock(open);
  useFocusTrap(open, panel);
  const depth = useDialogStack(open, onClose);

  /** Search-filtered, *before* the category pick — the panel's counts read from
   *  this, so they say where the matches are. */
  const searched = useMemo(() => filterSections(sections, query), [sections, query]);
  const searchedCount = useMemo(
    () => searched.reduce((total, section) => total + section.items.length, 0),
    [searched],
  );

  const filteredCollections = useMemo(
    () =>
      (collections ?? [])
        .map((collection) => ({
          ...collection,
          sections: filterSections(collection.sections, query),
        }))
        .filter((collection) => collection.sections.length > 0),
    [collections, query],
  );

  /* Resolved at render, never stored: a remembered key whose item has since
     stopped existing (a plugin uninstalled, an agent deleted) is dropped rather
     than rendering a hole. */
  const byKey = useMemo(() => {
    const map = new Map<string, CatalogueItem<T>>();
    for (const section of sections) for (const item of section.items) map.set(item.key, item);
    return map;
  }, [sections]);
  const recentMatched = useMemo(
    () =>
      recent
        .map((key) => byKey.get(key))
        .filter((item): item is CatalogueItem<T> => item !== undefined && matches(item, query)),
    [recent, byKey, query],
  );

  /** The sections the right-hand panel renders, for the active category. */
  const groups = useMemo((): CatalogueSection<T>[] => {
    const collection = filteredCollections.find((entry) => entry.key === category);
    if (collection) return collection.sections;
    if (category === RECENT) {
      return recentMatched.length
        ? [{ key: RECENT, title: 'Recently used', items: recentMatched }]
        : [];
    }
    if (category !== ALL) return searched.filter((section) => section.key === category);
    // "All" leads with the recents row — the shelf's one real advantage, kept
    // at the cost of a row rather than a permanent strip. Only unsearched: once
    // you are typing, you want the matches, not your habits.
    return recentMatched.length && !query.trim()
      ? [{ key: RECENT, title: 'Recently used', items: recentMatched }, ...searched]
      : searched;
  }, [category, filteredCollections, recentMatched, searched, query]);

  /** Flat, in render order — the arrow keys walk this. An item can appear twice
   *  (recents *and* its category), so the cursor is an index, not a key. */
  const flat = useMemo(() => groups.flatMap((section) => section.items), [groups]);

  // Reset the cursor whenever the visible set changes under it, so Enter can
  // never fire on an item that scrolled out of existence two keystrokes ago.
  useEffect(() => setCursor(0), [query, category]);

  // A category can stop matching as you type; drop back to All rather than
  // showing an empty grid with no way out.
  useEffect(() => {
    if (category === ALL || category === RECENT) return;
    if (filteredCollections.some((entry) => entry.key === category)) return;
    if (!searched.some((section) => section.key === category)) setCategory(ALL);
  }, [searched, category, filteredCollections]);

  useEffect(() => {
    if (open) {
      setQuery(opensWith.current ?? '');
      setRecent(recentKey ? readRecent(recentKey) : []);
      search.current?.focus();
    } else {
      setQuery('');
      setCategory(ALL);
    }
  }, [open, recentKey]);

  if (!open) return null;

  function move(delta: number) {
    setCursor((current) => Math.min(flat.length - 1, Math.max(0, current + delta)));
  }

  function commit(item: CatalogueItem<T> | undefined) {
    if (!item) return;
    if (item.disabledReason) return; // refused, with the reason already on screen
    if (recentKey) pushRecent(recentKey, item.key);
    onPick(item);
    onClose();
  }

  function onKeyDown(event: React.KeyboardEvent) {
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault();
        move(1);
        break;
      case 'ArrowUp':
        event.preventDefault();
        move(-1);
        break;
      case 'Enter':
        event.preventDefault();
        commit(flat[cursor]);
        break;
      default:
        break;
    }
  }

  const categories: { key: string; label: string; count: number; accent?: boolean }[] = [
    { key: ALL, label: allLabel, count: searchedCount },
    ...(recentMatched.length
      ? [{ key: RECENT, label: 'Recently used', count: recentMatched.length }]
      : []),
    ...filteredCollections.map((collection) => ({
      key: collection.key,
      label: collection.label,
      count: collection.sections.reduce((total, section) => total + section.items.length, 0),
      accent: collection.accent,
    })),
    ...searched.map((section) => ({
      key: section.key,
      label: section.title,
      count: section.items.length,
    })),
  ];

  /** Group headers are redundant once a single category is picked — the panel
   *  already says which one. Two exceptions: the recents row is a section
   *  *inside* All, and a collection's chapters are its whole structure. */
  const headed = category === ALL || filteredCollections.some((entry) => entry.key === category);

  return (
    <div
      style={{ zIndex: 50 + depth }}
      role="presentation"
      onClick={onClose}
      /* Centred, unlike the popover this replaces. That one was top-aligned at
         14vh because it was tall and its height changed as you typed; this one
         is a fixed 70vh, so it has nothing to jump about. */
      className="fixed inset-0 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[4px] animate-[fadeIn_150ms_ease_forwards]"
    >
      <div
        ref={panel}
        role="dialog"
        aria-modal
        aria-label={title ?? defaultTitle}
        data-testid={testId}
        onClick={(event) => event.stopPropagation()}
        onKeyDown={onKeyDown}
        className="flex h-[70vh] max-h-[720px] w-full max-w-[880px] flex-col overflow-hidden rounded-lg border border-line bg-surface shadow-pop animate-[slideUp_200ms_cubic-bezier(0.16,1,0.3,1)_forwards]"
      >
        {/* `flex-none` on the fixed bands and `min-h-0` on the scrolling one:
            flex children shrink by default, so under a fixed height the search
            row and the category panel collapse and clip their own content. */}
        <div className="flex flex-none items-center gap-2.5 border-b border-line px-4 py-3">
          <Search className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
          <input
            ref={search}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={title ? `${title}…` : searchPlaceholder}
            aria-label={searchLabel}
            className="min-w-0 flex-1 bg-transparent text-base text-ink outline-none placeholder:text-ink-3"
          />
          <span className="shrink-0 text-xs tabular-nums text-ink-3">
            {searchedCount} {countNoun}
            {searchedCount === 1 ? '' : 's'}
          </span>
        </div>

        <div className="flex min-h-0 flex-1">
          <nav
            aria-label="Categories"
            className="flex w-[200px] flex-none flex-col gap-px overflow-y-auto border-r border-line bg-surface-2 p-2"
          >
            {categories.map((entry) => (
              <CategoryRow
                key={entry.key}
                label={entry.label}
                count={entry.count}
                accent={entry.accent}
                active={category === entry.key}
                onClick={() => setCategory(entry.key)}
              />
            ))}
          </nav>

          <div className="min-h-0 flex-1 overflow-y-auto p-3">
            {flat.length === 0 ? (
              <p className="px-2 py-10 text-center text-sm text-ink-3">
                Nothing matches “{query.trim()}”.
              </p>
            ) : (
              groups.map((section, groupIndex) => (
                <section key={`${section.key}-${groupIndex}`} className="mb-3">
                  {headed && (
                    <h3 className="px-1 pb-1.5 pt-1 text-xs font-semibold tracking-[.08em] text-ink-3 uppercase">
                      {section.title}
                    </h3>
                  )}
                  <div className="grid gap-1.5 [grid-template-columns:repeat(auto-fill,minmax(228px,1fr))]">
                    {section.items.map((item, index) => {
                      // Index within `flat`, so the same item listed twice
                      // (recents and its category) highlights the one you are on.
                      const flatIndex =
                        groups
                          .slice(0, groupIndex)
                          .reduce((total, group) => total + group.items.length, 0) + index;
                      return (
                        <ItemCard
                          key={`${section.key}-${item.key}`}
                          item={item}
                          active={cursor === flatIndex}
                          onPick={() => commit(item)}
                          onHover={() => setCursor(flatIndex)}
                        />
                      );
                    })}
                  </div>
                </section>
              ))
            )}
          </div>
        </div>

        <div className="flex flex-none items-center gap-4 border-t border-line bg-surface-2 px-4 py-2 text-xs text-ink-3">
          <span>↑↓ move</span>
          <span>⏎ add</span>
          <span>esc close</span>
        </div>
      </div>
    </div>
  );
}

function CategoryRow({
  label,
  count,
  active,
  accent,
  onClick,
}: {
  label: string;
  count: number;
  active: boolean;
  accent?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cn(
        'flex items-center gap-2 rounded-sm px-2.5 py-2 text-left text-sm transition-colors duration-micro ease-standard',
        'pointer-coarse:min-h-[44px]',
        active ? 'bg-surface font-semibold text-ink' : 'text-ink-2 hover:bg-surface',
        accent && !active && 'text-brand-ink',
      )}
    >
      {accent && <Sparkles className="h-3.5 w-3.5 shrink-0 text-brand" aria-hidden />}
      <span className="min-w-0 flex-1 truncate">{label}</span>
      <span className="shrink-0 tabular-nums text-xs text-ink-3">{count}</span>
    </button>
  );
}

/**
 * One catalogue entry, as a card.
 *
 * The popover this grew out of used captioned icons with no border,
 * deliberately: they sat four-across in a 664px panel where a box around a
 * ragged two-line name read as a broken card. At 880px with a description under
 * the name there is a real card to draw, and the description is what makes a
 * catalogue choosable without hovering every entry to find out what it does.
 */
function ItemCard<T>({
  item,
  active,
  onPick,
  onHover,
}: {
  item: CatalogueItem<T>;
  active: boolean;
  onPick: () => void;
  onHover: () => void;
}) {
  const disabled = Boolean(item.disabledReason);
  return (
    <button
      type="button"
      disabled={disabled}
      title={item.disabledReason ?? item.description}
      onClick={onPick}
      onMouseEnter={onHover}
      onFocus={onHover}
      className={cn(
        'flex items-start gap-2.5 rounded-md border border-transparent p-2 text-left transition-colors duration-micro ease-standard',
        'pointer-coarse:min-h-[44px]',
        disabled
          ? 'cursor-not-allowed opacity-45'
          : cn('cursor-pointer hover:bg-surface-2', active && 'border-brand bg-brand-soft'),
      )}
    >
      <span
        aria-hidden
        className="relative flex size-9 shrink-0 items-center justify-center rounded-md"
        /* Same derivation as the canvas tile: pick something here and its
           colour does not change on the way to the canvas. */
        style={tileStyle(item.tile)}
      >
        {item.icon}
        {item.starred && (
          <span className="absolute -right-1 -top-1 text-xs leading-none text-brand">✦</span>
        )}
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5">
          <span
            className={cn(
              'min-w-0 flex-1 truncate text-sm font-semibold',
              active && !disabled ? 'text-brand-ink' : 'text-ink',
            )}
          >
            {item.title}
          </span>
          {item.badge && (
            <span
              title="Authored in this workspace as YAML, not installed as code"
              className="shrink-0 rounded-sm border border-line-2 px-1 py-px text-xs font-semibold tracking-[.04em] text-ink-3 uppercase"
            >
              {item.badge}
            </span>
          )}
        </span>
        <span className="line-clamp-2 block text-xs leading-[1.35] text-ink-3">
          {item.disabledReason ?? item.description}
        </span>
      </span>
    </button>
  );
}
