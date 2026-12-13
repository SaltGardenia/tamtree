/**
 * /settings/vector-stores — knowledge indexing 3.4.
 *
 * Every vector-store connection in the workspace: which store, whether it is
 * answering, which knowledge bases keep something in it, and any collection
 * Tamtree tried to remove from it and could not (2.4). A connection is created
 * and edited here with the same form the knowledge base's storage picker uses,
 * and checked on demand.
 *
 * A registered settings section (`builtin-sections`) rather than a Settings
 * tab: editors make connections when they set up a knowledge base, and the
 * rest of Settings is admin-only.
 *
 * Table only: a connection is a short row of facts, with nothing a card would
 * show that the row does not.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MoreVertical, Pencil, Plus, RefreshCw, Trash2, X } from 'lucide-react';
import { useCallback, useMemo, useState } from 'react';

import { ConnectionForm } from '../components/knowledge/ConnectionForm';
import {
  Button,
  ConfirmDialog,
  EmptyState,
  Field,
  FilterChip,
  IdentityTile,
  LIST_PAGE_FRAME,
  ListToolbar,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Notice,
  PageHeader,
  Pagination,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  SlidePanel,
  SortableTh,
  SortChip,
  StatStrip,
  StatTile,
  StatusDot,
  TabCount,
  Table,
  TableFrame,
  TableSkeleton,
  Tabs,
  TabsList,
  TabsTrigger,
  Td,
  TdDate,
  TdTitle,
  Th,
  Tr,
  useToast,
} from '../components/ui';
import { ApiError } from '../lib/api';
import { byKey, byNameThenId, type SortDirection, type SortValue } from '../lib/compare';
import { type Extension, listExtensions } from '../lib/extensions';
import { useListPipeline } from '../lib/list-pipeline';
import { type ListStateSchema, useListState } from '../lib/list-state';
import {
  checkVectorStoreConnection,
  deleteVectorStoreConnection,
  forgetPendingDrop,
  listPendingDrops,
  listVectorStoreConnections,
  type PendingDrop,
  STORE_HEALTH_LABEL,
  type VectorStoreConnection,
} from '../lib/vectorStores';

const PAGE_SIZE = 25;

type TabKey = 'all' | 'in_use' | 'unused' | 'attention';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'in_use', label: 'In use' },
  { key: 'unused', label: 'Not used' },
  { key: 'attention', label: 'Needs attention' },
];

/** A connection worth a look: not answering, or holding a collection Tamtree
 *  could not remove. */
export function needsAttention(connection: VectorStoreConnection): boolean {
  return (connection.health ?? 'healthy') !== 'healthy' || (connection.pending_drops ?? 0) > 0;
}

function matchesTab(connection: VectorStoreConnection, tab: TabKey): boolean {
  const used = (connection.used_by?.length ?? 0) > 0;
  if (tab === 'in_use') return used;
  if (tab === 'unused') return !used;
  if (tab === 'attention') return needsAttention(connection);
  return true;
}

type SortKey = 'name' | 'store' | 'used' | 'updated';

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'store', label: 'Store', natural: 'asc' },
  { value: 'used', label: 'Knowledge bases', natural: 'desc' },
  { value: 'updated', label: 'Updated', natural: 'desc' },
];

const LIST_SCHEMA: ListStateSchema<SortKey, 'store' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<
      SortKey,
      SortDirection
    >,
    default: { key: 'name', direction: 'asc' },
  },
  filters: {
    store: { default: 'any' },
    tab: { default: 'all', values: TABS.map((t) => t.key) },
  },
};

const REASON: Record<PendingDrop['reason'], string> = {
  kb_deleted: 'its knowledge base was deleted',
  retired: 'a rebuild replaced it',
  cancelled: 'its rebuild was cancelled',
};

function storeName(stores: Extension[], name: string): string {
  return stores.find((store) => store.name === name)?.manifest.display_name || name;
}

function matchesSearch(connection: VectorStoreConnection, needle: string): boolean {
  if (!needle) return true;
  const text = [connection.name, connection.provider, ...(connection.used_by ?? []).map((u) => u.name)]
    .join(' ')
    .toLowerCase();
  return text.includes(needle.trim().toLowerCase());
}

export function VectorStoresPage() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const connections = useQuery({
    queryKey: ['vector-store-connections'],
    queryFn: listVectorStoreConnections,
  });
  const stores = useQuery({
    queryKey: ['extensions', 'vector_stores'],
    queryFn: () => listExtensions('vector_stores'),
  });
  const drops = useQuery({ queryKey: ['pending-drops'], queryFn: listPendingDrops });

  const list = useListState('vector-stores', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const storeFilter = list.filters.store;
  const tab = list.filters.tab as TabKey;

  const [adding, setAdding] = useState(false);
  const [addingStore, setAddingStore] = useState<string>('');
  const [editing, setEditing] = useState<VectorStoreConnection | null>(null);
  const [confirming, setConfirming] = useState<VectorStoreConnection | null>(null);
  const [forgetting, setForgetting] = useState<PendingDrop | null>(null);

  const items = useMemo(() => connections.data?.items ?? [], [connections.data]);
  const available = useMemo(
    () => (stores.data?.items ?? []).filter((store) => store.enabled !== false),
    [stores.data],
  );
  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['vector-store-connections'] });
    void queryClient.invalidateQueries({ queryKey: ['pending-drops'] });
  };

  const check = useMutation({
    mutationFn: (connection: VectorStoreConnection) =>
      checkVectorStoreConnection(connection.id, true),
    onSuccess: (result, connection) => {
      invalidate();
      if (result.ok === false)
        toast(`“${connection.name}” didn’t answer. ${result.detail}`.trim(), 'error');
      else if (result.ok === null)
        toast(`“${connection.name}” has no check of its own; nothing failed recently.`, 'success');
      else toast(`“${connection.name}” is answering.`, 'success');
    },
    onError: (error) =>
      toast(error instanceof ApiError ? error.message : 'Couldn’t check that connection.', 'error'),
  });
  const remove = useMutation({
    mutationFn: (connection: VectorStoreConnection) => deleteVectorStoreConnection(connection.id),
    onSuccess: (_result, connection) => {
      invalidate();
      toast(`Deleted “${connection.name}”.`, 'success');
    },
    onError: (error) =>
      toast(
        error instanceof ApiError && error.message
          ? error.message
          : 'Couldn’t delete that connection.',
        'error',
      ),
    onSettled: () => setConfirming(null),
  });
  const forget = useMutation({
    mutationFn: (drop: PendingDrop) => forgetPendingDrop(drop.id),
    onSuccess: invalidate,
    onError: () => toast('Couldn’t forget that collection.', 'error'),
    onSettled: () => setForgetting(null),
  });

  const storeOptions = useMemo(
    () => [
      { value: 'any', label: 'Any store' },
      ...[...new Set(items.map((item) => item.provider))].map((name) => ({
        value: name,
        label: storeName(available, name),
      })),
    ],
    [items, available],
  );

  const tabCounts = useMemo(() => {
    const base = items.filter(
      (item) =>
        matchesSearch(item, search) && (storeFilter === 'any' || item.provider === storeFilter),
    );
    return Object.fromEntries(
      TABS.map((entry) => [entry.key, base.filter((item) => matchesTab(item, entry.key)).length]),
    ) as Record<TabKey, number>;
  }, [items, search, storeFilter]);

  const { visible, pageRows, page: currentPage, pageCount, total } = useListPipeline(items, {
    id: (item) => item.id,
    match: useCallback(
      (item: VectorStoreConnection) =>
        matchesSearch(item, search) &&
        (storeFilter === 'any' || item.provider === storeFilter) &&
        matchesTab(item, tab),
      [search, storeFilter, tab],
    ),
    compare: useMemo(() => {
      const accessor = (item: VectorStoreConnection): SortValue => {
        switch (sort.key) {
          case 'name':
            return item.name;
          case 'store':
            return storeName(available, item.provider);
          case 'used':
            return item.used_by?.length ?? 0;
          case 'updated':
            return item.updated_at;
        }
      };
      return byKey(accessor, sort.direction, byNameThenId);
    }, [sort, available]),
    pinned: new Set<string>(),
    page,
    pageSize: PAGE_SIZE,
  });

  const knowledgeBases = new Set(items.flatMap((item) => (item.used_by ?? []).map((u) => u.id)));
  const unhealthy = items.filter((item) => (item.health ?? 'healthy') !== 'healthy').length;
  const waiting = drops.data?.items.length;
  const orphaned = (drops.data?.items ?? []).filter((drop) => drop.connection_id === null);
  const addingExtension = available.find((store) => store.name === addingStore) ?? null;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Vector stores"
        lede="Where your knowledge bases keep their vectors, whether each store is answering, and what uses it."
        docs="user-guide/agents-and-ai/knowledge-bases"
        actions={
          <Button
            icon={
              adding ? <X className="h-4 w-4" aria-hidden /> : <Plus className="h-4 w-4" aria-hidden />
            }
            variant={adding ? 'secondary' : 'primary'}
            onClick={() => {
              setAdding((open) => !open);
              setAddingStore('');
            }}
          >
            {adding ? 'Cancel' : 'New connection'}
          </Button>
        }
      />

      {adding && (
        <div className="mt-6 flex flex-col gap-4 rounded border border-line bg-surface p-5">
          <Field htmlFor="new-connection-store" label="Store" className="max-w-sm">
            <Select value={addingStore} onValueChange={setAddingStore}>
              <SelectTrigger id="new-connection-store" aria-label="Store">
                <SelectValue placeholder="Choose a store" />
              </SelectTrigger>
              <SelectContent>
                {available.map((store) => (
                  <SelectItem key={store.name} value={store.name}>
                    {store.manifest.display_name || store.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          {addingExtension && (
            <ConnectionForm
              key={addingExtension.name}
              extension={addingExtension}
              idPrefix="new-connection"
              onSaved={(created) => {
                invalidate();
                setAdding(false);
                toast(`Created “${created.name}”.`, 'success');
              }}
              onCancel={() => setAdding(false)}
            />
          )}
        </div>
      )}

      <StatStrip className="mt-6">
        <StatTile
          label="Connections"
          value={connections.isLoading ? <Skeleton className="h-6 w-10" /> : items.length}
          detail="In this workspace"
        />
        <StatTile
          label="Knowledge bases on them"
          value={connections.isLoading ? <Skeleton className="h-6 w-10" /> : knowledgeBases.size}
          detail="Including ones mid-rebuild"
        />
        <StatTile
          label="Not answering"
          value={connections.isLoading ? <Skeleton className="h-6 w-10" /> : unhealthy}
          detail="Recent errors, or searches paused"
          tone={unhealthy > 0 ? 'alert' : undefined}
        />
        <StatTile
          label="Waiting to be removed"
          value={waiting ?? '—'}
          detail={drops.isError ? 'Not measured' : 'Collections a delete couldn’t reach yet'}
          tone={waiting ? 'alert' : undefined}
        />
      </StatStrip>

      {items.length > 0 && (
        <>
          <ListToolbar
            className="mt-6"
            search={{
              value: search,
              onChange: setSearch,
              placeholder: 'Search connections…',
              label: 'Search connections',
            }}
            trailing={
              <>
                <FilterChip
                  label={
                    storeFilter === 'any'
                      ? 'Store'
                      : `Store: ${storeOptions.find((o) => o.value === storeFilter)?.label}`
                  }
                  options={storeOptions}
                  selected={storeFilter === 'any' ? undefined : storeFilter}
                  onSelect={(value) => setFilter('store', value)}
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
          <Tabs className="mt-3" value={tab} onValueChange={(value) => setFilter('tab', value)}>
            <TabsList aria-label="Connection status" variant="underline">
              {TABS.map((entry) => (
                <TabsTrigger key={entry.key} value={entry.key}>
                  {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </>
      )}

      {connections.isLoading && <TableSkeleton className="mt-4" rows={3} columns={5} />}
      {connections.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your connections — refresh to try again.
        </p>
      )}

      {connections.data && items.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No vector stores connected yet."
          detail="A knowledge base keeps its vectors in a store you run or subscribe to. Connect one here, or while setting up a knowledge base."
          action={
            <Button variant="secondary" onClick={() => setAdding(true)}>
              Connect a store
            </Button>
          }
        />
      )}

      {items.length > 0 && visible.length === 0 && (
        <EmptyState
          className="mt-4"
          variant="results"
          title="No connections match these filters."
          detail="Try a different search, tab, or store."
          action={
            <Button
              variant="secondary"
              onClick={list.clearFilters}
              disabled={!list.filtersActive}
            >
              Clear filters
            </Button>
          }
        />
      )}

      {visible.length > 0 && (
        <TableFrame className="mt-4" label="Vector store connections">
          <Table>
            <thead>
              <tr>
                <SortableTh label="Name" sortKey="name" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit label="Store" sortKey="store" sort={sort} onSort={list.toggleSort} />
                <Th fit>Health</Th>
                <SortableTh
                  label="Knowledge bases"
                  sortKey="used"
                  sort={sort}
                  onSort={list.toggleSort}
                />
                <SortableTh
                  fit
                  label="Updated"
                  sortKey="updated"
                  sort={sort}
                  onSort={list.toggleSort}
                />
                <Th fit aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {pageRows.map((connection) => {
                const health = connection.health ?? 'healthy';
                const users = connection.used_by ?? [];
                return (
                  <Tr key={connection.id}>
                    <TdTitle tone={needsAttention(connection) ? 'warn' : undefined}>
                      <span className="flex items-center gap-2.5">
                        <IdentityTile id={connection.id} label={connection.name} size="sm" />
                        <span className="truncate">{connection.name}</span>
                      </span>
                    </TdTitle>
                    <Td fit>{storeName(available, connection.provider)}</Td>
                    <Td fit>
                      <span className="flex flex-col gap-0.5">
                        <StatusDot
                          tone={health === 'healthy' ? 'good' : health === 'open' ? 'danger' : 'warn'}
                          label={STORE_HEALTH_LABEL[health]}
                        />
                        {(connection.pending_drops ?? 0) > 0 && (
                          <span className="text-xs text-warn-ink">
                            {connection.pending_drops} collection
                            {connection.pending_drops === 1 ? '' : 's'} to remove
                          </span>
                        )}
                      </span>
                    </Td>
                    <Td>
                      {users.length === 0 ? (
                        <span className="text-ink-3">—</span>
                      ) : (
                        <span className="truncate" title={users.map((u) => u.name).join(', ')}>
                          {users.length <= 2
                            ? users.map((u) => u.name).join(', ')
                            : `${users[0].name} and ${users.length - 1} more`}
                        </span>
                      )}
                    </Td>
                    <TdDate iso={connection.updated_at} />
                    <Td fit numeric>
                      <Menu>
                        <MenuTrigger
                          aria-label={`Actions for ${connection.name}`}
                          className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                        >
                          <MoreVertical size={15} aria-hidden />
                        </MenuTrigger>
                        <MenuContent>
                          <MenuItem
                            icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                            disabled={check.isPending}
                            onSelect={() => check.mutate(connection)}
                          >
                            Check now
                          </MenuItem>
                          <MenuItem
                            icon={<Pencil className="h-4 w-4" aria-hidden />}
                            onSelect={() => setEditing(connection)}
                          >
                            Edit
                          </MenuItem>
                          <MenuSeparator />
                          <MenuItem
                            danger
                            icon={<Trash2 className="h-4 w-4" aria-hidden />}
                            disabled={remove.isPending}
                            onSelect={() => setConfirming(connection)}
                          >
                            Delete
                          </MenuItem>
                        </MenuContent>
                      </Menu>
                    </Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
          <Pagination
            page={currentPage}
            pageCount={pageCount}
            onPageChange={setPage}
            total={total}
            pageSize={PAGE_SIZE}
          />
        </TableFrame>
      )}

      {orphaned.length > 0 && (
        <Notice
          className="mt-6"
          tone="warn"
          title="Collections Tamtree couldn’t remove, from connections since deleted"
        >
          <p>
            Nothing will retry these: the connection they were in is gone. Remove each from the
            store yourself, then forget it here.
          </p>
          <ul className="mt-2 flex flex-col gap-1.5">
            {orphaned.map((drop) => (
              <li key={drop.id} className="flex flex-wrap items-center gap-2">
                <code className="font-mono text-sm">{drop.index_key}</code>
                <span className="text-ink-3">
                  in {drop.vector_store || 'a store'}: {REASON[drop.reason]}
                </span>
                <Button size="sm" variant="ghost" onClick={() => setForgetting(drop)}>
                  Forget
                </Button>
              </li>
            ))}
          </ul>
        </Notice>
      )}

      <SlidePanel
        isOpen={editing !== null}
        onClose={() => setEditing(null)}
        title={editing ? `Edit “${editing.name}”` : 'Edit connection'}
        width={560}
      >
        {editing && (
          <ConnectionForm
            key={editing.id}
            extension={
              available.find((store) => store.name === editing.provider) ??
              ({
                name: editing.provider,
                family: 'vector_stores',
                tier: 'code',
                manifest: {
                  name: editing.provider,
                  display_name: editing.provider,
                  description: '',
                  icon: null,
                  version: 1,
                  tier: 'code',
                  group_label: null,
                  badges: [],
                  params: [],
                  credentials: [],
                  supports_probe: false,
                  docs_url: null,
                },
                declared: false,
                capabilities: null,
                plugin: null,
                enabled: true,
              } satisfies Extension)
            }
            existing={editing}
            idPrefix="edit-connection"
            onSaved={(saved) => {
              invalidate();
              setEditing(null);
              toast(`Saved “${saved.name}”.`, 'success');
            }}
            onCancel={() => setEditing(null)}
          />
        )}
      </SlidePanel>

      <ConfirmDialog
        isOpen={confirming !== null}
        title={confirming ? `Delete “${confirming.name}”?` : 'Delete connection?'}
        description={
          confirming && (confirming.used_by?.length ?? 0) > 0
            ? `It holds knowledge for ${confirming.used_by!.map((u) => u.name).join(', ')}, so it can’t be deleted until they move elsewhere.`
            : 'Tamtree forgets this connection. Nothing in the store itself is deleted.'
        }
        confirmLabel="Delete"
        danger
        confirmDisabled={(confirming?.used_by?.length ?? 0) > 0}
        isConfirming={remove.isPending}
        onClose={() => setConfirming(null)}
        onConfirm={() => confirming && remove.mutate(confirming)}
      />

      <ConfirmDialog
        isOpen={forgetting !== null}
        title="Forget this collection?"
        description="Tamtree stops tracking it. Make sure you removed it from the store yourself."
        confirmLabel="Forget"
        isConfirming={forget.isPending}
        onClose={() => setForgetting(null)}
        onConfirm={() => forgetting && forget.mutate(forgetting)}
      />
    </div>
  );
}
