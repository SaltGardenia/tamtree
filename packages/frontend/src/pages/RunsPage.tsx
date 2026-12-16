/**
 * /runs — the executions list: every run in the workspace, newest
 * first, with status/trigger/duration/cost per row; clicking a row opens the
 * step-by-step detail. Polls gently while any listed run is still moving.
 *
 * **Every filter is a URL search param**, so a filtered list is a
 * link a person can send to a colleague and the back button walks the
 * filters the way it walks pages. `?flow=<id>` is the same param the editor
 * has always linked here with.
 *
 * **Sort is the server's** (`?sort=`, sent as `order`): the list is
 * cursor-paginated and unbounded, so a header click re-asks for the first page
 * in the new order and "Load more" continues it — the most expensive run
 * overall, not of the pages loaded so far. Cost and duration have no index, so
 * with "Any time" the server sorts the last 30 days, and the page says so.
 *
 * **Chats are grouped by default**: a chat leaves one
 * run per turn, so the list asks `/api/runs/grouped` and folds each
 * conversation into one row that expands to its turns. "Group chats" off, the
 * page calls `/api/runs` exactly as before. The choice is remembered per
 * viewer, not put in the URL — it is how *you* like to read the list, not a
 * filter a link should carry.
 */

import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { AlertTriangle, CornerDownRight } from 'lucide-react';
import { Fragment, useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';

import { FlowKindIcon, type FlowKind } from '../components/flows/FlowKindIcon';
import { FlowStatusDisc } from '../components/flows/FlowStatusIcon';
import { RunFailureChip } from '../components/runs/RunFailureBanner';
import {
  RUN_STATUS_CHOICES,
  RUN_TRUST_CHOICES,
  RUN_WINDOWS,
} from '../components/runs/run-filters';
import { RunStatusBadge, startedByLabel } from '../components/runs/RunStatusBadge';
import { costLabel, costNote } from '../components/runs/run-usage';
import { TrustStatusBadge } from '../trust/TrustStatusBadge';
import { AttentionQueue, Button, Checkbox, EmptyState, FilterBar, FilterChip, Identifier, LIST_PAGE_FRAME, PageHeader, RowExpander, SortableTh, Table, TableFrame, TableSkeleton, Td, TdDate, Th, Tr, type AttentionItem, Timestamp } from '../components/ui';
import {
  listFlows,
  listRuns,
  listRunsGrouped,
  listTriggerAttention,
  type StudioConversationGroup,
  type StudioRun,
  type StudioRunGroupItem,
  type RunOrder,
  type StudioRunGroupPage,
  type TriggerAttention,
} from '../lib/api/flows';
import {
  formatDuration,
  formatRunVersion,
  runDurationMs,
} from '../lib/ui/format';
import { parseRunFailure } from '../lib/run-errors';
import { runPollInterval } from '../lib/run-poll';
import {
  TURNS_LIMIT,
  chatTurnsLabel,
  matchCountLabel,
  turnLabel,
  useConversationTurns,
  useGroupChats,
} from '../lib/run-grouping';
import { encodeSort, type SortState } from '../lib/ui/compare';
import { type ListStateSchema, useListState } from '../lib/ui/list-state';
import { cn } from '../lib/ui/utils';

const MOVING = new Set(['queued', 'running']);

type RunSortKey = 'started' | 'duration' | 'cost';

/** Only the sort goes through `useListState`: the filters predate it and keep
 *  their own params (`since` has a meaningful empty value it can't express). */
const LIST_SCHEMA: ListStateSchema<RunSortKey, never> = {
  sort: {
    keys: { started: 'desc', duration: 'desc', cost: 'desc' },
    default: { key: 'started', direction: 'desc' },
  },
  filters: {},
};

/** Days the server sorts by cost or duration over when no window is picked. */
const SORT_WINDOW_DAYS = 30;

const SORT_LABELS: Record<RunSortKey, string> = {
  started: 'start time',
  duration: 'duration',
  cost: 'cost',
};

/** The run a row's status reads: its own, or a conversation's latest turn. */
function rowRun(item: StudioRunGroupItem): StudioRun {
  return item.kind === 'run' ? item.run : item.conversation.latest;
}

/* The choices themselves live beside the components that draw them: the
   editor's run drawer offers the same list against the same endpoint,
   and two surfaces filtering one endpoint with two vocabularies is how a
   product ends up calling `awaiting_human` two different things. */
const WINDOWS = RUN_WINDOWS;
const STATUS_CHOICES = RUN_STATUS_CHOICES;
const TRUST_CHOICES = RUN_TRUST_CHOICES;

/** Nothing for a failure this build cannot classify — an unlabelled row beats
 *  a wrong label, and the run detail still explains it in full. */
function FailureChip({ run }: { run: StudioRun }) {
  const failure = parseRunFailure(run.error);
  return failure ? <RunFailureChip failure={failure} /> : null;
}

export function RunsPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const flowId = searchParams.get('flow') ?? undefined;
  const status = searchParams.get('status') ?? '';
  const sinceParam = searchParams.get('since');
  const since = sinceParam === null ? 30 : sinceParam === '' ? null : Number(sinceParam);
  const trustStatus = searchParams.get('trust') ?? '';
  const failuresOnly = searchParams.get('failures') === '1';
  // "Only failures" is a shortcut over the same status filter, so the two can
  // never disagree about what the server was asked for.
  const effectiveStatus = failuresOnly ? 'failed' : status;

  /** Rewrite one param, dropping it when empty so URLs stay legible. */
  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(searchParams);
    if (value === null || value === '') next.delete(key);
    else next.set(key, value);
    setSearchParams(next, { replace: false });
  };

  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  /* Runs carry no flow type; the flow list this page already loads does.
     Unknown (a deleted flow, still loading) shows no badge rather than a guess. */
  const kindByFlow = useMemo(
    () => new Map((flows.data?.items ?? []).map((flow) => [flow.id, flow.flow_type] as const)),
    [flows.data],
  );
  const list = useListState('runs', LIST_SCHEMA);
  const sort: SortState<RunSortKey> = list.sort;
  // The schema's keys are exactly the server's, so the encoding is an order.
  const order = encodeSort(sort) as RunOrder;
  const [groupChats, setGroupChats] = useGroupChats();
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const toggleExpanded = (id: string) =>
    setExpanded((open) => {
      const next = new Set(open);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  // Both endpoints come back as one item shape, so one renderer and one poll
  // serve the grouped list and the flat one. The order is part of the key: a
  // new sort starts again from the first page, and the poll refetches the
  // loaded pages in the same order.
  const runs = useInfiniteQuery({
    queryKey: ['runs', groupChats ? 'grouped' : 'flat', flowId ?? null, effectiveStatus, trustStatus, since, order],
    queryFn: async ({ pageParam }): Promise<StudioRunGroupPage> => {
      const filters = {
        flowId,
        status: effectiveStatus || undefined,
        trustStatus: trustStatus || undefined,
        since: since ?? undefined,
        cursor: pageParam ?? undefined,
        order,
      };
      if (groupChats) return listRunsGrouped(filters);
      const page = await listRuns(filters);
      return {
        items: page.items.map((run) => ({ kind: 'run' as const, run })),
        next_cursor: page.next_cursor,
      };
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    // A header click is a new key: keep the rows (and the headers) on screen
    // until the new order arrives, rather than blanking to a skeleton.
    placeholderData: keepPreviousData,
    refetchInterval: (query) => {
      const pages = query.state.data?.pages ?? [];
      const runsInView = pages.flatMap((page) => page.items).map(rowRun);
      return runPollInterval(query, {
        moving: runsInView.some((run) => MOVING.has(run.status)),
        pages: pages.length,
        signature: runsInView.map((run) => `${run.id}:${run.status}`).join(','),
      });
    },
  });
  const items: StudioRunGroupItem[] = runs.data?.pages.flatMap((page) => page.items) ?? [];
  const filtered =
    Boolean(flowId) || Boolean(effectiveStatus) || Boolean(trustStatus) || since !== 30;

  // With "Any time" picked, a cost or duration order still covers only the
  // last 30 days (the server's window); say so rather than let
  // "Any time" claim more than the order does.
  const sortWindowed = since === null && sort.key !== 'started';

  // A failing trigger creates no run, so it never shows in the list below — this
  // strip is how the owner learns a workflow stopped triggering. Narrowed to the
  // one flow when the list is (`?flow=`); a gentle poll matches the run poll.
  const attention = useQuery({
    queryKey: ['trigger-attention'],
    queryFn: listTriggerAttention,
    refetchInterval: 30000,
  });
  const alerts: TriggerAttention[] = (attention.data?.items ?? []).filter(
    (trigger) => !flowId || trigger.flow_id === flowId,
  );
  const attentionItems: AttentionItem[] = alerts.map((trigger) => ({
    id: trigger.trigger_id,
    tone: 'danger',
    icon: AlertTriangle,
    title: trigger.flow_name,
    meta: (
      <>
        {trigger.last_error ?? 'The last check failed.'}
        {trigger.last_fire_at && (
          <>
            {' '}· last checked <Timestamp iso={trigger.last_fire_at} format="relative" />
          </>
        )}
      </>
    ),
    action: { label: 'Fix', to: `/flows/${trigger.flow_id}/edit` },
  }));

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Runs"
        lede="Every workflow run, step by step."
        docs="user-guide/runs/watching-runs"
        actions={
          filtered && (
            <Link to="/runs" className="text-sm font-medium text-brand-ink hover:underline">
              Clear filters
            </Link>
          )
        }
      />

      {/* The filters are `FilterChip`s over the **URL search params**, not local
          state — a filtered list is a link you can send someone, so
          `setParam` stays the store and the chips are only its face. That is
          also why `useListPipeline` is not here: the query is keyset-paginated
          server-side and there is no honest total to page against. */}
      <div className="mt-5 flex flex-wrap items-center gap-x-4 gap-y-2" data-testid="run-filters">
        {/* Workflow and Status are pinned; Checks and Time range wait behind
            `+ Filter` until picked — or until the URL sets them, since an
            active filter is always shown. */}
        <FilterBar
          more={[
            {
              id: 'trust',
              label: 'Checks',
              active: Boolean(trustStatus),
              onRemove: () => setParam('trust', null),
              chip: (
                <FilterChip
                  label={TRUST_CHOICES.find((choice) => choice.value === trustStatus)?.label ?? 'Checks'}
                  options={TRUST_CHOICES.map((choice) => ({ value: choice.value, label: choice.label }))}
                  selected={trustStatus || undefined}
                  defaultValue=""
                  onSelect={(value) => setParam('trust', value || null)}
                />
              ),
            },
            {
              id: 'since',
              label: 'Time range',
              active: since !== 30,
              onRemove: () => setParam('since', null),
              chip: (
                <FilterChip
                  label={WINDOWS.find((entry) => entry.days === since)?.label ?? 'Time range'}
                  options={WINDOWS.map((entry) => ({
                    value: entry.days === null ? '' : String(entry.days),
                    label: entry.label,
                  }))}
                  selected={since === null ? '' : String(since)}
                  // 30 days is the resting window, so the chip only lights when you move it.
                  defaultValue="30"
                  onSelect={(value) => setParam('since', value === '' ? '' : value)}
                />
              ),
            },
          ]}
        >
          <FilterChip
            label={
              flowId
                ? (flows.data?.items ?? []).find((flow) => flow.id === flowId)?.name ?? 'Workflow'
                : 'Workflow'
            }
            options={[
              { value: '', label: 'All workflows' },
              ...(flows.data?.items ?? []).map((flow) => ({ value: flow.id, label: flow.name })),
            ]}
            selected={flowId || undefined}
            defaultValue=""
            onSelect={(value) => setParam('flow', value || null)}
          />
          {/* Both the label and the selection read `effectiveStatus`, never the
              raw param: "only runs that failed" is a shortcut over this same
              filter, and a chip reading "Succeeded" while the server was asked
              for `failed` is the disagreement the old disabled-select prevented
              by other means. */}
          <FilterChip
            label={
              STATUS_CHOICES.find((choice) => choice.value === effectiveStatus)?.label ?? 'Status'
            }
            options={STATUS_CHOICES.map((choice) => ({ value: choice.value, label: choice.label }))}
            selected={effectiveStatus || undefined}
            defaultValue=""
            onSelect={(value) => setParam('status', value || null)}
          />
        </FilterBar>
        <div className="ml-auto flex flex-wrap items-center gap-4">
          <Checkbox
            label="Only runs that failed"
            checked={failuresOnly}
            onChange={(event) => setParam('failures', event.target.checked ? '1' : null)}
          />
          <Checkbox
            label="Group chats"
            checked={groupChats}
            onChange={(event) => setGroupChats(event.target.checked)}
          />
        </div>
      </div>

      {sortWindowed && (
        <p className="mt-3 text-xs text-ink-3" data-testid="sort-window-note">
          Sorted by {SORT_LABELS[sort.key]} over the last {SORT_WINDOW_DAYS} days. Pick a time range
          to sort a different one.
        </p>
      )}

      <AttentionQueue
        className="mt-6"
        title="Needs your attention"
        icon={AlertTriangle}
        items={attentionItems}
      />

      {runs.isLoading && <TableSkeleton className="mt-6" rows={5} columns={6} />}
      {runs.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your runs — refresh to try again.
        </p>
      )}

      {runs.data &&
        items.length === 0 &&
        (filtered ? (
          /* "Nothing matched" is a different problem from "nothing exists", and
             sending someone to build a workflow would be wrong advice.
             `variant="results"` draws a solid border rather than the dashed one:
             the container is full, and the filters are what emptied it. */
          <EmptyState
            className="mt-6"
            variant="results"
            title="No runs match these filters."
            detail="Try a wider time range, or clear them."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => void navigate('/runs')}>
                Clear filters
              </Button>
            }
          />
        ) : (
          <EmptyState
            className="mt-6"
            title="No runs yet."
            detail="Open a workflow and press Run — every execution lands here."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => void navigate('/flows')}>
                Go to workflows
              </Button>
            }
          />
        ))}

      {items.length > 0 && (
        <TableFrame className="mt-6">
          <Table>
            <thead>
              <Tr>
                <Th>Workflow</Th>
                <Th fit>Status</Th>
                <Th fit>Started by</Th>
                <SortableTh fit label="Started" sortKey="started" sort={sort} onSort={list.toggleSort} />
                <SortableTh fit label="Duration" sortKey="duration" sort={sort} onSort={list.toggleSort} numeric />
                <SortableTh fit label="Cost" sortKey="cost" sort={sort} onSort={list.toggleSort} numeric />
              </Tr>
            </thead>
            <tbody>
              {items.map((item) =>
                item.kind === 'run' ? (
                  <RunRow
                    key={item.run.id}
                    run={item.run}
                    kind={kindByFlow.get(item.run.flow_id)}
                    onOpen={() => void navigate(`/runs/${item.run.id}`)}
                  />
                ) : (
                  <Fragment key={item.conversation.conversation_id}>
                    <ConversationRow
                      group={item.conversation}
                      kind={kindByFlow.get(item.conversation.flow_id)}
                      expanded={expanded.has(item.conversation.conversation_id)}
                      onToggle={() => toggleExpanded(item.conversation.conversation_id)}
                      matchCount={matchCountLabel(item.conversation, {
                        status: effectiveStatus,
                        trustStatus,
                      })}
                      onOpen={() =>
                        void navigate(`/conversations/${item.conversation.conversation_id}`)
                      }
                    />
                    {expanded.has(item.conversation.conversation_id) && (
                      <ConversationTurns
                        group={item.conversation}
                        onOpen={(runId) => void navigate(`/runs/${runId}`)}
                      />
                    )}
                  </Fragment>
                ),
              )}
            </tbody>
          </Table>
        </TableFrame>
      )}

      {runs.hasNextPage && (
        <div className="mt-4 flex justify-center">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void runs.fetchNextPage()}
            disabled={runs.isFetchingNextPage}
          >
            {runs.isFetchingNextPage
              ? 'Loading…'
              : order === '-started'
                ? 'Older →'
                : 'Load more'}
          </Button>
        </div>
      )}
    </div>
  );
}

/** Every column — what `ConversationTurns` spans. */
const COLUMNS = 6;

/** One run, as a row. `turnRow` indents it under its conversation and marks it
 *  with ⤷, so the indent is not the only cue (the `/flows` nesting pattern). */
function RunRow({
  run,
  kind,
  turnRow = false,
  onOpen,
}: {
  run: StudioRun;
  /** Step-by-step or AI crew; absent when the flow is unknown. */
  kind?: FlowKind;
  turnRow?: boolean;
  onOpen: () => void;
}) {
  const turn = turnLabel(run.turn);
  const name = turnRow && turn ? turn : run.flow_name;
  /* One line per fact. Rows ran 90-110px tall
     because the name, the date, the status pair and the cost each wrapped at
     their own width; a history scanned by the screenful wants ~50px rows. The
     name truncates with the full name in its tooltip, and every other cell is
     `whitespace-nowrap`. */
  return (
    <Tr interactive onClick={onOpen}>
      <Td>
        <div className={cn('flex items-start gap-2', turnRow && 'pl-4')}>
          {turnRow && (
            <CornerDownRight size={13} aria-hidden className="mt-1 shrink-0 text-ink-3" />
          )}
          <div className="min-w-0 max-w-[20rem]">
            {/* The kind is an icon after the name (Flows does the same); 14px,
                so the column barely widens. A turn row sits under its chat,
                which already shows it. */}
            <div className="flex min-w-0 items-center gap-1.5">
              <span className="mr-3 truncate font-medium text-ink" title={name}>
                {name}
              </span>
              {kind && !turnRow && <FlowKindIcon kind={kind} />}
              {/* Which definition ran — a published version or the draft. */}
              <RunVersionMark version={run.flow_version} />
            </div>
            {/* In the flat list a chat turn still says which turn it is. */}
            {!turnRow && turn && <div className="truncate text-xs text-ink-3">{turn}</div>}
          </div>
        </div>
      </Td>
      <Td fit>
        <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
          <span className="flex items-center gap-1.5 whitespace-nowrap">
            <RunStatusBadge status={run.status} />
            {/* Beside "Failed", one word of blame. A page of
                history separates "my config is broken" from "the
                platform had a bad day" without opening a single run. */}
            {run.status === 'failed' && <FailureChip run={run} />}
          </span>
          {/* Checks: nothing for a clean run, so the badge marks only the
              few runs the checks acted on. It used to be a column of its own
              that was blank on nearly every row. */}
          <TrustStatusBadge status={run.trust_status} />
        </span>
      </Td>
      <Td fit className="text-ink-2">{startedByLabel(run)}</Td>
      {/* "2 h ago", then "15 Nov"; the exact moment in the tooltip. */}
      <TdDate iso={run.created_at} className="text-ink-3" />
      <Td fit numeric className="text-ink-3">
        {formatDuration(runDurationMs(run))}
      </Td>
      <Td
        fit
        numeric
        className="text-ink-3"
        title={MOVING.has(run.status) ? undefined : costNote(run)}
      >
        {/* The run row's own rollup, written when the run ended —
            an unfinished run has not totalled anything yet. Worded
            by `formatRunCost` so a pinned replay or a run that
            metered nothing never reads `free`. */}
        {MOVING.has(run.status) ? '—' : costLabel(run)}
      </Td>
    </Tr>
  );
}

/**
 * A whole chat as one row. Its status is the **latest** turn's, so the
 * chip says how the chat stands now; under a status or checks filter the match
 * count beside it says why the chat is listed at all. Clicking it opens
 * the conversation; the chevron lists its turns in place.
 */
function ConversationRow({
  group,
  kind,
  expanded,
  onToggle,
  matchCount,
  onOpen,
}: {
  group: StudioConversationGroup;
  kind?: FlowKind;
  expanded: boolean;
  onToggle: () => void;
  matchCount: string | null;
  onOpen: () => void;
}) {
  const latest = group.latest;
  return (
    <Tr interactive onClick={onOpen}>
      <Td>
        {/* The name with its kind and version, then the turn count. The count used to be a badge on the name
            line, which wrapped the name at most widths. */}
        <div className="min-w-0 max-w-[20rem]">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="mr-3 truncate font-medium text-ink" title={group.flow_name}>
              {group.flow_name}
            </span>
            {kind && <FlowKindIcon kind={kind} />}
            <RunVersionMark version={latest.flow_version} />
            <RowExpander
              expanded={expanded}
              label={`${expanded ? 'Hide' : 'Show'} the ${group.turns} turns of this ${group.flow_name} chat`}
              onToggle={onToggle}
              className="-my-1"
            />
          </div>
          <div className="truncate text-xs text-ink-3">
            {chatTurnsLabel(group.turns)}
          </div>
        </div>
      </Td>
      <Td fit>
        <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
          <span className="flex items-center gap-1.5 whitespace-nowrap">
            <RunStatusBadge status={latest.status} />
            {latest.status === 'failed' && <FailureChip run={latest} />}
          </span>
          <TrustStatusBadge status={latest.trust_status} />
        </span>
        {matchCount && <div className="mt-1 text-xs text-ink-3">{matchCount}</div>}
      </Td>
      <Td fit className="text-ink-2">{startedByLabel(latest)}</Td>
      <Td fit className="text-ink-3">
        <Timestamp iso={group.last_active_at} format="age" />
        <div className="text-xs">last active</div>
      </Td>
      {/* The chat's turns summed, the way its cost is: a reader comparing
          a chat with the runs around it needs the same columns filled. `—` only
          from a server that predates the totals. */}
      <Td
        className="text-right tabular-nums whitespace-nowrap text-ink-3"
        title="Finished turns only. A turn still running adds its time when it ends."
      >
        {group.duration_ms === undefined ? '—' : formatDuration(group.duration_ms)}
      </Td>
      <Td
        fit
        numeric
        className="text-ink-3"
        title={`Across ${group.turns} ${group.turns === 1 ? 'turn' : 'turns'}. A turn still running adds its cost when it ends.`}
      >
        {/* Worded from the turns' summed counts, like a run's row. The bare
            `formatUsd` said `free` for a chat whose calls nothing could price. */}
        {costLabel(group)}
      </Td>
    </Tr>
  );
}

/** An expanded chat's turns, oldest first, as ordinary run rows. */
function ConversationTurns({
  group,
  onOpen,
}: {
  group: StudioConversationGroup;
  onOpen: (runId: string) => void;
}) {
  const { turns, loading, error, truncated } = useConversationTurns(group.conversation_id);
  if (loading || error) {
    return (
      <Tr>
        <Td colSpan={COLUMNS} className={error ? 'text-danger-ink' : 'text-ink-3'}>
          <span className="pl-4">
            {error ? 'Couldn’t load this chat’s turns — try again.' : 'Loading turns…'}
          </span>
        </Td>
      </Tr>
    );
  }
  return (
    <>
      {truncated && (
        <Tr>
          <Td colSpan={COLUMNS} className="text-ink-3">
            <span className="pl-4">
              Showing the latest {TURNS_LIMIT} turns.{' '}
              <Link
                to={`/conversations/${group.conversation_id}`}
                className="font-medium text-brand-ink hover:underline"
              >
                Open the conversation
              </Link>{' '}
              to read all {group.turns}.
            </span>
          </Td>
        </Tr>
      )}
      {turns.map((run) => (
        <RunRow key={run.id} run={run} turnRow onOpen={() => onOpen(run.id)} />
      ))}
    </>
  );
}

/** Which definition a run executed, beside the kind icon as /flows shows a
 *  workflow: the D disc for a test run of the draft
 *  (stored as version 0), the P disc and `v{n}` for a published version. */
function RunVersionMark({ version }: { version: number }) {
  if (version <= 0) return <FlowStatusDisc status="draft" label="Ran the draft" />;
  return (
    <>
      <FlowStatusDisc status="published" label={`Ran published ${formatRunVersion(version)}`} />
      <Identifier className="shrink-0">{formatRunVersion(version)}</Identifier>
    </>
  );
}
