/**
 * The left pane of a crew run as the
 * whole conversation. Every turn in one scroll: what was asked, what the lead
 * replied, and under the reply one line: a strip (members asked, tools used,
 * time, tokens, checks) that opens the turn's step tree, and the thumbs. The turn the drawer was opened on is
 * open and scrolled into view; the others load their events only as they come
 * into view (`useInView`), under the same query key the editor reads a pinned
 * run's events with, so the open turn is never fetched twice.
 *
 * `StepList` is the tree itself, shared with the single-turn pane (a run with
 * no conversation).
 */

import { useQuery } from '@tanstack/react-query';
import {
  ArrowRightLeft,
  Brain,
  ChevronRight,
  CircleDot,
  MessageSquare,
  Quote,
  Spool,
  Sparkles,
  Wrench,
  type LucideIcon,
} from 'lucide-react';
import { useEffect, useMemo, useRef } from 'react';

import { Markdown } from '../templates/ReadmeMarkdown';
import { Badge } from '../ui/badge';
import { Skeleton } from '../ui/skeleton';

import { toolOutcomeOf } from './AgentTracePanel';
import {
  STEP_ROW,
  STEP_ROW_ASIDE,
  STEP_ROW_MARK_PX,
  STEP_ROW_SELECTED,
  stepRowName,
} from './StepRow';
import { RunStatusBadge } from './RunStatusBadge';
import { TurnRating } from './TurnRating';
import {
  callTokens,
  numberedTree,
  stepDuration,
  stepTitle,
  turnReply,
  turnStrip,
  turnTree,
  type StepKind,
  type StepNode,
  type TurnTree,
} from './step-tree';
import { isRunInFlight } from '../../editor/run/use-editor-run';
import { formatDuration, formatTokens } from '../../lib/ui/format';
import {
  getRunEvents,
  getRunOutput,
  listRuns,
  type RunEventOut,
  type StudioRun,
} from '../../lib/api/flows';
import { parseRunFailure } from '../../lib/run-errors';
import { useInView } from '../../lib/ui/use-in-view';
import { cn } from '../../lib/ui/utils';
import { Timestamp } from '../ui';

/** A finished turn's events and output do not change: read once. */
const SETTLED_MS = 5 * 60_000;

/** Each step kind's icon, in the tree and the turn's timing view. */
export const KIND_ICON: Record<StepKind, LucideIcon> = {
  turn: MessageSquare,
  call: Sparkles,
  tool: Wrench,
  delegation: ArrowRightLeft,
  said: Quote,
  think: Brain,
  other: CircleDot,
};

/** What a tree row says at its right: a model call's tokens and time, a tool's
 *  outcome and time, a delegation's step count, or the turn's status. */
function StepAside({ node, runStatus }: { node: StepNode; runStatus: string }) {
  const took = stepDuration(node);
  const time = took !== null ? formatDuration(took) : null;
  if (node.kind === 'turn') return <RunStatusBadge status={runStatus} dense />;
  if (node.kind === 'call') {
    const tokens = callTokens(node);
    return (
      <span className={STEP_ROW_ASIDE}>
        {[tokens > 0 ? formatTokens(tokens) : null, time].filter(Boolean).join(' · ')}
      </span>
    );
  }
  if (node.kind === 'tool' && node.call) {
    const { icon: Icon, tone, label } = toolOutcomeOf(node.call);
    return (
      <span className={cn(STEP_ROW_ASIDE, 'flex items-center gap-1', tone)}>
        <Icon aria-hidden className="size-3" />
        {label && <span>{label}</span>}
        {time && <span className="text-ink-3">{time}</span>}
      </span>
    );
  }
  if (node.kind === 'delegation' && node.delegation) {
    const stopped = node.delegation.open && !isRunInFlight(runStatus);
    const status = node.delegation.open
      ? stopped
        ? 'Didn’t finish'
        : 'Working…'
      : `${node.delegation.stepCount} ${node.delegation.stepCount === 1 ? 'step' : 'steps'}`;
    return (
      <span className={cn(STEP_ROW_ASIDE, stopped && 'text-danger-ink')}>
        {[status, time].filter(Boolean).join(' · ')}
      </span>
    );
  }
  return null;
}

/** A reply or a thought is named by what it says, cut to the row. */
function rowText(node: StepNode): string {
  if (node.kind === 'said' || node.kind === 'think') {
    const summary = node.event?.payload.summary;
    if (typeof summary === 'string' && summary) return summary;
  }
  return stepTitle(node);
}

/** One turn's steps as a listbox: click or arrow to pick. */
export function StepList({
  nodes,
  selectedId,
  onSelect,
  runStatus,
  label,
  indent = 0,
}: {
  nodes: readonly StepNode[];
  /** The picked step, when it is in this list. */
  selectedId: string | null;
  onSelect: (id: string) => void;
  runStatus: string;
  label: string;
  /** Extra left padding, in steps of the tree's own indent. */
  indent?: number;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const move = (delta: number) => {
    const index = nodes.findIndex((node) => node.id === selectedId);
    const next = nodes[Math.min(nodes.length - 1, Math.max(0, index + delta))];
    onSelect(next.id);
    listRef.current
      ?.querySelector<HTMLElement>(`[data-step-id="${next.id}"]`)
      ?.focus({ preventScroll: false });
  };
  // Tab lands on the picked row, or on the first when this turn has none picked.
  const focusable = selectedId ?? nodes[0]?.id;
  return (
    <div
      ref={listRef}
      role="listbox"
      aria-label={label}
      onKeyDown={(event) => {
        if (event.key === 'ArrowDown') {
          event.preventDefault();
          move(1);
        } else if (event.key === 'ArrowUp') {
          event.preventDefault();
          move(-1);
        }
      }}
    >
      {nodes.map((node) => {
        const chosen = node.id === selectedId;
        const Icon = KIND_ICON[node.kind];
        const depth = node.depth + indent;
        return (
          <div
            key={node.id}
            data-step-id={node.id}
            role="option"
            aria-selected={chosen}
            tabIndex={node.id === focusable ? 0 : -1}
            onClick={() => onSelect(node.id)}
            className={cn(
              STEP_ROW,
              depth === 0 ? 'pl-3' : depth === 1 ? 'pl-6' : depth === 2 ? 'pl-10' : 'pl-14',
              chosen && STEP_ROW_SELECTED,
            )}
          >
            <span
              className="grid shrink-0 place-items-center"
              style={{ width: STEP_ROW_MARK_PX, height: STEP_ROW_MARK_PX }}
            >
              <Icon aria-hidden className="size-3.5 text-ink-3" />
            </span>
            <span
              className={cn(
                stepRowName(chosen),
                'flex-1',
                node.kind === 'tool' && 'font-mono text-xs',
                node.kind === 'think' && 'text-ink-2',
              )}
            >
              {rowText(node)}
            </span>
            <StepAside node={node} runStatus={runStatus} />
          </div>
        );
      })}
    </div>
  );
}

/** The fields of a run row a turn reads. The open turn may be drawn before the
 *  conversation's list arrives, from what the drawer already has. */
export type TurnRow = Pick<StudioRun, 'id' | 'status'> &
  Partial<
    Pick<
      StudioRun,
      'turn' | 'created_at' | 'started_at' | 'completed_at' | 'tokens_in' | 'tokens_out' | 'error'
    >
  >;

/** How many turns the transcript reads. A conversation longer than this shows
 *  its latest turns; the Conversations table still lists it whole. */
const TURN_LIMIT = 50;

/** A conversation's turns, oldest first, and always the open run, even before
 *  the list arrives or when the run is in no conversation at all. One query
 *  key, so the drawer and the conversation panel share one fetch. */
export function useConversationTurns(
  conversationId: string | null,
  runId: string,
  runStatus: string,
): { rows: TurnRow[]; listed: boolean } {
  const turns = useQuery({
    queryKey: ['conversation-turns', conversationId],
    queryFn: () => listRuns({ conversationId: conversationId ?? '', limit: TURN_LIMIT }),
    enabled: conversationId !== null,
    // A turn being added is the only change; the open turn's own polling covers
    // the turn in flight.
    refetchInterval: isRunInFlight(runStatus) ? 5_000 : false,
  });
  const rows: TurnRow[] = useMemo(() => {
    const listed: TurnRow[] = [...(turns.data?.items ?? [])].reverse();
    return listed.some((row) => row.id === runId)
      ? listed
      : [...listed, { id: runId, status: runStatus }];
  }, [turns.data, runId, runStatus]);
  return { rows, listed: turns.data !== undefined };
}

/** A turn's events: the drawer's own for the open turn, fetched on sight for
 *  the rest. Same key as the editor's pinned-run query. */
export function useTurnEvents(
  run: TurnRow,
  given: readonly RunEventOut[] | undefined,
  wanted: boolean,
) {
  const own = given !== undefined;
  const query = useQuery({
    queryKey: ['run-events', run.id],
    queryFn: () => getRunEvents(run.id),
    enabled: !own && wanted,
    staleTime: isRunInFlight(run.status) ? 0 : SETTLED_MS,
  });
  return { events: own ? given : query.data?.items, loading: !own && query.isLoading };
}

function Strip({
  run,
  tree,
  loaded,
  open,
  onToggle,
  goes = false,
}: {
  run: TurnRow;
  tree: TurnTree;
  loaded: boolean;
  open: boolean;
  onToggle: () => void;
  /** In the conversation panel the strip opens the turn's run rather than
   *  unfolding its steps: nothing expands, so it claims no expanded state. */
  goes?: boolean;
}) {
  const strip = turnStrip(tree);
  const tokens = (run.tokens_in ?? 0) + (run.tokens_out ?? 0);
  const took =
    run.started_at && run.completed_at
      ? Date.parse(run.completed_at) - Date.parse(run.started_at)
      : null;
  const plural = (n: number) => `${n} ${n === 1 ? 'check' : 'checks'}`;
  return (
    <button
      type="button"
      aria-expanded={goes ? undefined : open}
      // The panel's whole turn is clickable too; one click must open it once.
      onClick={(event) => {
        event.stopPropagation();
        onToggle();
      }}
      className={cn(
        'flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1 rounded px-1.5 py-1 text-left text-xs text-ink-3',
        'hover:bg-nested focus-visible:outline-2 focus-visible:outline-focus',
      )}
      data-testid="turn-strip"
    >
      <ChevronRight
        aria-hidden
        className={cn('size-3.5 shrink-0 transition-transform', open && 'rotate-90')}
      />
      <span className="sr-only">
        {goes ? 'Open this turn’s run' : open ? 'Hide this turn’s steps' : 'Show this turn’s steps'}:
      </span>
      {loaded ? (
        <>
          {/* Only what the turn did: the lead answering alone, with no tools,
              is the ordinary turn and says nothing here. */}
          {strip.members.length > 0 && (
            <span className="font-semibold text-compose-ink">{strip.members.join(', ')}</span>
          )}
          {strip.tools.map((tool) => (
            <span key={tool} className="rounded bg-surface-2 px-1 font-mono text-ink-2">
              {tool}
            </span>
          ))}
        </>
      ) : (
        <Skeleton className="h-3 w-24" />
      )}
      {run.status === 'failed' && <span className="font-semibold text-danger-ink">Failed</span>}
      {took !== null && took >= 0 && <span className="tabular-nums">{formatDuration(took)}</span>}
      {tokens > 0 && <span className="tabular-nums">{formatTokens(tokens)} tokens</span>}
      {strip.checksActed > 0 && <span className="text-warn-ink">{plural(strip.checksActed)} acted</span>}
      {strip.checksErrored > 0 && (
        <span className="text-warn-ink">{plural(strip.checksErrored)} couldn’t run</span>
      )}
    </button>
  );
}

/** What a turn with no message and no reply says in its place. */
function emptyTurnText(status: string): string {
  if (status === 'cancelled') return 'Stopped before the crew replied. Nothing was recorded.';
  return 'Ended without a reply. Nothing was recorded.';
}

/** One turn: its heading, what was asked, the reply, the strip, and (open)
 *  its steps. With `onOpen` it is a turn of the conversation panel instead:
 *  no steps, the whole turn picks its run, and the picked one is drawn as the
 *  product's selection. */
export function TurnSection({
  run,
  number,
  events: given,
  current,
  open = false,
  onToggle,
  selectedId = null,
  onSelect,
  onOpen,
}: {
  run: TurnRow;
  /** Its place in the conversation; `null` while that is not known yet. */
  number: number | null;
  /** The drawer's own events, for the turn it was opened on. */
  events?: readonly RunEventOut[];
  /** The turn the drawer was opened on: scrolled into view on arrival. */
  current: boolean;
  open?: boolean;
  onToggle?: () => void;
  /** The picked step, when it is in this turn. */
  selectedId?: string | null;
  onSelect?: (id: string) => void;
  /** The conversation panel: picking this turn opens its run. */
  onOpen?: () => void;
}) {
  const { ref, inView } = useInView<HTMLElement>('200px');
  const { events, loading } = useTurnEvents(run, given, inView || open);
  const tree = useMemo(() => numberedTree(turnTree(events ?? []), number), [events, number]);
  const said = turnReply(tree);
  // A run from before stored no reply in its trace; its output has it.
  const output = useQuery({
    queryKey: ['run-output', run.id],
    queryFn: () => getRunOutput(run.id),
    enabled: (inView || open) && events !== undefined && said === null && run.status === 'succeeded',
    staleTime: SETTLED_MS,
  });
  const answer = output.data?.ports?.main?.[0]?.json?.answer;
  const reply = said ?? (typeof answer === 'string' && answer ? answer : null);
  const failure = run.status === 'failed' ? parseRunFailure(run.error) : null;
  const asked = tree.asked ? String(tree.asked.payload.content ?? '') : null;

  useEffect(() => {
    if (current) ref.current?.scrollIntoView?.({ block: 'nearest' });
    // On arrival only: picking steps must not yank the scroll back.
  }, [current, ref]);

  return (
    <section
      ref={ref}
      aria-label={number === null ? 'This turn' : `Turn ${number}`}
      data-testid="transcript-turn"
      data-run-id={run.id}
      aria-current={onOpen && current ? 'true' : undefined}
      onClick={onOpen}
      className={cn(
        'border-b border-line px-3 py-3',
        onOpen && (current ? STEP_ROW_SELECTED : 'cursor-pointer hover:bg-nested'),
      )}
    >
      {/* One name on the left, when on the right. The run's id is for matching
          a turn to a URL or a log line, not for reading: it is the tooltip. */}
      <p className="mb-2 flex items-baseline gap-2 text-xs text-ink-3" title={`Run ${run.id}`}>
        <span className="font-semibold uppercase tracking-wide">
          {number === null ? 'This turn' : `Turn ${number}`}
        </span>
        {current && !onOpen && <Badge tone="brand">This run</Badge>}
        {run.created_at && (
          <span className="ml-auto shrink-0 tabular-nums"><Timestamp iso={run.created_at} /></span>
        )}
      </p>
      {asked !== null && (
        <p className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap rounded-lg bg-surface-2 px-3 py-2 text-sm text-ink-2">
          {asked}
        </p>
      )}
      {failure ? (
        <p className="mr-6 mt-1.5 rounded-lg border border-danger-soft bg-danger-soft px-3 py-2 text-sm text-ink-2">
          <span className="font-semibold text-danger-ink">This turn failed. </span>
          {failure.message}
        </p>
      ) : reply !== null ? (
        // The clamp is on the text, inside the padding: on the bubble itself
        // the seventh line shows through the bottom padding, cut in half.
        <div className="mr-6 mt-2 rounded-lg border border-line-2 px-3 py-2 text-sm text-ink">
          <Markdown source={reply} className="line-clamp-6" />
        </div>
      ) : isRunInFlight(run.status) ? (
        <p className="mt-1.5 text-sm text-ink-3">The crew is still working…</p>
      ) : events !== undefined && asked === null ? (
        // Nothing to show as a chat: a turn stopped (or ended) before it
        // recorded the message or a reply. Say so rather than leave a heading
        // over an empty space.
        <p className="mt-1.5 text-sm text-ink-3">{emptyTurnText(run.status)}</p>
      ) : null}
      {/* The strip and the thumbs share a line; a note, or the form for one,
          takes the rating to a line of its own (`TurnRating`). */}
      <div className="mt-1.5 flex flex-wrap items-center gap-x-1">
        <Strip
          run={run}
          tree={tree}
          loaded={events !== undefined}
          open={open}
          onToggle={onOpen ?? onToggle ?? (() => {})}
          goes={Boolean(onOpen)}
        />
        {!isRunInFlight(run.status) && (reply !== null || failure) && (
          // Rating a turn is not picking it.
          <span className="contents" onClick={(event) => event.stopPropagation()}>
            <TurnRating runId={run.id} />
          </span>
        )}
      </div>
      {open && !onOpen && (
        <div className="mt-1 border-l-2 border-line-2">
          {loading ? (
            <div className="px-3 py-1.5" aria-busy="true">
              <Skeleton className="h-4 w-2/3" />
            </div>
          ) : (
            <StepList
              nodes={tree.nodes}
              selectedId={selectedId}
              onSelect={onSelect ?? (() => {})}
              runStatus={run.status}
              label={number === null ? 'Steps of this turn' : `Steps of turn ${number}`}
            />
          )}
        </div>
      )}
    </section>
  );
}

/**
 * The conversation a crew run belongs to, beside the canvas: every turn in
 * order, the open run's turn picked. Picking another turn opens its run, so the
 * drawer under the canvas is only ever about one run and this panel is how you
 * move between them. A run in no conversation (a crew started by a trigger or
 * another flow) is a conversation of one turn.
 */
export function ConversationPanel({
  conversationId,
  runId,
  runStatus,
  events,
  onOpenRun,
}: {
  conversationId: string | null;
  /** The open run: its turn is the picked one. */
  runId: string;
  runStatus: string;
  /** The open run's events, which the editor already has. */
  events: readonly RunEventOut[] | undefined;
  onOpenRun: (runId: string) => void;
}) {
  const { rows, listed } = useConversationTurns(conversationId, runId, runStatus);
  const known = conversationId === null || listed;
  const ownIndex = rows.findIndex((row) => row.id === runId);
  const ownTurn = rows[ownIndex]?.turn ?? (known ? ownIndex + 1 : null);
  return (
    <aside
      aria-label="Thread"
      data-testid="run-conversation"
      className="flex h-full min-h-0 flex-col border-r border-line bg-surface"
    >
      {/* The Composer's header, in the thread's own hue: a mark, a name,
          and a status line. Teal, so it is never read as the Composer's violet
          or as the brand orange that marks the picked turn below. */}
      <div className="flex items-center gap-2 border-b border-line bg-gradient-to-b from-dry-run-soft to-transparent px-3 py-2.5">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-dry-run shadow-sm">
          <Spool className="h-[17px] w-[17px] text-white" strokeWidth={2.25} aria-hidden />
        </span>
        <div className="flex min-w-0 flex-1 flex-col justify-center overflow-hidden leading-tight">
          {/* A crew runs as a chat, or once, as a workflow's agent step or off
              a trigger. Either is a thread: the status line says which. */}
          <span className="truncate text-sm font-extrabold text-ink">Thread</span>
          <span className="truncate text-xs font-bold text-dry-run-ink">
            {conversationId === null
              ? 'Ran once · not a chat'
              : rows.length === 1
                ? 'Chat · 1 turn'
                : ownTurn !== null
                  ? `Chat · turn ${ownTurn} of ${rows.length} · pick a turn to see its run`
                  : `Chat · ${rows.length} turns · pick a turn to see its run`}
          </span>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {rows.map((row, index) => (
          <TurnSection
            key={row.id}
            run={row}
            number={conversationId === null ? null : (row.turn ?? (known ? index + 1 : null))}
            events={row.id === runId ? events : undefined}
            current={row.id === runId}
            onOpen={() => {
              if (row.id !== runId) onOpenRun(row.id);
            }}
          />
        ))}
      </div>
    </aside>
  );
}
