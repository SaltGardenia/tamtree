/**
 * The search-first attachment picker — the answer to "what happens
 * with 100 MCP servers and 1000 tools?".
 *
 * Two modes, one dialog:
 *  - **Search** (anything typed): one server-side query per settled keystroke,
 *    capped, with the honest "showing the first N of M" line so a hit that is
 *    off-page is never silently missing.
 *  - **Browse** (empty box): a group header per source, contents fetched only
 *    when a group is expanded. 100 servers is 100 cheap rows, not 1000 tools.
 *
 * Generic over a `PickerAdapter`, which hands back TanStack Query descriptors
 * rather than raw promises — so caching, dedupe and lazy group loading are the
 * cache's job, and phase 2 can reuse the dialog for skills, knowledge bases and
 * policies by writing an adapter instead of another dialog.
 *
 * Picks stage locally: nothing reaches form state until "Add", and Cancel/Esc
 * throws the staging away (the save is still one explicit publish).
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, Search } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

import { Button, Modal, StatusDot, type StatusTone } from '../ui';
import { AttachmentBadgeChip } from './AttachmentRow';
import type { AttachmentBadge } from './attachment-items';
import { cn } from '../../lib/ui/utils';

export interface PickerOption {
  id: string;
  name: string;
  /** One line: what it does, where it comes from. */
  detail?: string;
  badge?: AttachmentBadge;
  /**
   * Set when the item exists but cannot be attached (an unapproved tool,
   * a quarantined skill). The row renders disabled with this as the reason,
   * rather than disappearing and leaving the user hunting for it.
   */
  disabledReason?: string;
  /**
   * The browse-mode group this option belongs to (an MCP server's
   * id, or `BUILT_IN_GROUP_ID`). Set by adapters that offer `groups`, on every
   * option regardless of how it was found (search, browse, or group
   * expansion) — that's what lets the group header's "N of M added" count and
   * its select-all/clear checkbox work without re-deriving membership.
   */
  groupId?: string;
  /**
   * Display name for `groupId` — carried alongside it so a just-picked option
   * can become an attached row that lands under its own server's header
   * instead of a nameless "Other" bucket, without waiting for a reload to
   * re-read the agent's saved summaries.
   */
  groupLabel?: string;
}

export interface PickerResult {
  options: PickerOption[];
  /** Matches ignoring the page cap — drives the "of M" in the cap notice. */
  total: number;
}

/** One browse-mode source: an MCP server, "Built-in", a kind. */
export interface PickerGroup {
  id: string;
  label: string;
  detail?: string;
  /** Connection status, shown as a dot + label — a server that is erroring, or
   *  one that is healthy, should say so before you expand it. Groups sort by
   *  this (connected first) so a long server list doesn't bury the ones that
   *  actually work at the bottom. */
  status?: { tone: StatusTone; label: string };
  /**
   * Where to go to resolve `status` — e.g. a pending-review server's approval
   * page. Rendered as a same-row "Review →" link (new tab, so the in-progress
   * pick isn't lost) instead of folding that action into expand/collapse.
   */
  statusHref?: string;
  /**
   * Attachable item count, for the header's select-all math and its
   * "N of M added" label. Best-known count — an adapter without an exact
   * approved-only count can pass its catalog total; once a group's contents
   * are actually fetched (expand, or a select-all fetch), `PickerDialog`
   * overrides this with the exact fetched total for that group.
   */
  total?: number;
  /**
   * How many of this group's items are already attached to the
   * entity being edited — computed by the adapter from data the caller
   * already has in memory (e.g. the loaded agent's own tool summaries), never
   * from a new fetch. Omit when unknown; the header then shows no count.
   */
  attachedCount?: number;
}

/** A TanStack Query descriptor: what to fetch and the key to cache it under. */
export interface PickerQuery<T> {
  queryKey: readonly unknown[];
  queryFn: () => Promise<T>;
}

export interface PickerAdapter {
  /** Singular noun for the copy: "tool" → "Add 2 tools", "Search tools…". */
  noun: string;
  /** Only when it is not `${noun}s`. */
  plural?: string;
  search: (query: string) => PickerQuery<PickerResult>;
  /** Grouped browse mode. Omit for a flat catalog (small ones: skills, KBs). */
  groups?: () => PickerQuery<PickerGroup[]>;
  /** Contents of one group — fetched only while that group is expanded. */
  groupContents?: (groupId: string) => PickerQuery<PickerResult>;
  /** Flat browse list, when there are no groups. */
  browse?: () => PickerQuery<PickerResult>;
}

const DEFAULT_DEBOUNCE_MS = 250;

/** Wait for typing to settle before asking the server. */
export function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    if (delayMs <= 0) {
      setSettled(value);
      return;
    }
    const timer = window.setTimeout(() => setSettled(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return settled;
}

export interface PickerDialogProps {
  isOpen: boolean;
  onClose: () => void;
  adapter: PickerAdapter;
  /** Ids already on the agent — shown checked and locked, never re-added. */
  attached: string[];
  /**
   * The staged picks, handed over in one go when the user commits. Whole options,
   * not just ids: the caller has to render a row for a brand-new attachment
   * immediately, and only the picker knows its name until the next save reloads.
   */
  onCommit: (picked: PickerOption[]) => void;
  title?: string;
  description?: string;
  /** Footer-left escape hatch, e.g. "Can't find it? Connect an MCP server". */
  footerLeft?: React.ReactNode;
  /** Test seam — 0 disables the debounce. */
  debounceMs?: number;
  /**
   * Right after a create-in-place drawer adds a single new item
   * (a persona, a knowledge base — never ambiguous), seed it into the
   * current staging so the user's next click is just "Add N" — this never
   * silently attaches on its own (stays intact: staging, not commit).
   * Re-passing the same option id is a no-op, so the caller doesn't need to
   * clear this after consuming it.
   */
  autoStageOption?: PickerOption | null;
  /**
   * (tools/MCP only): a newly connected server's group id to
   * auto-expand in browse mode. Deliberately separate from
   * `autoStageOption` — connecting a server offers no single obvious tool to
   * pre-check, so nothing gets staged, only revealed.
   */
  autoExpandGroupId?: string | null;
}

export function PickerDialog({
  isOpen,
  onClose,
  adapter,
  attached,
  onCommit,
  title,
  description,
  footerLeft,
  debounceMs = DEFAULT_DEBOUNCE_MS,
  autoStageOption,
  autoExpandGroupId,
}: PickerDialogProps) {
  const plural = adapter.plural ?? `${adapter.noun}s`;
  const [query, setQuery] = useState('');
  // Whole options, so a pick survives switching between search and browse — and
  // so the commit can name what it added.
  const [staged, setStaged] = useState<PickerOption[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);
  // A group's exact attachable total, once actually known (fetched
  // via expand or a select-all fetch) — overrides the adapter's best-known
  // `PickerGroup.total` once we have something better.
  const [groupExactTotals, setGroupExactTotals] = useState<Record<string, number>>({});
  // Groups currently fetching their contents for a select-all on a
  // still-collapsed group — shown on that group's own header row, never as a
  // dialog-wide loading state (the rest of the dialog stays interactive).
  const [fetchingGroups, setFetchingGroups] = useState<Set<string>>(new Set());
  const listRef = useRef<HTMLDivElement>(null);
  const queryClient = useQueryClient();
  const settledQuery = useDebouncedValue(query.trim(), debounceMs);
  const searching = settledQuery.length > 0;

  // Every open starts clean: staging from a cancelled visit must not leak into
  // the next one.
  useEffect(() => {
    if (isOpen) {
      setQuery('');
      setStaged([]);
      setExpanded(null);
      setGroupExactTotals({});
      setFetchingGroups(new Set());
    }
  }, [isOpen]);

  // A create-in-place drawer stacked over this dialog just added an
  // item — stage it (never commit outright) or reveal its group.
  useEffect(() => {
    if (!autoStageOption) return;
    setStaged((current) =>
      current.some((option) => option.id === autoStageOption.id)
        ? current
        : [...current, autoStageOption],
    );
  }, [autoStageOption]);

  useEffect(() => {
    // Depends on `isOpen` too, not just `autoExpandGroupId`: a caller that
    // opens the same group twice in a row (the attached-rows list's own
    // "Add" shortcut, issue 8 follow-up) passes an unchanged id the second
    // time — without `isOpen` here, this effect wouldn't re-fire, and the
    // "every open starts clean" effect above would leave `expanded` at null.
    if (isOpen && autoExpandGroupId) setExpanded(autoExpandGroupId);
  }, [autoExpandGroupId, isOpen]);

  const attachedSet = useMemo(() => new Set(attached), [attached]);

  const searchQuery = adapter.search(settledQuery);
  const results = useQuery({
    queryKey: searchQuery.queryKey,
    queryFn: searchQuery.queryFn,
    enabled: isOpen && searching,
  });

  const groupsQuery = adapter.groups?.();
  const groups = useQuery({
    queryKey: groupsQuery?.queryKey ?? ['picker', 'groups', 'none'],
    queryFn: groupsQuery?.queryFn ?? (() => Promise.resolve([] as PickerGroup[])),
    enabled: isOpen && !searching && Boolean(groupsQuery),
  });

  const browseQuery = adapter.browse?.();
  const browse = useQuery({
    queryKey: browseQuery?.queryKey ?? ['picker', 'browse', 'none'],
    queryFn: browseQuery?.queryFn ?? (() => Promise.resolve({ options: [], total: 0 })),
    enabled: isOpen && !searching && !groupsQuery && Boolean(browseQuery),
  });

  const toggle = (option: PickerOption) =>
    setStaged((current) =>
      current.some((staged) => staged.id === option.id)
        ? current.filter((staged) => staged.id !== option.id)
        : [...current, option],
    );

  /** "Select all" / "Clear all" over one visible page of options. */
  const toggleAll = (options: PickerOption[], select: boolean) =>
    setStaged((current) => {
      if (select) {
        const have = new Set(current.map((staged) => staged.id));
        return [...current, ...options.filter((option) => !have.has(option.id))];
      }
      const drop = new Set(options.map((option) => option.id));
      return current.filter((staged) => !drop.has(staged.id));
    });

  /**
   * The group header's tri-state checkbox. A collapsed group's
   * tool ids are unknown, so selecting it fetches contents first — via the
   * same `groupContents` query a manual expand would use, so the cache
   * dedupes rather than double-fetching. Unattachable rows never enter
   * `staged`, matching the individual-row behaviour in `OptionList`.
   */
  const toggleGroupAll = async (group: PickerGroup) => {
    if (!adapter.groupContents) return;
    const stagedInGroup = staged.filter((option) => option.groupId === group.id);
    const effectiveTotal = groupExactTotals[group.id] ?? group.total;
    const attachedInGroup = (group.attachedCount ?? 0) + stagedInGroup.length;
    const isFullySelected =
      effectiveTotal !== undefined && effectiveTotal > 0 && attachedInGroup >= effectiveTotal;

    if (isFullySelected) {
      setStaged((current) => current.filter((option) => option.groupId !== group.id));
      return;
    }

    const groupQuery = adapter.groupContents(group.id);
    let result = queryClient.getQueryData<PickerResult>(groupQuery.queryKey);
    if (!result) {
      setFetchingGroups((current) => new Set(current).add(group.id));
      try {
        result = await queryClient.fetchQuery({
          queryKey: groupQuery.queryKey,
          queryFn: groupQuery.queryFn,
        });
      } finally {
        setFetchingGroups((current) => {
          const next = new Set(current);
          next.delete(group.id);
          return next;
        });
      }
    }

    if (!result) return;
    setGroupExactTotals((current) => ({ ...current, [group.id]: result.total }));
    const attachable = result.options.filter(
      (option) => !attachedSet.has(option.id) && !option.disabledReason,
    );
    setStaged((current) => {
      const have = new Set(current.map((option) => option.id));
      return [...current, ...attachable.filter((option) => !have.has(option.id))];
    });
  };

  /** ↑/↓ walk the rows; Space/Enter is the checkbox's own job. */
  const onListKeyDown = (event: React.KeyboardEvent) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const rows = Array.from(
      listRef.current?.querySelectorAll<HTMLInputElement>('input[data-picker-option]') ?? [],
    );
    if (rows.length === 0) return;
    event.preventDefault();
    const current = rows.indexOf(document.activeElement as HTMLInputElement);
    const step = event.key === 'ArrowDown' ? 1 : -1;
    const next = current === -1 ? 0 : (current + step + rows.length) % rows.length;
    rows[next]?.focus();
  };

  const commit = () => {
    if (staged.length === 0) return;
    onCommit(staged);
    onClose();
  };

  const activeResult = searching ? results.data : groupsQuery ? undefined : browse.data;
  const isLoading = searching ? results.isLoading : groupsQuery ? groups.isLoading : browse.isLoading;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={title ?? `Add ${plural}`}
      description={description}
      maxWidth={620}
      bodyClassName="px-6 py-5"
      footer={
        <div className="flex w-full items-center justify-between gap-3">
          <div className="text-sm text-ink-3">{footerLeft}</div>
          <div className="flex items-center gap-3">
            <Button variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button onClick={commit} disabled={staged.length === 0}>
              {staged.length === 0
                ? `Add ${plural}`
                : `Add ${staged.length} ${staged.length === 1 ? adapter.noun : plural}`}
            </Button>
          </div>
        </div>
      }
    >
      <label className="relative block">
        <Search
          className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-ink-3"
          aria-hidden
        />
        <input
          autoFocus
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={`Search ${plural}…`}
          aria-label={`Search ${plural}`}
          className="w-full rounded-btn border border-line-2 bg-surface py-2 pr-3 pl-9 text-sm text-ink placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
        />
      </label>

      <div
        ref={listRef}
        onKeyDown={onListKeyDown}
        className="mt-3 max-h-[46vh] overflow-y-auto"
        role="group"
        aria-label={`Available ${plural}`}
      >
        {isLoading && <p className="py-6 text-center text-sm text-ink-3">Looking…</p>}

        {!isLoading && searching && (
          <OptionList
            options={results.data?.options ?? []}
            attached={attachedSet}
            staged={staged}
            onToggle={toggle}
            onToggleAll={toggleAll}
            empty={`No ${plural} match “${settledQuery}”.`}
          />
        )}

        {!isLoading && !searching && groupsQuery && (
          <div className="flex flex-col">
            {(groups.data ?? []).length === 0 && (
              <p className="py-6 text-center text-sm text-ink-3">
                Nothing to add yet — connect a source to get started.
              </p>
            )}
            {(groups.data ?? []).map((group) => {
              const stagedInGroup = staged.filter((option) => option.groupId === group.id);
              const effectiveTotal = groupExactTotals[group.id] ?? group.total;
              const attachedInGroup = (group.attachedCount ?? 0) + stagedInGroup.length;
              const isChecked =
                effectiveTotal !== undefined && effectiveTotal > 0 && attachedInGroup >= effectiveTotal;
              const isIndeterminate = !isChecked && attachedInGroup > 0;
              const isFetchingGroup = fetchingGroups.has(group.id);
              return (
                <div key={group.id} className="border-b border-line last:border-0">
                  <div className="flex items-center gap-2 py-2.5">
                    {adapter.groupContents && (
                      <input
                        type="checkbox"
                        data-picker-option
                        aria-label={`Select all ${group.label} ${plural}`}
                        className="accent-brand shrink-0"
                        checked={isChecked}
                        disabled={isFetchingGroup}
                        ref={(el) => {
                          if (el) el.indeterminate = isIndeterminate;
                        }}
                        onChange={() => void toggleGroupAll(group)}
                      />
                    )}
                    <button
                      type="button"
                      aria-expanded={expanded === group.id}
                      onClick={() =>
                        setExpanded((current) => (current === group.id ? null : group.id))
                      }
                      className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    >
                      {expanded === group.id ? (
                        <ChevronDown className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
                      ) : (
                        <ChevronRight className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
                      )}
                      <span className="min-w-0 flex-1 truncate text-sm font-medium text-ink">
                        {group.label}
                      </span>
                      {group.detail && (
                        <span className="shrink-0 text-sm text-ink-3">{group.detail}</span>
                      )}
                      {effectiveTotal !== undefined && (
                        <span className="shrink-0 text-sm text-ink-3">
                          {attachedInGroup} of {effectiveTotal} added
                        </span>
                      )}
                      {isFetchingGroup && (
                        <span className="shrink-0 text-sm text-ink-3">Adding…</span>
                      )}
                      {group.status && (
                        <StatusDot
                          tone={group.status.tone}
                          label={group.status.label}
                          className="shrink-0 text-sm font-normal"
                        />
                      )}
                    </button>
                    {group.statusHref && (
                      <a
                        href={group.statusHref}
                        target="_blank"
                        rel="noreferrer"
                        className="shrink-0 whitespace-nowrap text-sm font-medium text-brand-ink hover:underline"
                      >
                        Review →
                      </a>
                    )}
                  </div>
                  {expanded === group.id && adapter.groupContents && (
                    <div className="pb-2 pl-6">
                      <PickerGroupContents
                        groupId={group.id}
                        query={adapter.groupContents(group.id)}
                        attached={attachedSet}
                        staged={staged}
                        onToggle={toggle}
                        onToggleAll={toggleAll}
                        plural={plural}
                        setGroupTotal={setGroupExactTotals}
                      />
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {!isLoading && !searching && !groupsQuery && (
          <OptionList
            options={activeResult?.options ?? []}
            attached={attachedSet}
            staged={staged}
            onToggle={toggle}
            onToggleAll={toggleAll}
            empty={`No ${plural} yet.`}
          />
        )}
      </div>

      {activeResult && activeResult.total > activeResult.options.length && (
        <p className="mt-2 text-sm text-ink-3">
          Showing the first {activeResult.options.length} of {activeResult.total} — keep typing to
          narrow.
        </p>
      )}

      {/* (UXJ-F-019): name the picks before the commit, so a tick that
          landed on the wrong row is caught here rather than as a wrong chip.
          The line is always laid out, empty or not — appearing on the first
          tick would grow the centred modal and move every row under the
          pointer, the very shift the audit reported. */}
      <p aria-live="polite" className="mt-2 min-h-5 truncate text-sm text-ink-3">
        {staged.length > 0 && `Adding: ${staged.map((option) => option.name).join(', ')}`}
      </p>
    </Modal>
  );
}

/** One group's contents, mounted only while expanded — that is the lazy fetch. */
function PickerGroupContents({
  groupId,
  query,
  attached,
  staged,
  onToggle,
  onToggleAll,
  plural,
  setGroupTotal,
}: {
  groupId: string;
  query: PickerQuery<PickerResult>;
  attached: Set<string>;
  staged: PickerOption[];
  onToggle: (option: PickerOption) => void;
  onToggleAll: (options: PickerOption[], select: boolean) => void;
  plural: string;
  /**
   * The raw `useState` dispatch from the parent, passed down
   * directly rather than wrapped in an inline callback — its identity is
   * stable across renders (React's own guarantee), so the effect below can
   * depend on it without re-firing every time the parent re-renders.
   */
  setGroupTotal: React.Dispatch<React.SetStateAction<Record<string, number>>>;
}) {
  const contents = useQuery({ queryKey: query.queryKey, queryFn: query.queryFn });
  useEffect(() => {
    if (!contents.data) return;
    const total = contents.data.total;
    setGroupTotal((current) => (current[groupId] === total ? current : { ...current, [groupId]: total }));
  }, [contents.data, groupId, setGroupTotal]);
  if (contents.isLoading) {
    return <p className="py-3 text-sm text-ink-3">Looking…</p>;
  }
  return (
    <>
      <OptionList
        options={contents.data?.options ?? []}
        attached={attached}
        staged={staged}
        onToggle={onToggle}
        onToggleAll={onToggleAll}
        empty={`No ${plural} here.`}
      />
      {contents.data && contents.data.total > contents.data.options.length && (
        <p className="mt-1 text-sm text-ink-3">
          Showing the first {contents.data.options.length} of {contents.data.total} — search to
          narrow.
        </p>
      )}
    </>
  );
}

function OptionList({
  options,
  attached,
  staged,
  onToggle,
  onToggleAll,
  empty,
}: {
  options: PickerOption[];
  attached: Set<string>;
  staged: PickerOption[];
  onToggle: (option: PickerOption) => void;
  onToggleAll?: (options: PickerOption[], select: boolean) => void;
  empty: string;
}) {
  if (options.length === 0) {
    return <p className="py-6 text-center text-sm text-ink-3">{empty}</p>;
  }
  // Already-attached and disabled rows can't be bulk-picked — "all" means all
  // of what's actually selectable on this page.
  const selectable = options.filter(
    (option) => !attached.has(option.id) && !option.disabledReason,
  );
  const allStaged =
    selectable.length > 0 &&
    selectable.every((option) => staged.some((pick) => pick.id === option.id));
  return (
    <div className="flex flex-col">
      {onToggleAll && selectable.length > 1 && (
        <div className="flex items-center justify-end border-b border-line py-1.5">
          <button
            type="button"
            className="text-sm font-semibold text-brand-ink hover:underline"
            onClick={() => onToggleAll(selectable, !allStaged)}
          >
            {allStaged ? 'Clear all' : `Select all ${selectable.length}`}
          </button>
        </div>
      )}
      {options.map((option) => {
        const isAttached = attached.has(option.id);
        const reason = isAttached ? 'Already attached' : option.disabledReason;
        const disabled = Boolean(reason);
        return (
          <label
            key={option.id}
            className={cn(
              'flex items-center gap-3 border-b border-line py-2 last:border-0',
              disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer',
            )}
          >
            <input
              type="checkbox"
              data-picker-option
              className="accent-brand"
              checked={isAttached || staged.some((pick) => pick.id === option.id)}
              disabled={disabled}
              onChange={() => onToggle(option)}
            />
            <span className="min-w-0 flex-1">
              <span data-picker-option-name className="block truncate text-sm text-ink">
                {option.name}
              </span>
              {(option.detail || reason) && (
                <span className="block truncate text-sm text-ink-3">
                  {[reason, option.detail].filter(Boolean).join(' · ')}
                </span>
              )}
            </span>
            {option.badge && (
              <AttachmentBadgeChip tone={option.badge.tone}>{option.badge.label}</AttachmentBadgeChip>
            )}
          </label>
        );
      })}
    </div>
  );
}
