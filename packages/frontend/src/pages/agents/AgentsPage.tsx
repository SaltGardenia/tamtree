/**
 * /agents — reusable agents (P-AGENTS). Each agent is a job description
 * (instructions), a model, and the tools/knowledge/skills it may use; build one
 * once and reference it from any crew. This page only lists them — creating
 * one is `/agents/new`, which renders the same `AgentConfigSections` form the
 * detail page does. The header primary used to toggle a two-field box here,
 * which meant the fields you were offered were never the fields you needed.
 *
 * Rebuilt onto the shared listing primitives (nothing here
 * is hand-rolled). Two rollup fetches, not one: `rollup7` (`days=7`) backs the
 * stat strip and every card's run count/spend/sparkline/"in N workflows" chip;
 * `rollup30` backs only the "Not used in 30 days" tab, whose definition is
 * pinned to a 30-day window independent of the page's 7-day figures. Neither
 * is O(agents) — both are the one batched `/api/agents/rollup` call.
 *
 * Table view shares the exact same `visibleAgents` array the card
 * view renders — one `useMemo`, two renderers, so the two views can never
 * disagree about which agents match the current filters. The Cards/Table
 * choice persists to `localStorage` (`tamtree.agents.view`), guarded the same
 * way `lib/ui/theme.ts` guards its own read — a corrupt or absent value falls
 * back to Cards rather than throwing.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink, MoreVertical, Pin, PinOff, Plus, Trash2 } from 'lucide-react';
import { useCallback, useEffect, useMemo } from 'react';
import { Link, useNavigate } from 'react-router';

import { AgentInitialTile } from '../../components/agents/AgentInitialTile';
import { Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, CountChip, EmptyState, EntityCard, EntityCardSkeleton, FilterBar, FilterChip, Identifier, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, ModelChip, PageHeader, Pagination, Skeleton, SortableTh, SortChip, Sparkline, StatStrip, StatTile, TabCount, Table, TableFrame, Tabs, TabsList, TabsTrigger, Tooltip, Td, TdTitle, Th, Timestamp, Tr, ViewToggle, useToast, TdDate } from '../../components/ui';
import { byKey, byNameThenId, timeValue, type SortDirection, type SortState, type SortValue } from '../../lib/ui/compare';
import { useListPipeline } from '../../lib/ui/list-pipeline';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import { useListView } from '../../lib/ui/list-view';
import { agentAttentionTone, agentCapabilityChips } from '../../lib/agents/agent-card';
import { getAgentsRollup, type AgentRollupEntry, type AgentRollupTotals } from '../../lib/agents/agent-rollup';
import { countOrDash } from '../../lib/ui/format';
import { type Agent, deleteAgent, listAgents } from '../../lib/api/agents';
import { listModelProfiles, type ModelProfile } from '../../lib/api/models';
import { usePinned } from '../../lib/ui/pinned';
import { spendVolumeDelta, volumeDelta } from '../../lib/ui/stat-delta';
import { cn } from '../../lib/ui/utils';

const nf = new Intl.NumberFormat('en-US');
const money = (value: string | number) => `$${Number(value).toFixed(2)}`;
const formatRunTime = (ms: number | null): string => (ms == null ? '—' : `${(ms / 1000).toFixed(1)}s`);

type TabKey = 'all' | 'recent' | 'updated' | 'stale';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'recent', label: 'Recently used' },
  { key: 'updated', label: 'Recently updated' },
  { key: 'stale', label: 'Not used in 30 days' },
];

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

type CapabilityFilter = 'all' | 'tools' | 'skills' | 'knowledge' | 'persona' | 'review';

const CAPABILITY_OPTIONS: { value: CapabilityFilter; label: string }[] = [
  { value: 'all', label: 'Any capability' },
  { value: 'tools', label: 'Has tools' },
  { value: 'skills', label: 'Has skills' },
  { value: 'knowledge', label: 'Has knowledge' },
  { value: 'persona', label: 'Has persona' },
  { value: 'review', label: 'Needs review' },
];

function matchesCapability(agent: Agent, capability: CapabilityFilter): boolean {
  switch (capability) {
    case 'all':
      return true;
    case 'tools':
      return agent.tool_ids.length > 0;
    case 'skills':
      return agent.skill_version_ids.length > 0;
    case 'knowledge':
      return agent.knowledge_base_ids.length > 0;
    case 'persona':
      return Boolean(agent.persona_name);
    case 'review':
      return agentAttentionTone(agent) === 'warn';
  }
}

/** "Used by: none" finds agents no workflow names — the ones ＋ New agent
 *  and the Composer leave behind when a draft moves on. Read from the
 *  rollup's active-graph `referenced_by_flows`, the count the card chip shows. */
type UsageFilter = 'all' | 'used' | 'unused';

const USAGE_OPTIONS: { value: UsageFilter; label: string }[] = [
  { value: 'all', label: 'Any usage' },
  { value: 'used', label: 'Used by a workflow' },
  { value: 'unused', label: 'Used by: none' },
];

function matchesUsage(referencedByFlows: number | undefined, usage: UsageFilter): boolean {
  if (usage === 'all') return true;
  // Until the rollup lands the count is unknown: hide nothing rather than guess.
  if (referencedByFlows === undefined) return true;
  return usage === 'unused' ? referencedByFlows === 0 : referencedByFlows > 0;
}

const ANY_MODEL = '';
const WORKSPACE_DEFAULT_MODEL = '__workspace_default__';

function matchesModel(agent: Agent, model: string): boolean {
  if (model === ANY_MODEL) return true;
  if (model === WORKSPACE_DEFAULT_MODEL) return !agent.model_profile_name;
  return agent.model_profile_name === model;
}

function matchesSearch(agent: Agent, needle: string): boolean {
  if (!needle) return true;
  const hay = `${agent.name} ${agent.description ?? ''}`.toLowerCase();
  return hay.includes(needle);
}

/** Sort keys are the table's columns, plus spend, which only the cards show.
 *  Run figures come from the 7-day rollup, the window the table shows. */
type SortKey = 'name' | 'model' | 'tools' | 'skills' | 'runs' | 'last_run' | 'updated' | 'spend';

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'updated', label: 'Updated', natural: 'desc' },
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'model', label: 'Model', natural: 'asc' },
  { value: 'tools', label: 'Tools', natural: 'desc' },
  { value: 'skills', label: 'Skills', natural: 'desc' },
  { value: 'runs', label: 'Runs · 7d', natural: 'desc' },
  { value: 'last_run', label: 'Last run', natural: 'desc' },
  { value: 'spend', label: 'Spend · 7d', natural: 'desc' },
];

const PAGE_SIZE = 24;

/** Everything about the list that a link should carry. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'model' | 'capability' | 'usage' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'updated', direction: 'desc' },
  },
  filters: {
    model: { default: ANY_MODEL },
    capability: { default: 'all', values: CAPABILITY_OPTIONS.map((o) => o.value) },
    usage: { default: 'all', values: USAGE_OPTIONS.map((o) => o.value) },
    tab: { default: 'all', values: TABS.map((t) => t.key) },
  },
};

/** The one action-menu surface for both the card and table views,
 *  so they can't drift. `triggerClassName` differs by context (the card
 *  trigger floats over card content and needs its own surface/shadow; the
 *  table trigger sits inside a cell that already has a row background). */
function AgentActionsMenu({
  agent,
  pinned,
  onOpen,
  onTogglePin,
  onRemove,
  removing,
  triggerClassName,
}: {
  agent: Agent;
  pinned: boolean;
  onOpen: () => void;
  onTogglePin: () => void;
  onRemove: () => void;
  removing: boolean;
  triggerClassName?: string;
}) {
  return (
    <Menu>
      <Tooltip content={`Actions for ${agent.name}`}>
        <MenuTrigger asChild>
          <button
            type="button"
            aria-label={`Actions for ${agent.name}`}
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
        <MenuSeparator />
        <MenuItem
          danger
          icon={<Trash2 className="h-4 w-4" aria-hidden />}
          disabled={removing}
          onSelect={() => {
            if (window.confirm(`Delete “${agent.name}”? This can’t be undone.`)) onRemove();
          }}
        >
          Remove
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}

/** The extra card-only affordance — visible on hover/focus like
 *  `AgentActionsMenu`, but stays visible once pinned so a pinned agent's
 *  status reads at a glance, not only on hover. The `Pin`/`Unpin` menu item
 *  above is the same action; this is a faster path for the common case. */
function PinToggle({
  agent,
  pinned,
  onToggle,
}: {
  agent: Agent;
  pinned: boolean;
  onToggle: () => void;
}) {
  return (
    <Tooltip content={pinned ? `Unpin ${agent.name}` : `Pin ${agent.name}`}>
      <button
        type="button"
        aria-pressed={pinned}
        aria-label={pinned ? `Unpin ${agent.name}` : `Pin ${agent.name}`}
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

function AgentCard({
  agent,
  entry,
  recent,
  pinned,
  onTogglePin,
  onRemove,
  removing,
}: {
  agent: Agent;
  entry: AgentRollupEntry | undefined;
  /** The 30-day rollup: the last run the footer states (as on Flows). */
  recent?: AgentRollupEntry | undefined;
  pinned: boolean;
  onTogglePin: () => void;
  onRemove: () => void;
  removing: boolean;
}) {
  const navigate = useNavigate();
  const tone = agentAttentionTone(agent);
  const runs = entry?.runs ?? 0;
  /* The Flows card's rules (the common card): a sparkline needs runs on 3+
     days, and the footer says *when*. */
  const activeDays = (entry?.runs_by_day ?? []).filter((v) => v > 0).length;
  /* "Workspace default" on most cards was a repeated mark; a model is named
     only when the agent picked one. */
  const model = agent.model_profile_name;

  return (
    <EntityCard
      to={`/agents/${agent.id}`}
      className="min-h-0"
      leading={<AgentInitialTile agent={agent} size="sm" />}
      title={agent.name}
      /* A version is news once there is a second one: `v1` on every card was
         a repeated mark. */
      badge={agent.version > 1 ? <Identifier>v{agent.version}</Identifier> : undefined}
      // Omit the slot rather than fill it with "No
      // description yet" — `EntityCard` already renders nothing when
      // `description` is falsy.
      description={agent.description}
      chips={
        <>
          {tone === 'warn' && <CountChip count="!" label="needs review" tone="warn" />}
          {agentCapabilityChips(agent, entry?.referenced_by_flows).map((chip) => (
            <CountChip key={chip.label} count={chip.count} label={chip.label} tone={chip.tone} />
          ))}
        </>
      }
      footer={
        <>
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="truncate" title={model ?? undefined}>
              {model ? `${model} · ` : ''}
              {recent?.last_run_at ? (
                <>
                  Ran <Timestamp iso={recent.last_run_at} format="age" />
                </>
              ) : (
                <>
                  {/* Only the 30-day window is known, so not "Never run". */}
                  {recent ? 'No runs in 30d · ' : ''}updated{' '}
                  <Timestamp iso={agent.updated_at} format="age" />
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
                {runs} run{runs === 1 ? '' : 's'} · 7d
              </span>
            </span>
          )}
        </>
      }
      pin={<PinToggle agent={agent} pinned={pinned} onToggle={onTogglePin} />}
      actions={
        <AgentActionsMenu
          agent={agent}
          pinned={pinned}
          onOpen={() => navigate(`/agents/${agent.id}`)}
          onTogglePin={onTogglePin}
          onRemove={onRemove}
          removing={removing}
        />
      }
    />
  );
}

/** The same table this page shipped before 6.7, plus a Description
 *  column, reading the identical `visibleAgents` array the card view does —
 *  the two views can never disagree about which agents match the filters. */
function AgentsTable({
  agents,
  rollupById,
  modelProfiles,
  pinned,
  onTogglePin,
  onRemove,
  removingId,
  sort,
  onSort,
}: {
  agents: Agent[];
  sort: SortState<SortKey>;
  onSort: (key: SortKey) => void;
  /** The 7-day rollup, for the Runs and Last run columns. Absent while it
   *  loads or if it failed — the cells read `—`, never a guessed 0. */
  rollupById: Map<string, AgentRollupEntry>;
  /** Looked up by `agent.model_profile_id` for the Model column's
   *  provider chip. */
  modelProfiles: ModelProfile[] | undefined;
  pinned: Set<string>;
  onTogglePin: (id: string) => void;
  onRemove: (id: string) => void;
  removingId: string | undefined;
}) {
  const navigate = useNavigate();
  return (
    <TableFrame className="mt-4">
      <Table>
        <thead>
          <Tr>
            <SortableTh label="Name" sortKey="name" sort={sort} onSort={onSort} />
            <SortableTh fit label="Model" sortKey="model" sort={sort} onSort={onSort} />
            <SortableTh fit numeric label="Tools" sortKey="tools" sort={sort} onSort={onSort} />
            <SortableTh fit numeric label="Skills" sortKey="skills" sort={sort} onSort={onSort} />
            <SortableTh fit numeric label="Runs · 7d" sortKey="runs" sort={sort} onSort={onSort} />
            <SortableTh fit label="Last run" sortKey="last_run" sort={sort} onSort={onSort} />
            <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={onSort} />
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {agents.map((agent) => (
            <Tr
              key={agent.id}
              interactive
              onClick={() => navigate(`/agents/${agent.id}`)}
            >
              <TdTitle
                tone={agentAttentionTone(agent) === 'warn' ? 'warn' : undefined}
                /* Medium, as on /flows: TdTitle's 560 read bold. */
                className="font-medium"
              >
                <div className="flex items-center gap-2.5">
                  <AgentInitialTile agent={agent} size="sm" />
                  {/* A cap, so `truncate` has a width to truncate at: an auto-layout
                      cell grows to its content, and one long crew-member name
                      ("Order Desk (crew, …) · Order Lookup") pushed Updated past
                      the frame at 1440 once Tools and Skills became columns. The
                      model chip below is capped for the same reason. */}
                  <span className="max-w-[18rem] truncate" title={agent.description || agent.name}>
                    {agent.name}
                  </span>
                  {/* Beside the name, as on /flows (not a
                      column). From v2 only, like the card: `v1` everywhere is
                      a repeated mark. */}
                  {agent.version > 1 && (
                    <Identifier className="shrink-0">v{agent.version}</Identifier>
                  )}
                  {pinned.has(agent.id) && (
                    <>
                      <Pin size={13} aria-hidden fill="currentColor" className="shrink-0 text-brand" />
                      <span className="sr-only">Pinned</span>
                    </>
                  )}
                </div>
              </TdTitle>
              <Td fit className="text-ink-2">
                <ModelChip
                  provider={modelProfiles?.find((p) => p.id === agent.model_profile_id)?.provider}
                  model={agent.model_profile_name}
                  className="max-w-[11rem]"
                />
              </Td>
              <Td fit numeric className="text-ink-2">{countOrDash(agent.tool_ids.length)}</Td>
              <Td fit numeric className="text-ink-2">{countOrDash(agent.skill_version_ids.length)}</Td>
              <Td fit numeric className="text-ink-2">
                {countOrDash(rollupById.get(agent.id)?.runs)}
              </Td>
              <TdDate iso={rollupById.get(agent.id)?.last_run_at} />
              <TdDate iso={agent.updated_at} />
              <Td fit numeric onClick={(event) => event.stopPropagation()}>
                <AgentActionsMenu
                  agent={agent}
                  pinned={pinned.has(agent.id)}
                  onOpen={() => navigate(`/agents/${agent.id}`)}
                  onTogglePin={() => onTogglePin(agent.id)}
                  onRemove={() => onRemove(agent.id)}
                  removing={removingId === agent.id}
                  triggerClassName="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                />
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableFrame>
  );
}

/** Shared by the loading state (totals always `undefined`, never
 *  errored) and the loaded state (totals may be pending or errored behind
 *  the agents list itself, since it's a second, independent fetch). A
 *  rollup failure degrades this strip to `—`, never a blank page and never a
 *  fabricated `0` — the agent list itself stays fully usable. */
function AgentsStatStrip({
  totals,
  rollupFailed,
  onRetry,
  retrying,
}: {
  totals: AgentRollupTotals | undefined;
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
      <StatTile
        label="Agents"
        value={totals ? nf.format(totals.agents_total) : fallback}
        detail={totals ? `${nf.format(totals.added_this_month)} added this month` : fallbackDetail}
      />
      <StatTile
        label="Runs · last 7 days"
        value={totals ? nf.format(totals.runs) : fallback}
        delta={totals ? volumeDelta(totals.runs, totals.runs_prev) : undefined}
        detail={totals ? `${nf.format(totals.runs_prev)} in the previous 7 days` : fallbackDetail}
      />
      <StatTile
        // Mirrors the flows listing's stat strip — median
        // of succeeded runs, not a mean over every terminal run.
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
        delta={totals ? spendVolumeDelta(Number(totals.spend_usd), Number(totals.spend_prev)) : undefined}
        detail={totals ? `${money(totals.spend_prev)} in the previous 7 days` : fallbackDetail}
      />
    </StatStrip>
  );
}

/** Six is a plausible first page at the card grid's default 19rem min-width in
 *  a normal viewport. The card itself is `EntityCardSkeleton`, which lives in
 *  `entity-card.tsx` beside `EntityCard` — same file is the only thing that
 *  keeps the two shapes in step. */
const LOADING_CARD_COUNT = 6;

export function AgentsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents });
  const rollup7 = useQuery({ queryKey: ['agents-rollup', 7], queryFn: () => getAgentsRollup(7), retry: 1 });
  const rollup30 = useQuery({ queryKey: ['agents-rollup', 30], queryFn: () => getAgentsRollup(30), retry: 1 });
  // The table's Model column chip needs each profile's provider,
  // which the agent payload itself doesn't carry (only its resolved name).
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });

  // Search, sort, filters, tab and page live in the URL (`useListState`), so a
  // filtered list survives a reload and can be linked. View and pins don't.
  const list = useListState('agents', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const model = list.filters.model;
  const capability = list.filters.capability as CapabilityFilter;
  const usage = list.filters.usage as UsageFilter;
  const tab = list.filters.tab as TabKey;
  const [view, setView] = useListView('agents', 'table');
  const { pinned, toggle: togglePin, prune: prunePinned } = usePinned('agents');

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['agents'] });

  const remove = useMutation({
    mutationFn: (id: string) => deleteAgent(id),
    onSuccess: () => {
      invalidate();
      toast('Agent deleted.', 'success');
    },
    onError: () => toast('Could not delete this agent.', 'error'),
  });

  const allAgents = useMemo(() => agents.data?.items ?? [], [agents.data]);

  // A pin surviving the agent it points to is harmless (it just
  // never matches), but worth sweeping once the real roster is known.
  useEffect(() => {
    if (agents.data) prunePinned(allAgents.map((agent) => agent.id));
  }, [agents.data, allAgents, prunePinned]);

  const rollup7ById = useMemo(
    () => new Map((rollup7.data?.agents ?? []).map((entry) => [entry.agent_id, entry])),
    [rollup7.data],
  );
  const rollup30ById = useMemo(
    () => new Map((rollup30.data?.agents ?? []).map((entry) => [entry.agent_id, entry])),
    [rollup30.data],
  );

  const matchesTab = useMemo(
    () =>
      (agent: Agent, key: TabKey): boolean => {
        switch (key) {
          case 'all':
            return true;
          case 'recent':
            return rollup7ById.get(agent.id)?.last_run_at != null;
          case 'updated':
            return Date.now() - new Date(agent.updated_at).getTime() <= SEVEN_DAYS_MS;
          case 'stale': {
            const entry = rollup30ById.get(agent.id);
            return entry != null && entry.last_run_at == null;
          }
        }
      },
    [rollup7ById, rollup30ById],
  );

  const tabCounts = useMemo(
    () => ({
      all: allAgents.length,
      recent: allAgents.filter((a) => matchesTab(a, 'recent')).length,
      updated: allAgents.filter((a) => matchesTab(a, 'updated')).length,
      stale: allAgents.filter((a) => matchesTab(a, 'stale')).length,
    }),
    [allAgents, matchesTab],
  );

  const modelOptions = useMemo(() => {
    const names = new Set<string>();
    let hasDefault = false;
    for (const agent of allAgents) {
      if (agent.model_profile_name) names.add(agent.model_profile_name);
      else hasDefault = true;
    }
    const options = Array.from(names)
      .sort()
      .map((name) => ({ value: name, label: name }));
    if (hasDefault) options.push({ value: WORKSPACE_DEFAULT_MODEL, label: 'Workspace default' });
    return options;
  }, [allAgents]);

  /* One accessor per sort key, reading the same figure the column shows.
     Agents with no runs have no last run: `compare` puts those last in both
     directions. */
  const compareAgents = useMemo(() => {
    const accessor = (agent: Agent): SortValue => {
      const entry = rollup7ById.get(agent.id);
      switch (sort.key) {
        case 'name':
          return agent.name;
        case 'model':
          // Unset means the workspace default; sort it under that name.
          return agent.model_profile_name || 'Workspace default';
        case 'tools':
          return agent.tool_ids.length;
        case 'skills':
          return agent.skill_version_ids.length;
        case 'runs':
          return entry?.runs ?? null;
        case 'last_run':
          return timeValue(entry?.last_run_at);
        case 'updated':
          return timeValue(agent.updated_at);
        case 'spend':
          // `own_spend_usd`, not `spend_usd`: the whole-run figure gives every
          // agent in a multi-agent flow the same number, so sorting on it
          // ranks flows rather than agents.
          return entry ? Number(entry.own_spend_usd) : null;
      }
    };
    return byKey(accessor, sort.direction, byNameThenId);
  }, [sort, rollup7ById]);

  /** The filter-empty state's "Clear filters" action. Leaves sort alone: an
   *  ordering choice never causes an empty result. */
  const clearFilters = list.clearFilters;

  const needle = search.trim().toLowerCase();

  /* The partition-sort-concatenate is now `lib/ui/list-pipeline`, which does
     the same four steps for every listing and returns the **clamped** page —
     filtering can shrink the set under the page you are standing on, and page 4
     of a two-page set renders an empty panel over a non-empty list. */
  const {
    visible: visibleAgents,
    pageRows,
    page: currentPage,
    pageCount,
    total,
  } = useListPipeline(allAgents, {
    id: (agent) => agent.id,
    match: useCallback(
      (agent: Agent) =>
        matchesSearch(agent, needle) &&
        matchesModel(agent, model) &&
        matchesCapability(agent, capability) &&
        matchesUsage(rollup30ById.get(agent.id)?.referenced_by_flows, usage) &&
        matchesTab(agent, tab),
      [needle, model, capability, usage, tab, matchesTab, rollup30ById],
    ),
    compare: compareAgents,
    pinned,
    page,
    pageSize: PAGE_SIZE,
  });

  /** How many of the *revealed* filters are active. The search box and the tabs
   *  are already on screen, so a number for them would be noise. */
  const activeFilters = list.activeFilterCount - (tab !== 'all' ? 1 : 0);

  const totals = rollup7.data?.totals;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Agents"
        lede="Reusable AI teammates you build once and reference from any crew."
        docs="user-guide/agents-and-ai/agents"
        actions={
          <Button
            onClick={() => navigate('/agents/new')}
            icon={<Plus className="h-4 w-4" aria-hidden />}
          >
            New agent
          </Button>
        }
      />

      {agents.isLoading && (
        <>
          <AgentsStatStrip totals={undefined} rollupFailed={false} />
          <CardGrid className="mt-6">
            {Array.from({ length: LOADING_CARD_COUNT }).map((_, index) => (
              <EntityCardSkeleton key={index} />
            ))}
          </CardGrid>
        </>
      )}
      {agents.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your agents — refresh to try again.
        </p>
      )}

      {agents.data && allAgents.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No agents yet."
          detail="An agent is a reusable job description — build one once, then reference it from any crew or workflow."
          action={
            <div className="mt-4 flex flex-col items-center gap-2">
              <Button variant="secondary" onClick={() => navigate('/agents/new')}>
                Create your first agent
              </Button>
              <Link to="/templates" className="text-xs text-ink-3 underline hover:text-ink-2">
                Or browse agent templates
              </Link>
            </div>
          }
        />
      )}

      {agents.data && allAgents.length > 0 && (
        <>
          <AgentsStatStrip
            totals={totals}
            rollupFailed={rollup7.isError}
            onRetry={() => void rollup7.refetch()}
            retrying={rollup7.isFetching}
          />

          <ListToolbar
            className="mt-6"
            search={{
              value: search,
              onChange: setSearch,
              placeholder: 'Search agents…',
              label: 'Search agents',
            }}
            trailing={
              <>
                <ViewToggle
                  value={view}
                  onChange={setView}
                  options={CARD_TABLE_VIEW_OPTIONS}
                  withLabels
                  aria-label="Agents view"
                />
                {/* Sort sits apart from the filters: an ordering choice never
                    causes an empty result, so it is the one control here that is
                    safe to leave in view. */}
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
                label="Model"
                options={[{ value: ANY_MODEL, label: 'Any model' }, ...modelOptions]}
                selected={model || undefined}
                onSelect={(value) => setFilter('model', value)}
              />
              <FilterChip
                label="Capabilities"
                options={CAPABILITY_OPTIONS}
                selected={capability === 'all' ? undefined : capability}
                onSelect={(value) => setFilter('capability', value)}
              />
              <FilterChip
                label="Usage"
                options={USAGE_OPTIONS}
                selected={usage === 'all' ? undefined : usage}
                onSelect={(value) => setFilter('usage', value)}
              />
            </FilterBar>
          </ListToolbar>

          <Tabs
            className="mt-3"
            value={tab}
            onValueChange={(value) => setFilter('tab', value)}
          >
            <TabsList aria-label="Agent activity" variant="underline">
              {TABS.map((entry) => (
                <TabsTrigger key={entry.key} value={entry.key}>
                  {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>

          {visibleAgents.length === 0 ? (
            /* `variant="results"` — a plain border, not the dashed one. The
               dashed frame says "nothing has been put here yet"; this container
               is full, and the filters are what emptied it. */
            <EmptyState
              className="mt-6"
              variant="results"
              title={needle ? `No agents match “${search.trim()}”.` : 'No agents match these filters.'}
              detail="Try a different search, tab, or filter."
              action={
                <Button className="mt-4" variant="secondary" onClick={clearFilters}>
                  Clear filters
                </Button>
              }
            />
          ) : view === 'cards' ? (
            <CardGrid className="mt-4">
              {pageRows.map((agent) => (
                <AgentCard
                  key={agent.id}
                  agent={agent}
                  entry={rollup7ById.get(agent.id)}
                  recent={rollup30ById.get(agent.id)}
                  pinned={pinned.has(agent.id)}
                  onTogglePin={() => togglePin(agent.id)}
                  onRemove={() => remove.mutate(agent.id)}
                  removing={remove.isPending && remove.variables === agent.id}
                />
              ))}
            </CardGrid>
          ) : (
            <AgentsTable
              agents={pageRows}
              rollupById={rollup7ById}
              modelProfiles={models.data?.items}
              pinned={pinned}
              onTogglePin={togglePin}
              onRemove={(id) => remove.mutate(id)}
              removingId={remove.isPending ? remove.variables : undefined}
              sort={sort}
              onSort={list.toggleSort}
            />
          )}

          {visibleAgents.length > 0 && (
            <Pagination
              className="mt-6"
              page={currentPage}
              pageCount={pageCount}
              onPageChange={setPage}
              total={total}
              pageSize={PAGE_SIZE}
            />
          )}
        </>
      )}
    </div>
  );
}
