/**
 * Every execution of this workflow, newest first — the drawer's list view.
 *
 * **Why a list in here at all**, when `/runs?flow=<id>` already ships a fuller
 * one: leaving the editor to pick a run costs the canvas position, the
 * selection and the build-and-test loop. So this is deliberately *thin* — it
 * reuses `/runs`'s components and vocabulary wholesale and links out to it for
 * everything it does not do.
 *
 * **Drawer density, page components.** The reuse is of the components and the
 * vocabulary, not of the page's *scale*: this list shares a 300px drawer with
 * the run view, and the execution tree next door runs 12px type on 26px rows.
 * So every shared part here is asked for at `dense` — one type scale across
 * both halves of the drawer, and `/runs` untouched at its own.
 *
 * **No sort control.** The source is keyset-paginated newest-first; a sort
 * over the one page in hand misrepresents the set, and an honest one needs a
 * server `order` param plus a per-column cursor. `RunsPage.tsx` documents the
 * same trade-off from the other side. Newest-first, and "See all in Runs →" is
 * the escape hatch.
 *
 * **A crew's list is its conversations.** Each row is named by the
 * chat's first message — the same name the Test panel's history list gives it
 * — with its turns, last activity and cost. Picking the row expands it in
 * place to its runs, every turn oldest first, and picking one of those opens
 * the run view, pinning that run exactly as picking a run does — so `?run=`
 * links keep working. "Open conversation" opens the conversation view
 * in a new tab and leaves the canvas where it is. Per-run columns a chat has
 * no single figure for (duration, steps) are not drawn as a column of dashes.
 */

import { ArrowRight, ChevronRight, CornerDownRight, ExternalLink } from 'lucide-react';
import { Fragment, useEffect, useState } from 'react';
import { Link } from 'react-router';

import {
  RUN_STATUS_CHOICES,
  RUN_TRUST_CHOICES,
  RUN_WINDOWS,
  RUN_WINDOW_DEFAULT_DAYS,
} from '../../components/runs/run-filters';
import {
  Button,
  EmptyState,
  FilterBar,
  FilterChip,
  Input,
  Pager,
  Table,
  TableSkeleton,
  Td,
  Th,
  Tr,
  TdDate,
} from '../../components/ui';
import { RunFailureChip } from '../../components/runs/RunFailureBanner';
import { RunStatusBadge, startedByLabel } from '../../components/runs/RunStatusBadge';
import {
  formatDuration,
  formatTokens,
  formatRunVersion,
  formatUsd,
  runDurationMs,
} from '../../lib/ui/format';
import type { StudioConversationGroup, StudioRun } from '../../lib/api/flows';
import { parseRunFailure } from '../../lib/run-errors';
import { matchCountLabel, turnLabel, useConversationTurns } from '../../lib/run-grouping';
import { cn } from '../../lib/ui/utils';
import { conversationName } from '../chat/history';
import { shortRunId } from '../run/use-editor-run';
import { runDetailText, runRowTone } from './run-list';
import { LiveHereBadge, RunRow } from './RunRow';
import type { RunListController } from './useRunList';

export interface RunListViewProps {
  flowId: string;
  list: RunListController;
  /** The run the editor is showing, so its row can say so. */
  pinnedRunId: string | null;
  /** The run this editor started and is executing (a workflow's test run),
   *  so its row can say it is the one running here. */
  liveRunId?: string | null;
  /** The conversations open in this editor's Try it chat (a crew's), so
   *  their rows can say so. */
  liveConversationIds?: readonly string[];
  onSelect: (runId: string) => void;
  /** Whether this workflow has a Run button at all. A crew has none — the
   *  backend 409s a crew test run — so telling its author to press one would
   *  be advice they cannot take. Their runs arrive from chat and triggers, and
   *  land here just the same.
   *
   *  The false branch used to say only *"Every execution of this
   *  workflow lands here"* — true, and useless. It is the one empty state whose
   *  reader has no idea how to stop it being empty, so it now names the route
   *  they do have (the dock's Test panel) instead of only the one they don't.
   *  Phrased as the capability rather than as "the crew", because that is what
   *  this flag is: a workflow that grows a Run button gets the other line. */
  canTestRun?: boolean;
}

/** The run table is nine columns wide; the crew's conversation table
 *  ten, with Tokens. */
const COLUMNS = 9;
const CREW_COLUMNS = 10;

/** How long typing settles before the search is asked. */
const SEARCH_DEBOUNCE_MS = 300;

export function RunListView({
  flowId,
  list,
  pinnedRunId,
  liveRunId = null,
  liveConversationIds = [],
  onSelect,
  canTestRun = false,
}: RunListViewProps) {
  const { filters } = list;
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const toggleExpanded = (id: string) =>
    setExpanded((open) => {
      const next = new Set(open);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const activeCount =
    (filters.status ? 1 : 0) +
    (filters.trust ? 1 : 0) +
    (filters.since !== RUN_WINDOW_DEFAULT_DAYS ? 1 : 0);
  /* The box answers each keystroke; the list is asked once typing
     settles. Reset from the URL when it changes underneath (Clear, Back). */
  const [search, setSearch] = useState(filters.query);
  useEffect(() => setSearch(filters.query), [filters.query]);
  const { setQuery } = filters;
  useEffect(() => {
    if (search.trim() === filters.query) return;
    const timer = window.setTimeout(() => setQuery(search), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [search, filters.query, setQuery]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* The same components, the same vocabulary and the same URL-param
          store `/runs` uses — prefixed here (`?runStatus=`…) so a filtered
          drawer is still a link, and so none of them can collide with `?run=`
          or `?node=`. */}
      <div className="flex min-h-[30px] shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-2.5 py-1">
        {list.grouped && (
          <Input
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search what was said"
            aria-label="Search conversations"
            className="h-[22px] max-w-[16rem] flex-1 px-2 text-xs"
          />
        )}
        {/* Status pinned; Checks and Time range behind `+ Filter`, as on
            `/runs` — and shown whenever the URL has them set. */}
        <FilterBar
          dense
          onClear={activeCount > 0 ? filters.clear : undefined}
          more={[
            {
              id: 'trust',
              label: 'Checks',
              active: Boolean(filters.trust),
              onRemove: () => filters.setTrust(''),
              chip: (
                <FilterChip
                  dense
                  label={
                    RUN_TRUST_CHOICES.find((choice) => choice.value === filters.trust)?.label ??
                    'Checks'
                  }
                  options={RUN_TRUST_CHOICES}
                  selected={filters.trust || undefined}
                  defaultValue=""
                  onSelect={filters.setTrust}
                />
              ),
            },
            {
              id: 'since',
              label: 'Time range',
              active: filters.since !== RUN_WINDOW_DEFAULT_DAYS,
              onRemove: () => filters.setSince(String(RUN_WINDOW_DEFAULT_DAYS)),
              chip: (
                <FilterChip
                  dense
                  label={
                    RUN_WINDOWS.find((entry) => entry.days === filters.since)?.label ?? 'Time range'
                  }
                  options={RUN_WINDOWS.map((entry) => ({
                    value: entry.days === null ? '' : String(entry.days),
                    label: entry.label,
                  }))}
                  selected={filters.since === null ? '' : String(filters.since)}
                  // 30 days is the resting window, so the chip only lights when you move it.
                  defaultValue={String(RUN_WINDOW_DEFAULT_DAYS)}
                  onSelect={filters.setSince}
                />
              ),
            },
          ]}
        >
          <FilterChip
            dense
            label={
              RUN_STATUS_CHOICES.find((choice) => choice.value === filters.status)?.label ?? 'Status'
            }
            options={RUN_STATUS_CHOICES}
            selected={filters.status || undefined}
            defaultValue=""
            onSelect={filters.setStatus}
          />
        </FilterBar>
      </div>

      <div className="min-h-0 flex-1 overflow-auto">
        {/* An error keeps whatever rows it had. Blanking the table because one
            refetch failed throws away the thing the reader was looking at, and
            they can see for themselves that it has stopped updating. */}
        {list.error && (
          <p className="flex items-center gap-2 border-b border-line bg-danger-soft px-3 py-1.5 text-xs text-danger-ink">
            Couldn’t load this workflow’s runs.
            <Button
              variant="ghost"
              size="sm"
              className="h-[22px] px-2 text-xs font-bold"
              onClick={list.refetch}
            >
              Retry
            </Button>
          </p>
        )}

        {list.loading && (
          <TableSkeleton
            dense
            className="m-2.5"
            rows={5}
            columns={list.grouped ? CREW_COLUMNS : COLUMNS}
          />
        )}

        {!list.loading &&
          list.items.length === 0 &&
          !list.hasStaleRows &&
          (filters.active ? (
            /* "Nothing matched" is a different problem from "nothing exists",
               and telling someone to press Run would be wrong advice. */
            <EmptyState
              dense
              className="m-2.5"
              variant="results"
              title={list.grouped ? 'No conversations match these filters.' : 'No runs match these filters.'}
              detail="Try a wider time range, or clear them."
              action={
                <Button size="sm" variant="secondary" onClick={filters.clear}>
                  Clear filters
                </Button>
              }
            />
          ) : (
            <EmptyState
              dense
              className="m-2.5"
              title={list.grouped ? 'No conversations yet.' : 'No runs yet.'}
              detail={
                canTestRun
                  ? 'Press Plan run — every execution of this workflow lands here.'
                  : 'Send a message from the Test panel — every execution of this workflow lands here, along with anything a trigger starts.'
              }
            />
          ))}

        {list.items.length > 0 && !list.grouped && (
          <Table dense aria-label="Runs of this workflow">
            <thead>
              <Tr>
                <Th fit>Status</Th>
                <Th>Run</Th>
                <Th fit>Version</Th>
                <Th fit>Started</Th>
                <Th fit numeric>Duration</Th>
                <Th fit numeric>Steps</Th>
                <Th fit>Started by</Th>
                <Th>Detail</Th>
                <Th fit aria-label="Open" />
              </Tr>
            </thead>
            <tbody>
              {list.items.map((item) =>
                item.kind === 'run' ? (
                  <RunRow
                    key={item.run.id}
                    run={item.run}
                    pinned={item.run.id === pinnedRunId}
                    live={item.run.id === liveRunId}
                    onSelect={onSelect}
                  />
                ) : null,
              )}
            </tbody>
          </Table>
        )}

        {list.items.length > 0 && list.grouped && (
          <Table dense aria-label="Conversations of this workflow">
            <thead>
              <Tr>
                <Th fit>Status</Th>
                <Th>Conversation</Th>
                <Th fit numeric>Turns</Th>
                <Th fit>Version</Th>
                <Th fit>Last active</Th>
                <Th fit numeric>Cost</Th>
                <Th fit numeric>Tokens</Th>
                <Th fit>Started by</Th>
                <Th>Detail</Th>
                <Th fit aria-label="Open" />
              </Tr>
            </thead>
            <tbody>
              {list.items.map((item) =>
                item.kind === 'run' ? (
                  /* A run outside any chat — a trigger's, say — is still one
                     row of the crew's list, in the same columns. */
                  <CrewRunRow
                    key={item.run.id}
                    run={item.run}
                    pinned={item.run.id === pinnedRunId}
                    live={item.run.id === liveRunId}
                    onSelect={onSelect}
                  />
                ) : (
                  <Fragment key={item.conversation.conversation_id}>
                    <ConversationRow
                      group={item.conversation}
                      expanded={expanded.has(item.conversation.conversation_id)}
                      live={liveConversationIds.includes(item.conversation.conversation_id)}
                      onToggle={() => toggleExpanded(item.conversation.conversation_id)}
                      matchCount={matchCountLabel(item.conversation, {
                        status: filters.status,
                        trustStatus: filters.trust,
                      })}
                    />
                    {expanded.has(item.conversation.conversation_id) && (
                      <ConversationTurns
                        conversationId={item.conversation.conversation_id}
                        pinnedRunId={pinnedRunId}
                        onSelect={onSelect}
                      />
                    )}
                  </Fragment>
                ),
              )}
            </tbody>
          </Table>
        )}
      </div>

      <div className="flex h-[30px] shrink-0 items-center justify-between border-t border-line pl-3">
        {/* Everything this list deliberately does not do lives one click
            away, on the page that already does it. */}
        <Link
          to={`/runs?flow=${flowId}`}
          className="inline-flex items-center gap-1 text-xs font-bold text-brand-ink hover:underline"
        >
          See all in Runs
          <ArrowRight className="h-3 w-3" aria-hidden />
        </Link>
        {/* Prev/Next, never numbered pages — the source is keyset and has
            no honest total to page against. */}
        <Pager
          dense
          bare
          onPrev={list.prev}
          onNext={list.next}
          hasPrev={list.hasPrev}
          hasNext={list.hasNext}
          loading={list.isFetching}
        />
      </div>
    </div>
  );
}

/** The offer, for a run or a chat that rose above the anchor. */
/**
 * A whole chat as one row of the crew's list. The status is the
 * **latest** turn's. Picking the row shows its runs underneath: a
 * conversation is opened by choosing which of its runs to look at, not by
 * jumping to one, and it is not a run itself, so it has nothing to pin. The
 * last cell opens the conversation view in a new tab.
 */
function ConversationRow({
  group,
  expanded,
  live,
  onToggle,
  matchCount,
}: {
  group: StudioConversationGroup;
  expanded: boolean;
  live: boolean;
  onToggle: () => void;
  matchCount: string | null;
}) {
  const latest = group.latest;
  const name = conversationName(group);
  const failure = latest.status === 'failed' ? parseRunFailure(latest.error) : null;
  // Under a filter, why the chat is listed; otherwise what went wrong in it.
  const detail = matchCount ?? conversationDetail(group);
  return (
    <Tr
      interactive
      aria-expanded={expanded}
      aria-label={`Conversation: ${name}`}
      onClick={onToggle}
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        onToggle();
      }}
    >
      <Td fit tone={runRowTone(latest.status)}>
        <span className="flex flex-wrap items-center gap-1.5">
          <RunStatusBadge dense status={latest.status} />
          {failure && <RunFailureChip dense failure={failure} />}
        </span>
      </Td>
      <Td className="w-[40%] max-w-0">
        <span className="flex min-w-0 items-center gap-1.5">
          <ChevronRight
            aria-hidden
            className={cn(
              'h-3.5 w-3.5 shrink-0 text-ink-3 transition-transform duration-short ease-standard',
              expanded && 'rotate-90',
            )}
          />
          <span title={name} className="truncate font-semibold text-ink">
            {name}
          </span>
          {live && <LiveHereBadge />}
        </span>
        {/* The chat is named by its first message; what the crew last
            said is the other half of "which chat was this". */}
        {group.last_reply && (
          <span title={group.last_reply} className="block truncate pl-5 text-ink-3">
            {group.last_reply}
          </span>
        )}
      </Td>
      <Td fit numeric className="text-ink-2">
        {group.turns}
      </Td>
      <Td fit
        className={cn('whitespace-nowrap', latest.flow_version > 0 ? 'text-ink-2' : 'text-ink-3')}
      >
        {formatRunVersion(latest.flow_version)}
      </Td>
      <TdDate iso={group.last_active_at} className="text-ink-3" />
      <Td fit numeric className="whitespace-nowrap text-ink-2">
        {formatUsd(group.total_cost_usd)}
      </Td>
      <Td fit numeric className="whitespace-nowrap text-ink-2">
        {formatTokens(group.tokens_in + group.tokens_out)}
      </Td>
      <Td fit className="whitespace-nowrap text-ink-2">{startedByLabel(latest)}</Td>
      {/* Room for "1 failed · 1 flagged": the conversation cell takes what is
          left, and a count cut to "1 fla…" says nothing. */}
      <Td className="min-w-[8.5rem] max-w-0">
        <span title={detail ?? undefined} className="block truncate text-ink-3">
          {detail}
        </span>
      </Td>
      <Td fit numeric className="w-6" onClick={(event) => event.stopPropagation()}>
        <a
          href={`/conversations/${group.conversation_id}`}
          target="_blank"
          rel="noreferrer"
          aria-label="Open conversation"
          title="Open conversation"
          className="ml-auto flex items-center justify-center rounded-btn p-0.5 text-ink-3 hover:bg-hover hover:text-ink"
        >
          <ExternalLink className="h-3.5 w-3.5" aria-hidden />
        </a>
      </Td>
    </Tr>
  );
}

/** Whether any turn broke or was flagged by the guardrails — the latest's
 *  status cannot say — and how its turns were rated. Counts only: the
 *  Turns column beside it is the "of". */
export function conversationDetail(group: StudioConversationGroup): string | null {
  const parts = [
    group.failed_turns > 0 ? `${group.failed_turns} failed` : null,
    (group.flagged_turns ?? 0) > 0 ? `${group.flagged_turns} flagged` : null,
    // Each turn's newest thumb, a builder's or an end user's.
    (group.rated_up ?? 0) > 0 ? `${group.rated_up} 👍` : null,
    (group.rated_down ?? 0) > 0 ? `${group.rated_down} 👎` : null,
  ].filter((part) => part !== null);
  return parts.length > 0 ? parts.join(' · ') : null;
}

/**
 * One run in the crew's conversation columns: a turn under an expanded chat
 * (indented, marked ⤷), or a run that belongs to no chat. Its own duration and
 * steps go in Detail, since the table has no per-run columns for them.
 */
function CrewRunRow({
  run,
  pinned,
  live = false,
  onSelect,
  turnRow = false,
}: {
  run: StudioRun;
  pinned: boolean;
  live?: boolean;
  onSelect: (runId: string) => void;
  turnRow?: boolean;
}) {
  const turn = turnLabel(run.turn);
  const failure = run.status === 'failed' ? parseRunFailure(run.error) : null;
  const detail = runDetailText(run);
  return (
    <Tr
      interactive
      aria-current={pinned ? 'true' : undefined}
      className={cn(pinned && 'bg-brand-soft-2')}
      onClick={() => onSelect(run.id)}
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        onSelect(run.id);
      }}
    >
      <Td fit tone={runRowTone(run.status)}>
        <span className="flex flex-wrap items-center gap-1.5">
          <RunStatusBadge dense status={run.status} />
          {failure && <RunFailureChip dense failure={failure} />}
        </span>
      </Td>
      <Td className="whitespace-nowrap text-ink-2">
        <span className={cn('flex items-center gap-1.5', turnRow && 'pl-5')}>
          {turnRow && <CornerDownRight className="h-3 w-3 shrink-0 text-ink-3" aria-hidden />}
          {turn && <span>{turn}</span>}
          <span className="font-mono">#{shortRunId(run.id)}</span>
          {live && <LiveHereBadge />}
        </span>
      </Td>
      <Td numeric className="text-ink-3">
        {turnRow ? null : '—'}
      </Td>
      <Td fit className={cn('whitespace-nowrap', run.flow_version > 0 ? 'text-ink-2' : 'text-ink-3')}>
        {formatRunVersion(run.flow_version)}
      </Td>
      <TdDate iso={run.created_at} className="text-ink-3" />
      <Td fit numeric className="whitespace-nowrap text-ink-3">
        {formatUsd(run.total_cost_usd)}
      </Td>
      <Td fit numeric className="whitespace-nowrap text-ink-3">
        {formatTokens(run.tokens_in + run.tokens_out)}
      </Td>
      <Td fit className="whitespace-nowrap text-ink-2">{startedByLabel(run)}</Td>
      <Td className="max-w-0">
        <span
          title={detail.step ? `${detail.step} — ${detail.text}` : detail.text}
          className={cn(
            'block truncate',
            detail.tone === 'danger' ? 'text-danger-ink' : 'text-ink-3',
          )}
        >
          <span className="text-ink-3">
            {formatDuration(runDurationMs(run))} · {run.step_count} steps ·{' '}
          </span>
          {detail.step && <span className="font-semibold">{detail.step} — </span>}
          {detail.text}
        </span>
      </Td>
      <Td fit numeric className="w-6 text-ink-3">
        <ChevronRight className="ml-auto h-3.5 w-3.5" aria-hidden />
      </Td>
    </Tr>
  );
}

/** An expanded chat's turns, oldest first. Picking one pins it, as picking any
 *  run does. */
function ConversationTurns({
  conversationId,
  pinnedRunId,
  onSelect,
}: {
  conversationId: string;
  pinnedRunId: string | null;
  onSelect: (runId: string) => void;
}) {
  const { turns, loading, error, truncated } = useConversationTurns(conversationId);
  const note = loading
    ? 'Loading turns…'
    : error
      ? 'Couldn’t load this chat’s turns.'
      : truncated
        ? 'Showing the latest turns — open the conversation for all of them.'
        : null;
  return (
    <>
      {note && (
        <Tr>
          <Td colSpan={CREW_COLUMNS} className={error ? 'text-danger-ink' : 'text-ink-3'}>
            <span className="pl-5">{note}</span>
          </Td>
        </Tr>
      )}
      {turns.map((run) => (
        <CrewRunRow
          key={run.id}
          run={run}
          turnRow
          pinned={run.id === pinnedRunId}
          onSelect={onSelect}
        />
      ))}
    </>
  );
}
