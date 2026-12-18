/**
 * /flows — the workflows list: every draft in the workspace, newest
 * change first, plus the entry point ("New workflow" → choose pipeline
 * or crew → starter draft → straight into the canvas). It adds organization:
 * a folder/tag filter bar, folder + tag chips per row, and an Organize dialog
 * that files a flow and edits its tags (with inline tag/folder create).
 *
 * Listing conformance: the whole page converges onto the shared listing-page
 * shape (`AgentsPage.tsx` is the benchmark) — shell header, lede, stat strip,
 * toolbar, tabs, and now the Results zone: one `visibleFlows` array feeding
 * both `CardGrid`/`EntityCard` and the table, `FlowActionsMenu` shared by
 * both views, and client-side pinning via `usePinned('flows')`.
 *
 * Create stays the `NewWorkflowDialog` modal (the pipeline/crew fork
 * needs explanatory copy no inline field captures, and ~20 e2e specs depend
 * on it) — the header action always reads "New workflow" with a permanent
 * `Plus` icon, no `Plus`/`X` toggle, since nothing inline opens.
 *
 * `FlowActionsMenu`'s `Remove` is new destructive surface — the listing
 * previously exposed no delete. Confirm-gated and menu-last, same shape as
 * `AgentActionsMenu`'s.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronRight, Copy, CornerDownRight, Download, ExternalLink, FolderTree, Layers, MoreHorizontal, MoreVertical, Pin, PinOff, Plus, SquarePen, Trash2, Upload } from 'lucide-react';
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';

import { ExportWorkflowDialog } from '../../components/templates/ExportWorkflowDialog';
import { ImportSourceDialog } from '../../components/templates/ImportSourceDialog';
import { ImportWizard } from '../../components/templates/ImportWizard';
import { Badge, Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, CountChip, EmptyState, EntityCard, EntityCardSkeleton, fieldClass, FilterBar, FilterChip, Identifier, IdentityTile, Input, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Modal, PageHeader, Pagination, RowExpander, Skeleton, SortableTh, SortChip, Sparkline, StatStrip, StatTile, TabCount, Table, TableFrame, Tabs, TabsList, TabsTrigger, Timestamp, Tooltip, Td, Th, Tr, ViewToggle, TdDate } from '../../components/ui';
import { byKey, byNameThenId, timeValue, type SortDirection, type SortState, type SortValue } from '../../lib/ui/compare';
import { useListPipeline } from '../../lib/ui/list-pipeline';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import { useListView } from '../../lib/ui/list-view';
import { newNodeInstance } from '../../editor/convert';
import type { FlowDefinition, NodeManifest } from '../../editor/types';
import { useNow } from '../../hooks/useNow';
import { ApiError, api } from '../../lib/api/api';
import { FlowKindIcon } from '../../components/flows/FlowKindIcon';
import { FlowStatusIcon } from '../../components/flows/FlowStatusIcon';
import { flowChips, flowStatus, flowStatusKey, type FlowStatusKey } from '../../lib/flows/flow-card';
import { buildFlowHierarchy, nestToggleCopy, type FlowChild } from '../../lib/flows/flow-hierarchy';
import { folderProjects, foldersInProject, matchesProject, NO_PROJECT } from '../../lib/flows/flow-projects';
import {
  createFlow,
  deleteFlow,
  duplicateFlow,
  getFlowsRollup,
  listFlows,
  updateFlow,
  type FlowRollupEntry,
  type FlowRollupTotals,
  type StudioFlowSummary,
} from '../../lib/api/flows';
import {
  createFolder,
  createTag,
  listFolders,
  listProjects,
  listTags,
  setFlowOrganization,
  type Folder,
  type Tag,
} from '../../lib/api/organization';
import { usePinned } from '../../lib/ui/pinned';
import { useCan } from '../../lib/session';
import type { TemplateSource } from '../../lib/api/templates';
import { spendVolumeDelta, volumeDelta } from '../../lib/ui/stat-delta';
import { cn } from '../../lib/ui/utils';
import { NewWorkflowDialog } from './NewWorkflowDialog';
import { ProjectsDialog } from '../ProjectsDialog';

const nf = new Intl.NumberFormat('en-US');
const money = (value: string | number) => `$${Number(value).toFixed(2)}`;
const formatRunTime = (ms: number | null): string => (ms == null ? '—' : `${(ms / 1000).toFixed(1)}s`);

/** Zone 4: the stat strip, factored so the loading branch (`totals`
 *  `undefined`) and the loaded branch render the exact same shape — a rollup
 *  failure degrades to `—` and must never blank the list underneath it. */
function FlowsStatStrip({
  totals,
  topLevel,
  rollupFailed,
  onRetry,
  retrying,
}: {
  totals: FlowRollupTotals | undefined;
  /** Top-level workflows: the rows the All tab counts. `undefined` until every
   *  page of the roster has loaded. */
  topLevel?: number;
  rollupFailed: boolean;
  onRetry?: () => void;
  retrying?: boolean;
}) {
  const pending = <Skeleton className="h-[26px] w-10" />;
  const pendingDetail = <Skeleton className="h-3 w-24" />;
  const fallback = rollupFailed ? '—' : pending;
  const fallbackDetail = rollupFailed ? '—' : pendingDetail;

  return (
    <StatStrip
      className="mt-6"
      error={rollupFailed && onRetry ? { onRetry, retrying } : undefined}
    >
      {/* The tile counts top-level workflows, the rows the All
          tab counts, so the two figures on one screen agree. The rollup's
          `flows_total` includes nested children; when it differs it moves to
          the detail line rather than being dropped. */}
      <StatTile
        label="Workflows"
        value={topLevel !== undefined ? nf.format(topLevel) : totals ? pending : fallback}
        detail={
          !totals
            ? fallbackDetail
            : topLevel !== undefined && topLevel !== totals.flows_total
              ? `${nf.format(totals.flows_total)} incl. nested · ${nf.format(totals.added_this_month)} new this month`
              : `${nf.format(totals.added_this_month)} added this month`
        }
      />
      <StatTile
        label="Runs · last 7 days"
        value={totals ? nf.format(totals.runs) : fallback}
        delta={totals ? volumeDelta(totals.runs, totals.runs_prev) : undefined}
        detail={totals ? `${nf.format(totals.runs_prev)} in the previous 7 days` : fallbackDetail}
      />
      <StatTile
        // This used to be a mean over every terminal run —
        // a failure or a run left parked on approval could swing it wildly.
        // It's the median of succeeded runs now; label the number itself so
        // the honesty travels with it, not just the fine print underneath.
        label={
          <span title="Median duration of succeeded runs in the window. Failed, cancelled, and still-running runs are excluded.">
            Median run time
          </span>
        }
        value={totals ? formatRunTime(totals.avg_run_ms) : fallback}
        detail={
          !totals
            ? fallbackDetail
            : totals.avg_run_ms == null
              ? 'No succeeded runs in the last 7 days'
              : 'Succeeded runs only'
        }
      />
      <StatTile
        label="Spend · last 7 days"
        value={totals ? money(totals.spend_usd) : fallback}
        delta={totals ? spendVolumeDelta(totals.spend_usd, totals.spend_prev) : undefined}
        detail={totals ? `${money(totals.spend_prev)} in the previous 7 days` : fallbackDetail}
      />
    </StatStrip>
  );
}

const LOADING_CARD_COUNT = 6;

type TabKey = 'all' | 'recent' | 'updated' | 'stale';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'recent', label: 'Recently run' },
  { key: 'updated', label: 'Recently updated' },
  { key: 'stale', label: 'Not run in 30 days' },
];

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

function matchesSearch(flow: StudioFlowSummary, needle: string): boolean {
  if (!needle) return true;
  const hay = `${flow.name} ${flow.description ?? ''}`.toLowerCase();
  return hay.includes(needle);
}

/** Sort keys are the table's columns, plus spend, which only the cards show.
 *  Run figures come from the 30-day rollup, the window the table shows. */
type SortKey = 'name' | 'last_run' | 'runs' | 'success' | 'created' | 'updated' | 'spend';

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'updated', label: 'Updated', natural: 'desc' },
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'last_run', label: 'Last run', natural: 'desc' },
  { value: 'runs', label: 'Runs · 30d', natural: 'desc' },
  { value: 'success', label: 'Success rate', natural: 'desc' },
  { value: 'created', label: 'Created', natural: 'desc' },
  { value: 'spend', label: 'Spend · 7d', natural: 'desc' },
];

const PAGE_SIZE = 24;
/** Flows per catalog request (the server caps `limit` at 500). */
const FLOW_PAGE_SIZE = 200;

/** Everything about the list that a link should carry. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'project' | 'folder' | 'tag' | 'type' | 'status' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'updated', direction: 'desc' },
  },
  filters: {
    project: { default: '' },
    folder: { default: '' },
    tag: { default: '' },
    type: { default: '', values: ['', 'pipeline', 'crew'] },
    status: { default: '', values: ['', 'draft', 'published', 'pending_gate', 'blocked'] },
    tab: { default: 'all', values: ['all', 'recent', 'updated', 'stale'] },
  },
};

/** Facet filters over the two columns the table already shows, Type and
 *  Status. `''` is the resting "any" value in both — same shape as the
 *  Folder/Tag chips, so `clearFilters` and the active count stay uniform.
 *  The type labels are `flowTypeLabel`'s, not the raw `pipeline`/`crew`, so
 *  the menu reads the way the rows do. */
type TypeFilter = '' | StudioFlowSummary['flow_type'];
type StatusFilter = '' | FlowStatusKey;

const TYPE_OPTIONS: { value: TypeFilter; label: string }[] = [
  { value: '', label: 'Any type' },
  { value: 'pipeline', label: 'Step-by-step' },
  { value: 'crew', label: 'AI crew' },
];

const STATUS_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: '', label: 'Any status' },
  { value: 'draft', label: 'Draft' },
  { value: 'published', label: 'Published' },
  { value: 'pending_gate', label: 'Pending gate' },
  { value: 'blocked', label: 'Blocked' },
];

const TRIGGER_TYPE = 'tamtree.manual_trigger';
const AGENT_TYPE = 'tamtree.agent';

export type WorkflowKind = 'pipeline' | 'crew';

export function pipelineStarterDefinition(
  manifests: Map<string, NodeManifest>,
): FlowDefinition {
  const trigger = manifests.get(TRIGGER_TYPE);
  const nodes = trigger ? [newNodeInstance(trigger, { x: 80, y: 160 }, new Set())] : [];
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes,
    connections: [],
    nodes_in_order: nodes.map((node) => node.id),
  };
}

/** Crew journey: Agent root on a blank canvas — no trigger placeholder. */
export function crewStarterDefinition(manifests: Map<string, NodeManifest>): FlowDefinition {
  const agent = manifests.get(AGENT_TYPE);
  const nodes = agent ? [newNodeInstance(agent, { x: 80, y: 160 }, new Set())] : [];
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'crew',
    nodes,
    connections: [],
    nodes_in_order: nodes.map((node) => node.id),
  };
}

/** @deprecated use pipelineStarterDefinition */
export const starterDefinition = pipelineStarterDefinition;

export function starterDefinitionFor(
  kind: WorkflowKind,
  manifests: Map<string, NodeManifest>,
): FlowDefinition {
  return kind === 'crew' ? crewStarterDefinition(manifests) : pipelineStarterDefinition(manifests);
}

/** Create a workflow from its type's starter — the New workflow dialog's
 *  call, shared with the Crew step's "+ New crew…". Names are unique per
 *  workspace, so the untouched default ("New pipeline") collides from the
 *  second workflow on — and an error under a name nobody chose asks the author
 *  to solve a problem they did not make. The default numbers itself instead; a
 *  name the author typed still gets the error, since only they know what it
 *  should be instead. */
export async function createStarterFlow({
  kind,
  name,
  isDefault,
  manifests,
  folderId = null,
}: {
  kind: WorkflowKind;
  name: string;
  isDefault: boolean;
  manifests: Map<string, NodeManifest>;
  /** (authz): a project member must name a folder in one of their
   *  projects; anyone else may leave the workflow unfiled. */
  folderId?: string | null;
}): Promise<StudioFlowSummary> {
  const definition = starterDefinitionFor(kind, manifests);
  /* The next free number is read from the workspace's own names rather than
     found by trying 2, 3, 4… one POST at a time: that walk gave up at 50, and a
     workspace with fifty "New pipeline N" drafts could not create from the
     default at all. A few tries remain for a name taken between the read and
     the POST. */
  const refused: string[] = [];
  let candidate = name;
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await createFlow(candidate, definition, kind, folderId);
    } catch (error) {
      const taken = error instanceof ApiError && error.status === 409 && error.code === 'conflict';
      if (!isDefault || !taken || attempt >= 4) throw error;
      refused.push(candidate);
      const listed = await api<{ items: { name: string }[] }>('/api/flows').catch(() => ({
        items: [],
      }));
      candidate = nextFreeName(name, [...listed.items.map((flow) => flow.name), ...refused]);
    }
  }
}

/** `New pipeline 51` when the workspace has `New pipeline` and `New pipeline 2`
 *  … `New pipeline 50`: one past the highest number already used with this
 *  base. Gaps are not refilled, so the newest draft is always the highest. */
export function nextFreeName(base: string, names: readonly string[]): string {
  let highest = 1;
  for (const name of names) {
    if (name === base) continue;
    if (!name.startsWith(`${base} `)) continue;
    const suffix = name.slice(base.length + 1);
    if (/^\d+$/.test(suffix)) highest = Math.max(highest, Number(suffix));
  }
  return `${base} ${highest + 1}`;
}

/** Plain-language copy for an export refusal — 422 `secret_material_found`
 * means the flow's closure (prompts, skills, configs) carries secret-looking
 * text that must not leave the workspace in a package. */
/** Move-and-tag dialog: full-set assignment via PUT /api/flows/{id}/organization. */
function OrganizeDialog({
  flow,
  folders,
  tags,
  onClose,
}: {
  flow: StudioFlowSummary;
  folders: Folder[];
  tags: Tag[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [folderId, setFolderId] = useState<string>(flow.folder_id ?? '');
  const [tagIds, setTagIds] = useState<string[]>(flow.tags.map((tag) => tag.id));
  const [newTag, setNewTag] = useState('');
  const [newFolder, setNewFolder] = useState('');

  const addTag = useMutation({
    mutationFn: () => createTag({ name: newTag.trim() }),
    onSuccess: (tag) => {
      setTagIds((current) => [...current, tag.id]);
      setNewTag('');
      void queryClient.invalidateQueries({ queryKey: ['tags'] });
    },
  });

  const addFolder = useMutation({
    mutationFn: () => createFolder({ name: newFolder.trim() }),
    onSuccess: (folder) => {
      setFolderId(folder.id);
      setNewFolder('');
      void queryClient.invalidateQueries({ queryKey: ['folders'] });
    },
  });

  const save = useMutation({
    mutationFn: () =>
      setFlowOrganization(flow.id, { folder_id: folderId || null, tag_ids: tagIds }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['flows'] });
      onClose();
    },
  });

  const toggleTag = (id: string) =>
    setTagIds((current) =>
      current.includes(id) ? current.filter((tag) => tag !== id) : [...current, id],
    );

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Organize workflow"
      description={`File “${flow.name}” into a folder and manage its tags.`}
      footer={
        <>
          {save.isError && (
            <p className="mr-auto self-center text-sm text-danger-ink">
              {save.error instanceof Error ? save.error.message : 'Could not save.'}
            </p>
          )}
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button size="sm" disabled={save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? 'Saving…' : 'Save'}
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <div>
          <label htmlFor="organize-folder" className="text-sm font-semibold text-ink">
            Folder
          </label>
          <select
            id="organize-folder"
            className={`${fieldClass} mt-1.5`}
            value={folderId}
            onChange={(event) => setFolderId(event.target.value)}
          >
            <option value="">No folder</option>
            {folders.map((folder) => (
              <option key={folder.id} value={folder.id}>
                {folder.name}
              </option>
            ))}
          </select>
          <form
            className="mt-2 flex gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (newFolder.trim()) addFolder.mutate();
            }}
          >
            <Input
              aria-label="New folder name"
              placeholder="New folder…"
              value={newFolder}
              onChange={(event) => setNewFolder(event.target.value)}
            />
            <Button
              type="submit"
              variant="ghost"
              size="sm"
              disabled={addFolder.isPending || !newFolder.trim()}
            >
              Add
            </Button>
          </form>
        </div>

        <div>
          <p className="text-sm font-semibold text-ink">Tags</p>
          {tags.length === 0 && (
            <p className="mt-1.5 text-sm text-ink-3">No tags yet — create one below.</p>
          )}
          {tags.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {tags.map((tag) => {
                const on = tagIds.includes(tag.id);
                return (
                  <button
                    key={tag.id}
                    type="button"
                    aria-pressed={on}
                    onClick={() => toggleTag(tag.id)}
                    className={`rounded-full border px-2.5 py-1 text-sm font-medium ${
                      on
                        ? 'border-brand bg-brand-soft text-brand-ink'
                        : 'border-line-2 text-ink-2 hover:bg-surface-2'
                    }`}
                  >
                    {tag.name}
                  </button>
                );
              })}
            </div>
          )}
          <form
            className="mt-2 flex gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (newTag.trim()) addTag.mutate();
            }}
          >
            <Input
              aria-label="New tag name"
              placeholder="New tag…"
              value={newTag}
              onChange={(event) => setNewTag(event.target.value)}
            />
            <Button
              type="submit"
              variant="ghost"
              size="sm"
              disabled={addTag.isPending || !newTag.trim()}
            >
              Add tag
            </Button>
          </form>
          {addTag.isError && (
            <p className="mt-1 text-sm text-danger-ink">
              {addTag.error instanceof Error ? addTag.error.message : 'Could not create the tag.'}
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
}

/** Renaming used to require opening the editor. Mirrors
 *  `OrganizeDialog`'s shape so the listing has one dialog vocabulary. */
function RenameFlowDialog({ flow, onClose }: { flow: StudioFlowSummary; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(flow.name);
  const trimmedName = name.trim();

  const save = useMutation({
    mutationFn: () => updateFlow(flow.id, { name: trimmedName }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['flows'] });
      onClose();
    },
  });

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Rename workflow"
      footer={
        <>
          {save.isError && (
            <p className="mr-auto self-center text-sm text-danger-ink">
              {save.error instanceof Error ? save.error.message : 'Could not rename.'}
            </p>
          )}
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={save.isPending || !trimmedName}
            onClick={() => save.mutate()}
          >
            {save.isPending ? 'Saving…' : 'Save'}
          </Button>
        </>
      }
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (trimmedName) save.mutate();
        }}
      >
        <label htmlFor="rename-flow-name" className="text-sm font-semibold text-ink">
          Name
        </label>
        <Input
          id="rename-flow-name"
          className="mt-1.5"
          autoFocus
          value={name}
          onFocus={(event) => event.target.select()}
          onChange={(event) => setName(event.target.value)}
        />
      </form>
    </Modal>
  );
}

/** The one action-menu surface for both the card and table views: Open,
 *  Pin/Unpin, Duplicate, Export, Organize, then a confirm-gated destructive
 *  Remove — new surface, since the listing exposed no delete before this.
 *  `triggerClassName` differs by context, same as `AgentActionsMenu`. */
function FlowActionsMenu({
  flow,
  pinned,
  onOpen,
  onTogglePin,
  onDuplicate,
  duplicating,
  onExport,
  exporting,
  onOrganize,
  onRename,
  onRemove,
  removing,
  triggerClassName,
}: {
  flow: StudioFlowSummary;
  pinned: boolean;
  onOpen: () => void;
  onTogglePin: () => void;
  onDuplicate: () => void;
  duplicating: boolean;
  onExport: () => void;
  exporting: boolean;
  onOrganize: () => void;
  onRename: () => void;
  onRemove: () => void;
  removing: boolean;
  triggerClassName?: string;
}) {
  return (
    <Menu>
      <Tooltip content={`Actions for ${flow.name}`}>
        <MenuTrigger asChild>
          <button
            type="button"
            aria-label={`Actions for ${flow.name}`}
            className={
              triggerClassName ??
              'rounded-btn bg-surface p-1.5 text-ink-3 hover:bg-hover hover:text-ink'
            }
          >
            <MoreVertical size={15} aria-hidden />
          </button>
        </MenuTrigger>
      </Tooltip>
      <MenuContent align="end">
        <MenuItem icon={<ExternalLink className="h-4 w-4" aria-hidden />} onSelect={onOpen}>
          Open
        </MenuItem>
        <MenuItem icon={pinned ? <PinOff className="h-4 w-4" aria-hidden /> : <Pin className="h-4 w-4" aria-hidden />} onSelect={onTogglePin}>
          {pinned ? 'Unpin' : 'Pin'}
        </MenuItem>
        <MenuItem icon={<SquarePen className="h-4 w-4" aria-hidden />} onSelect={onRename}>
          Rename
        </MenuItem>
        <MenuItem icon={<Copy className="h-4 w-4" aria-hidden />} disabled={duplicating} onSelect={onDuplicate}>
          {duplicating ? 'Duplicating…' : 'Duplicate'}
        </MenuItem>
        <MenuItem icon={<Download className="h-4 w-4" aria-hidden />} disabled={exporting} onSelect={onExport}>
          {exporting ? 'Exporting…' : 'Export'}
        </MenuItem>
        <MenuItem icon={<FolderTree className="h-4 w-4" aria-hidden />} onSelect={onOrganize}>
          Organize
        </MenuItem>
        <MenuSeparator />
        <MenuItem
          danger
          icon={<Trash2 className="h-4 w-4" aria-hidden />}
          disabled={removing}
          onSelect={() => {
            if (window.confirm(`Delete “${flow.name}”? This can’t be undone.`)) onRemove();
          }}
        >
          Remove
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}

/** The card-only pin affordance — visible on hover/focus like
 *  `FlowActionsMenu`, but stays visible once pinned. Mirrors `PinToggle` on
 *  `AgentsPage`. */
function FlowPinToggle({
  flow,
  pinned,
  onToggle,
}: {
  flow: StudioFlowSummary;
  pinned: boolean;
  onToggle: () => void;
}) {
  return (
    <Tooltip content={pinned ? `Unpin ${flow.name}` : `Pin ${flow.name}`}>
      <button
        type="button"
        aria-pressed={pinned}
        aria-label={pinned ? `Unpin ${flow.name}` : `Pin ${flow.name}`}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          onToggle();
        }}
        className={cn(
          'rounded-btn bg-surface p-1.5 transition-opacity hover:bg-hover',
          pinned
            ? 'text-brand opacity-100'
            : 'text-ink-3 opacity-0 hover:text-ink group-hover:opacity-100 group-focus-within:opacity-100',
        )}
      >
        <Pin size={15} aria-hidden fill={pinned ? 'currentColor' : 'none'} />
      </button>
    </Tooltip>
  );
}

/** The published version beside the kind icon, in the card's corner and the
 *  table's name cell alike (not a column of its own).
 *  Nothing for a flow never published: `v0` on every draft was a repeated mark. */
function FlowVersion({ version }: { version: number }) {
  return version > 0 ? <Identifier className="shrink-0">v{version}</Identifier> : null;
}

/** What a row needs to draw its half of the parent/child tree. Absent when
 *  nesting is off (a search is running), which is what flattens the list. */
interface NestState {
  readonly children: readonly FlowChild[];
  readonly expanded: boolean;
  readonly onToggle: () => void;
  /** A sub-workflow nobody runs. Marked rather than hidden — hiding a flow
   *  with no visible parent would strand it. */
  readonly orphan: boolean;
}

/** The chevron + count that opens a parent's children. Always visible, never
 *  hover-revealed, and ≥44px on a coarse pointer: this is the only way to
 *  reach a nested child, so a tablet must not have to guess it is there. */
function SubflowToggle({
  children,
  expanded,
  onToggle,
  flowName,
}: {
  children: readonly FlowChild[];
  expanded: boolean;
  onToggle: () => void;
  flowName: string;
}) {
  const copy = nestToggleCopy(children);
  return (
    <button
      type="button"
      aria-expanded={expanded}
      aria-label={`${expanded ? 'Hide' : 'Show'} the ${copy} ${flowName} runs`}
      onClick={(event) => {
        // The whole card is a stretched link; without this the chevron
        // navigates instead of expanding.
        event.preventDefault();
        event.stopPropagation();
        onToggle();
      }}
      className="relative z-10 -mx-1.5 flex items-center gap-1 rounded-btn px-1.5 py-1 text-xs font-medium text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-11"
    >
      <ChevronRight
        size={14}
        aria-hidden
        className={cn(
          'shrink-0 transition-transform duration-short ease-standard',
          expanded && 'rotate-90',
        )}
      />
      {copy}
    </button>
  );
}

/** A child row, in the card's drawer and the table alike. `⤷` and the indent
 *  carry "this is run by the row above"; the shared badge says the child has
 *  more than one owner, so editing it changes both. */
function SubflowChildRow({ child, onOpen }: { child: FlowChild; onOpen: () => void }) {
  const status = flowStatus(child.flow);
  return (
    <Link
      to={`/flows/${child.flow.id}/edit`}
      onClick={(event) => {
        event.stopPropagation();
        onOpen();
      }}
      className="relative z-10 flex items-center gap-2 rounded-btn px-2 py-1.5 text-xs text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-11"
    >
      <CornerDownRight size={13} aria-hidden className="shrink-0 text-ink-3" />
      <span className="min-w-0 flex-1 truncate font-medium text-ink">{child.flow.name}</span>
      {child.fromTemplate && <Badge tone="neutral">From {child.fromTemplate}</Badge>}
      {!child.fromTemplate && child.parentCount > 1 && (
        <Badge tone="neutral">Shared · {child.parentCount} parents</Badge>
      )}
      <Badge tone={status.tone}>{status.label}</Badge>
    </Link>
  );
}

/** The ⤷ chip on a sub-workflow shown at the top level — either an orphan
 *  nobody runs, or any child while a search has flattened the tree. */
function SubflowChip({ parents }: { parents?: readonly StudioFlowSummary[] }) {
  if (parents && parents.length > 0) {
    const label =
      parents.length === 1 ? `in ${parents[0].name}` : `in ${parents.length} workflows`;
    return (
      <Badge tone="neutral">
        <CornerDownRight size={11} aria-hidden className="mr-1 inline shrink-0" />
        {label}
      </Badge>
    );
  }
  return (
    <Badge tone="neutral">
      <CornerDownRight size={11} aria-hidden className="mr-1 inline shrink-0" />
      Sub-workflow
    </Badge>
  );
}

function FlowCard({
  flow,
  entry,
  recent,
  pinned,
  onTogglePin,
  onDuplicate,
  duplicating,
  onExport,
  exporting,
  onOrganize,
  onRename,
  onRemove,
  removing,
  nest,
  parents,
}: {
  flow: StudioFlowSummary;
  /** The 7-day rollup: the run count and its sparkline. */
  entry: FlowRollupEntry | undefined;
  /** The 30-day rollup: the last run the footer states. */
  recent?: FlowRollupEntry | undefined;
  /** Absent while a search flattens the tree. */
  nest?: NestState;
  /** The parents this flow is run by, when it is showing at the top level
   *  because search flattened the list. */
  parents?: readonly StudioFlowSummary[];
  pinned: boolean;
  onTogglePin: () => void;
  onDuplicate: () => void;
  duplicating: boolean;
  onExport: () => void;
  exporting: boolean;
  onOrganize: () => void;
  onRename: () => void;
  onRemove: () => void;
  removing: boolean;
}) {
  const navigate = useNavigate();
  const status = flowStatus(flow);
  const runs = entry?.runs ?? 0;
  const failed = entry?.failed_runs ?? 0;
  /* Round 3: a sparkline needs a shape to show. One bar on one day floated
     mid-card like a rendering glitch; under three active days the footer
     states the count and outcome instead. */
  const activeDays = (entry?.runs_by_day ?? []).filter((v) => v > 0).length;
  const attention = status.tone === 'warn' || status.tone === 'danger';

  return (
    <EntityCard
      to={`/flows/${flow.id}/edit`}
      /* Sized to its content (round 3): with the tile and the status badge
         gone, a quiet card is a title and a footer, and the 128px floor left
         a hole between them. Grid rows still stretch to their tallest card. */
      className="min-h-0"
      /* The hued monogram every list shares. Round 3 had dropped the
         kind glyph, which was the same on every card; the per-id hue is not.
         Its kind is the chip row's first badge. */
      leading={<IdentityTile id={flow.id} label={flow.name} size="sm" />}
      title={flow.name}
      /* Kind and version sit in the card's fixed top-right corner, not after
         the name. A version is news only once there is
         one: `v0` on every draft was a repeated mark. */
      badge={
        <>
          <FlowKindIcon kind={flow.flow_type} />
          <FlowVersion version={flow.published_version} />
        </>
      }
      // Omit the slot rather than fill it with "No
      // description yet" — `EntityCard` already renders nothing when
      // `description` is falsy.
      description={flow.description}
      chips={
        <>
          {/* The table's rule: a badge for Blocked / Pending gate only.
              Draft and Published are a quiet word in the footer. */}
          {attention && <Badge tone={status.tone}>{status.label}</Badge>}
          {flow.managed_by === 'code' && <Badge tone="neutral">Code-managed</Badge>}
          {parents && parents.length > 0 && <SubflowChip parents={parents} />}
          {nest?.orphan && <SubflowChip />}
          {flowChips(flow, entry).map((chip) => (
            <CountChip key={chip.label} count={chip.count} label={chip.label} tone={chip.tone} />
          ))}
        </>
      }
      metrics={
        nest && nest.children.length > 0 ? (
          <div className="flex flex-col gap-1">
            <SubflowToggle
              children={nest.children}
              expanded={nest.expanded}
              onToggle={nest.onToggle}
              flowName={flow.name}
            />
            {nest.expanded && (
              <div className="flex flex-col border-l border-line pl-2">
                {nest.children.map((child) => (
                  <SubflowChildRow
                    key={child.flow.id}
                    child={child}
                    onOpen={() => navigate(`/flows/${child.flow.id}/edit`)}
                  />
                ))}
              </div>
            )}
          </div>
        ) : undefined
      }
      footer={
        <>
          {/* Round 3: the card says *when*. Its kind is the icon by the title. */}
          <span className="flex min-w-0 items-center gap-1.5">
            {!attention && <span className="shrink-0">{status.label} ·</span>}
            <span className="truncate">
              {recent?.last_run_at ? (
                <>
                  Ran <Timestamp iso={recent.last_run_at} format="age" />
                </>
              ) : (
                <>
                  {/* Only the 30-day window is known, so not "Never run". */}
                  {recent ? 'No runs in 30d · ' : ''}updated{' '}
                  <Timestamp iso={flow.updated_at} format="age" />
                </>
              )}
            </span>
          </span>
          {runs > 0 && (
            <span className="flex shrink-0 items-center gap-2 tabular-nums">
              {activeDays >= 3 && (
                <span className="w-14">
                  <Sparkline
                    values={entry?.runs_by_day ?? []}
                    ariaLabel={`${runs} run${runs === 1 ? '' : 's'} over the last 7 days`}
                    formatValue={(v) => `${v} run${v === 1 ? '' : 's'}`}
                  />
                </span>
              )}
              <span>
                {nf.format(runs)} run{runs === 1 ? '' : 's'} · 7d
                {failed > 0 ? '' : ', all ok'}
              </span>
            </span>
          )}
        </>
      }
      pin={<FlowPinToggle flow={flow} pinned={pinned} onToggle={onTogglePin} />}
      actions={
        <FlowActionsMenu
          flow={flow}
          pinned={pinned}
          onOpen={() => navigate(`/flows/${flow.id}/edit`)}
          onTogglePin={onTogglePin}
          onDuplicate={onDuplicate}
          duplicating={duplicating}
          onExport={onExport}
          exporting={exporting}
          onOrganize={onOrganize}
          onRename={onRename}
          onRemove={onRemove}
          removing={removing}
        />
      }
    />
  );
}

/** Last run, runs in 30 days and success rate, from the 30-day rollup.
 * Unknown reads `—`, never a fabricated 0;
 *  a flow with no runs has no success rate to state. */
/** Below this many runs a success rate is an anecdote, not a rate:
 *  one failed run is "0%". The cell is always a percentage so
 *  the column reads one way; under this sample it stays muted and never turns
 *  amber, and its title says why. (It was a "1/4" count, which read as a
 *  second format in the same column.) */
const SUCCESS_MIN_SAMPLE = 5;

function FlowRollupCells({ entry, now }: { entry: FlowRollupEntry | undefined; now: number }) {
  const runs = entry?.runs ?? 0;
  const succeeded = entry ? entry.runs - entry.failed_runs : 0;
  const rated = runs >= SUCCESS_MIN_SAMPLE;
  const success = runs > 0 ? Math.round((succeeded / runs) * 100) : null;
  return (
    <>
      <TdDate iso={entry?.last_run_at} now={now} />
      <Td fit numeric className="whitespace-nowrap text-ink-2">
        {entry ? nf.format(entry.runs) : '—'}
      </Td>
      <Td fit
        numeric
        className={cn(
          'whitespace-nowrap',
          !rated ? 'text-ink-3' : success != null && success < 90 ? 'text-warn-ink' : 'text-ink-2',
        )}
        title={
          runs > 0
            ? `${nf.format(succeeded)} of ${nf.format(runs)} runs succeeded${rated ? '' : ' — too few for a reliable rate'}`
            : undefined
        }
      >
        {success == null ? '—' : `${success}%`}
      </Td>
    </>
  );
}

function FlowsTable({
  flows,
  pinned,
  onTogglePin,
  onDuplicate,
  duplicatingId,
  onExport,
  exportingId,
  onOrganize,
  onRename,
  onRemove,
  removingId,
  nestOf,
  parentsOf,
  rollupOf,
  sort,
  onSort,
}: {
  flows: StudioFlowSummary[];
  sort: SortState<SortKey>;
  onSort: (key: SortKey) => void;
  pinned: Set<string>;
  /** The 30-day rollup for a flow; `undefined` while it loads or if it failed. */
  rollupOf: (flowId: string) => FlowRollupEntry | undefined;
  /** Per-parent nesting state, or `undefined` per row when nesting is off. */
  nestOf?: (flow: StudioFlowSummary) => NestState | undefined;
  /** The parents of a child surfaced at the top level by a search. */
  parentsOf?: (flow: StudioFlowSummary) => readonly StudioFlowSummary[] | undefined;
  onTogglePin: (id: string) => void;
  onDuplicate: (flow: StudioFlowSummary) => void;
  duplicatingId: string | undefined;
  onExport: (flow: StudioFlowSummary) => void;
  exportingId: string | undefined;
  onOrganize: (flow: StudioFlowSummary) => void;
  onRename: (flow: StudioFlowSummary) => void;
  onRemove: (id: string) => void;
  removingId: string | undefined;
}) {
  const navigate = useNavigate();
  const now = useNow();
  return (
    <TableFrame className="mt-4">
      <Table>
        <thead>
          <Tr>
            {/* The columns an operator scans by.
                Description wrapped every row, and Type is now the name's
                tile. Trigger, owner and the last run's outcome are not
                in the list or rollup payloads yet. */}
            <SortableTh label="Name" sortKey="name" sort={sort} onSort={onSort} />
            <SortableTh fit label="Last run" sortKey="last_run" sort={sort} onSort={onSort} />
            <SortableTh fit numeric label="Runs · 30d" sortKey="runs" sort={sort} onSort={onSort} />
            <SortableTh fit numeric label="Success" sortKey="success" sort={sort} onSort={onSort} />
            <SortableTh fit label="Created" sortKey="created" sort={sort} onSort={onSort} />
            <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={onSort} />
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {flows.map((flow) => {
            const nest = nestOf?.(flow);
            const parents = parentsOf?.(flow);
            const children = nest && nest.expanded ? nest.children : [];
            return (
              <Fragment key={flow.id}>
              <Tr interactive 
                onClick={() => navigate(`/flows/${flow.id}/edit`)}
              >
                <Td className="font-medium text-ink">
                  <div className="flex items-center gap-2.5">
                    <IdentityTile id={flow.id} label={flow.name} size="sm" />
                    <span className="mr-3 truncate">{flow.name}</span>
                    <FlowKindIcon kind={flow.flow_type} />
                    <FlowStatusIcon flow={flow} />
                    <FlowVersion version={flow.published_version} />
                    {nest && nest.children.length > 0 && (
                      <RowExpander
                        expanded={nest.expanded}
                        label={`${nest.expanded ? 'Hide' : 'Show'} the ${nestToggleCopy(nest.children)} ${flow.name} runs`}
                        onToggle={nest.onToggle}
                      />
                    )}
                    {parents && parents.length > 0 && <SubflowChip parents={parents} />}
                    {nest?.orphan && <SubflowChip />}
                    {pinned.has(flow.id) && (
                      <>
                        <Pin size={13} aria-hidden fill="currentColor" className="shrink-0 text-brand" />
                        <span className="sr-only">Pinned</span>
                      </>
                    )}
                  </div>
                </Td>
                <FlowRollupCells entry={rollupOf(flow.id)} now={now} />
                <TdDate iso={flow.created_at} now={now} />
                <TdDate iso={flow.updated_at} now={now} />
                <Td fit numeric onClick={(event) => event.stopPropagation()}>
                  <FlowActionsMenu
                    flow={flow}
                    pinned={pinned.has(flow.id)}
                    onOpen={() => navigate(`/flows/${flow.id}/edit`)}
                    onTogglePin={() => onTogglePin(flow.id)}
                    onDuplicate={() => onDuplicate(flow)}
                    duplicating={duplicatingId === flow.id}
                    onExport={() => onExport(flow)}
                    exporting={exportingId === flow.id}
                    onOrganize={() => onOrganize(flow)}
                    onRename={() => onRename(flow)}
                    onRemove={() => onRemove(flow.id)}
                    removing={removingId === flow.id}
                    triggerClassName="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                  />
                </Td>
              </Tr>
              {/* Children are their own rows rather than one colSpan drawer, so
                  every column still lines up and a child reads as a row of the
                  same table — indented, and marked with ⤷ so the indent is not
                  the only cue. */}
              {children.map((child) => {
                return (
                  <Tr
                    key={`${flow.id}:${child.flow.id}`}
                    interactive
                    onClick={() => navigate(`/flows/${child.flow.id}/edit`)}
                  >
                    <Td className="font-medium text-ink">
                      <div className="flex items-center gap-2.5 pl-4">
                        <CornerDownRight
                          size={13}
                          aria-hidden
                          className="shrink-0 text-ink-3"
                        />
                        <IdentityTile id={child.flow.id} label={child.flow.name} size="sm" />
                        <span className="mr-3 truncate">{child.flow.name}</span>
                        <FlowKindIcon kind={child.flow.flow_type} />
                        <FlowStatusIcon flow={child.flow} />
                        <FlowVersion version={child.flow.published_version} />
                        {child.parentCount > 1 && (
                          <Badge tone="neutral">Shared · {child.parentCount} parents</Badge>
                        )}
                      </div>
                    </Td>
                    <FlowRollupCells entry={rollupOf(child.flow.id)} now={now} />
                    <TdDate iso={child.flow.created_at} now={now} />
                    <TdDate iso={child.flow.updated_at} now={now} />
                    <Td fit numeric onClick={(event) => event.stopPropagation()}>
                      <FlowActionsMenu
                        flow={child.flow}
                        pinned={pinned.has(child.flow.id)}
                        onOpen={() => navigate(`/flows/${child.flow.id}/edit`)}
                        onTogglePin={() => onTogglePin(child.flow.id)}
                        onDuplicate={() => onDuplicate(child.flow)}
                        duplicating={duplicatingId === child.flow.id}
                        onExport={() => onExport(child.flow)}
                        exporting={exportingId === child.flow.id}
                        onOrganize={() => onOrganize(child.flow)}
                        onRename={() => onRename(child.flow)}
                        onRemove={() => onRemove(child.flow.id)}
                        removing={removingId === child.flow.id}
                        triggerClassName="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                      />
                    </Td>
                  </Tr>
                );
              })}
              </Fragment>
            );
          })}
        </tbody>
      </Table>
    </TableFrame>
  );
}

export function FlowsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [dialogOpen, setDialogOpen] = useState(false);
  const [kind, setKind] = useState<WorkflowKind>('pipeline');
  const [organizing, setOrganizing] = useState<StudioFlowSummary | null>(null);
  const [renaming, setRenaming] = useState<StudioFlowSummary | null>(null);
  const [managingProjects, setManagingProjects] = useState(false);
  const canOrganize = useCan('organize:workspace');

  // Filtering moved client-side (listing conformance): one unfiltered
  // workspace catalog, filtered/sorted/searched in the browser. `list_flows`
  // keeps its `folder_id`/`tag_id` server params for other callers, but this
  // page no longer passes them, so the query key drops the filter object.
  //
  // The catalog arrives in keyset pages. The page renders on the first
  // one and keeps fetching until `next_cursor` runs out, so a large workspace
  // shows its newest-edited flows at once instead of after the whole list.
  // Under `['flows']`, so every `invalidateQueries(['flows'])` refetches it.
  const flows = useInfiniteQuery({
    queryKey: ['flows', 'catalog'],
    queryFn: ({ pageParam }) => listFlows({ limit: FLOW_PAGE_SIZE, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = flows;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const rollup7 = useQuery({ queryKey: ['flows-rollup', 7], queryFn: () => getFlowsRollup(7), retry: 1 });
  // Only the "Not run in 30 days" tab needs this — its definition is pinned
  // to a 30-day window independent of the page's 7-day headline figures.
  const rollup30 = useQuery({ queryKey: ['flows-rollup', 30], queryFn: () => getFlowsRollup(30), retry: 1 });
  const folders = useQuery({ queryKey: ['folders'], queryFn: listFolders });
  const projects = useQuery({ queryKey: ['projects'], queryFn: listProjects });
  const tags = useQuery({ queryKey: ['tags'], queryFn: listTags });
  const manifestsQuery = useQuery({
    queryKey: ['node-types'],
    queryFn: () => api<{ items: NodeManifest[] }>('/api/node-types'),
    staleTime: 5 * 60_000,
  });

  // Search, sort, filters, tab and page live in the URL (`useListState`), so a
  // filtered list survives a reload and can be linked. View and pins don't.
  const list = useListState('flows', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const {
    project: projectFilter,
    folder: folderFilter,
    tag: tagFilter,
  } = list.filters;
  const typeFilter = list.filters.type as TypeFilter;
  const statusFilter = list.filters.status as StatusFilter;
  const tab = list.filters.tab as TabKey;
  const [view, setView] = useListView('flows', 'table');
  const { pinned, toggle: togglePin, prune: prunePinned } = usePinned('flows');

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['flows'] });

  const create = useMutation({
    mutationFn: ({
      kind: workflowKind,
      name,
      isDefault,
      folderId,
    }: {
      kind: WorkflowKind;
      name: string;
      isDefault: boolean;
      folderId: string | null;
    }) => {
      const manifests = new Map(
        (manifestsQuery.data?.items ?? []).map((manifest) => [manifest.name, manifest]),
      );
      return createStarterFlow({ kind: workflowKind, name, isDefault, manifests, folderId });
    },
    onSuccess: (flow) => {
      setDialogOpen(false);
      invalidate();
      void navigate(`/flows/${flow.id}/edit`);
    },
  });

  // Export opens the version/evaluations dialog;
  // Import workflow re-deploys a package, updating the workflow an earlier
  // import created rather than adding a copy beside it.
  const [exportTarget, setExportTarget] = useState<StudioFlowSummary | null>(null);
  const [importPicking, setImportPicking] = useState(false);
  const [importSource, setImportSource] = useState<TemplateSource | null>(null);

  const duplicate = useMutation({
    mutationFn: (flow: StudioFlowSummary) => duplicateFlow(flow.id),
    onSuccess: (copy) => {
      invalidate();
      void navigate(`/flows/${copy.id}/edit`);
    },
  });

  const remove = useMutation({
    mutationFn: (id: string) => deleteFlow(id),
    onSuccess: invalidate,
  });

  const openDialog = () => {
    setKind('pipeline');
    setDialogOpen(true);
  };

  /* `?new=1` opens the dialog on arrival: global search's "New workflow"
     action lands here. The param is dropped so a refresh does not reopen it. */
  const [searchParams, setSearchParams] = useSearchParams();
  useEffect(() => {
    if (searchParams.get('new') !== '1') return;
    setKind('pipeline');
    setDialogOpen(true);
    const next = new URLSearchParams(searchParams);
    next.delete('new');
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  // Create stays a modal — the header action always reads "New workflow"
  // with a `Plus` icon (no `Plus`/`X` toggle, since nothing inline opens).
  const allFlows = useMemo(
    () => flows.data?.pages.flatMap((page) => page.items) ?? [],
    [flows.data],
  );

  /* Which parents are open. Per-visit `useState` rather than localStorage: the
     tree is small, the chevron is always visible, and a remembered open state
     that no longer matches the roster is more confusing than a closed one. */
  const [expandedParents, setExpandedParents] = useState<ReadonlySet<string>>(new Set());
  const toggleParent = useCallback((id: string) => {
    setExpandedParents((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }, []);

  const hierarchy = useMemo(() => buildFlowHierarchy(allFlows), [allFlows]);

  // A pin surviving the flow it points to is harmless (it just never
  // matches), but worth sweeping once the real roster is known.
  useEffect(() => {
    if (flows.data && !hasNextPage) prunePinned(allFlows.map((flow) => flow.id));
  }, [flows.data, hasNextPage, allFlows, prunePinned]);

  const rollup7ById = useMemo(
    () => new Map((rollup7.data?.items ?? []).map((entry) => [entry.flow_id, entry])),
    [rollup7.data],
  );
  const rollup30ById = useMemo(
    () => new Map((rollup30.data?.items ?? []).map((entry) => [entry.flow_id, entry])),
    [rollup30.data],
  );

  const matchesTab = useMemo(
    () =>
      (flow: StudioFlowSummary, key: TabKey): boolean => {
        switch (key) {
          case 'all':
            return true;
          case 'recent':
            return rollup7ById.get(flow.id)?.last_run_at != null;
          case 'updated':
            return Date.now() - new Date(flow.updated_at).getTime() <= SEVEN_DAYS_MS;
          case 'stale': {
            const entry = rollup30ById.get(flow.id);
            return entry != null && entry.last_run_at == null;
          }
        }
      },
    [rollup7ById, rollup30ById],
  );

  /* One accessor per sort key, reading the same figure the column shows.
     Never-run flows have no last run and no success rate: `compare` puts those
     last in both directions. */
  const compareFlows = useMemo(() => {
    const accessor = (flow: StudioFlowSummary): SortValue => {
      const recent = rollup30ById.get(flow.id);
      switch (sort.key) {
        case 'name':
          return flow.name;
        case 'last_run':
          return timeValue(recent?.last_run_at);
        case 'runs':
          return recent?.runs ?? null;
        case 'success':
          return recent && recent.runs > 0 ? (recent.runs - recent.failed_runs) / recent.runs : null;
        case 'created':
          return timeValue(flow.created_at);
        case 'updated':
          return timeValue(flow.updated_at);
        case 'spend':
          return rollup7ById.get(flow.id)?.spend_usd ?? null;
      }
    };
    return byKey(accessor, sort.direction, byNameThenId);
  }, [sort, rollup7ById, rollup30ById]);

  /** The filter-empty state's "Clear filters" action. Leaves sort alone: an
   *  ordering choice never causes an empty result. */
  const clearFilters = list.clearFilters;

  const needle = search.trim().toLowerCase();

  const allFolders = useMemo(() => folders.data?.items ?? [], [folders.data]);
  const allProjects = useMemo(() => projects.data?.items ?? [], [projects.data]);
  const projectByFolder = useMemo(() => folderProjects(allFolders), [allFolders]);
  /* Under a Project filter the Folder chip offers that project's folders only,
     so the two can never combine into an empty list. */
  const folderOptions = useMemo(
    () => foldersInProject(allFolders, projectFilter),
    [allFolders, projectFilter],
  );

  /* A search flattens the tree. A child hidden under a collapsed parent is
     still a flow somebody is looking for, and making them guess which parent
     owns it — or open every one — is worse than losing the nesting for as long
     as the search box has something in it. Matched children say which parent
     they belong to instead, via the "in ‹parent›" chip. */
  const nesting = needle === '';
  const rootFlows = nesting ? hierarchy.topLevel : allFlows;

  /** Every narrowing but the tab: the search and the filter chips. */
  const matchesFilters = useCallback(
    (flow: StudioFlowSummary) =>
      matchesSearch(flow, needle) &&
      matchesProject(flow, projectFilter, projectByFolder) &&
      (folderFilter === '' || flow.folder_id === folderFilter) &&
      (tagFilter === '' || flow.tags.some((tag) => tag.id === tagFilter)) &&
      (typeFilter === '' || flow.flow_type === typeFilter) &&
      (statusFilter === '' || flowStatusKey(flow) === statusFilter),
    [needle, projectFilter, projectByFolder, folderFilter, tagFilter, typeFilter, statusFilter],
  );

  /* Counted over the rows the page actually shows, not every flow: while
     nesting is on a child is not a row, and a tab reading "All 12" above eight
     visible cards is the arithmetic nobody can reproduce. That includes the
     search and the filter chips: "All 341" above "No workflows match" was the
     same arithmetic (round 3). */
  const tabCounts = useMemo(() => {
    const shown = rootFlows.filter(matchesFilters);
    return {
      all: shown.length,
      recent: shown.filter((f) => matchesTab(f, 'recent')).length,
      updated: shown.filter((f) => matchesTab(f, 'updated')).length,
      stale: shown.filter((f) => matchesTab(f, 'stale')).length,
    };
  }, [rootFlows, matchesFilters, matchesTab]);

  const {
    visible: visibleFlows,
    pageRows,
    page: currentPage,
    pageCount,
    total,
  } = useListPipeline(rootFlows, {
    id: (flow) => flow.id,
    match: useCallback(
      (flow: StudioFlowSummary) => matchesFilters(flow) && matchesTab(flow, tab),
      [matchesFilters, tab, matchesTab],
    ),
    compare: compareFlows,
    pinned,
    page,
    pageSize: PAGE_SIZE,
  });

  const nestOf = useCallback(
    (flow: StudioFlowSummary): NestState | undefined =>
      nesting
        ? {
            // Children follow the list's sort, within their parent.
            children: [...(hierarchy.childrenOf.get(flow.id) ?? [])].sort((a, b) =>
              compareFlows(a.flow, b.flow),
            ),
            expanded: expandedParents.has(flow.id),
            onToggle: () => toggleParent(flow.id),
            orphan: hierarchy.orphanIds.has(flow.id),
          }
        : undefined,
    [nesting, hierarchy, expandedParents, toggleParent, compareFlows],
  );

  /** Only while a search has flattened the tree: a child showing at the top
   *  level needs to say whose it is. */
  const parentsOf = useCallback(
    (flow: StudioFlowSummary): readonly StudioFlowSummary[] | undefined =>
      nesting ? undefined : hierarchy.parentsOf.get(flow.id),
    [nesting, hierarchy],
  );

  // The tab is a view of the list, not a filter chip: it doesn't light Clear.
  const activeFilters = list.activeFilterCount - (tab !== 'all' ? 1 : 0);

  const totals = rollup7.data?.totals;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Workflows"
        lede="Wire your agents together into one repeatable run."
        docs="user-guide/workflows"
        actions={
          <>
            {/* One named secondary, then ⋯, then the primary. Three
                bordered buttons wrapped unevenly at 390px (two, then the
                primary alone). Projects is a setup action, not a daily one,
                so it lives in ⋯; below `sm` Import joins it, and the primary
                always stays on the row. */}
            <Button
              variant="secondary"
              className="max-sm:hidden"
              onClick={() => setImportPicking(true)}
              icon={<Upload className="h-4 w-4" aria-hidden />}
            >
              Import workflow
            </Button>
            <Menu>
              <Tooltip content="More workflow actions">
                <MenuTrigger asChild>
                  <Button
                    variant="icon"
                    aria-label="More workflow actions"
                    icon={<MoreHorizontal size={15} aria-hidden />}
                    className={cn(!canOrganize && 'sm:hidden')}
                  />
                </MenuTrigger>
              </Tooltip>
              <MenuContent align="end">
                <MenuItem
                  className="sm:hidden"
                  icon={<Upload className="h-4 w-4" aria-hidden />}
                  onSelect={() => setImportPicking(true)}
                >
                  Import workflow
                </MenuItem>
                {canOrganize && (
                  <MenuItem
                    icon={<Layers className="h-4 w-4" aria-hidden />}
                    onSelect={() => setManagingProjects(true)}
                  >
                    Manage projects…
                  </MenuItem>
                )}
              </MenuContent>
            </Menu>
            <Button
              onClick={openDialog}
              disabled={create.isPending || !manifestsQuery.data}
              icon={<Plus className="h-4 w-4" aria-hidden />}
            >
              New workflow
            </Button>
          </>
        }
      />

      {flows.isLoading && (
        <>
          <FlowsStatStrip totals={undefined} rollupFailed={false} />
          <CardGrid className="mt-6">
            {Array.from({ length: LOADING_CARD_COUNT }).map((_, index) => (
              <EntityCardSkeleton key={index} />
            ))}
          </CardGrid>
        </>
      )}
      {flows.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your workflows — refresh to try again.
        </p>
      )}

      {flows.data && allFlows.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No workflows yet."
          detail="A workflow is a pipeline or crew you build on the canvas, test, then publish."
          action={
            <div className="mt-4 flex flex-col items-center gap-2">
              <Button
                variant="secondary"
                onClick={openDialog}
                disabled={create.isPending || !manifestsQuery.data}
              >
                Create your first workflow
              </Button>
              <Link to="/templates" className="text-xs text-ink-3 underline hover:text-ink-2">
                Or browse workflow templates
              </Link>
            </div>
          }
        />
      )}

      {flows.data && allFlows.length > 0 && (
        <>
          <FlowsStatStrip
            totals={totals}
            topLevel={flows.data && !hasNextPage ? hierarchy.topLevel.length : undefined}
            rollupFailed={rollup7.isError}
            onRetry={() => void rollup7.refetch()}
            retrying={rollup7.isFetching}
          />

          <ListToolbar
            className="mt-6"
            search={{
              value: search,
              onChange: setSearch,
              placeholder: 'Search workflows…',
              label: 'Search workflows',
            }}
            trailing={
              <>
                <ViewToggle
                  value={view}
                  onChange={setView}
                  options={CARD_TABLE_VIEW_OPTIONS}
                  withLabels
                  aria-label="Workflows view"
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
            <FilterBar
              onClear={activeFilters > 0 ? clearFilters : undefined}
              more={[
                {
                  id: 'tag',
                  label: 'Tag',
                  active: tagFilter !== '',
                  onRemove: () => setFilter('tag', ''),
                  chip: (
                    <FilterChip
                      label="Tag"
                      options={[
                        { value: '', label: 'Any tag' },
                        ...(tags.data?.items ?? []).map((tag) => ({ value: tag.id, label: tag.name })),
                      ]}
                      selected={tagFilter || undefined}
                      onSelect={(value) => setFilter('tag', value)}
                    />
                  ),
                },
                {
                  id: 'type',
                  label: 'Type',
                  active: typeFilter !== '',
                  onRemove: () => setFilter('type', ''),
                  chip: (
                    <FilterChip
                      label="Type"
                      options={TYPE_OPTIONS}
                      selected={typeFilter || undefined}
                      onSelect={(value) => setFilter('type', value)}
                    />
                  ),
                },
                {
                  id: 'status',
                  label: 'Status',
                  active: statusFilter !== '',
                  onRemove: () => setFilter('status', ''),
                  chip: (
                    <FilterChip
                      label="Status"
                      options={STATUS_OPTIONS}
                      selected={statusFilter || undefined}
                      onSelect={(value) => setFilter('status', value)}
                    />
                  ),
                },
              ]}
            >
              {(allProjects.length > 0 || projectFilter !== '') && (
                <FilterChip
                  label="Project"
                  options={[
                    { value: '', label: 'Any project' },
                    ...allProjects.map((project) => ({ value: project.id, label: project.name })),
                    { value: NO_PROJECT, label: 'No project' },
                  ]}
                  selected={projectFilter || undefined}
                  onSelect={(value) =>
                    list.setFilters({
                      project: value,
                      // A folder outside the new project would empty the list.
                      ...(folderFilter && !foldersInProject(allFolders, value).some((f) => f.id === folderFilter)
                        ? { folder: '' }
                        : {}),
                    })
                  }
                />
              )}
              <FilterChip
                label="Folder"
                options={[
                  { value: '', label: 'Any folder' },
                  ...folderOptions.map((folder) => ({
                    value: folder.id,
                    label: folder.name,
                  })),
                ]}
                selected={folderFilter || undefined}
                onSelect={(value) => setFilter('folder', value)}
              />
            </FilterBar>
          </ListToolbar>

          <Tabs
            className="mt-3"
            value={tab}
            onValueChange={(value) => setFilter('tab', value)}
          >
            <TabsList aria-label="Workflow activity" variant="underline">
              {TABS.map((entry) => (
                <TabsTrigger key={entry.key} value={entry.key}>
                  {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>

          {visibleFlows.length === 0 ? (
            <EmptyState
              className="mt-6"
              variant="results"
              title={needle ? `No workflows match “${search.trim()}”.` : 'No workflows match these filters.'}
              detail="Try a different search, tab, or filter."
              action={
                <Button className="mt-4" variant="secondary" onClick={clearFilters}>
                  Clear filters
                </Button>
              }
            />
          ) : view === 'cards' ? (
            <CardGrid className="mt-4">
              {pageRows.map((flow) => (
                <FlowCard
                  key={flow.id}
                  flow={flow}
                  entry={rollup7ById.get(flow.id)}
                  recent={rollup30ById.get(flow.id)}
                  pinned={pinned.has(flow.id)}
                  onTogglePin={() => togglePin(flow.id)}
                  onDuplicate={() => duplicate.mutate(flow)}
                  duplicating={duplicate.isPending && duplicate.variables?.id === flow.id}
                  onExport={() => setExportTarget(flow)}
                  exporting={false}
                  onOrganize={() => setOrganizing(flow)}
                  onRename={() => setRenaming(flow)}
                  onRemove={() => remove.mutate(flow.id)}
                  removing={remove.isPending && remove.variables === flow.id}
                  nest={nestOf(flow)}
                  parents={parentsOf(flow)}
                />
              ))}
            </CardGrid>
          ) : (
            <FlowsTable
              flows={pageRows}
              pinned={pinned}
              rollupOf={(id) => rollup30ById.get(id)}
              onTogglePin={togglePin}
              onDuplicate={(flow) => duplicate.mutate(flow)}
              duplicatingId={duplicate.isPending ? duplicate.variables?.id : undefined}
              onExport={setExportTarget}
              exportingId={undefined}
              onOrganize={setOrganizing}
              onRename={setRenaming}
              onRemove={(id) => remove.mutate(id)}
              removingId={remove.isPending ? remove.variables : undefined}
              nestOf={nestOf}
              parentsOf={parentsOf}
              sort={sort}
              onSort={list.toggleSort}
            />
          )}

          {visibleFlows.length > 0 && (
            <Pagination
              className="mt-6"
              page={currentPage}
              pageCount={pageCount}
              onPageChange={setPage}
              total={total}
              pageSize={PAGE_SIZE}
            />
          )}
          {hasNextPage && (
            <p className="mt-3 text-xs text-ink-3" role="status">
              Loading more workflows… ({allFlows.length} so far)
            </p>
          )}
        </>
      )}

      {organizing && (
        <OrganizeDialog
          flow={organizing}
          folders={folders.data?.items ?? []}
          tags={tags.data?.items ?? []}
          onClose={() => setOrganizing(null)}
        />
      )}

      {renaming && <RenameFlowDialog flow={renaming} onClose={() => setRenaming(null)} />}

      {managingProjects && (
        <ProjectsDialog
          projects={allProjects}
          folders={allFolders}
          flows={allFlows}
          onClose={() => setManagingProjects(false)}
        />
      )}

      {exportTarget && (
        <ExportWorkflowDialog
          flowId={exportTarget.id}
          flowName={exportTarget.name}
          onClose={() => setExportTarget(null)}
        />
      )}

      {importPicking && (
        <ImportSourceDialog
          title="Import a workflow"
          description="From a file exported in another workspace. If it was imported here before, you can update that workflow instead of adding a copy."
          onClose={() => setImportPicking(false)}
          onPick={(picked) => {
            setImportPicking(false);
            setImportSource(picked);
          }}
        />
      )}
      {importSource && (
        <ImportWizard
          source={importSource}
          mode="promote"
          onClose={() => {
            setImportSource(null);
            invalidate();
          }}
          onViewPackage={() => {
            setImportSource(null);
            void navigate('/templates');
          }}
        />
      )}

      {dialogOpen && (
        <NewWorkflowDialog
          kind={kind}
          onKindChange={setKind}
          folders={allFolders}
          projects={allProjects}
          onCreate={(name, isDefault, folderId) =>
            create.mutate({ kind, name, isDefault, folderId })
          }
          onClose={() => setDialogOpen(false)}
          onBrowseTemplates={() => {
            setDialogOpen(false);
            void navigate('/templates');
          }}
          creating={create.isPending}
          error={
            create.isError
              ? create.error instanceof Error
                ? create.error.message
                : 'Could not create this workflow.'
              : null
          }
        />
      )}
    </div>
  );
}
