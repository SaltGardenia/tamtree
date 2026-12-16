/**
 * /assets — the Asset Library. The workspace's single home for all
 * binary content: uploaded brand assets (logos, banners, fonts, clips) and
 * workflow-generated assets (everything `Save Asset` persists). One table, one
 * API, one page — provenance is derived, not a second system.
 *
 * The library's unit is the *output*: everything one run saved, grouped by the
 * server (`GET /api/assets/groups`) so a run's files never straddle two pages.
 * A run of six files used to be six unrelated cards — a video, its subtitles,
 * transcript, manifest, cover and thumbnail — and a library of 27 runs read as
 * 97 tiles, most of them a grey file glyph. `Group by: Files` is the old flat
 * list, for when the file *is* what you are looking for. Filters (kind /
 * source / tag / name / date) narrow the files before grouping. Viewer role is
 * read-only — the UI never offers an action the authz matrix would
 * reject.
 *
 * Deleting: `Select` turns the cards and rows into a selection, and
 * the bar it raises moves every selected output's files to the trash after the
 * impact check (`DeleteAssetsDialog`). `Sort: Largest first` is the way to
 * find what is taking the space. The Trash tab restores or purges.
 *
 * Uploading and inspecting both left this page. The drop target used to unfold
 * between the hero and the filter bar, pushing the grid you were adding to down
 * the page behind a primary that read "Close"; the detail was a 22rem `<aside>`
 * pinned beside the grid, playing video at 350px and wrapping a tags field
 * after four characters, at no URL anyone could send. They are `/assets/new`
 * and `/assets/:id`.
 */

import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { CheckSquare, ChevronRight, Download, ExternalLink, Folder, MoreVertical, Trash2, Upload } from 'lucide-react';
import { useMemo, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router';

import { Notice, Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, Checkbox, CountChip, EmptyState, EntityCard, FilterBar, FilterChip, IdentityTile, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, PageHeader, Pagination, StickyActionBar, Table, TableFrame, TableSkeleton, Tabs, TabsList, TabsTrigger, Td, Th, Tr, ViewToggle, Timestamp, TdDate, Tooltip } from '../../components/ui';
import { AssetPreview } from '../../components/assets/AssetPreview';
import { DeleteAssetsDialog } from '../../components/assets/DeleteAssetsDialog';
import { DeletesIn } from '../../components/assets/DeletesIn';
import { AssetTrash } from './AssetTrash';
import { contentsSummary, primaryAsset } from '../../lib/assets/asset-groups';
import { clampPage, pageCountOf } from '../../lib/ui/pagination';
import { useListView } from '../../lib/ui/list-view';
import { useCan } from '../../lib/session';
import { cn } from '../../lib/ui/utils';
import {
  assetContentUrl,
  assetKindLabel,
  assetSourceLabel,
  formatBytes,
  getAssetFacets,
  KNOWLEDGE_FOLDER,
  listAssetFolders,
  listAssetGroups,
  listAssets,
  soonestDeletesAt,
  type Asset,
  type AssetFolder,
  type AssetFacets,
  type AssetGroup,
  type AssetFilters,
  type AssetOrder,
  type AssetSource,
} from '../../lib/api/assets';

const PAGE_SIZE = 24;

interface FilterState {
  /** One folder by name; '' is the whole library. */
  folder: string;
  kind: string;
  source: '' | AssetSource;
  tags: string;
  q: string;
  after: string;
  before: string;
}

const EMPTY_FILTERS: FilterState = {
  folder: '',
  kind: '',
  source: '',
  tags: '',
  q: '',
  after: '',
  before: '',
};

type GroupBy = 'output' | 'file';

const GROUP_BY_OPTIONS = [
  { value: 'output', label: 'Outputs' },
  { value: 'file', label: 'Files' },
];

const GROUP_BY_KEY = 'tamtree.assets.groupBy';

const SOURCE_OPTIONS = [
  { value: '', label: 'Any source' },
  { value: 'uploaded', label: 'Uploaded' },
  { value: 'generated', label: 'Generated' },
];

/** `Created` is a preset chip, not a pair of date pickers: two native date
 *  fields were the widest, tallest thing on the toolbar, for a filter people
 *  reach for as "lately", not as a calendar range. Value = days back. */
const CREATED_OPTIONS = [
  { value: '', label: 'Any time' },
  { value: '1', label: 'Today' },
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
  { value: '90', label: 'Last 90 days' },
];

/** The local date `days - 1` days ago as `YYYY-MM-DD` ("Today" is 1 day). */
function daysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - (days - 1));
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

/** Which preset `after` came from, or `''` for none. */
function createdPreset(after: string): string {
  if (!after) return '';
  return CREATED_OPTIONS.find((o) => o.value && daysAgo(Number(o.value)) === after)?.value ?? '';
}

const ORDER_OPTIONS = [
  { value: 'newest', label: 'Newest' },
  { value: 'largest', label: 'Largest first' },
];

type Tab = 'library' | 'trash';

/** Guarded both ways, like `useListView`: a blocked `localStorage` throws, and
 *  a remembered preference is worth less than a page that renders. */
function readGroupBy(): GroupBy {
  try {
    return localStorage.getItem(GROUP_BY_KEY) === 'file' ? 'file' : 'output';
  } catch {
    return 'output';
  }
}

function writeGroupBy(value: GroupBy): void {
  try {
    localStorage.setItem(GROUP_BY_KEY, value);
  } catch {
    // storage unavailable: the choice still applies for this page view
  }
}

function tagList(tags: string): string[] {
  return tags
    .split(',')
    .map((t) => t.trim())
    .filter(Boolean);
}

function toQuery(filters: FilterState, offset: number, order: AssetOrder = 'newest'): AssetFilters {
  const tag = tagList(filters.tags);
  return {
    order,
    folder: filters.folder || undefined,
    kind: filters.kind || undefined,
    source: filters.source || undefined,
    tag: tag.length > 0 ? tag : undefined,
    q: filters.q.trim() || undefined,
    created_after: filters.after ? new Date(filters.after).toISOString() : undefined,
    created_before: filters.before ? new Date(filters.before).toISOString() : undefined,
    limit: PAGE_SIZE,
    offset,
  };
}

export function AssetsPage() {
  const navigate = useNavigate();
  const canWrite = useCan('write:assets');

  /* The folder lives in the URL — the knowledge wizard links straight to
     `/assets?folder=knowledge` — so opening one is a place you can link to. */
  const [params, setParams] = useSearchParams();
  const [filters, setFiltersState] = useState<FilterState>(() => ({
    ...EMPTY_FILTERS,
    folder: params.get('folder') ?? '',
  }));
  const setFilters = (next: FilterState | ((prev: FilterState) => FilterState)) =>
    setFiltersState((prev) => {
      const resolved = typeof next === 'function' ? next(prev) : next;
      if (resolved.folder !== prev.folder) {
        setParams(resolved.folder ? { folder: resolved.folder } : {}, { replace: true });
      }
      return resolved;
    });
  const folders = useQuery({ queryKey: ['asset-folders'], queryFn: listAssetFolders });
  const [offset, setOffset] = useState(0);
  const [view, setView] = useListView('assets');
  const [groupBy, setGroupByState] = useState<GroupBy>(readGroupBy);
  const grouped = groupBy === 'output';
  const [tab, setTab] = useState<Tab>('library');
  const [order, setOrder] = useState<AssetOrder>('newest');
  const [selecting, setSelecting] = useState(false);
  // An output's key (or a file's id) -> the asset ids deleting it moves.
  const [selected, setSelected] = useState<Map<string, string[]>>(new Map());
  const [deleting, setDeleting] = useState(false);

  const query = useMemo(() => toQuery(filters, offset, order), [filters, offset, order]);
  // The grid holds the last page while a filter or page change loads, rather
  // than flashing a skeleton under every chip press.
  const assets = useQuery({
    queryKey: ['assets', query],
    queryFn: () => listAssets(query),
    enabled: !grouped,
    placeholderData: keepPreviousData,
  });
  const groups = useQuery({
    queryKey: ['asset-groups', query],
    queryFn: () => listAssetGroups(query),
    enabled: grouped,
    placeholderData: keepPreviousData,
  });
  const active = grouped ? groups : assets;
  // Paging never changes a count, so the facets are keyed off page one.
  const facetQuery = useMemo(() => toQuery(filters, 0), [filters]);
  const facets = useQuery({
    queryKey: ['asset-facets', facetQuery],
    queryFn: () => getAssetFacets(facetQuery),
    // The chips are the control being pressed: they must not vanish while the
    // counts for the new filter load.
    placeholderData: keepPreviousData,
  });

  // Every narrowing control resets paging.
  const patchFilter = (patch: Partial<FilterState>) => {
    setFilters((prev) => ({ ...prev, ...patch }));
    setOffset(0);
  };

  const setGroupBy = (value: GroupBy) => {
    writeGroupBy(value);
    setGroupByState(value);
    setOffset(0);
    setSelected(new Map());
  };

  const toggle = (key: string, ids: string[]) =>
    setSelected((prev) => {
      const next = new Map(prev);
      if (next.has(key)) next.delete(key);
      else next.set(key, ids);
      return next;
    });
  const stopSelecting = () => {
    setSelecting(false);
    setSelected(new Map());
  };
  const selectedIds = [...selected.values()].flat();
  const selection = selecting ? { selected, toggle } : undefined;

  const items = assets.data?.items ?? [];
  const groupItems = groups.data?.items ?? [];
  /* The files list has no total of its own (`GET /api/assets` pages by
     limit/offset); the kind facets count the same filtered set, so the
     picked kind's count, or all of them, is the files' total. */
  const fileTotal = filters.kind
    ? (facets.data?.kinds.find((entry) => entry.value === filters.kind)?.count ?? 0)
    : (facets.data?.kinds.reduce((sum, entry) => sum + entry.count, 0) ?? 0);
  const total = grouped ? (groups.data?.total ?? 0) : Math.max(fileTotal, offset + items.length);
  const pageCount = pageCountOf(total, PAGE_SIZE);
  const page = clampPage(Math.floor(offset / PAGE_SIZE) + 1, pageCount);
  const shown = grouped ? groupItems.length : items.length;

  /** What `Clear filters` on the toolbar resets beyond the search box. */
  const activeFilters = [filters.kind, filters.source, filters.tags, filters.after, filters.before].filter(
    Boolean,
  ).length;
  const narrowed =
    activeFilters > 0 || Boolean(filters.q) || Boolean(filters.kind) || Boolean(filters.folder);
  /** Nothing to search, filter or sort yet — the empty state stands alone. */
  const emptyLibrary = Boolean(active.data) && shown === 0 && !narrowed;

  return (
    /* Plain `LIST_PAGE_FRAME` again. The page used to be a flex row with its own
       scrolling column so the detail `<aside>` beside it could stay put; with
       the detail on its own route there is one column, scrolled by the shell
       like every other listing. */
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Assets"
        lede="Your workspace’s library of images, audio, video, and brand files."
        docs="user-guide/runs/assets"
        actions={
          canWrite && (
            <Button
              icon={<Upload className="h-4 w-4" aria-hidden />}
              onClick={() => navigate('/assets/new')}
            >
              Upload files
            </Button>
          )
        }
      />

      <Tabs className="mt-3" value={tab} onValueChange={(value) => setTab(value as Tab)}>
        <TabsList aria-label="Assets" variant="underline">
          <TabsTrigger value="library">Library</TabsTrigger>
          <TabsTrigger value="trash">Trash</TabsTrigger>
        </TabsList>
      </Tabs>

      {tab === 'trash' ? (
        <AssetTrash canWrite={canWrite} />
      ) : (
      <>
      {!emptyLibrary && (
      <AssetToolbar
        order={order}
        onOrder={(value) => {
          setOrder(value);
          setOffset(0);
        }}
        selecting={canWrite ? selecting : undefined}
        onSelecting={() => (selecting ? stopSelecting() : setSelecting(true))}
        filters={filters}
        onChange={patchFilter}
        view={view}
        onView={setView}
        activeCount={activeFilters}
        onClear={() => {
          setFilters((prev) => ({ ...EMPTY_FILTERS, folder: prev.folder }));
          setOffset(0);
        }}
        groupBy={groupBy}
        onGroupBy={setGroupBy}
        showSource={
          Boolean(filters.source) || facets.isError || (facets.data?.sources.uploaded ?? 0) > 0
        }
        facets={facets.data}
      />
      )}

      <FolderBar
        folders={folders.data?.items ?? []}
        current={filters.folder}
        onOpen={(folder) => patchFilter({ folder })}
      />

      {active.isLoading && <TableSkeleton className="mt-6" rows={4} columns={4} />}
      {active.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your assets — refresh to try again.
        </p>
      )}

      {active.data &&
        shown === 0 &&
        /* The page had one empty state for both cases, so "your search matched
           nothing" and "you have no assets" offered the same advice — upload
           your first file — which is wrong advice for the first. */
        (narrowed ? (
          <EmptyState
            className="mt-6"
            variant="results"
            title={filters.q ? `No assets match “${filters.q}”.` : 'No assets match these filters.'}
            detail="Try a different search, kind, or date range."
            action={
              <Button
                className="mt-4"
                variant="secondary"
                onClick={() => {
                  setFilters(EMPTY_FILTERS);
                  setOffset(0);
                }}
              >
                Clear filters
              </Button>
            }
          />
        ) : (
          <EmptyState
            className="mt-6"
            title="No assets yet."
            detail={
              canWrite
                ? 'Upload brand files, or let a workflow save its output here.'
                : 'Once files are uploaded or a workflow saves output, they’ll appear here.'
            }
            action={
              canWrite && (
                <Button
                  className="mt-4"
                  variant="secondary"
                  onClick={() => navigate('/assets/new')}
                >
                  Upload your first file
                </Button>
              )
            }
          />
        ))}

      {grouped && groupItems.length > 0 &&
        (view === 'cards' ? (
          <CardGrid className="mt-4" minWidth="16rem">
            {groupItems.map((group) => (
              <Selectable
                key={group.key}
                id={group.key}
                ids={group.items.map((item) => item.id)}
                label={group.title}
                selection={selection}
              >
                <OutputCard group={group} />
              </Selectable>
            ))}
          </CardGrid>
        ) : (
          <OutputTable groups={groupItems} selection={selection} canWrite={canWrite} />
        ))}

      {!grouped && items.length > 0 &&
        (view === 'cards' ? (
          <CardGrid className="mt-4" minWidth="16rem">
            {items.map((asset) => (
              <Selectable
                key={asset.id}
                id={asset.id}
                ids={[asset.id]}
                label={asset.name}
                selection={selection}
              >
                <AssetCard asset={asset} />
              </Selectable>
            ))}
          </CardGrid>
        ) : (
          <AssetTable items={items} selection={selection} canWrite={canWrite} />
        ))}

      {shown > 0 && (
        <Pagination
          className="mt-6"
          page={page}
          pageCount={pageCount}
          onPageChange={(next) => setOffset((next - 1) * PAGE_SIZE)}
          total={total}
          pageSize={PAGE_SIZE}
        />
      )}
      </>
      )}

      <StickyActionBar
        visible={tab === 'library' && selecting && selected.size > 0}
        label="Selection"
        left={
          <span className="text-sm text-ink-2">
            {selected.size} selected · {selectedIds.length === 1 ? '1 file' : `${selectedIds.length} files`}
          </span>
        }
        actions={
          <>
            <Button variant="ghost" onClick={() => setSelected(new Map())}>
              Clear
            </Button>
            <Button variant="danger" onClick={() => setDeleting(true)}>
              Delete
            </Button>
          </>
        }
      />
      <DeleteAssetsDialog
        isOpen={deleting}
        onClose={() => setDeleting(false)}
        ids={selectedIds}
        subject={selected.size === 1 ? 'the selected item' : `${selected.size} selected items`}
        onDeleted={stopSelecting}
      />
    </div>
  );
}

interface Selection {
  selected: Map<string, string[]>;
  toggle: (key: string, ids: string[]) => void;
}

/** A card with a tick box over its corner while selecting. The box sits beside
 *  the card's link, not inside it, so ticking never navigates. */
function Selectable({
  id,
  ids,
  label,
  selection,
  children,
}: {
  id: string;
  ids: string[];
  label: string;
  selection?: Selection;
  children: ReactNode;
}) {
  if (!selection) return <>{children}</>;
  const on = selection.selected.has(id);
  return (
    <div className={`relative rounded ${on ? 'ring-2 ring-brand' : ''}`}>
      {children}
      <span className="absolute left-2 top-2 rounded bg-surface/90 p-1 shadow-sm">
        <Checkbox
          checked={on}
          onChange={() => selection.toggle(id, ids)}
          aria-label={`Select ${label}`}
        />
      </span>
    </div>
  );
}

function SelectCell({ id, ids, label, selection }: { id: string; ids: string[]; label: string; selection: Selection }) {
  return (
    <Td className="w-8" onClick={(event) => event.stopPropagation()}>
      <Checkbox
        checked={selection.selected.has(id)}
        onChange={() => selection.toggle(id, ids)}
        aria-label={`Select ${label}`}
      />
    </Td>
  );
}

/**
 * One toolbar row: search, then the filters as dropdown chips the same 28px
 * height as Sort — always in view — then view, grouping, sort and select at
 * the far end. Kind and Tag are dropdown chips like the rest. Hidden while the
 * library is empty.
 */
function AssetToolbar({
  order,
  onOrder,
  selecting,
  onSelecting,
  filters,
  onChange,
  view,
  onView,
  activeCount,
  onClear,
  groupBy,
  onGroupBy,
  showSource,
  facets,
}: {
  order: AssetOrder;
  onOrder: (order: AssetOrder) => void;
  /** Undefined for a viewer: there is nothing they could do with a selection. */
  selecting?: boolean;
  onSelecting: () => void;
  filters: FilterState;
  onChange: (patch: Partial<FilterState>) => void;
  view: 'cards' | 'table';
  onView: (view: 'cards' | 'table') => void;
  activeCount: number;
  onClear: () => void;
  groupBy: GroupBy;
  onGroupBy: (value: GroupBy) => void;
  /** Source is noise in a library that is all workflow output: it appears once
   *  something has been uploaded, or while it is the active filter. */
  showSource: boolean;
  /** Kind and tag counts for the current filters; their chips wait for them. */
  facets?: AssetFacets;
}) {
  const kinds = (facets?.kinds ?? []).filter(
    (entry) => entry.count > 0 || entry.value === filters.kind,
  );
  if (filters.kind && !kinds.some((entry) => entry.value === filters.kind)) {
    kinds.push({ value: filters.kind, count: 0 });
  }
  const tags = [...(facets?.tags ?? [])];
  for (const tag of tagList(filters.tags)) {
    if (!tags.some((entry) => entry.value === tag)) tags.push({ value: tag, count: 0 });
  }
  const pickedTag = tagList(filters.tags)[0] ?? '';
  return (
    <>
      <ListToolbar
        className="mt-6"
        search={{
          value: filters.q,
          onChange: (value) => onChange({ q: value }),
          placeholder: 'Search by name…',
          label: 'Search assets',
        }}
        trailing={
          <>
            <ViewToggle
              value={view}
              onChange={onView}
              options={CARD_TABLE_VIEW_OPTIONS}
              withLabels
              aria-label="Assets view"
            />
            {/* Where Sort sits on other listings: an ordering choice, never a
                filter, so it can never cause an empty result. */}
            <FilterChip
              label={`Group by: ${groupBy === 'output' ? 'Outputs' : 'Files'}`}
              options={GROUP_BY_OPTIONS}
              selected={groupBy}
              defaultValue="output"
              onSelect={(value) => onGroupBy(value === 'file' ? 'file' : 'output')}
            />
            <FilterChip
              label={`Sort: ${order === 'largest' ? 'Largest first' : 'Newest'}`}
              options={ORDER_OPTIONS}
              selected={order}
              defaultValue="newest"
              onSelect={(value) => onOrder(value === 'largest' ? 'largest' : 'newest')}
            />
            {/* Icon-only until it is on (round 6): with Kind in the toolbar the
                worded button wrapped the row at 1440. On, it says "Done". */}
            {selecting !== undefined &&
              (selecting ? (
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<CheckSquare className="h-4 w-4" aria-hidden />}
                  onClick={onSelecting}
                  aria-pressed
                >
                  Done
                </Button>
              ) : (
                <Tooltip content="Select">
                  <Button
                    variant="icon"
                    aria-label="Select"
                    aria-pressed={false}
                    icon={<CheckSquare className="h-4 w-4" aria-hidden />}
                    onClick={onSelecting}
                  />
                </Tooltip>
              ))}
          </>
        }
      >
        <FilterBar onClear={activeCount > 0 ? onClear : undefined}>
          {/* Kind and Tag sit with the other filters (round 6): they were a
              second row of toggle chips under the toolbar, the one listing
              whose controls took two rows. Counts ride in the option labels. */}
          {kinds.length > 0 && (
            <FilterChip
              label={filters.kind ? assetKindLabel(filters.kind) : 'Kind'}
              options={[
                { value: '', label: 'Any kind' },
                ...kinds.map((entry) => ({
                  value: entry.value,
                  label: `${assetKindLabel(entry.value)} (${entry.count})`,
                })),
              ]}
              selected={filters.kind || undefined}
              defaultValue=""
              onSelect={(value) => onChange({ kind: value })}
            />
          )}
          {tags.length > 0 && (
            <FilterChip
              label={pickedTag ? `#${pickedTag}` : 'Tag'}
              options={[
                { value: '', label: 'Any tag' },
                ...tags.map((entry) => ({ value: entry.value, label: `#${entry.value} (${entry.count})` })),
              ]}
              selected={pickedTag || undefined}
              defaultValue=""
              onSelect={(value) => onChange({ tags: value })}
            />
          )}
          {showSource && (
            <FilterChip
              label={SOURCE_OPTIONS.find((o) => o.value && o.value === filters.source)?.label ?? 'Source'}
              options={SOURCE_OPTIONS}
              selected={filters.source || undefined}
              defaultValue=""
              onSelect={(value) => onChange({ source: value as '' | AssetSource })}
            />
          )}
          <FilterChip
            label={
              CREATED_OPTIONS.find((o) => o.value && o.value === createdPreset(filters.after))
                ?.label ?? 'Created'
            }
            options={CREATED_OPTIONS}
            selected={createdPreset(filters.after) || undefined}
            defaultValue=""
            onSelect={(value) => onChange({ after: value ? daysAgo(Number(value)) : '', before: '' })}
          />
        </FilterBar>
      </ListToolbar>
    </>
  );
}

/** The Files view's card: the common `EntityCard` with the file as its cover,
 *  like an output's card (round 6; it was a hand-rolled link tile). */
function AssetCard({ asset }: { asset: Asset }) {
  return (
    <EntityCard
      to={`/assets/${asset.id}`}
      cover={
        <div className="flex h-36 items-center justify-center overflow-hidden bg-surface-2">
          <AssetPreview asset={asset} variant="card" />
        </div>
      }
      title={asset.name}
      description={assetSourceLabel(asset.source)}
      footer={
        <>
          <span className="tabular-nums">
            {assetKindLabel(asset.kind)} · {formatBytes(asset.size_bytes)}
          </span>
          <DeletesIn at={asset.deletes_at} className="ml-auto shrink-0" />
          <span className={cn('shrink-0', !asset.deletes_at && 'ml-auto')}>
            <Timestamp iso={asset.created_at} format="age" />
          </span>
        </>
      }
    />
  );
}

/**
 * A row's ⋮ menu, as on every other table: Open, Download (a single file), and
 * Delete for a writer, through the same impact check the selection bar uses.
 */
function AssetActionsMenu({
  name,
  to,
  ids,
  downloadId,
  runId,
  canWrite,
}: {
  name: string;
  to: string;
  ids: string[];
  /** The one file a Download fetches; absent for a multi-file output. */
  downloadId?: string;
  runId?: string | null;
  canWrite: boolean;
}) {
  const navigate = useNavigate();
  const [deleting, setDeleting] = useState(false);
  return (
    <>
      <Menu>
        <MenuTrigger
          aria-label={`More actions for ${name}`}
          className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
        >
          <MoreVertical size={15} aria-hidden />
        </MenuTrigger>
        <MenuContent align="end">
          <MenuItem icon={<ExternalLink className="h-4 w-4" aria-hidden />} onSelect={() => navigate(to)}>
            Open
          </MenuItem>
          {downloadId && (
            <MenuItem
              icon={<Download className="h-4 w-4" aria-hidden />}
              onSelect={() => {
                window.location.href = assetContentUrl(downloadId);
              }}
            >
              Download
            </MenuItem>
          )}
          {canWrite && (
            <>
              <MenuSeparator />
              <MenuItem
                danger
                icon={<Trash2 className="h-4 w-4" aria-hidden />}
                onSelect={() => setDeleting(true)}
              >
                Delete
              </MenuItem>
            </>
          )}
        </MenuContent>
      </Menu>
      <DeleteAssetsDialog
        isOpen={deleting}
        onClose={() => setDeleting(false)}
        ids={ids}
        subject={`“${name}”`}
        runId={runId ?? undefined}
      />
    </>
  );
}

/** The table's Name cell, as on /flows: a hued tile, then the name in medium
 *  weight. The full name rides in the `title` for a truncated one. */
function NameCell({ id, name }: { id: string; name: string }) {
  return (
    <Td className="font-medium text-ink">
      <div className="flex items-center gap-2.5">
        <IdentityTile id={id} label={name} size="sm" />
        <span className="truncate" title={name}>
          {name}
        </span>
      </div>
    </Td>
  );
}

function AssetTable({
  items,
  selection,
  canWrite,
}: {
  items: Asset[];
  selection?: Selection;
  canWrite: boolean;
}) {
  const navigate = useNavigate();
  return (
    <TableFrame className="mt-4" label="Files">
      <Table>
        <thead>
          <Tr>
            {selection && (
              <Th className="w-8">
                <span className="sr-only">Select</span>
              </Th>
            )}
            <Th>Name</Th>
            <Th fit>Kind</Th>
            <Th fit>Source</Th>
            <Th fit numeric>Size</Th>
            <Th fit>Added</Th>
            <Th fit>Deletes</Th>
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {items.map((asset) => (
            <Tr key={asset.id} interactive onClick={() => navigate(`/assets/${asset.id}`)}>
              {selection && (
                <SelectCell id={asset.id} ids={[asset.id]} label={asset.name} selection={selection} />
              )}
              <NameCell id={asset.id} name={asset.name} />
              <Td fit className="text-ink-2">{assetKindLabel(asset.kind)}</Td>
              <Td fit className="text-ink-2">{assetSourceLabel(asset.source)}</Td>
              <Td fit numeric className="text-ink-2">{formatBytes(asset.size_bytes)}</Td>
              <TdDate iso={asset.created_at} />
              <Td fit>
                {asset.deletes_at ? <DeletesIn at={asset.deletes_at} /> : <span className="text-ink-3">—</span>}
              </Td>
              <Td fit numeric onClick={(event) => event.stopPropagation()}>
                <AssetActionsMenu
                  name={asset.name}
                  to={`/assets/${asset.id}`}
                  ids={[asset.id]}
                  downloadId={asset.id}
                  runId={asset.created_by_run_id}
                  canWrite={canWrite}
                />
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableFrame>
  );
}

/** Where an output came from, in words: its workflow, or that someone uploaded it. */
function provenance(group: AssetGroup): string {
  if (group.flow_name) return group.flow_name;
  return group.run_id ? 'Workflow output' : 'Uploaded';
}

/**
 * One output. A run's files open the output page; a lone file (an upload, or a
 * run that saved one thing) opens the asset itself — there is nothing to
 * group, so a stop in between would only be a click.
 */
function OutputCard({ group }: { group: AssetGroup }) {
  const single = group.items.length === 1 ? group.items[0] : null;
  const to = single ? `/assets/${single.id}` : `/assets/outputs/${group.run_id}`;
  // No cover: show the file the output is about, which for a run that saved
  // only text is the first lines of that text rather than an empty tile.
  const visual = group.cover ?? single ?? primaryAsset(group.items) ?? null;
  return (
    <EntityCard
      to={to}
      cover={
        <div className="flex h-36 items-center justify-center overflow-hidden bg-surface-2">
          {visual && <AssetPreview asset={visual} variant="card" />}
        </div>
      }
      title={<span title={group.title}>{group.title}</span>}
      description={provenance(group)}
      chips={
        single ? undefined : (
          <>
            {contentsSummary(group.items).map((entry) => (
              <CountChip key={entry.role} count={entry.count} label={entry.label} />
            ))}
          </>
        )
      }
      footer={
        <>
          <span className="tabular-nums">
            {single
              ? `${assetKindLabel(single.kind)} · ${formatBytes(single.size_bytes)}`
              : `${group.items.length} files · ${formatBytes(group.size_bytes)}`}
          </span>
          <DeletesIn at={soonestDeletesAt(group.items)} className="ml-auto shrink-0" />
          <span
            className={cn('shrink-0', !soonestDeletesAt(group.items) && 'ml-auto')}
          >
            <Timestamp iso={group.created_at} format="age" />
          </span>
        </>
      }
    />
  );
}

function OutputTable({
  groups,
  selection,
  canWrite,
}: {
  groups: AssetGroup[];
  selection?: Selection;
  canWrite: boolean;
}) {
  const navigate = useNavigate();
  return (
    <TableFrame className="mt-4" label="Outputs">
      <Table>
        <thead>
          <Tr>
            {selection && (
              <Th className="w-8">
                <span className="sr-only">Select</span>
              </Th>
            )}
            <Th>Name</Th>
            <Th fit>From</Th>
            <Th>Contents</Th>
            <Th fit numeric>Size</Th>
            <Th fit>Added</Th>
            <Th fit>Deletes</Th>
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {groups.map((group) => {
            const single = group.items.length === 1 ? group.items[0] : null;
            const to = single ? `/assets/${single.id}` : `/assets/outputs/${group.run_id}`;
            const deletesAt = soonestDeletesAt(group.items);
            return (
              <Tr key={group.key} interactive onClick={() => navigate(to)}>
                {selection && (
                  <SelectCell
                    id={group.key}
                    ids={group.items.map((item) => item.id)}
                    label={group.title}
                    selection={selection}
                  />
                )}
                <NameCell id={group.key} name={group.title} />
                <Td fit className="text-ink-2">{provenance(group)}</Td>
                <Td className="text-ink-2">
                  {single
                    ? assetKindLabel(single.kind)
                    : contentsSummary(group.items)
                        .map((entry) => `${entry.count} ${entry.label}`)
                        .join(', ')}
                </Td>
                <Td fit numeric className="text-ink-2">{formatBytes(group.size_bytes)}</Td>
                <TdDate iso={group.created_at} />
                <Td fit>
                  {deletesAt ? <DeletesIn at={deletesAt} /> : <span className="text-ink-3">—</span>}
                </Td>
                <Td fit numeric onClick={(event) => event.stopPropagation()}>
                  <AssetActionsMenu
                    name={group.title}
                    to={to}
                    ids={group.items.map((item) => item.id)}
                    downloadId={single?.id}
                    runId={group.run_id}
                    canWrite={canWrite}
                  />
                </Td>
              </Tr>
            );
          })}
        </tbody>
      </Table>
    </TableFrame>
  );
}

/**
 * The library's folders. At the top level, a tile per folder; inside one,
 * the way back out. A folder is a name with files in it, so there is no empty
 * folder to show. The `knowledge` folder is Tamtree's: its files arrive from
 * the knowledge wizard and are deleted 24 hours after upload, which it says.
 */
function FolderBar({
  folders,
  current,
  onOpen,
}: {
  folders: AssetFolder[];
  current: string;
  onOpen: (folder: string) => void;
}) {
  if (current) {
    const folder = folders.find((entry) => entry.name === current);
    return (
      <div className="mt-4 flex flex-col gap-3">
        <nav aria-label="Folder" className="flex items-center gap-1 text-sm">
          <button type="button" className="text-brand-ink hover:underline" onClick={() => onOpen('')}>
            All assets
          </button>
          <ChevronRight className="h-3.5 w-3.5 text-ink-3" aria-hidden />
          <span className="flex items-center gap-1.5 font-medium text-ink">
            <Folder className="h-4 w-4 text-ink-3" aria-hidden />
            {current}
          </span>
        </nav>
        {(folder?.managed || current === KNOWLEDGE_FOLDER) && (
          <Notice tone="info" title="Files here are deleted 24 hours after upload">
            They were uploaded to build a knowledge base, and wait here to be indexed. Each one
            moves to the trash when its 24 hours are up. Move a file out of this folder to keep it.
          </Notice>
        )}
      </div>
    );
  }
  if (folders.length === 0) return null;
  return (
    <section aria-label="Folders" className="mt-4">
      <h2 className="text-sm font-semibold text-ink">Folders</h2>
      <div className="mt-2 grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-3">
        {folders.map((folder) => (
          <button
            key={folder.name}
            type="button"
            onClick={() => onOpen(folder.name)}
            className="flex items-start gap-3 rounded border border-line bg-surface p-3 text-left hover:border-line-2"
          >
            <Folder className="mt-0.5 h-5 w-5 shrink-0 text-ink-3" aria-hidden />
            <span className="flex min-w-0 flex-col gap-0.5">
              <span className="truncate text-sm font-medium text-ink">{folder.name}</span>
              <span className="text-xs text-ink-3">
                {folder.files === 1 ? '1 file' : `${folder.files} files`} ·{' '}
                {formatBytes(folder.size_bytes)}
              </span>
              {folder.managed && (
                <span className="text-xs text-ink-3">Deleted 24 hours after upload</span>
              )}
              <DeletesIn at={folder.next_expiry} />
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}
