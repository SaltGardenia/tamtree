/**
 * /credentials — encrypted connection store. Add API keys, basic
 * auth, and OAuth2 credentials; secrets are write-only and never shown again.
 *
 * The listing lists. Both forms it used to open over itself — "Add credential"
 * and "Rotate key", two `SlidePanel`s — are pages now: `/credentials/new` and
 * `/credentials/:id/edit`. A type spec can ask for five fields, the secret is
 * unrecoverable once typed, and an OAuth type navigates the whole window on
 * Save; none of that survives a panel a stray click dismisses.
 *
 * The listing shape itself is the `/foundations/list` benchmark: toolbar, tabs,
 * both views, pagination and all four states. It was a bare table until now —
 * a workspace with forty connections had no way to find one, and the only
 * empty state was hand-rolled.
 *
 * **No stat strip.** A credential has nothing to measure: there is no
 * `last_used_at`, no run count, no rollup endpoint, and four tiles built from
 * what is here would be four ways of restating the row count. The benchmark
 * forbids padding a strip more strongly than it asks for one.
 *
 * **Row actions stay icons rather than a kebab.** Four actions is the widest
 * cell in the app and `RowActions` is what fixed it; the card view renders the
 * same four from the same definition, as a menu, because a card has no column
 * to widen. One list, two presentations — see `credentialActions`.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ListChecks, MoreVertical, Pin, Plug, Plus, SquarePen, Trash2, Zap } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router';

import { ApiError } from '../../lib/api/api';
import { Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, ConfirmDialog, CountChip, EmptyState, EntityCard, EntityCardSkeleton, FilterBar, FilterChip, IdentityTile, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, PageHeader, Pagination, RowActionButton, RowActions, SortableTh, SortChip, TabCount, Table, TableFrame, TableSkeleton, Tabs, TabsList, TabsTrigger, Tooltip, Td, TdTitle, Th, Tr, ViewToggle, useToast, Timestamp, TdDate } from '../../components/ui';
import {
  credentialChips,
  credentialMatchesSearch,
  credentialTone,
  isOAuth,
  needsOAuth,
  needsSetup,
  oauthStatusLabel,
} from '../../lib/credentials/credential-card';
import {
  deleteCredential,
  listCredentialTypes,
  listCredentials,
  oauthAuthorizeUrl,
  probeDetail,
  testCredential,
  type Credential,
  type TestConnectionResult,
} from '../../lib/api/credentials';
import { byKey, byNameThenId, timeValue, type SortDirection, type SortValue } from '../../lib/ui/compare';
import { useListPipeline } from '../../lib/ui/list-pipeline';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import { useListView } from '../../lib/ui/list-view';
import { usePinned } from '../../lib/ui/pinned';
import { cn } from '../../lib/ui/utils';

const PAGE_SIZE = 24;

/**
 * Tabs are the status axis. There is no activity one to offer: `Credential`
 * carries no `last_used_at`, so a "not used in 30 days" slice would be a guess
 * dressed as a measurement.
 */
type TabKey = 'all' | 'attention' | 'connected' | 'keys';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'attention', label: 'Needs attention' },
  { key: 'connected', label: 'Connected' },
  { key: 'keys', label: 'API keys' },
];

function matchesTab(row: Credential, tab: TabKey): boolean {
  switch (tab) {
    case 'all':
      return true;
    case 'attention':
      return credentialTone(row) === 'warn';
    case 'connected':
      return isOAuth(row) && row.oauth_status === 'connected';
    case 'keys':
      return !isOAuth(row);
  }
}

type SortKey = 'name' | 'type' | 'added';

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'type', label: 'Type', natural: 'asc' },
  { value: 'added', label: 'Added', natural: 'desc' },
];

const ANY = '';

const STATUS_OPTIONS = [
  { value: ANY, label: 'Any status' },
  { value: 'connected', label: 'Connected' },
  { value: 'pending', label: 'Not connected' },
  { value: 'expired', label: 'Reconnect required' },
  { value: 'no_secret', label: 'No secret stored' },
];

/** Everything about the list that a link should carry. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'type' | 'status' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'name', direction: 'asc' },
  },
  filters: {
    type: { default: ANY },
    status: { default: ANY, values: STATUS_OPTIONS.map((o) => o.value) },
    tab: { default: 'all', values: TABS.map((t) => t.key) },
  },
};

function matchesStatus(row: Credential, status: string): boolean {
  if (status === ANY) return true;
  if (status === 'no_secret') return !row.has_secret;
  return isOAuth(row) && row.oauth_status === status;
}

export function CredentialsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [searchParams] = useSearchParams();
  const highlightId = searchParams.get('id');
  const credentials = useQuery({ queryKey: ['credentials'], queryFn: listCredentials });
  const types = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  const [testResults, setTestResults] = useState<Record<string, TestConnectionResult>>({});
  const [deleteConflict, setDeleteConflict] = useState<{ id: string; name: string; message: string } | null>(
    null,
  );
  const [confirming, setConfirming] = useState<Credential | null>(null);

  // Search, sort, filters, tab and page live in the URL (`useListState`), so a
  // filtered list survives a reload and can be linked. View and pins don't.
  const list = useListState('credentials', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const type = list.filters.type;
  const status = list.filters.status;
  const tab = list.filters.tab as TabKey;
  // **Table by default, unlike most listings.** A credential has no visual
  // identity to recognise and five facts worth reading at once — type, secret,
  // sign-in state, the last probe's result and when it was added. A card can
  // carry three of those; the grid would be a worse view of the same rows. The
  // toggle is still here, and the choice still persists.
  const [view, setView] = useListView('credentials', 'table');
  const { pinned, toggle: togglePin, prune } = usePinned('credentials');

  const items = useMemo(() => credentials.data?.items ?? [], [credentials.data]);

  useEffect(() => {
    if (items.length > 0) prune(items.map((row) => row.id));
  }, [items, prune]);

  useEffect(() => {
    if (!highlightId || !credentials.data) return;
    document
      .getElementById(`credential-row-${highlightId}`)
      ?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [highlightId, credentials.data]);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['credentials'] });
  };

  // `force` re-runs the same delete after the caller has seen the 409's
  // dependent-server list and chosen to unlink them anyway.
  const remove = useMutation({
    mutationFn: ({ id, force }: { id: string; force?: boolean }) => deleteCredential(id, force),
    onSuccess: (_result, variables) => {
      invalidate();
      if (deleteConflict?.id === variables.id) setDeleteConflict(null);
    },
    onError: (error, variables) => {
      if (error instanceof ApiError && error.status === 409) {
        const row = items.find((entry) => entry.id === variables.id);
        setDeleteConflict({ id: variables.id, name: row?.name ?? 'this credential', message: error.message });
        return;
      }
      toast('Couldn’t delete that credential. Try again.', 'error');
    },
  });

  const test = useMutation({
    mutationFn: (id: string) => testCredential(id),
    onSuccess: (result, id) => setTestResults((prev) => ({ ...prev, [id]: result })),
  });

  const typeOptions = useMemo(() => {
    const specs = types.data?.items ?? [];
    const present = Array.from(new Set(items.map((row) => row.type))).sort();
    return [
      { value: ANY, label: 'Any type' },
      ...present.map((value) => ({
        value,
        label: specs.find((spec) => spec.type === value)?.display_name ?? value,
      })),
    ];
  }, [items, types.data]);

  const typeLabel = useCallback(
    (value: string) =>
      types.data?.items.find((spec) => spec.type === value)?.display_name ?? value,
    [types.data],
  );

  // Counts read the set the *other* controls have already narrowed, so a tab's
  // number describes what clicking it would actually show — but never moves
  // with the tab you are standing on.
  const tabCounts = useMemo(() => {
    const base = items.filter(
      (row) =>
        credentialMatchesSearch(row, search) &&
        (type === ANY || row.type === type) &&
        matchesStatus(row, status),
    );
    return Object.fromEntries(
      TABS.map((entry) => [entry.key, base.filter((row) => matchesTab(row, entry.key)).length]),
    ) as Record<TabKey, number>;
  }, [items, search, type, status]);

  // One pipeline, both views. If the two could disagree about which rows match,
  // the toggle would be a bug rather than a preference.
  const { visible, pageRows, page: currentPage, pageCount, total } = useListPipeline(items, {
    id: (row) => row.id,
    match: useCallback(
      (row: Credential) =>
        credentialMatchesSearch(row, search) &&
        (type === ANY || row.type === type) &&
        matchesStatus(row, status) &&
        matchesTab(row, tab),
      [search, type, status, tab],
    ),
    // One sort for the whole list, set from the chip or a header; it reads
    // the figure each column shows (the type by its display name).
    compare: useMemo(() => {
      const accessor = (row: Credential): SortValue => {
        switch (sort.key) {
          case 'name':
            return row.name;
          case 'type':
            return typeLabel(row.type);
          case 'added':
            return timeValue(row.created_at);
        }
      };
      return byKey(accessor, sort.direction, byNameThenId);
    }, [sort, typeLabel]),
    pinned,
    page,
    pageSize: PAGE_SIZE,
  });

  const activeFilters = list.activeFilterCount - (tab !== 'all' ? 1 : 0);
  const filtersActive = list.filtersActive;

  /** Leaves sort alone: an ordering choice never causes an empty result. */
  const clearFilters = list.clearFilters;

  const actionsFor = (row: Credential) =>
    credentialActions({
      row,
      testing: test.isPending && test.variables === row.id,
      testDisabled: test.isPending || needsSetup(row),
      removing: remove.isPending && remove.variables?.id === row.id,
      removeDisabled: remove.isPending,
      onConnect: () => window.location.assign(oauthAuthorizeUrl(row.id)),
      onTest: () => test.mutate(row.id),
      onEdit: () => navigate(`/credentials/${row.id}/edit`),
      onFinishSetup: () =>
        navigate(`/credentials/${row.id}/edit?step=${encodeURIComponent(row.setup_pending ?? '')}`),
      onRemove: () => setConfirming(row),
    });

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Credentials"
        lede="The accounts and API keys your agents use, stored encrypted."
        docs="user-guide/workspace/credentials"
        actions={
          <Button
            onClick={() => navigate('/credentials/new')}
            icon={<Plus className="h-4 w-4" aria-hidden />}
          >
            Add credential
          </Button>
        }
      />

      <ListToolbar
        className="mt-6"
        search={{
          value: search,
          onChange: setSearch,
          placeholder: 'Search credentials…',
          label: 'Search credentials',
        }}
        trailing={
          <>
            <ViewToggle
              value={view}
              onChange={setView}
              options={CARD_TABLE_VIEW_OPTIONS}
              withLabels
              aria-label="Credentials view"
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
            label="Type"
            options={typeOptions}
            selected={type || undefined}
            onSelect={(value) => setFilter('type', value)}
          />
          <FilterChip
            label="Status"
            options={STATUS_OPTIONS}
            selected={status || undefined}
            onSelect={(value) => setFilter('status', value)}
          />
        </FilterBar>
      </ListToolbar>

      <Tabs
        className="mt-3"
        value={tab}
        onValueChange={(value) => setFilter('tab', value)}
      >
        <TabsList aria-label="Credential status" variant="underline">
          {TABS.map((entry) => (
            <TabsTrigger key={entry.key} value={entry.key}>
              {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {(credentials.isLoading || types.isLoading) &&
        (view === 'cards' ? (
          <CardGrid className="mt-4">
            {Array.from({ length: 6 }).map((_entry, index) => (
              <EntityCardSkeleton key={`skeleton-${index}`} />
            ))}
          </CardGrid>
        ) : (
          <TableSkeleton className="mt-4" rows={4} columns={5} />
        ))}

      {(credentials.isError || types.isError) && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn&apos;t load your credentials — refresh to try again.
        </p>
      )}

      {credentials.data && items.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No credentials yet."
          detail="A credential is one saved sign-in — an API key, an account, an OAuth connection — that your workflows use to reach a service on your behalf."
          action={
            <Button variant="secondary" onClick={() => navigate('/credentials/new')}>
              Add your first credential
            </Button>
          }
        />
      )}

      {credentials.data && items.length > 0 && visible.length === 0 && (
        <EmptyState
          className="mt-4"
          variant="results"
          title={
            search.trim()
              ? `No credentials match “${search.trim()}”.`
              : 'No credentials match these filters.'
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
          {pageRows.map((row) => (
            <EntityCard
              key={row.id}
              to={`/credentials/${row.id}/edit`}
              className="min-h-0"
              leading={
                <IdentityTile id={row.id} label={row.name} size="sm" />
              }
              title={row.name}
              description={typeLabel(row.type)}
              chips={
                <>
                  {/* Only what needs a look; "connected" is the footer's word. */}
                  {credentialChips(row).filter((chip) => chip.tone === 'warn').map((chip) => (
                    <CountChip key={chip.label} count={chip.count} label={chip.label} tone={chip.tone} />
                  ))}
                  {/* `Test` is offered in both views, so its result has to be
                      legible in both — otherwise pressing it here does nothing
                      you can see. */}
                  {testResults[row.id] && (
                    <CountChip
                      count={testResults[row.id].ok ? '✓' : '!'}
                      label={
                        testResults[row.id].ok
                          ? (probeDetail(testResults[row.id]) ?? 'working')
                          : testResults[row.id].message
                      }
                      tone={testResults[row.id].ok ? 'neutral' : 'warn'}
                    />
                  )}
                </>
              }
              footer={
                /* Status word, then *when* (the common card). The secret's state
                   is a chip when it is missing, and nothing when it is saved. */
                <span className="truncate">
                  {isOAuth(row) ? oauthStatusLabel(row.oauth_status) : 'API key'} · added{' '}
                  <Timestamp iso={row.created_at} format="age" />
                </span>
              }
              pin={
                <button
                  type="button"
                  aria-label={pinned.has(row.id) ? `Unpin ${row.name}` : `Pin ${row.name}`}
                  aria-pressed={pinned.has(row.id)}
                  className={cn(
                    'rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink',
                    pinned.has(row.id) && 'text-brand',
                  )}
                  onClick={() => togglePin(row.id)}
                >
                  <Pin size={15} aria-hidden fill={pinned.has(row.id) ? 'currentColor' : 'none'} />
                </button>
              }
              actions={<CredentialActionsMenu row={row} actions={actionsFor(row)} />}
            />
          ))}
        </CardGrid>
      )}

      {visible.length > 0 && view === 'table' && (
        <TableFrame className="mt-4" label="Credentials">
          <Table>
            <thead>
              <tr>
                <SortableTh label="Name" sortKey="name" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit label="Type" sortKey="type" sort={sort} onSort={list.toggleSort} />
                <Th fit>Secret</Th>
                <Th fit>Status</Th>
                <Th>Health</Th>
                <SortableTh fit label="Added" sortKey="added" sort={sort} onSort={list.toggleSort} />
                <Th fit aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {pageRows.map((row) => {
                const probe = testResults[row.id];
                return (
                  <Tr
                    key={row.id}
                    id={`credential-row-${row.id}`}
                    className={cn(row.id === highlightId && 'bg-brand-soft')}
                  >
                    <TdTitle tone={credentialTone(row)}>
                      <span className="flex items-center gap-2.5">
                        <IdentityTile id={row.id} label={row.name} size="sm" />
                        <span className="truncate">{row.name}</span>
                        {pinned.has(row.id) && (
                          <>
                            <Pin size={13} aria-hidden fill="currentColor" className="shrink-0 text-brand" />
                            <span className="sr-only">Pinned</span>
                          </>
                        )}
                      </span>
                    </TdTitle>
                    <Td fit>{typeLabel(row.type)}</Td>
                    <Td fit>{row.has_secret ? 'Saved' : 'Missing'}</Td>
                    <Td fit>
                      {isOAuth(row)
                        ? oauthStatusLabel(row.oauth_status)
                        : row.setup_pending
                          ? 'Setup not finished'
                          : '—'}
                    </Td>
                    <Td>{probe ? (probe.ok ? (probeDetail(probe) ?? 'Working') : probe.message) : '—'}</Td>
                    <TdDate iso={row.created_at} />
                    {/* Four actions is the widest cell in the app, and the
                        reason the labels had to go: as text they made the
                        column wider than Type, Secret, Status and Health
                        combined. Each label survives as the button's
                        accessible name and its tooltip. */}
                    <RowActions>
                      {actionsFor(row).map((action) => (
                        <RowActionButton
                          key={action.key}
                          label={action.label}
                          icon={action.icon}
                          danger={action.danger}
                          loading={action.loading}
                          disabled={action.disabled}
                          onClick={action.onSelect}
                        />
                      ))}
                    </RowActions>
                  </Tr>
                );
              })}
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
          if (confirming) remove.mutate({ id: confirming.id });
          setConfirming(null);
        }}
        title={`Remove “${confirming?.name ?? ''}”?`}
        description="The stored secret is destroyed and cannot be recovered. Anything still signing in with this credential stops working."
        confirmLabel="Remove"
        danger
        isConfirming={remove.isPending}
      />

      <ConfirmDialog
        isOpen={deleteConflict !== null}
        onClose={() => setDeleteConflict(null)}
        onConfirm={() => deleteConflict && remove.mutate({ id: deleteConflict.id, force: true })}
        title={`Can’t delete “${deleteConflict?.name}” yet`}
        description={deleteConflict?.message}
        confirmLabel="Delete anyway"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

interface CredentialAction {
  key: string;
  /** Doubles as the accessible name, the tooltip and the menu item's text, so
   *  it names the record: "Test Stripe", not "Test". */
  label: string;
  icon: ReactNode;
  onSelect: () => void;
  danger?: boolean;
  loading?: boolean;
  disabled?: boolean;
}

/**
 * The four things you can do to a credential, defined once.
 *
 * The table draws them as icons in a `RowActions` cell and the card draws them
 * as a menu, because a card has no column to widen — but both read this list,
 * so the two surfaces cannot drift into offering different actions or
 * disabling them under different conditions.
 */
function credentialActions({
  row,
  testing,
  testDisabled,
  removing,
  removeDisabled,
  onConnect,
  onTest,
  onEdit,
  onFinishSetup,
  onRemove,
}: {
  row: Credential;
  testing: boolean;
  testDisabled: boolean;
  removing: boolean;
  removeDisabled: boolean;
  onConnect: () => void;
  onTest: () => void;
  onEdit: () => void;
  onFinishSetup: () => void;
  onRemove: () => void;
}): CredentialAction[] {
  const actions: CredentialAction[] = [];
  // OAuth's unfinished step is a sign-in, which one click can start from here;
  // any other unfinished setup opens the step it is waiting on.
  if (needsOAuth(row)) {
    actions.push({
      key: 'connect',
      label: row.oauth_status === 'expired' ? `Reconnect ${row.name}` : `Connect ${row.name}`,
      icon: <Plug size={15} aria-hidden />,
      onSelect: onConnect,
    });
  } else if (row.setup_pending) {
    actions.push({
      key: 'finish-setup',
      label: `Finish setting up ${row.name}`,
      icon: <ListChecks size={15} aria-hidden />,
      onSelect: onFinishSetup,
    });
  }
  actions.push({
    key: 'test',
    label: `Test ${row.name}`,
    icon: <Zap size={15} aria-hidden />,
    onSelect: onTest,
    loading: testing,
    disabled: testDisabled,
  });
  // "Edit" rather than "Rotate key": the page it opens renames as well as
  // replaces the secret, and a row action naming only half of that hides the
  // other.
  actions.push({
    key: 'edit',
    label: `Edit ${row.name}`,
    icon: <SquarePen size={15} aria-hidden />,
    onSelect: onEdit,
  });
  actions.push({
    key: 'remove',
    label: `Remove ${row.name}`,
    icon: <Trash2 size={15} aria-hidden />,
    onSelect: onRemove,
    danger: true,
    loading: removing,
    disabled: removeDisabled,
  });
  return actions;
}

/** The card's presentation of `credentialActions`. Destructive item last,
 *  behind a separator, and it opens the confirm rather than deleting. */
function CredentialActionsMenu({ row, actions }: { row: Credential; actions: CredentialAction[] }) {
  const safe = actions.filter((action) => !action.danger);
  const destructive = actions.filter((action) => action.danger);
  return (
    <Menu>
      <Tooltip content={`Actions for ${row.name}`}>
        <MenuTrigger aria-label={`Actions for ${row.name}`}>
          <MoreVertical size={15} aria-hidden />
        </MenuTrigger>
      </Tooltip>
      <MenuContent>
        {safe.map((action) => (
          <MenuItem
            key={action.key}
            icon={action.icon}
            disabled={action.disabled}
            onSelect={action.onSelect}
          >
            {action.label}
          </MenuItem>
        ))}
        <MenuSeparator />
        {destructive.map((action) => (
          <MenuItem
            key={action.key}
            danger
            icon={action.icon}
            disabled={action.disabled}
            onSelect={action.onSelect}
          >
            {action.label}
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}
