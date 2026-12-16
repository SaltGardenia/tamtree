/**
 * /evals — Evaluations (evals.html design): plain-language test
 * conversations that keep agents honest. Suites hold cases (written by hand,
 * saved from real runs, or auto-seeded from negative feedback); a suite runs
 * against a published workflow in pretend mode, and — attached as a publish
 * gate — blocks a new version that scores below its threshold.
 *
 * **The listing lists.** It used to be a master/detail split: a column of
 * suites at 0.32fr beside four hand-rolled panels at 0.68fr, with the suite you
 * were reading identified only by a tinted row. A suite now has a URL —
 * `/evals/:id` — so it can be linked to from a run, a gate or a message, and
 * the panels are that page's `Section`s.
 *
 * That split also had no loading state and no error state at all: `isLoading`
 * only suppressed the empty state, so a slow fetch rendered a bare header and a
 * failed one rendered the same. All four states are here now.
 *
 * **No stat strip.** A suite's honest figures — pass rate, last run — belong to
 * a *run* against a *workflow*, and a workspace-wide roll-up of them would be
 * averaging across different workflows at different versions. There is no
 * rollup endpoint and inventing one to fill four tiles is the padding the
 * benchmark forbids.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MoreVertical, Pin, Plus, Trash2, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';

import { Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, ConfirmDialog, CountChip, EmptyState, EntityCard, EntityCardSkeleton, Field, IdentityTile, Input, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, PageHeader, Pagination, SortableTh, SortChip, TabCount, Table, TableFrame, TableSkeleton, Tabs, TabsList, TabsTrigger, Td, TdTitle, Th, Tr, ViewToggle, useToast } from '../components/ui';
import {
  suiteChips,
  suiteMatchesSearch,
  suiteTone,
} from '../lib/evals/eval-card';
import { createEvalSuite, deleteEvalSuite, listEvalSuites, type EvalSuite } from '../lib/api/evals';
import { byKey, byNameThenId, type SortDirection, type SortValue } from '../lib/ui/compare';
import { useListPipeline } from '../lib/ui/list-pipeline';
import { type ListStateSchema, useListState } from '../lib/ui/list-state';
import { useListView } from '../lib/ui/list-view';
import { usePinned } from '../lib/ui/pinned';
import { cn } from '../lib/ui/utils';

const PAGE_SIZE = 24;

/** Tabs are the status axis, and `case_count` is the only honest one a suite
 *  has. "Gating a workflow" would need the per-flow gate walk the detail page
 *  does, which is N reads — too much to spend on a tab count. */
type TabKey = 'all' | 'ready' | 'empty';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'ready', label: 'Has checks' },
  { key: 'empty', label: 'No checks yet' },
];

/** A flow's own suite has no description of its own; say what it holds. */
/* The card omits an empty description rather than saying so.
   The flow-tests line was the same sentence on most cards; "Flow tests" in
   the footer says it once. */
function suiteDescription(suite: EvalSuite) {
  return suite.description || undefined;
}

function matchesTab(suite: EvalSuite, tab: TabKey): boolean {
  if (tab === 'all') return true;
  if (tab === 'ready') return suite.case_count > 0;
  return suite.case_count === 0;
}

type SortKey = 'name' | 'checks';

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'checks', label: 'Checks', natural: 'desc' },
];

/** Everything about the list that a link should carry. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'name', direction: 'asc' },
  },
  filters: {
    tab: { default: 'all', values: TABS.map((t) => t.key) },
  },
};

export function EvalsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const suites = useQuery({ queryKey: ['eval-suites'], queryFn: listEvalSuites });

  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  // Search, sort, tab and page live in the URL (`useListState`).
  const list = useListState('evals', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const tab = list.filters.tab as TabKey;
  const [view, setView] = useListView('evals', 'table');
  const [confirming, setConfirming] = useState<EvalSuite | null>(null);
  const { pinned, toggle: togglePin, prune } = usePinned('evals');

  const items = useMemo(() => suites.data?.items ?? [], [suites.data]);

  useEffect(() => {
    if (items.length > 0) prune(items.map((suite) => suite.id));
  }, [items, prune]);

  // Creating lands you where you configure: a suite with no checks protects
  // nothing, so the next thing to do is always on its own page.
  const create = useMutation({
    mutationFn: () => createEvalSuite({ name: name.trim(), description: description.trim() }),
    onSuccess: (suite) => {
      setName('');
      setDescription('');
      setAdding(false);
      void queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
      toast(`Created “${suite.name}”.`, 'success');
      navigate(`/evals/${suite.id}`);
    },
    onError: () => toast('Couldn’t create that suite.', 'error'),
  });

  const remove = useMutation({
    mutationFn: (id: string) => deleteEvalSuite(id),
    onSuccess: (_result, id) => {
      const removed = items.find((suite) => suite.id === id)?.name ?? 'Suite';
      void queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
      toast(`Deleted “${removed}”.`, 'success');
    },
    onError: () => toast('Couldn’t delete that suite.', 'error'),
  });

  const tabCounts = useMemo(() => {
    const base = items.filter((suite) => suiteMatchesSearch(suite, search));
    return Object.fromEntries(
      TABS.map((entry) => [entry.key, base.filter((suite) => matchesTab(suite, entry.key)).length]),
    ) as Record<TabKey, number>;
  }, [items, search]);

  // One pipeline, both views — if cards and the table could disagree about
  // which suites match, the toggle would be a bug rather than a preference.
  const { visible, pageRows, page: currentPage, pageCount, total } = useListPipeline(items, {
    id: (suite) => suite.id,
    match: useCallback(
      (suite: EvalSuite) => suiteMatchesSearch(suite, search) && matchesTab(suite, tab),
      [search, tab],
    ),
    // One sort for the whole list, from the chip or a header.
    compare: useMemo(() => {
      const accessor = (suite: EvalSuite): SortValue =>
        sort.key === 'checks' ? suite.case_count : suite.name;
      return byKey(accessor, sort.direction, byNameThenId);
    }, [sort]),
    pinned,
    page,
    pageSize: PAGE_SIZE,
  });

  const filtersActive = list.filtersActive;
  /** Leaves sort alone: an ordering choice never causes an empty result. */
  const clearFilters = list.clearFilters;

  const canSave = name.trim() !== '';

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Evaluations"
        lede="Test conversations a new version must pass before it can go live."
        docs="user-guide/runs/evals"
        actions={
          <Button
            icon={
              adding ? <X className="h-4 w-4" aria-hidden /> : <Plus className="h-4 w-4" aria-hidden />
            }
            onClick={() => setAdding((open) => !open)}
          >
            {adding ? 'Cancel' : 'New suite'}
          </Button>
        }
      />

      {/* Create is two fields inline, not a modal: a suite is a name and a
          sentence, and everything that makes it worth having — the checks, the
          gate, the grading model — is configured on the page you land on. */}
      {adding && (
        <form
          className="mt-6 rounded border border-line bg-surface p-5"
          onSubmit={(event) => {
            event.preventDefault();
            if (canSave && !create.isPending) create.mutate();
          }}
        >
          <div className="grid gap-4">
            <Field htmlFor="suite-name" label="Name" hint="You can change this later.">
              {(field) => (
                <Input
                  {...field}
                  autoFocus
                  placeholder="Refund answers"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              )}
            </Field>
            <Field
              htmlFor="suite-description"
              label="What does it protect?"
              hint="Optional — one line, so the next person knows what this suite is for."
            >
              {(field) => (
                <Input
                  {...field}
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                />
              )}
            </Field>
          </div>
          {create.isError && (
            <p className="mt-3 text-sm text-danger-ink">
              {create.error instanceof Error ? create.error.message : 'Couldn’t create the suite.'}
            </p>
          )}
          <div className="mt-4 flex justify-end">
            <Button type="submit" disabled={!canSave || create.isPending}>
              {create.isPending ? 'Creating…' : 'Create suite'}
            </Button>
          </div>
        </form>
      )}

      <ListToolbar
        className="mt-6"
        search={{
          value: search,
          onChange: setSearch,
          placeholder: 'Search suites…',
          label: 'Search suites',
        }}
        trailing={
          <>
            <ViewToggle
              value={view}
              onChange={setView}
              options={CARD_TABLE_VIEW_OPTIONS}
              withLabels
              aria-label="Suites view"
            />
            <SortChip
              options={SORT_OPTIONS}
              sort={sort}
              isDefault={list.sortIsDefault}
              onChange={list.setSort}
            />
          </>
        }
      />

      {/* No `Filters` disclosure: a suite has a name, a description and a check
          count, and the count is already the tab axis. A button revealing an
          empty row would be a control that does nothing. */}

      <Tabs
        className="mt-3"
        value={tab}
        onValueChange={(value) => setFilter('tab', value)}
      >
        <TabsList aria-label="Suite readiness" variant="underline">
          {TABS.map((entry) => (
            <TabsTrigger key={entry.key} value={entry.key}>
              {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {suites.isLoading &&
        (view === 'cards' ? (
          <CardGrid className="mt-4">
            {Array.from({ length: 6 }).map((_entry, index) => (
              <EntityCardSkeleton key={`skeleton-${index}`} />
            ))}
          </CardGrid>
        ) : (
          <TableSkeleton className="mt-4" rows={4} columns={3} />
        ))}

      {suites.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your test suites — refresh to try again.
        </p>
      )}

      {suites.data && items.length === 0 && !adding && (
        <EmptyState
          className="mt-6"
          title="No test suites yet."
          detail="A suite is a bundle of test conversations your agent must pass. Write them by hand or save them straight from a run, then attach the suite to a workflow so a bad version can’t ship."
          action={
            <Button variant="secondary" onClick={() => setAdding(true)}>
              Create your first suite
            </Button>
          }
        />
      )}

      {suites.data && items.length > 0 && visible.length === 0 && (
        <EmptyState
          className="mt-4"
          variant="results"
          title={
            search.trim() ? `No suites match “${search.trim()}”.` : 'No suites match these filters.'
          }
          detail="Try a different search or tab."
          action={
            <Button variant="secondary" onClick={clearFilters} disabled={!filtersActive}>
              Clear filters
            </Button>
          }
        />
      )}

      {visible.length > 0 && view === 'cards' && (
        <CardGrid className="mt-4">
          {pageRows.map((suite) => (
            <EntityCard
              key={suite.id}
              to={`/evals/${suite.id}`}
              leading={
                <IdentityTile id={suite.id} label={suite.name} size="sm" />
              }
              /* Sized to its content: the common (Flows) card. */
              className="min-h-0"
              title={suite.name}
              description={suiteDescription(suite)}
              chips={
                <>
                  {suiteChips(suite).map((chip) => (
                    <CountChip key={chip.label} count={chip.count} label={chip.label} tone={chip.tone} />
                  ))}
                </>
              }
              footer={
                /* Quiet facts only: a suite's kind (a workflow's own tests) and
                   its grader when it isn't the default one on every card. */
                <span className="truncate">
                  {[
                    suite.flow_id ? 'Flow tests' : 'Suite',
                    suite.judge_profile_name && `graded by ${suite.judge_profile_name}`,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </span>
              }
              pin={
                <button
                  type="button"
                  aria-label={pinned.has(suite.id) ? `Unpin ${suite.name}` : `Pin ${suite.name}`}
                  aria-pressed={pinned.has(suite.id)}
                  className={cn(
                    'rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink',
                    pinned.has(suite.id) && 'text-brand',
                  )}
                  onClick={() => togglePin(suite.id)}
                >
                  <Pin size={15} aria-hidden fill={pinned.has(suite.id) ? 'currentColor' : 'none'} />
                </button>
              }
              actions={
                <SuiteActionsMenu
                  suite={suite}
                  pinned={pinned.has(suite.id)}
                  busy={remove.isPending}
                  onOpen={() => navigate(`/evals/${suite.id}`)}
                  onPin={() => togglePin(suite.id)}
                  onDelete={() => setConfirming(suite)}
                />
              }
            />
          ))}
        </CardGrid>
      )}

      {visible.length > 0 && view === 'table' && (
        <TableFrame className="mt-4" label="Test suites">
          <Table>
            <thead>
              <tr>
                <SortableTh label="Name" sortKey="name" sort={sort} onSort={list.toggleSort} />
                <Th fit>Type</Th>
                <SortableTh fit label="Checks" sortKey="checks" sort={sort} onSort={list.toggleSort} numeric />
                <Th fit>Grading model</Th>
                <Th fit aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {pageRows.map((suite) => (
                <Tr key={suite.id} interactive onClick={() => navigate(`/evals/${suite.id}`)}>
                  <TdTitle tone={suiteTone(suite)}>
                    <span className="flex items-center gap-2.5">
                      <IdentityTile id={suite.id} label={suite.name} size="sm" />
                      <span className="truncate" title={suite.description || undefined}>
                        {suite.name}
                      </span>
                      {pinned.has(suite.id) && (
                        <>
                          <Pin size={13} aria-hidden fill="currentColor" className="shrink-0 text-brand" />
                          <span className="sr-only">Pinned</span>
                        </>
                      )}
                    </span>
                  </TdTitle>
                  {/* What the suite runs against — the card's "Flow tests" badge,
                      or a policy suite the publish gate attaches on its own. */}
                  <Td fit className="text-ink-2">
                    {suite.flow_id
                      ? 'Workflow'
                      : suite.kind === 'policy_compliance'
                        ? 'Policy'
                        : 'Agent'}
                  </Td>
                  {/* Zero is the honest number here — a suite really does hold
                      no checks — but it is also the problem, so it says so. */}
                  <Td fit numeric>
                    {suite.case_count === 0 ? (
                      <span className="text-warn-ink">none</span>
                    ) : (
                      suite.case_count
                    )}
                  </Td>
                  <Td fit>{suite.judge_profile_name ?? 'Workspace default'}</Td>
                  <Td fit numeric onClick={(event) => event.stopPropagation()}>
                    <SuiteActionsMenu
                      suite={suite}
                      pinned={pinned.has(suite.id)}
                      busy={remove.isPending}
                      dense
                      onOpen={() => navigate(`/evals/${suite.id}`)}
                      onPin={() => togglePin(suite.id)}
                      onDelete={() => setConfirming(suite)}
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
        onClose={() => setConfirming(null)}
        onConfirm={() => {
          if (confirming) remove.mutate(confirming.id);
          setConfirming(null);
        }}
        title={`Delete “${confirming?.name ?? ''}”?`}
        description="Its checks and every recorded run go with it. Any workflow gated by this suite stops being gated."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

/** One menu, both views — two action surfaces drift. */
function SuiteActionsMenu({
  suite,
  pinned,
  busy,
  dense = false,
  onOpen,
  onPin,
  onDelete,
}: {
  suite: EvalSuite;
  pinned: boolean;
  busy: boolean;
  dense?: boolean;
  onOpen: () => void;
  onPin: () => void;
  onDelete: () => void;
}) {
  return (
    <Menu>
      <MenuTrigger
        aria-label={`Actions for ${suite.name}`}
        className={dense ? 'rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink' : undefined}
      >
        <MoreVertical size={15} aria-hidden />
      </MenuTrigger>
      <MenuContent>
        <MenuItem onSelect={onOpen}>Open</MenuItem>
        <MenuItem onSelect={onPin}>{pinned ? 'Unpin' : 'Pin'}</MenuItem>
        <MenuSeparator />
        <MenuItem danger disabled={busy} icon={<Trash2 className="h-4 w-4" aria-hidden />} onSelect={onDelete}>
          Delete suite
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
