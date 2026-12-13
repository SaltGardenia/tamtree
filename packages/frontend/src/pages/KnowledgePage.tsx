/**
 * /knowledge — WS3 knowledge bases (P6.1): retrieval collections agents search
 * with the managed knowledge.search tool. This page lists them and creates new
 * ones; a base's documents and settings live on its own /knowledge/:id page.
 *
 * P11.1: rebuilt onto the shared listing primitives (IA11 — nothing here is
 * hand-rolled), and the create modal replaced by the source-first wizard. The
 * wizard is `/knowledge/new` now rather than a box that unfolded above the stat
 * strip, the toolbar, the tabs and the grid — source tiles sharing a scroll
 * with the collection they add to, behind a primary that read "Cancel" while it
 * was open, at no URL anyone could link to.
 *
 * **The stat strip carries current totals rather than windowed measurements,
 * and that is deliberate.** The benchmark asks every tile to name its window,
 * because a bare number over an unstated period is ambiguous. A knowledge base
 * has no run history to window: what a person wants to know is how much is in
 * there *now* and whether anything is broken *now*, and those are unambiguous
 * without a period. There is no `/rollup` endpoint here and inventing one to
 * manufacture a 7-day delta would be padding, which the benchmark forbids more
 * strongly than it demands windows. Every tile still names its scope.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink, MoreVertical, Pin, PinOff, Plus, Trash2 } from 'lucide-react';
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';

import { Badge, Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, ConfirmDialog, CountChip, EmptyState, EntityCard, EntityCardSkeleton, FilterBar, FilterChip, IdentityTile, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, PageHeader, Pagination, Skeleton, SortableTh, SortChip, StatStrip, StatTile, TabCount, Table, TableFrame, Tabs, TabsList, TabsTrigger, Timestamp, Tooltip, Td, Th, Tr, ViewToggle, useToast, TdDate } from '../components/ui';
import { byKey, byNameThenId, timeValue, type SortDirection, type SortValue } from '../lib/compare';
import { useListPipeline } from '../lib/list-pipeline';
import { type ListStateSchema, useListState } from '../lib/list-state';
import { useListView } from '../lib/list-view';
import {
  type KnowledgeBase,
  cardSyncLabel,
  deleteKnowledgeBase,
  knowledgeBasesRefetchInterval,
  listKnowledgeBases,
} from '../lib/knowledge';
import {
  kbActivity,
  kbCountChips,
  kbDraftSummary,
  kbEmbeddingLabel,
  kbHref,
  kbIsStale,
  kbMatchesSearch,
} from '../lib/knowledge-card';
import { usePinned } from '../lib/pinned';
import { cn } from '../lib/utils';

type TabKey = 'all' | 'working' | 'attention' | 'stale';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'working', label: 'Updating' },
  { key: 'attention', label: 'Needs attention' },
  { key: 'stale', label: 'Not synced in 30 days' },
];

/** The table's columns, plus `updated`, which the cards show and the table
 *  doesn't. */
type SortKey = 'name' | 'documents' | 'passages' | 'embedding' | 'synced' | 'updated';

const PAGE_SIZE = 24;

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'updated', label: 'Updated', natural: 'desc' },
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'documents', label: 'Documents', natural: 'desc' },
  { value: 'passages', label: 'Passages', natural: 'desc' },
  { value: 'embedding', label: 'Embedding', natural: 'asc' },
  { value: 'synced', label: 'Last synced', natural: 'desc' },
];

/** Everything about the list that a link should carry. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'store' | 'sync' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'updated', direction: 'desc' },
  },
  filters: {
    store: { default: '' },
    sync: { default: '' },
    tab: { default: 'all', values: TABS.map((t) => t.key) },
  },
};

const nf = new Intl.NumberFormat('en-US');

function matchesTab(kb: KnowledgeBase, tab: TabKey): boolean {
  if (tab === 'all') return true;
  if (tab === 'working') return kb.active_document_count > 0;
  if (tab === 'attention') return kb.error_document_count > 0;
  return kbIsStale(kb);
}

export function KnowledgePage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { toast } = useToast();

  const kbs = useQuery({
    queryKey: ['knowledge-bases'],
    queryFn: listKnowledgeBases,
    // P6.3 (D-K6): poll only while some base is actually ingesting, and stop as
    // soon as they all settle — same rule as the detail page.
    refetchInterval: (query) => knowledgeBasesRefetchInterval(query.state.data?.items),
  });

  // Search, sort, filters, tab and page live in the URL (`useListState`).
  const list = useListState('knowledge', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const { store, sync } = list.filters;
  const tab = list.filters.tab as TabKey;
  const [view, setView] = useListView('knowledge');
  const [confirming, setConfirming] = useState<KnowledgeBase | null>(null);
  const { pinned, toggle: togglePin, prune } = usePinned('knowledge');

  const items = useMemo(() => kbs.data?.items ?? [], [kbs.data]);

  useEffect(() => {
    if (items.length > 0) prune(items.map((kb) => kb.id));
  }, [items, prune]);

  const remove = useMutation({
    mutationFn: (id: string) => deleteKnowledgeBase(id),
    onSuccess: (_result, id) => {
      const name = items.find((kb) => kb.id === id)?.name ?? 'Knowledge base';
      void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      toast(`Deleted “${name}”.`, 'success');
    },
    onError: () => toast('Couldn’t delete that knowledge base.', 'error'),
  });

  const storeOptions = useMemo(() => {
    const names = Array.from(new Set(items.map((kb) => kb.vector_store))).sort();
    return [{ value: '', label: 'Any storage' }, ...names.map((n) => ({ value: n, label: n }))];
  }, [items]);

  const syncOptions = useMemo(() => {
    const values = Array.from(new Set(items.map((kb) => kb.sync_frequency))).sort();
    return [{ value: '', label: 'Any schedule' }, ...values.map((v) => ({ value: v, label: v }))];
  }, [items]);

  const tabCounts = useMemo(() => {
    const base = items.filter(
      (kb) =>
        kbMatchesSearch(kb, search) &&
        (store === '' || kb.vector_store === store) &&
        (sync === '' || kb.sync_frequency === sync),
    );
    return {
      all: base.length,
      working: base.filter((kb) => matchesTab(kb, 'working')).length,
      attention: base.filter((kb) => matchesTab(kb, 'attention')).length,
      stale: base.filter((kb) => matchesTab(kb, 'stale')).length,
    } satisfies Record<TabKey, number>;
  }, [items, search, store, sync]);

  // One pipeline, both views. If the two could disagree about which bases match,
  // the toggle would be a bug rather than a preference. Pinning reorders within
  // the sort, never instead of it, and never changes membership.
  const {
    visible,
    pageRows,
    page: currentPage,
    pageCount,
    total,
  } = useListPipeline(items, {
    id: (kb) => kb.id,
    match: useCallback(
      (kb: KnowledgeBase) =>
        kbMatchesSearch(kb, search) &&
        (store === '' || kb.vector_store === store) &&
        (sync === '' || kb.sync_frequency === sync) &&
        matchesTab(kb, tab),
      [search, store, sync, tab],
    ),
    // One sort for the whole list, reading what each column shows. A base
    // never synced, or with no embedding model, sorts last.
    compare: useMemo(() => {
      const accessor = (kb: KnowledgeBase): SortValue => {
        switch (sort.key) {
          case 'name':
            return kb.name;
          case 'documents':
            return kb.document_count;
          case 'passages':
            return kb.chunk_count;
          case 'embedding':
            return kbEmbeddingLabel(kb) ?? null;
          case 'synced':
            return timeValue(kb.last_synced_at);
          case 'updated':
            return timeValue(kb.updated_at);
        }
      };
      return byKey(accessor, sort.direction, byNameThenId);
    }, [sort]),
    pinned,
    page,
    pageSize: PAGE_SIZE,
  });

  const activeFilters = list.activeFilterCount - (tab !== 'all' ? 1 : 0);

  const totals = useMemo(
    () => ({
      bases: items.length,
      documents: items.reduce((sum, kb) => sum + kb.document_count, 0),
      chunks: items.reduce((sum, kb) => sum + kb.chunk_count, 0),
      active: items.reduce((sum, kb) => sum + kb.active_document_count, 0),
      failing: items.reduce((sum, kb) => sum + kb.error_document_count, 0),
    }),
    [items],
  );

  const filtersActive = list.filtersActive;
  /** Leaves sort alone: an ordering choice never causes an empty result. */
  const clearFilters = list.clearFilters;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Knowledge"
        lede="Collections your agents can search to answer from your own documents."
        docs="user-guide/agents-and-ai/knowledge-bases"
        actions={
          <>
            {/* ADR D3: a collection already filled elsewhere, searched as is. */}
            <Button variant="secondary" onClick={() => navigate('/knowledge/attach')}>
              Attach a collection
            </Button>
            <Button
              icon={<Plus className="h-4 w-4" aria-hidden />}
              onClick={() => navigate('/knowledge/new')}
            >
              New knowledge base
            </Button>
          </>
        }
      />

      <StatStrip className="mt-6">
        <StatTile
          label="Knowledge bases"
          value={kbs.isLoading ? <Skeleton className="h-7 w-12" /> : nf.format(totals.bases)}
          detail="In this workspace"
        />
        <StatTile
          label="Documents"
          value={kbs.isLoading ? <Skeleton className="h-7 w-12" /> : nf.format(totals.documents)}
          detail={
            totals.active > 0
              ? `${nf.format(totals.active)} still indexing`
              : 'Across all knowledge bases'
          }
        />
        <StatTile
          label="Passages indexed"
          value={kbs.isLoading ? <Skeleton className="h-7 w-12" /> : nf.format(totals.chunks)}
          detail="What agents actually search"
        />
        <StatTile
          label="Needs attention"
          value={kbs.isLoading ? <Skeleton className="h-7 w-12" /> : nf.format(totals.failing)}
          detail={totals.failing > 0 ? 'Documents that failed to index' : 'Nothing failing'}
        />
      </StatStrip>

      <ListToolbar
        className="mt-6"
        search={{
          value: search,
          onChange: setSearch,
          placeholder: 'Search knowledge bases…',
          label: 'Search knowledge bases',
        }}
        trailing={
          <>
            <ViewToggle
              value={view}
              onChange={setView}
              options={CARD_TABLE_VIEW_OPTIONS}
              withLabels
              aria-label="Knowledge view"
            />
            <SortChip
              options={SORT_OPTIONS}
              sort={sort}
              isDefault={list.sortIsDefault}
              onChange={list.setSort}
            />
          </>
        }
      >
        <FilterBar onClear={activeFilters > 0 ? clearFilters : undefined}>
          <FilterChip
            label="Storage"
            options={storeOptions}
            selected={store || undefined}
            onSelect={(value) => setFilter('store', value)}
          />
          <FilterChip
            label="Schedule"
            options={syncOptions}
            selected={sync || undefined}
            onSelect={(value) => setFilter('sync', value)}
          />
        </FilterBar>
      </ListToolbar>

      <Tabs
        className="mt-3"
        value={tab}
        onValueChange={(value) => setFilter('tab', value)}
      >
        <TabsList aria-label="Knowledge base activity" variant="underline">
          {TABS.map((entry) => (
            <TabsTrigger key={entry.key} value={entry.key}>
              {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {kbs.isLoading && (
        <CardGrid className="mt-4">
          {Array.from({ length: 6 }).map((_entry, index) => (
            <EntityCardSkeleton key={`skeleton-${index}`} />
          ))}
        </CardGrid>
      )}

      {kbs.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your knowledge bases — refresh to try again.
        </p>
      )}

      {kbs.data && items.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No knowledge bases yet."
          detail="A knowledge base is a set of documents your agents can look things up in — a handbook, a docs site, a spreadsheet of past tickets."
          action={
            <Button variant="secondary" onClick={() => navigate('/knowledge/new')}>
              Create your first knowledge base
            </Button>
          }
        />
      )}

      {kbs.data && items.length > 0 && visible.length === 0 && (
        <EmptyState
          className="mt-4"
          variant="results"
          title={
            search.trim()
              ? `No knowledge bases match “${search.trim()}”.`
              : 'No knowledge bases match these filters.'
          }
          detail="Try a different search, tab, or filter."
          action={
            <Button variant="secondary" onClick={clearFilters} disabled={!filtersActive}>
              Clear filters
            </Button>
          }
        />
      )}

      {visible.length > 0 && view === 'cards' && (
        <CardGrid className="mt-4">
          {pageRows.map((kb) => (
            <EntityCard
              key={kb.id}
              to={kbHref(kb)}
              leading={
                <IdentityTile id={kb.id} label={kb.name} size="sm" />
              }
              /* Sized to its content: the common (Flows) card. */
              className="min-h-0"
              title={kb.name}
              badge={kb.status === 'draft' ? <Badge tone="warn">Draft</Badge> : undefined}
              /* R2-F-012: omit an empty description rather than say so. */
              description={kb.status === 'draft' ? kbDraftSummary(kb) : kb.description}
              chips={
                <>
                  {kbCountChips(kb).map((chip) => (
                    <CountChip key={chip.label} count={chip.count} label={chip.label} />
                  ))}
                  <ActivityMark kb={kb} />
                </>
              }
              footer={<CardFooter kb={kb} />}
              pin={
                <button
                  type="button"
                  aria-label={`Pin ${kb.name}`}
                  aria-pressed={pinned.has(kb.id)}
                  className={cn(
                    'rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink',
                    pinned.has(kb.id) && 'text-brand',
                  )}
                  onClick={() => togglePin(kb.id)}
                >
                  <Pin size={15} aria-hidden />
                </button>
              }
              actions={
                <KbActionsMenu
                  kb={kb}
                  pinned={pinned.has(kb.id)}
                  busy={remove.isPending}
                  onOpen={() => navigate(kbHref(kb))}
                  onPin={() => togglePin(kb.id)}
                  onDelete={() => setConfirming(kb)}
                />
              }
            />
          ))}
        </CardGrid>
      )}

      {visible.length > 0 && view === 'table' && (
        <TableFrame className="mt-4">
          <Table>
            <thead>
              <Tr>
                <SortableTh label="Name" sortKey="name" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit numeric label="Documents" sortKey="documents" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit numeric label="Passages" sortKey="passages" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit label="Embedding" sortKey="embedding" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit label="Last synced" sortKey="synced" sort={sort} onSort={list.toggleSort} />
                <Th fit aria-label="Actions" />
              </Tr>
            </thead>
            <tbody>
              {pageRows.map((kb) => (
                <Tr
                  key={kb.id}
                  interactive
                  onClick={() => navigate(kbHref(kb))}
                >
                  <Td className="font-medium text-ink">
                    <span className="flex items-center gap-2">
                      <IdentityTile id={kb.id} label={kb.name} size="sm" />
                      <span className="truncate" title={kb.description || undefined}>
                        {kb.name}
                      </span>
                      {kb.status === 'draft' && <Badge tone="warn">Draft</Badge>}
                      {pinned.has(kb.id) && (
                        <>
                          <Pin size={13} className="text-brand" aria-hidden />
                          <span className="sr-only">Pinned</span>
                        </>
                      )}
                    </span>
                  </Td>
                  <Td fit numeric className="text-ink-2">
                    {kb.document_count ? nf.format(kb.document_count) : '—'}
                  </Td>
                  <Td fit numeric className="text-ink-2">
                    {kb.chunk_count ? nf.format(kb.chunk_count) : '—'}
                  </Td>
                  <Td fit className="text-ink-2">{kbEmbeddingLabel(kb) ?? '—'}</Td>
                  <TdDate iso={kb.last_synced_at} empty="Never" />
                  <Td fit numeric onClick={(event) => event.stopPropagation()}>
                    <KbActionsMenu
                      kb={kb}
                      pinned={pinned.has(kb.id)}
                      busy={remove.isPending}
                      dense
                      onOpen={() => navigate(kbHref(kb))}
                      onPin={() => togglePin(kb.id)}
                      onDelete={() => setConfirming(kb)}
                    />
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </TableFrame>
      )}

      {visible.length > 0 && (
        <Pagination
          className="mt-6"
          page={currentPage}
          pageCount={pageCount}
          onPageChange={setPage}
          total={total}
          pageSize={PAGE_SIZE}
        />
      )}

      <ConfirmDialog
        isOpen={confirming !== null}
        title={`Delete “${confirming?.name ?? ''}”?`}
        description="Its documents and everything indexed from them are removed. Agents attached to it lose access immediately."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
        onClose={() => setConfirming(null)}
        onConfirm={() => {
          if (confirming) remove.mutate(confirming.id);
          setConfirming(null);
        }}
      />
    </div>
  );
}

/** P6.3: what the base is doing right now, if anything. Activity leads, errors
 *  follow — see `kbActivity`, where that rule is tested. */
function ActivityMark({ kb }: { kb: KnowledgeBase }) {
  const activity = kbActivity(kb);
  if (activity.kind === 'idle') return null;
  const working = activity.kind === 'working';
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 text-xs',
        working ? 'text-running-ink' : 'text-danger-ink',
      )}
    >
      <span
        className={cn(
          'size-1.5 rounded-full',
          working ? 'animate-pulse bg-running-ink' : 'bg-danger-ink',
        )}
      />
      {activity.label}
    </span>
  );
}

function CardFooter({ kb }: { kb: KnowledgeBase }) {
  /* The common (Flows) card's footer: what it runs on, then *when*. The
     storage name was the same word on every card; the Storage filter and the
     table carry it. */
  const embedding = kbEmbeddingLabel(kb);
  const sync = cardSyncLabel(kb);
  const parts: ReactNode[] = [
    kb.mode === 'attached' ? 'Attached collection' : (embedding ?? 'Not indexed yet'),
  ];
  if (sync === 'synced' && kb.last_synced_at)
    parts.push(
      <span key="sync">
        synced <Timestamp iso={kb.last_synced_at} format="age" />
      </span>,
    );
  else if (sync === 'never synced') parts.push('never synced');
  return (
    <span className="truncate" title={embedding ?? undefined}>
      {parts.map((part, index) => (
        <span key={index}>
          {index > 0 && ' · '}
          {part}
        </span>
      ))}
    </span>
  );
}

/** One menu, both views — two action surfaces drift. */
function KbActionsMenu({
  kb,
  pinned,
  busy,
  dense = false,
  onOpen,
  onPin,
  onDelete,
}: {
  kb: KnowledgeBase;
  pinned: boolean;
  busy: boolean;
  dense?: boolean;
  onOpen: () => void;
  onPin: () => void;
  onDelete: () => void;
}) {
  return (
    <Menu>
      <Tooltip content={`Actions for ${kb.name}`}>
        <MenuTrigger
          aria-label={`Actions for ${kb.name}`}
          className={
            dense ? 'rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink' : undefined
          }
        >
          <MoreVertical size={15} aria-hidden />
        </MenuTrigger>
      </Tooltip>
      <MenuContent>
        <MenuItem icon={<ExternalLink className="h-4 w-4" aria-hidden />} onSelect={onOpen}>
          Open
        </MenuItem>
        <MenuItem icon={pinned ? <PinOff className="h-4 w-4" aria-hidden /> : <Pin className="h-4 w-4" aria-hidden />} onSelect={onPin}>
          {pinned ? 'Unpin' : 'Pin'}
        </MenuItem>
        <MenuSeparator />
        <MenuItem danger icon={<Trash2 className="h-4 w-4" aria-hidden />} disabled={busy} onSelect={onDelete}>
          Delete
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
