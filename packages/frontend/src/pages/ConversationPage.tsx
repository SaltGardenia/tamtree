/**
 * /conversations/:id — one chat, read as one conversation.
 * A chat leaves one run per turn, and a turn's answer depends on the
 * turns before it, so reading one turn at a time on `/runs/:id` is reading a
 * conversation through a keyhole. This is where it is read; `/runs/:id` stays
 * the page one turn is debugged on, and every turn marker links there.
 *
 * **Read-only by construction.** It renders the editor's chat bubbles with no
 * input bar, so there is nothing to type into and no band to explain why. The
 * one action is on a failed latest turn: **Retry from where it failed**,
 * which resumes that turn as a new run.
 *
 * Where each line comes from (server `GET /api/conversations/{id}`): the
 * person's words and the crew's mid-turn questions are persisted trace
 * events; the crew's answer is the turn's own output. A turn past trace
 * retention keeps its answer and loses its messages, and says so.
 *
 * The latest turn may still be running. Its answer is streamed as tokens
 * arrive and the conversation is refetched when it ends.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Gauge,
  GitBranch,
  MessagesSquare,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { RunStatusBadge, startedByLabel } from '../components/runs/RunStatusBadge';
import { TurnRunPane } from '../components/runs/TurnRunPane';
import { costLabel, costNote } from '../components/runs/run-usage';
import { turnStrip, turnTree } from '../components/runs/step-tree';
import { turnFacts } from '../components/runs/turn-facts';
import {
  Badge,
  Button,
  buttonClass,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  IdentityTile,
  MetaBar,
  PageHeader,
  RailEmpty,
  RailStat,
  RailWidget,
  Section,
  Skeleton,
  StatusDot,
  Timestamp,
} from '../components/ui';
import {
  AssistantBubble,
  AwaitingBanner,
  RunBanner,
  UserBubble,
} from '../editor/chat/ChatBubbles';
import { isRunInFlight } from '../editor/run/use-editor-run';
import { useRunStream } from '../hooks/useRunStream';
import { usePageHeader } from '../layouts/AppShell';
import { ApiError } from '../lib/api/api';
import { retryConversationTurn } from '../lib/api/conversations';
import {
  getConversation,
  getRunEvents,
  type StudioConversation,
  type StudioRun,
  type TranscriptEntry,
} from '../lib/api/flows';
import { chatTurnsLabel, conversationCrumb, turnLabel } from '../lib/run-grouping';
import { TrustStatusBadge, hasTrustBadge } from '../trust/TrustStatusBadge';

const MOVING = new Set(['queued', 'running']);

/** The DOM id a rail dot jumps to. */
const turnAnchor = (turn: number) => `turn-${turn}`;

export function ConversationPage() {
  const { id = '' } = useParams();
  const query = useInfiniteQuery({
    queryKey: ['conversation', id],
    queryFn: ({ pageParam }) => getConversation(id, pageParam ?? undefined),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_before_turn,
    enabled: Boolean(id),
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 2,
  });
  /* The trail names the chat by the flow it runs, as the run page's trail
     does for a turn of it — `Runs › Support crew (conversation)`. */
  usePageHeader({
    title: conversationCrumb(query.data?.pages[0]?.flow_name),
    icon: Gauge,
    back: '/runs',
  });

  if (query.isLoading) return <ConversationSkeleton />;
  if (query.isError || !query.data) {
    if (query.error instanceof ApiError && query.error.status === 404) {
      return (
        <div className={DETAIL_PAGE_FRAME}>
          <EmptyState
            title="This conversation doesn’t exist."
            detail="It may have been deleted, or the link is from another workspace."
            action={
              <Link to="/runs" className="mt-4 inline-block text-sm font-medium text-brand-ink">
                Back to Runs
              </Link>
            }
          />
        </div>
      );
    }
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this conversation.</p>
        <Button variant="ghost" onClick={() => void query.refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  // Pages come newest first; a chat reads oldest first.
  const pages = [...query.data.pages].reverse();
  const head = query.data.pages[0];
  return (
    <ConversationView
      head={head}
      turns={pages.flatMap((page) => page.turns)}
      transcript={pages.flatMap((page) => page.transcript)}
      trimmed={new Set(pages.flatMap((page) => page.trimmed_run_ids))}
      hasEarlier={query.hasNextPage}
      loadingEarlier={query.isFetchingNextPage}
      onLoadEarlier={() => void query.fetchNextPage()}
      onTurnEnded={() => void query.refetch()}
    />
  );
}

function ConversationView({
  head,
  turns,
  transcript,
  trimmed,
  hasEarlier,
  loadingEarlier,
  onLoadEarlier,
  onTurnEnded,
}: {
  head: StudioConversation;
  turns: StudioRun[];
  transcript: TranscriptEntry[];
  trimmed: ReadonlySet<string>;
  hasEarlier: boolean;
  loadingEarlier: boolean;
  onLoadEarlier: () => void;
  onTurnEnded: () => void;
}) {
  const navigate = useNavigate();
  const latest = turns.at(-1);
  const live = latest && MOVING.has(latest.status) ? latest : null;
  const streamed = useStreamedAnswer(live?.id ?? null, onTurnEnded);
  const byRun = groupByRun(transcript);
  const retry = useTurnRetry(head.conversation_id, onTurnEnded);
  const who = head.end_user_name ?? (head.end_user_id ? 'End user' : 'Manual test');
  /* The turn whose run is open in place. One at a time: each pane is the
     height of a run page's step pane, and two open would push the transcript
     they explain off the screen. */
  const [openTurn, setOpenTurn] = useState<string | null>(null);
  /* The rail's turn row opens that turn's run in place and brings it into
     view. A bare `#turn-n` jump did nothing visible whenever the turn was
     already on screen — always, on a one-turn chat — so the click read as
     broken; it only moved the page once an open pane had made it taller.
     Opens, never toggles: a row that closes an open pane on its second click
     reads as the same bug. */
  const openTurnFromRail = useCallback((run: StudioRun) => {
    setOpenTurn(run.id);
    // After the pane has rendered, so the scroll lands on the turn's final layout.
    requestAnimationFrame(() => {
      const smooth = !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      document
        .getElementById(turnAnchor(run.turn ?? 0))
        ?.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
    });
  }, []);

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/runs', label: 'Runs' }}
          eyebrow={
            <MetaBar
              items={[
                latest ? (
                  <StatusDot
                    key="status"
                    tone={latest.status === 'failed' ? 'danger' : live ? 'running' : 'good'}
                    label={live ? 'Turn running' : `Latest turn ${latest.status}`}
                  />
                ) : null,
                <Badge key="chip" tone="neutral">
                  {chatTurnsLabel(head.turn_count)}
                </Badge>,
                who,
                <span key="active">
                  Last active <Timestamp iso={head.last_active_at} format="relative" />
                </span>,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={head.flow_id} label={head.flow_name} />
              {head.flow_name}
            </span>
          }
          lede="Every turn of this chat, in order. Open a turn to debug it on its own."
          actions={
            <Button
              icon={<GitBranch className="h-4 w-4" aria-hidden />}
              onClick={() => void navigate(`/flows/${head.flow_id}/edit`)}
            >
              {/* The run page's word for the same place. */}
              Open workflow
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={MessagesSquare}
              title="Transcript"
              description="What was said, turn by turn. Each turn is one run; Run details opens its steps here."
              count={<>· {head.turn_count === 1 ? '1 turn' : `${head.turn_count} turns`}</>}
            >
              <div className="flex flex-col gap-2.5 p-5">
                {hasEarlier && (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="self-center"
                    onClick={onLoadEarlier}
                    disabled={loadingEarlier}
                  >
                    {loadingEarlier ? 'Loading…' : 'Load earlier turns'}
                  </Button>
                )}
                {turns.length === 0 && (
                  <EmptyState
                    title="Nothing has been said yet."
                    detail="This conversation was opened but never written to."
                  />
                )}
                {turns.map((run) => (
                  <TurnBlock
                    key={run.id}
                    run={run}
                    entries={byRun.get(run.id) ?? []}
                    trimmed={trimmed.has(run.id)}
                    streamed={run.id === live?.id ? streamed : null}
                    retry={run === latest && run.status === 'failed' ? retry : undefined}
                    open={openTurn === run.id}
                    onToggle={() => setOpenTurn((current) => (current === run.id ? null : run.id))}
                  />
                ))}
              </div>
            </Section>
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <RailWidget icon={Gauge} label="Totals" right="All turns">
              <RailStat label="Turns" value={<span className="tabular-nums">{head.turn_count}</span>} />
              <RailStat
                label="Failed"
                value={<span className="tabular-nums">{head.failed_turns}</span>}
              />
              <RailStat
                label="Cost"
                /* Every turn's counts, summed by the server, so this says
                   what the run pages say rather than `free` for an unpriced chat. */
                value={<span className="tabular-nums">{costLabel(head)}</span>}
              />
              <RailStat
                label="Tokens"
                value={
                  <span className="tabular-nums">
                    {head.tokens_in.toLocaleString()} in · {head.tokens_out.toLocaleString()} out
                  </span>
                }
              />
            </RailWidget>
            <RailWidget icon={MessagesSquare} label="Turns" right="Oldest first">
              {turns.length === 0 ? (
                <RailEmpty>No turns yet</RailEmpty>
              ) : (
                <TurnList turns={turns} onOpen={openTurnFromRail} />
              )}
            </RailWidget>
          </div>
        </div>
      </div>
    </div>
  );
}

/** One turn: its lines, then the marker that says how it went and opens it. */
/** Answer delivery: retry a failed latest turn, then refetch so the new
 *  run appears as the latest turn and streams. */
function useTurnRetry(conversationId: string, onStarted: () => void): TurnRetry {
  const [state, setState] = useState<{ pending: boolean; error: string | null }>({
    pending: false,
    error: null,
  });
  const run = useCallback(
    (runId: string) => {
      setState({ pending: true, error: null });
      retryConversationTurn(conversationId, runId).then(
        () => {
          setState({ pending: false, error: null });
          onStarted();
        },
        (cause: unknown) =>
          setState({
            pending: false,
            error: cause instanceof Error ? cause.message : 'Couldn’t retry this turn.',
          }),
      );
    },
    [conversationId, onStarted],
  );
  return { run, ...state };
}

interface TurnRetry {
  run: (runId: string) => void;
  pending: boolean;
  error: string | null;
}

function TurnBlock({
  run,
  entries,
  trimmed,
  streamed,
  retry,
  open,
  onToggle,
}: {
  run: StudioRun;
  entries: TranscriptEntry[];
  trimmed: boolean;
  streamed: string | null;
  retry?: TurnRetry;
  open: boolean;
  onToggle: () => void;
}) {
  const turn = run.turn ?? 0;
  const answered = entries.some((entry) => entry.kind === 'answer');
  return (
    <div id={turnAnchor(turn)} className="flex scroll-mt-24 flex-col gap-2.5">
      {trimmed && (
        <p className="self-center text-xs text-ink-3">Transcript no longer kept for this turn.</p>
      )}
      {entries.map((entry, index) => (
        <TranscriptLine
          key={`${entry.kind}-${entry.seq ?? 'end'}`}
          entry={entry}
          answered={
            entry.kind === 'question' &&
            entries.slice(index + 1).some((later) => later.kind === 'user')
          }
          retry={retry ? { ...retry, run: () => retry.run(run.id) } : undefined}
        />
      ))}
      {retry?.error && <p className="self-start text-xs text-danger-ink">{retry.error}</p>}
      {streamed !== null && <AssistantBubble content={streamed} streaming />}
      {!answered && run.status === 'succeeded' && !trimmed && (
        <p className="self-start text-xs text-ink-3">
          This turn’s answer wasn’t kept — it finished before answers were saved.
        </p>
      )}
      <TurnFooter run={run} open={open} onToggle={onToggle} />
      {open && <TurnRunPane run={run} />}
    </div>
  );
}

function TranscriptLine({
  entry,
  answered = false,
  retry,
}: {
  entry: TranscriptEntry;
  /** A `question` a later line in its turn replied to. */
  answered?: boolean;
  retry?: { run: () => void; pending: boolean };
}) {
  switch (entry.kind) {
    case 'user':
      if (entry.decision) {
        return (
          <p className="self-end text-xs font-medium text-ink-2">
            {decisionLabel(entry.decision)}
            {entry.text && `: “${entry.text}”`}
          </p>
        );
      }
      return <UserBubble content={entry.text} />;
    case 'answer':
      return <AssistantBubble content={entry.text} />;
    case 'question':
      // The banner the editor showed when the crew asked, kept in place.
      return (
        <AwaitingBanner
          state={{
            kind: entry.question_kind === 'approval' ? 'approval' : 'input',
            prompt: entry.text,
            pendingTool: null,
            nodeId: null,
          }}
          answered={answered ? {} : undefined}
        />
      );
    case 'error':
      // Inline, at the point where the conversation broke.
      return (
        <RunBanner
          status="failed"
          message={entry.text}
          onRetry={retry?.run}
          retrying={retry?.pending}
        />
      );
    case 'notice':
      return <p className="self-center text-xs text-ink-3">{entry.text}</p>;
    default:
      return null;
  }
}

function decisionLabel(decision: string): string {
  if (decision === 'approve') return 'Approved';
  if (decision === 'reject') return 'Rejected';
  if (decision === 'edit') return 'Approved with edits';
  return decision;
}

/** A turn's foot. Its number, how it went, and the facts a reader scans a
 *  chat for (who was asked, steps, tokens, time, checks, cost), then a real
 *  **Run details** button that opens the turn's steps in place, with
 *  "Open full page" beside it while they are open. Before,
 *  this was a grey `Open run →` link and the turn said only status, cost and
 *  duration. */
function TurnFooter({
  run,
  open,
  onToggle,
}: {
  run: StudioRun;
  open: boolean;
  onToggle: () => void;
}) {
  const moving = MOVING.has(run.status);
  const strip = useTurnStrip(run);
  const facts = turnFacts(run, strip);
  const label = turnLabel(run.turn) ?? 'Turn';
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 self-stretch border-t border-line pt-2 text-xs text-ink-3">
      <span className="font-semibold text-ink-2">{label}</span>
      <RunStatusBadge dense status={run.status} />
      {hasTrustBadge(run.trust_status) && <TrustStatusBadge status={run.trust_status} />}
      <ul className="contents" aria-label={`${label} facts`}>
        {facts.map((fact) => (
          <li key={fact.key} className="tabular-nums before:mr-2 before:content-['·']">
            {fact.text}
          </li>
        ))}
        {!moving && (
          <li className="tabular-nums before:mr-2 before:content-['·']" title={costNote(run)}>
            {costLabel(run)}
          </li>
        )}
      </ul>
      <span className="ml-auto flex items-center gap-2">
        {startedByLabel(run)}
        {open && (
          <Link to={`/runs/${run.id}`} className={buttonClass({ variant: 'ghost', size: 'sm' })}>
            <ExternalLink className="h-4 w-4" aria-hidden />
            Open full page
          </Link>
        )}
        <Button
          variant="secondary"
          size="sm"
          aria-expanded={open}
          aria-label={`${label}, ${run.status}: ${open ? 'hide' : 'show'} run details`}
          icon={
            open ? (
              <ChevronDown className="h-4 w-4" aria-hidden />
            ) : (
              <ChevronRight className="h-4 w-4" aria-hidden />
            )
          }
          onClick={onToggle}
        >
          Run details
        </Button>
      </span>
    </div>
  );
}

/** Who a turn asked and what its checks did, from its trace (`turnStrip`, as
 *  the run page's crew tile reads it). Null until the trace is read. Polled
 *  while the turn moves, and read once more when it stops, so the last
 *  delegation and the closing checks are in it. */
function useTurnStrip(run: StudioRun) {
  const moving = isRunInFlight(run.status);
  const events = useQuery({
    queryKey: ['run-events', run.id],
    queryFn: () => getRunEvents(run.id),
    refetchInterval: moving ? 5_000 : false,
  });
  const wasMoving = useRef(moving);
  const { refetch } = events;
  useEffect(() => {
    if (wasMoving.current && !moving) void refetch();
    wasMoving.current = moving;
  }, [moving, refetch]);
  const items = events.data?.items;
  return useMemo(() => (Array.isArray(items) ? turnStrip(turnTree(items)) : null), [items]);
}

/** The rail's turns, oldest first: one row each with its number, when it
 *  started and how it went, opening the turn's run in the transcript.: this
 *  was one coloured dot per turn, which named nothing until hovered. */
function TurnList({ turns, onOpen }: { turns: StudioRun[]; onOpen: (run: StudioRun) => void }) {
  return (
    <div>
      {turns.map((run) => (
        <RailStat
          key={run.id}
          label={
            /* Still a real link to the anchor, so a modified click or "copy link"
               behaves as one; a plain click opens the turn's run (`onOpen`). */
            <a
              href={`#${turnAnchor(run.turn ?? 0)}`}
              onClick={(e) => {
                if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                e.preventDefault();
                onOpen(run);
              }}
              className="font-medium text-ink hover:text-brand-ink hover:underline"
            >
              {turnLabel(run.turn) ?? 'Turn'}
              <span className="font-normal text-ink-3"> · <Timestamp iso={run.created_at} format="relative" /></span>
            </a>
          }
          value={<RunStatusBadge dense status={run.status} />}
        />
      ))}
    </div>
  );
}

/** The running turn's answer so far, from its token stream. `null` while no
 *  turn is running. Calls `onEnded` once the turn finishes, so the page
 *  refetches the answer it kept. */
function useStreamedAnswer(runId: string | null, onEnded: () => void): string | null {
  const [text, setText] = useState<{ runId: string; value: string } | null>(null);
  const onEvent = useCallback(
    (data: unknown) => {
      if (!runId || typeof data !== 'object' || data === null) return;
      const event = data as { event?: string; delta?: string; member?: string | null };
      // The lead's tokens are the answer; a member's are its own work.
      if (event.event !== 'token' || event.member || typeof event.delta !== 'string') return;
      const delta = event.delta;
      setText((was) => ({
        runId,
        value: (was?.runId === runId ? was.value : '') + delta,
      }));
    },
    [runId],
  );
  useRunStream(runId, { onEvent, onTerminal: onEnded });
  if (!runId) return null;
  return text?.runId === runId ? text.value : '';
}

function groupByRun(transcript: TranscriptEntry[]): Map<string, TranscriptEntry[]> {
  const byRun = new Map<string, TranscriptEntry[]>();
  for (const entry of transcript) {
    const list = byRun.get(entry.run_id) ?? [];
    list.push(entry);
    byRun.set(entry.run_id, list);
  }
  return byRun;
}

function ConversationSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME} aria-busy="true">
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-24 w-full" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-8 w-48" />
            <Skeleton className="h-16 w-2/3 self-end" />
            <Skeleton className="h-24 w-3/4" />
            <Skeleton className="h-16 w-2/3 self-end" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-36 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}
