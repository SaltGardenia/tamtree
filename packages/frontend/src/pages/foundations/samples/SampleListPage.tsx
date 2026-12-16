/**
 * A listing page built entirely from `components/ui`, against deliberately
 * hostile fixture data — the second half of the foundations reference.
 *
 * The foundations page shows each primitive alone, at rest, with copy chosen to
 * flatter it. That is a catalogue, and a catalogue cannot tell you whether a
 * card survives a 90-character title, whether the grid still reads with a
 * fourteen-chip row in it, or whether the table's last column stays reachable
 * next to a 320px rail. Those are compositional questions, and they only have
 * answers at full size with awkward data in them.
 *
 * So: the real primitives, the real toolbar order, one `useMemo` feeding both
 * views, and 237 records containing every edge case on purpose. Dev-only —
 * fixtures are not product surface. See `foundations-dev-only.test.ts`.
 *
 * The page frame is `LIST_PAGE_FRAME`, which caps it. This page ran to the
 * full window until 2026-08-15, on the reasoning that an `auto-fill` grid
 * should use whatever width it is given — and what that produced was a listing
 * handing over to a `/foundations/form` two-thirds as wide, one click away.
 * The constant's cap carries its own gutters so both benchmarks land on the
 * same 1280px content box; see `list-layout.ts` for the arithmetic.
 *
 * The page owns its own header: a `PageHeader` **inside the content** with the
 * title, the lede, and the primary on the title row. It does not call
 * `usePageHeader`, so the shell bar falls back to its breadcrumb — a page's
 * primary action is not app chrome, and up there it shares a row with the global
 * search and the theme switch, which belong to every page equally.
 *
 * The controls that operate on the *list* rather than the page — `Filters`, the
 * view toggle, `Sort` — sit together at the end of the toolbar, one row down,
 * beside the search box they work with. Splitting them across two rows put half
 * the list's controls next to a button that creates a record, which is a
 * different kind of thing entirely. Filters is a disclosure, not a decoration —
 * the filter row below only exists while it is pressed, and its count is what
 * stops a hidden active filter from looking like an empty result.
 */

import { Plus } from 'lucide-react';
import { useMemo, useState } from 'react';

import {
  Button,
  CARD_TABLE_VIEW_OPTIONS,
  CardGrid,
  EmptyState,
  EntityCardSkeleton,
  FilterBar,
  FilterChip,
  FilterChipGroup,
 
  LIST_PAGE_FRAME,
  ListToolbar,
  PageHeader,
  Pager,
  Pagination,
  SortableTh,
  SortChip,
  StatStrip,
  TabCount,
  Table,
  TableFrame,
  Tabs,
  TabsList,
  TabsTrigger,
  Th,
  ViewToggle,
} from '../../../components/ui';
import { pageCountOf, pageSlice, clampPage } from '../../../lib/ui/pagination';
import { byKey, nextSort, timeValue, type SortDirection, type SortState, type SortValue } from '../../../lib/ui/compare';
import { Specimen, Stage, StageNote } from '../chrome';
import { SAMPLE_MODELS, SAMPLE_RECORDS, SAMPLE_TOTALS, type SampleRecord } from './fixtures';
import {
  SampleCard,
  SampleRow,
  SampleStatStrip,
} from './sample-list-parts';

type ViewMode = 'cards' | 'table';
type TabKey = 'all' | 'live' | 'attention' | 'draft';
type SortKey = 'name' | 'runs' | 'success' | 'updated';
/** Which of the four list states to render. A page that can only be seen in
 *  one state is a page whose other three states nobody has looked at. */
type StateMode = 'loaded' | 'loading' | 'error' | 'empty';

const PAGE_SIZE = 20;

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'live', label: 'Live' },
  { key: 'attention', label: 'Needs attention' },
  { key: 'draft', label: 'Draft' },
];

/** The resting order. Sorting by it is not a filter you applied. */
const DEFAULT_SORT: SortState<SortKey> = { key: 'updated', direction: 'desc' };

/** One entry per sortable column, with the direction a first click uses. */
const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'updated', label: 'Updated', natural: 'desc' },
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'runs', label: 'Runs', natural: 'desc' },
  { value: 'success', label: 'Success', natural: 'desc' },
];

const STATE_OPTIONS = [
  { value: 'loaded' as const, label: 'Loaded' },
  { value: 'loading' as const, label: 'Loading' },
  { value: 'error' as const, label: 'Error' },
  { value: 'empty' as const, label: 'Empty workspace' },
];

const ANY_MODEL = '';

function matchesTab(record: SampleRecord, tab: TabKey): boolean {
  switch (tab) {
    case 'all':
      return true;
    case 'live':
      return record.tone === 'live' || record.tone === 'running';
    case 'attention':
      return record.tone === 'danger' || record.tone === 'warn';
    case 'draft':
      return record.tone === 'neutral';
  }
}

function matchesSearch(record: SampleRecord, needle: string): boolean {
  if (!needle) return true;
  return (
    record.name.toLowerCase().includes(needle) ||
    (record.description ?? '').toLowerCase().includes(needle)
  );
}

export function SampleListPage() {
  const [view, setView] = useState<ViewMode>('cards');
  const [stateMode, setStateMode] = useState<StateMode>('loaded');
  const [search, setSearch] = useState('');
  const [model, setModel] = useState(ANY_MODEL);
  const [tab, setTab] = useState<TabKey>('all');
  // One sort state, two controls over it: the chip (both views) and the
  // headers (table). A real page keeps it in the URL with `useListState`; the
  // specimen keeps it local so it doesn't write to the gallery's URL.
  const [sort, setSort] = useState<SortState<SortKey>>(DEFAULT_SORT);
  const toggleSort = (key: SortKey) =>
    setSort((current) =>
      nextSort(current, key, SORT_OPTIONS.find((o) => o.value === key)?.natural ?? 'asc'),
    );
  const [page, setPage] = useState(1);

  // Only what the revealed row holds. The search box is always on screen and
  // the tabs are their own control, so counting either would put a number on
  // the button for something the user can already see.
  const activeFilters = model === ANY_MODEL ? 0 : 1;


  const all = stateMode === 'empty' ? [] : [...SAMPLE_RECORDS];
  const needle = search.trim().toLowerCase();

  // One array, both views. If cards and table can disagree about which records
  // match, the toggle is a bug rather than a preference.
  const visible = useMemo(() => {
    const filtered = all.filter(
      (record) =>
        matchesSearch(record, needle) &&
        (model === ANY_MODEL || record.model === model) &&
        matchesTab(record, tab),
    );
    const accessor = (record: SampleRecord): SortValue => {
      switch (sort.key) {
        case 'name':
          return record.name;
        case 'runs':
          return record.runs;
        case 'success':
          return record.successRate ?? null;
        case 'updated':
          return timeValue(record.updatedAt);
      }
    };
    return [...filtered].sort(byKey(accessor, sort.direction));
  }, [all, needle, model, tab, sort]);

  const tabCounts = useMemo(
    () =>
      Object.fromEntries(
        TABS.map((entry) => [entry.key, all.filter((r) => matchesTab(r, entry.key)).length]),
      ) as Record<TabKey, number>,
    [all],
  );

  const rows = visible;
  const pageCount = pageCountOf(rows.length, PAGE_SIZE);
  // Filtering can shrink the set under the page we are on; clamping is what
  // stops that showing an empty panel over a non-empty list.
  const current = clampPage(page, pageCount);
  const pageRows = pageSlice(rows, current, PAGE_SIZE);

  const clearFilters = () => {
    setSearch('');
    setModel(ANY_MODEL);
    setTab('all');
    setPage(1);
    // Sort is deliberately left alone: an ordering choice never causes an
    // empty result, so resetting it would be a surprising no-op.
  };

  return (
    <div className={LIST_PAGE_FRAME}>
      {/* Page-local scaffolding — the explanation of what you are looking at,
          and the switch for the states that are otherwise unreachable. It is
          not part of the listing shape being demonstrated. */}
      <Stage tint className="mb-8">
        <Specimen
          title="What this page is"
          code="pages/foundations/samples/SampleListPage.tsx"
          note="Dev only. Fixtures, not records."
        >
          <p className="max-w-[70ch] text-sm leading-[1.6] text-ink-2">
            The listing benchmark composed from the shared library and pointed at 237
            records of deliberately hostile fixture data — a 90-character name, an
            unbroken 70-character token, a null description, a six-figure run count,
            zero-run records and one of every status tone. If a layout gives way, it
            gives way here first.
          </p>
          <StageNote>
            The four list states are a switch rather than a code path, because three of
            them are otherwise only reachable by breaking something. The tag rows are
            new: this page reported that outside{' '}
            <code className="font-mono text-xs">TagInput</code> the library had no way to
            render a tag at all, and the fourteen-tag record is why{' '}
            <code className="font-mono text-xs">TagList</code> takes a{' '}
            <code className="font-mono text-xs">max</code> rather than drawing what it is
            given.
          </StageNote>
          <div className="mt-4">
            <FilterChipGroup
              aria-label="List state"
              items={STATE_OPTIONS}
              value={stateMode}
              onChange={(next) => {
                setStateMode(next);
                setPage(1);
              }}
            />
          </div>
        </Specimen>
      </Stage>

      {/* The title row carries the one action that makes a record, and nothing
          else. Everything that filters, sorts or re-renders the list is on the
          toolbar with the search box.

          `sticky`: a listing is the longest scroll in the product — 237 records
          here, twelve pages of them — and `New record` used to be reachable only
          by scrolling back to the top. Pinned, it narrows to a bar carrying the
          two things still doing work down there: which collection you are in,
          and the button that adds to it. Only this row pins; the strip, the
          toolbar and the tabs travel with the list they describe. */}
      <PageHeader
        sticky
        title="Sample listing"
        lede="Everything a record listing is made of, in the order a listing puts it."
        docs="contributing/deep-dives/frontend"
        actions={<Button icon={<Plus className="h-4 w-4" aria-hidden />}>New record</Button>}
      />

      <StatStrip className="mt-6">
        <SampleStatStrip
          totals={stateMode === 'loading' ? undefined : SAMPLE_TOTALS}
          failed={stateMode === 'error'}
        />
      </StatStrip>

      {stateMode === 'error' ? (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn&rsquo;t load your records — refresh to try again.
        </p>
      ) : stateMode === 'loading' ? (
        <CardGrid className="mt-6">
          {Array.from({ length: 6 }, (_, i) => (
            <EntityCardSkeleton key={i} />
          ))}
        </CardGrid>
      ) : stateMode === 'empty' ? (
        <EmptyState
          className="mt-6"
          title="No records yet."
          detail="A record is one configured job — a model, its tools, and the instructions it reads before every reply. Make one and it shows up here."
          action={
            <div className="mt-4 flex flex-col items-center gap-2">
              <Button variant="secondary">Create your first record</Button>
              <a className="text-xs text-ink-3 underline hover:text-ink-2" href="#browse">
                or start from a template
              </a>
            </div>
          }
        />
      ) : (
        <>
          <ListToolbar
            className="mt-6"
            search={{
              value: search,
              onChange: (value) => {
                setSearch(value);
                setPage(1);
              },
              placeholder: 'Search records…',
              label: 'Search records',
            }}
            trailing={
              <>
                <ViewToggle
                  value={view}
                  onChange={setView}
                  options={CARD_TABLE_VIEW_OPTIONS}
                  withLabels
                  aria-label="Records view"
                />
                {/* Sort sits apart from the filters: an ordering choice never
                    causes an empty result, so it is the one control here that is
                    safe to leave in view.
                    `defaultValue` is what stops it shouting. Sort always has a
                    value, so it used to be permanently brand-lit next to
                    genuinely inactive filter chips — the one control you had
                    not touched, styled as the one you had. */}
                <SortChip
                  options={SORT_OPTIONS}
                  sort={sort}
                  isDefault={
                    sort.key === DEFAULT_SORT.key && sort.direction === DEFAULT_SORT.direction
                  }
                  onChange={setSort}
                />
              </>
            }
          >
            <FilterBar onClear={activeFilters > 0 ? clearFilters : undefined}>
                <FilterChip
                  label="Model"
                  options={[
                    { value: ANY_MODEL, label: 'Any model' },
                    ...SAMPLE_MODELS.map((m) => ({ value: m, label: m })),
                  ]}
                  selected={model || undefined}
                  onSelect={(value) => {
                    setModel(value);
                    setPage(1);
                  }}
                />
            </FilterBar>
          </ListToolbar>

          <Tabs
            className="mt-3"
            value={tab}
            onValueChange={(value) => {
              setTab(value as TabKey);
              setPage(1);
            }}
          >
            <TabsList aria-label="Record status" variant="underline">
              {TABS.map((entry) => (
                <TabsTrigger key={entry.key} value={entry.key}>
                  {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>

          {visible.length === 0 ? (
            <EmptyState
              className="mt-6"
              variant="results"
              title="No records match these filters."
              detail="Try a different search, tab, or filter."
              action={
                <Button className="mt-4" variant="secondary" onClick={clearFilters}>
                  Clear filters
                </Button>
              }
            />
          ) : view === 'cards' ? (
            <>
              <CardGrid className="mt-4">
                {pageRows.map((record) => (
                  <SampleCard key={record.id} record={record} />
                ))}
              </CardGrid>
              <div className="mt-4 overflow-hidden rounded border border-line bg-surface">
                <Pagination
                  page={current}
                  pageCount={pageCount}
                  onPageChange={setPage}
                  total={rows.length}
                  pageSize={PAGE_SIZE}
                />
              </div>
            </>
          ) : (
            <TableFrame className="mt-4">
              <Table>
                <thead>
                  <tr>
                    <SortableTh label="Name" sortKey="name" sort={sort} onSort={toggleSort} />
                    <Th>Tags</Th>
                    <Th fit>Status</Th>
                    <Th fit>Model</Th>
                    <SortableTh fit label="Runs" sortKey="runs" sort={sort} onSort={toggleSort} numeric />
                    <SortableTh fit label="Success" sortKey="success" sort={sort} onSort={toggleSort} numeric />
                    <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={toggleSort} />
                    <Th fit aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {pageRows.map((record) => (
                    <SampleRow key={record.id} record={record} />
                  ))}
                </tbody>
              </Table>
              <Pagination
                page={current}
                pageCount={pageCount}
                onPageChange={setPage}
                total={rows.length}
                pageSize={PAGE_SIZE}
              />
            </TableFrame>
          )}

          <Stage tint className="mt-10">
            <Specimen
              title="Two pagers, two jobs"
              code="components/ui/pagination.tsx · pager.tsx"
              note="Numbered needs an honest total. Keyset does not."
            >
              <StageNote>
                <code className="font-mono text-xs">Pagination</code> is for a set already
                in memory, where the total is a fact about an array.{' '}
                <code className="font-mono text-xs">Pager</code> is for a keyset-paginated
                endpoint with no total, where a numbered row would have to invent one. The
                API is the tell: if you cannot answer &ldquo;which page of how many&rdquo;
                truthfully, you want the one below.
              </StageNote>
              <div className="mt-4 overflow-hidden rounded border border-line bg-surface">
                <Pagination
                  page={current}
                  pageCount={pageCount}
                  onPageChange={setPage}
                  total={rows.length}
                  pageSize={PAGE_SIZE}
                />
                <Pager
                  onPrev={() => setPage(current - 1)}
                  onNext={() => setPage(current + 1)}
                  hasPrev={current > 1}
                  hasNext={current < pageCount}
                />
              </div>
            </Specimen>
          </Stage>
        </>
      )}
    </div>
  );
}
