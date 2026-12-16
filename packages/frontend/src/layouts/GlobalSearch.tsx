/**
 * ⌘K everywhere but the canvas — the global search palette.
 *
 * Before typing it shows what you opened last (server-side recents) and
 * a few quick actions. While typing it shows `GET /api/search` grouped by
 * kind, then the rail's pages and the actions that match. Kind chips under the
 * input narrow it (Tab cycles them, and `flow:` / `agent:` / `run:` … typed as
 * a prefix picks one).
 *
 * The canvas keeps ⌘K for its own `CommandPalette`; the shell only
 * listens off the editor route.
 *
 * A preview pane beside the list on wide screens (`SearchPreview`), `⌘↵`
 * for the highlighted hit's second move (`secondaryAction`: navigation only,
 * the palette never starts work), `⌘C` to copy its link, and a seven-day run
 * sparkline on workflow rows.
 *
 * Snippets come from the server already escaped, with `<mark>` as the only
 * tag, and are still rendered as text nodes and `<mark>` elements, never as
 * HTML: the palette does not trust a string to stay safe.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Plus, Search, type LucideIcon } from 'lucide-react';
import { useNavigate } from 'react-router';

import { useBodyScrollLock } from '../lib/ui/scroll-lock';
import { useDialogStack } from '../lib/ui/dialog-stack';
import { useFocusTrap } from '../lib/ui/focus-trap';
import {
  SEARCH_KINDS,
  hitLink,
  kindInfo,
  listRecent,
  parseQuery,
  recordOpen,
  searchAll,
  searchPageUrl,
  secondaryAction,
  type RecentHit,
  type SearchHit,
  type SearchKind,
} from '../lib/api/search';
import { cn } from '../lib/ui/utils';
import { visibleGroups } from './nav-map';
import { SearchPreview, Sparkline, runs7d } from './SearchPreview';
import { Snippet, metaPill } from './search-hit';
import { Timestamp } from '../components/ui';

export const SEARCH_DEBOUNCE_MS = 120;

type Row =
  | { type: 'hit'; key: string; hit: SearchHit | RecentHit }
  | { type: 'link'; key: string; label: string; hint: string; icon: LucideIcon; to: string };

interface Section {
  title: string;
  total?: number;
  rows: Row[];
}

const CHIPS: (SearchKind | null)[] = [null, ...SEARCH_KINDS.map((k) => k.kind)];

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}

function quickActions(): Row[] {
  return [
    { type: 'link', key: 'act:new-flow', label: 'New workflow', hint: 'Action', icon: Plus, to: '/flows?new=1' },
  ];
}

function pageRows(permissions: readonly string[] | undefined, text: string): Row[] {
  const needle = text.toLowerCase();
  return visibleGroups(permissions)
    .flatMap((group) => group.items)
    .filter((item) => item.label.toLowerCase().includes(needle))
    .map((item) => ({
      type: 'link' as const,
      key: `page:${item.to}`,
      label: item.label,
      hint: 'Page',
      icon: item.icon,
      to: item.to,
    }));
}

export interface GlobalSearchProps {
  open: boolean;
  onClose: () => void;
  permissions: readonly string[] | undefined;
  /** Typed into the box on open (the editor's "Search everywhere"). */
  initialQuery?: string;
}

export function GlobalSearch({ open, onClose, permissions, initialQuery }: GlobalSearchProps) {
  const navigate = useNavigate();
  const [raw, setRaw] = useState('');
  const [chip, setChip] = useState<SearchKind | null>(null);
  const [cursor, setCursor] = useState(0);
  const [copied, setCopied] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const restoreTo = useRef<HTMLElement | null>(null);

  // Before the focus trap, as in the editor's palette: effects run in order,
  // and capturing after the trap would record our own input.
  useEffect(() => {
    if (open) {
      restoreTo.current = document.activeElement as HTMLElement | null;
      if (initialQuery) setRaw(initialQuery);
      input.current?.focus();
    } else {
      setRaw('');
      setChip(null);
      setCopied(false);
      restoreTo.current?.focus?.();
      restoreTo.current = null;
    }
    // `initialQuery` is read on open only (not a dependency): a later change must not retype the box.
  }, [open]);

  useBodyScrollLock(open);
  useFocusTrap(open, panel);
  const depth = useDialogStack(open, onClose);

  // A typed `flow:` prefix moves into the chip and out of the text.
  useEffect(() => {
    const parsed = parseQuery(raw);
    if (parsed.kind) {
      setChip(parsed.kind);
      setRaw(parsed.text);
    }
  }, [raw]);

  const text = raw.trim();
  const debounced = useDebounced(text, SEARCH_DEBOUNCE_MS);

  const recent = useQuery({
    queryKey: ['search-recent'],
    queryFn: () => listRecent(8),
    enabled: open,
    staleTime: 0,
  });
  const results = useQuery({
    queryKey: ['search', debounced, chip],
    queryFn: () => searchAll(debounced, { kinds: chip ? [chip] : undefined }),
    enabled: open && debounced.length > 0,
    placeholderData: keepPreviousData,
  });

  const sections: Section[] = useMemo(() => {
    if (!text) {
      const recents = (recent.data ?? []).filter((r) => !chip || r.kind === chip);
      const out: Section[] = [];
      if (recents.length) {
        out.push({
          title: 'Recent',
          rows: recents.map((hit) => ({ type: 'hit', key: `r:${hit.kind}:${hit.id}`, hit })),
        });
      }
      if (!chip) out.push({ title: 'Quick actions', rows: quickActions() });
      return out;
    }
    const out: Section[] = (results.data?.groups ?? []).map((group) => ({
      title: group.label,
      total: group.total,
      rows: group.items.map((hit) => ({ type: 'hit' as const, key: `h:${hit.kind}:${hit.id}`, hit })),
    }));
    if (!chip) {
      const pages = pageRows(permissions, text);
      if (pages.length) out.push({ title: 'Pages', rows: pages });
      const actions = quickActions().filter(
        (row) => row.type === 'link' && row.label.toLowerCase().includes(text.toLowerCase()),
      );
      if (actions.length) out.push({ title: 'Actions', rows: actions });
    }
    const found = (results.data?.groups ?? []).reduce((sum, group) => sum + group.total, 0);
    if (found > 0) {
      out.push({
        title: 'More',
        rows: [
          {
            type: 'link',
            key: 'see-all',
            label: `See all ${found} results for “${text}”`,
            hint: 'Page',
            icon: Search,
            to: searchPageUrl(text, chip),
          },
        ],
      });
    }
    return out;
  }, [text, chip, recent.data, results.data, permissions]);

  const rows = useMemo(() => sections.flatMap((s) => s.rows), [sections]);

  useEffect(() => setCursor(0), [debounced, chip]);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);
  useEffect(() => {
    list.current?.querySelector('[data-active="true"]')?.scrollIntoView?.({ block: 'nearest' });
  }, [cursor, rows]);

  if (!open) return null;

  const searching = text.length > 0 && (debounced !== text || results.isFetching) && !results.data;

  const activeRow = rows[cursor];
  const activeHit = activeRow?.type === 'hit' ? activeRow.hit : null;
  const activeAction = activeHit ? secondaryAction(activeHit) : null;
  const showPreview = rows.some((row) => row.type === 'hit');

  function commit(row: Row | undefined, secondary = false) {
    if (!row) return;
    if (row.type === 'hit') {
      const action = secondary ? secondaryAction(row.hit) : null;
      if (secondary && !action) return;
      recordOpen(row.hit.kind, row.hit.id);
      void navigate(action ? action.to : row.hit.url);
    } else {
      void navigate(row.to);
    }
    onClose();
  }

  function copyLink(row: Row | undefined) {
    if (!row) return;
    const link = hitLink(row.type === 'hit' ? row.hit.url : row.to);
    void navigator.clipboard?.writeText(link).then(
      () => setCopied(true),
      () => undefined,
    );
  }

  function cycleChip(delta: number) {
    const at = CHIPS.indexOf(chip);
    setChip(CHIPS[(at + delta + CHIPS.length) % CHIPS.length]);
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      setCursor((current) => Math.min(rows.length - 1, Math.max(0, current + delta)));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      commit(rows[cursor], event.metaKey || event.ctrlKey);
    } else if (
      event.key.toLowerCase() === 'c' &&
      (event.metaKey || event.ctrlKey) &&
      input.current?.selectionStart === input.current?.selectionEnd
    ) {
      // Only with no text selected in the input, so ⌘C on typed text still copies it.
      event.preventDefault();
      copyLink(rows[cursor]);
    } else if (event.key === 'Tab') {
      event.preventDefault();
      cycleChip(event.shiftKey ? -1 : 1);
    } else if (event.key === 'Backspace' && raw === '' && chip) {
      setChip(null);
    }
  }

  let index = -1;
  return (
    <div
      style={{ zIndex: 50 + depth }}
      role="presentation"
      onClick={onClose}
      className="fixed inset-0 flex items-start justify-center bg-black/35 p-4 pt-[12vh] backdrop-blur-[4px] animate-[fadeIn_150ms_ease_forwards]"
    >
      <div
        ref={panel}
        role="dialog"
        aria-modal
        aria-label="Search"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={onKeyDown}
        className="flex max-h-[70vh] w-full max-w-[720px] flex-col overflow-hidden md:max-w-[920px] rounded border border-line bg-surface shadow-pop animate-[slideUp_200ms_cubic-bezier(0.16,1,0.3,1)_forwards]"
      >
        <div className="flex flex-none items-center gap-2 border-b border-line px-4 py-3">
          <Search className="h-4 w-4 text-ink-3" aria-hidden />
          <input
            ref={input}
            type="search"
            value={raw}
            onChange={(event) => setRaw(event.target.value)}
            placeholder="Search workflows, agents, runs, knowledge…"
            aria-label="Search everything"
            className="min-w-0 flex-1 bg-transparent text-base text-ink outline-none placeholder:text-ink-3"
          />
        </div>

        <div role="tablist" aria-label="Kinds" className="flex flex-none flex-wrap gap-1.5 border-b border-line px-4 py-2">
          {CHIPS.map((kind) => {
            const selected = kind === chip;
            return (
              <button
                key={kind ?? 'all'}
                type="button"
                role="tab"
                aria-selected={selected}
                tabIndex={-1}
                onClick={() => {
                  setChip(kind);
                  input.current?.focus();
                }}
                className={cn(
                  'rounded-full border px-2.5 py-0.5 text-xs font-medium',
                  selected
                    ? 'border-brand bg-brand-soft text-brand-ink'
                    : 'border-line-2 text-ink-2 hover:bg-surface-2',
                )}
              >
                {kind ? kindInfo(kind).plural : 'All'}
              </button>
            );
          })}
        </div>

        <div className="flex min-h-0 flex-1">
          <div ref={list} aria-label="Results" className="min-h-0 flex-1 overflow-y-auto p-2">
          {searching ? (
            <div aria-label="Searching" className="space-y-2 p-2">
              {[0, 1, 2].map((i) => (
                <div key={i} className="h-9 animate-pulse rounded-btn bg-surface-2" />
              ))}
            </div>
          ) : rows.length === 0 ? (
            text ? (
              <div className="px-2 py-8 text-center text-sm text-ink-3">
                <p>Nothing matches “{text}”{chip ? ` in ${kindInfo(chip).plural.toLowerCase()}` : ''}.</p>
                <button
                  type="button"
                  className="mt-3 text-brand-ink underline-offset-2 hover:underline"
                  onClick={() => commit(quickActions()[0])}
                >
                  Create a new workflow
                </button>
              </div>
            ) : (
              <p className="px-2 py-8 text-center text-sm text-ink-3">
                Things you open show up here. Start typing to search.
              </p>
            )
          ) : (
            sections.map((section) => (
              <section key={section.title} className="mb-1">
                <h3 className="flex items-center px-2 pb-1 pt-2 text-xs font-semibold uppercase tracking-[.08em] text-ink-3">
                  {section.title}
                  {section.total !== undefined && section.total > section.rows.length && (
                    <span className="ml-auto font-normal normal-case tracking-normal">
                      {section.rows.length} of {section.total}
                    </span>
                  )}
                </h3>
                {section.rows.map((row) => {
                  index += 1;
                  const position = index;
                  const active = position === cursor;
                  return (
                    <button
                      key={row.key}
                      type="button"
                      data-active={active}
                      onMouseEnter={() => setCursor(position)}
                      onClick={() => commit(row)}
                      className={cn(
                        'flex w-full items-center gap-3 rounded-btn px-2.5 py-2 text-left text-sm',
                        'transition-colors duration-micro ease-standard',
                        active ? 'bg-brand-soft text-brand-ink' : 'text-ink-2 hover:bg-surface-2',
                      )}
                    >
                      {row.type === 'hit' ? <HitRow hit={row.hit} /> : <LinkRow row={row} />}
                    </button>
                  );
                })}
              </section>
            ))
          )}
          </div>
          {showPreview && !searching && (
            <aside className="hidden w-[280px] flex-none overflow-y-auto border-l border-line md:block">
              <SearchPreview hit={activeHit} />
            </aside>
          )}
        </div>

        <div className="flex flex-none items-center gap-4 border-t border-line bg-surface-2 px-4 py-2 text-xs text-ink-3">
          <span>↑↓ move</span>
          <span>⏎ open</span>
          {activeAction && <span>⌘⏎ {activeAction.label.toLowerCase()}</span>}
          <span>⌘C copy link</span>
          <span>tab kind</span>
          <span>esc close</span>
          {copied && (
            <span role="status" className="ml-auto text-brand-ink">
              Link copied
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function HitRow({ hit }: { hit: SearchHit | RecentHit }) {
  const info = kindInfo(hit.kind);
  const Icon = info.icon;
  const pill = metaPill(hit);
  const snippet = 'snippet_html' in hit ? hit.snippet_html : null;
  // A run's subtitle is its status, which the pill already says.
  const subtitle = hit.subtitle === pill ? null : hit.subtitle;
  const spark = runs7d(hit);
  const lastRun = hit.meta.last_run as { at?: string } | undefined;
  const lastRunAt = typeof lastRun?.at === 'string' ? lastRun.at : null;
  return (
    <>
      <Icon className="h-4 w-4 shrink-0 text-brand-ink" aria-hidden />
      <span className="min-w-0 flex-1">
        <span className="block truncate font-semibold text-ink">{hit.title}</span>
        {(snippet || subtitle) && (
          <span className="block truncate text-xs text-ink-3">
            {snippet ? <Snippet html={snippet} /> : subtitle}
          </span>
        )}
      </span>
      {pill && (
        <span className="shrink-0 rounded-full border border-line-2 px-2 py-[1px] text-xs text-ink-2">
          {pill}
        </span>
      )}
      {spark && <Sparkline counts={spark} className="shrink-0" />}
      <span className="shrink-0 text-xs text-ink-3">
        {'opened_at' in hit ? (
          <Timestamp iso={hit.opened_at} format="relative" />
        ) : lastRunAt ? (
          <Timestamp iso={lastRunAt} format="relative" />
        ) : (
          info.label
        )}
      </span>
    </>
  );
}

function LinkRow({ row }: { row: Extract<Row, { type: 'link' }> }) {
  const Icon = row.icon;
  return (
    <>
      <Icon className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
      <span className="min-w-0 flex-1 truncate">{row.label}</span>
      <span className="shrink-0 text-xs text-ink-3">{row.hint}</span>
    </>
  );
}
