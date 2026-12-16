/**
 * "Activity log" (was "What the checks did"): the decision
 * log, ported from `GuardrailsPage.tsx`'s `ActivityFeed`/`FeedRow` (unchanged
 * rendering) so that page can import from here instead of carrying a second
 * copy until deletes it — same move as for `ProtectionRow`/
 * `OrphanRow`. Renamed and re-described so it can't be mistaken for more
 * configuration: the rules above decide what runs, this is only a record of
 * what they did, and nothing here can be edited.
 *
 * The one real addition: while no judge model is set, every deep
 * check errors on every reply, and a feed that's wall-to-wall yellow
 * "Check errored" rows is the exact problem this feed exists to fix.
 * So while there's no judge, errored rows are hidden by default behind an
 * explicit "N checks couldn't run — show them" toggle. Once a judge is set,
 * errors are rare and meaningful again, so nothing is hidden.
 *
 * Lazy: the query is gated on the section approaching the viewport
 * (`useInView`), not on page render, so opening /trust never pulls event
 * rows a reader may never scroll to. `Skeleton` rows stand in until then.
 *
 * One page at a time via the shared `Pager` (decision 0c: cursor
 * Prev/Next, not numbered pages or "Load more" accumulation). Every filter
 * or window change resets back to the first page, since a cursor from the
 * old filter set means nothing under the new one.
 *
 * Grouped repeat rows: a run of consecutive events that are the same
 * *kind* of thing (same detector, same action, same errored-ness) collapses
 * into one "Personal data hidden ×9" row instead of nine identical-looking
 * ones, expandable back to the individual entries. Only adjacent events
 * group — merging non-adjacent ones would misrepresent the newest-first
 * order the rest of the feed relies on.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';

import { Card, EmptyState, IconChip, Pager, Section, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Skeleton, Timestamp } from '../components/ui';
import { detectorIcon } from '../lib/ui/icons';
import {
  ACTION_DEFAULT,
  ACTION_OPTIONS,
  DETECTOR_ORDER,
  actionOutcome,
  actionTone,
  detectorCopy,
  detectorErrorSentence,
  eventHeadline,
  getJudgeProfile,
  listGuardrailEvents,
  seedEvalCaseFromEvent,
  type GuardrailEvent,
} from '../lib/api/guardrails';
import { useCursorPager } from '../lib/ui/use-cursor-pager';
import { useInView } from '../lib/ui/use-in-view';
import { cn } from '../lib/ui/utils';

const DEFAULT_WINDOW_DAYS = 14;
// Matches the mockup's own lazy-load margin — the fetch starts a little
// before the section is actually on screen, not exactly at the edge.
const LAZY_ROOT_MARGIN = '120px';

export interface ActivityFeedProps {
  /** Shares `RecentActivity`'s window so this feed's default range
   * never disagrees with the hero tiles above. Defaults to the earlier
   * fallback for standalone use (e.g. tests). Ignored while `activeWindow`
   * narrows to a specific bucket. */
  days?: number;
  /** Narrows the feed to one timeline bucket's exact window, wired from
   * `RecentActivity`'s chart via `TrustPage` — clicking a bar answers
   * "what happened then?" instead of being a silent no-op. */
  activeWindow?: { from: string; to: string } | null;
  onClearWindow?: () => void;
}

export function ActivityFeed({ days = DEFAULT_WINDOW_DAYS, activeWindow, onClearWindow }: ActivityFeedProps) {
  const { ref, inView } = useInView<HTMLDivElement>(LAZY_ROOT_MARGIN);
  const [detector, setDetector] = useState('all');
  const [action, setAction] = useState('all');
  const [showErrors, setShowErrors] = useState(false);
  // Shared with SetupBanner/RecentActivity's query key — react-query dedupes.
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const hasJudge = Boolean(judge.data?.profile_name);

  const filters = {
    ...(activeWindow ? { from: activeWindow.from, to: activeWindow.to } : { days }),
    limit: 20,
    significant: true,
    ...(detector === 'all' ? {} : { detector }),
    ...(action === 'all' ? {} : { action }),
  };

  // A cursor from the previous filter set means nothing under a new
  // one, so any filter/window change goes back to page one.
  const pager = useCursorPager();
  useEffect(() => {
    pager.reset();
  }, [detector, action, days, activeWindow?.from, activeWindow?.to, pager.reset]);

  const events = useQuery({
    queryKey: [
      'guardrail-events',
      detector,
      action,
      days,
      activeWindow?.from,
      activeWindow?.to,
      pager.cursor,
    ],
    queryFn: () => listGuardrailEvents({ ...filters, cursor: pager.cursor }),
    // Nothing is requested until the section is near the viewport.
    enabled: inView,
  });
  const items: GuardrailEvent[] = events.data?.items ?? [];

  const errorCount = items.filter((event) => event.detector_error).length;
  const hideErrors = !hasJudge && !showErrors;
  const visible = hideErrors ? items.filter((event) => !event.detector_error) : items;
  // `isLoading` is `isPending && isFetching` (react-query v5) — while the
  // query is merely disabled-and-unfetched (not yet in view) it's neither,
  // so gate the skeleton on `isPending` too or a still-off-screen section
  // would render nothing at all instead of a placeholder.
  const showSkeleton = !inView || events.isPending;

  return (
    /* `frame={false}`: the log below is a `Card` already, so the section's
       container would be a second border around a first. `ref` rides a wrapper
       because the in-view check needs an element this component owns. */
    <div ref={ref}>
    <Section
      density="page"
      frame={false}
      title="Activity log"
      description={
        <>
          A record of what actually happened: one line each time a check acted on a real reply,
          newest first. The rules above decide what runs — this is what they did. Nothing here can
          be edited.
          {activeWindow && (
            <span className="mt-1 block">
              Narrowed to the period you selected on the chart above.{' '}
              <button type="button" className="text-brand-ink hover:underline" onClick={onClearWindow}>
                Clear
              </button>
            </span>
          )}
        </>
      }
      actions={
        <div className="flex gap-2">
          <Select value={detector} onValueChange={setDetector}>
            <SelectTrigger aria-label="Filter by check" className="h-8 w-[150px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All checks</SelectItem>
              {DETECTOR_ORDER.map((slug) => (
                <SelectItem key={slug} value={slug}>
                  {detectorCopy(slug).name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={action} onValueChange={setAction}>
            <SelectTrigger aria-label="Filter by outcome" className="h-8 w-[150px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All outcomes</SelectItem>
              {/* Every recorded event carries a real action, so the "no
                  override" sentinel is not a filterable outcome. */}
              {ACTION_OPTIONS.filter((option) => option.value !== ACTION_DEFAULT).map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      }
    >
      {showSkeleton && <LogSkeleton />}
      {inView && events.isError && (
        <p className="mt-4 text-sm text-danger-ink">
          Couldn’t load guardrail activity — refresh to try again.
        </p>
      )}

      {inView && events.data && items.length === 0 && (
        <EmptyState
          className="mt-4 px-4 py-10"
          title="Nothing to report."
          detail="Guardrail activity appears here as your agents run."
        />
      )}

      {visible.length > 0 && (
        <Card className="mt-4 overflow-hidden">
          {groupFeedEvents(visible).map((group) =>
            group.length === 1 ? (
              <FeedRow key={group[0].id} event={group[0]} />
            ) : (
              <GroupedFeedRow key={group[0].id} events={group} />
            ),
          )}
          {(pager.hasPrev || events.data?.next_cursor) && (
            <Pager
              onPrev={pager.prev}
              onNext={() => pager.next(events.data?.next_cursor)}
              hasPrev={pager.hasPrev}
              hasNext={Boolean(events.data?.next_cursor)}
              loading={events.isFetching}
            />
          )}
        </Card>
      )}

      {!hasJudge && errorCount > 0 && (
        <button
          type="button"
          className="mt-3 text-sm text-ink-3 hover:text-ink-2"
          onClick={() => setShowErrors((shown) => !shown)}
        >
          {showErrors
            ? `Hide ${errorCount} ${errorCount === 1 ? 'check' : 'checks'} that couldn’t run`
            : `… ${errorCount} ${errorCount === 1 ? 'check' : 'checks'} couldn’t run — show them`}
        </button>
      )}
    </Section>
    </div>
  );
}

// Stands in for the log both before it's in view and while its first
// page is in flight — widths match the mockup's own placeholder rows.
const SKELETON_ROW_WIDTHS = ['w-[44%]', 'w-[64%]', 'w-[38%]', 'w-[56%]', 'w-[48%]'];

function LogSkeleton() {
  return (
    <Card className="mt-4 p-4">
      {SKELETON_ROW_WIDTHS.map((width, index) => (
        <Skeleton key={width} className={cn('h-3.5', width, index > 0 && 'mt-2.5')} />
      ))}
    </Card>
  );
}

/**
 * Chunks a newest-first list into runs of consecutive events that share
 * a detector, action and errored-ness — the same three fields `eventHeadline`
 * and `actionTone` key off, so a group is exactly "rows a reader can't tell
 * apart at a glance". Every input event appears in exactly one output group,
 * so `groups.flat()` always reconstructs `events` and the displayed counts
 * can't drift from the ungrouped total.
 */
export function groupFeedEvents(events: GuardrailEvent[]): GuardrailEvent[][] {
  const groups: GuardrailEvent[][] = [];
  for (const event of events) {
    const last = groups.at(-1);
    const lastEvent = last?.[0];
    if (
      lastEvent &&
      lastEvent.detector === event.detector &&
      lastEvent.action === event.action &&
      lastEvent.detector_error === event.detector_error
    ) {
      last.push(event);
    } else {
      groups.push([event]);
    }
  }
  return groups;
}

/** The same "reply held back / went out unchecked" copy `FeedRow` uses for
 * an errored check — every event in the group shares it, since it depends
 * only on the action and errored-ness a group is keyed on, not on any one
 * event's own detail. */
function groupDetail(first: GuardrailEvent): string | null {
  if (first.detector_error) {
    return first.action === 'block'
      ? 'The reply was held back while this check is being fixed.'
      : 'The reply went out unchecked while this check is being fixed.';
  }
  return detectorCopy(first.detector).description;
}

function GroupedFeedRow({ events }: { events: GuardrailEvent[] }) {
  const [expanded, setExpanded] = useState(false);
  const first = events[0];

  return (
    <div className="border-b border-line last:border-b-0">
      <div className="flex items-start gap-3 p-3.5">
        <IconChip icon={detectorIcon(first.detector)} />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-ink">
            {eventHeadline(first)} <span className="text-ink-3">×{events.length}</span>
          </div>
          <p className="mt-0.5 break-words text-sm text-ink-3">{groupDetail(first)}</p>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-3">
            <span><Timestamp iso={first.created_at} format="relative" /></span>
            <button type="button" className="text-brand-ink hover:underline" onClick={() => setExpanded((v) => !v)}>
              {expanded ? 'Hide each one' : 'Show each one'}
            </button>
          </div>
        </div>
        <span
          className={cn('shrink-0 rounded-full px-2 py-0.5 text-xs font-medium', actionTone(first))}
        >
          {first.detector_error ? 'Check errored' : actionOutcome(first.action)}
        </span>
      </div>
      {expanded && (
        <div className="border-t border-line bg-neutral-soft pl-[52px]">
          {events.map((event) => (
            <div key={event.id} className="border-b border-line py-2.5 pr-3.5 last:border-b-0">
              {event.detector_error ? (
                <p className="break-words text-sm text-ink-3">{groupDetail(event)}</p>
              ) : (
                event.detail && <p className="break-words text-sm text-ink-3">{event.detail}</p>
              )}
              <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-3">
                <span><Timestamp iso={event.created_at} format="relative" /></span>
                {event.run_id && (
                  <Link to={`/runs/${event.run_id}`} className="text-brand-ink hover:underline">
                    View run
                  </Link>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * "Add to eval suite" — the manual half of the guardrail→eval loop.
 * Only on rows that name a run, because a case is built by replaying that
 * run's input; a catch outside a run has nothing to replay.
 *
 * The outcome is stated in place rather than in a toast: 409 means this run is
 * already a case (which is a *good* answer to "did this get captured?"), and
 * anything else means the run's payloads are gone to retention. A button that
 * silently does nothing is the one thing this must not be.
 */
function SeedCaseAction({ event }: { event: GuardrailEvent }) {
  const [state, setState] = useState<'idle' | 'done' | 'already' | 'error'>('idle');
  const seed = useMutation({
    mutationFn: () => seedEvalCaseFromEvent(event.id),
    onSuccess: () => setState('done'),
    onError: (error: unknown) => {
      const code = (error as { code?: string } | null)?.code;
      setState(code === 'already_seeded' ? 'already' : 'error');
    },
  });

  if (state === 'done') return <span className="text-ink-3">Added to eval suite</span>;
  if (state === 'already') return <span className="text-ink-3">Already an eval case</span>;
  if (state === 'error') return <span className="text-ink-3">This run’s details are gone</span>;
  return (
    <button
      type="button"
      className="text-brand-ink hover:underline disabled:opacity-60"
      disabled={seed.isPending}
      onClick={() => seed.mutate()}
    >
      {seed.isPending ? 'Adding…' : 'Add to eval suite'}
    </button>
  );
}

function FeedRow({ event }: { event: GuardrailEvent }) {
  return (
    <div className="flex items-start gap-3 border-b border-line p-3.5 last:border-b-0">
      <IconChip icon={detectorIcon(event.detector)} />
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-ink">{eventHeadline(event)}</div>
        {/* Detector-authored and it can quote the customer's own words, so it
            renders as text — never as markup. `detector_error` details are a
            raw exception string from the SDK (e.g. "detector error
            (RuntimeError): …") and must never reach the UI verbatim. */}
        {event.detector_error ? (
          <p className="mt-0.5 break-words text-sm text-ink-3">
            {detectorErrorSentence(event.action)}
          </p>
        ) : (
          event.detail && <p className="mt-0.5 break-words text-sm text-ink-3">{event.detail}</p>
        )}
        <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-3">
          <span><Timestamp iso={event.created_at} format="relative" /></span>
          {event.run_id && (
            <>
              <Link to={`/runs/${event.run_id}`} className="text-brand-ink hover:underline">
                View run
              </Link>
              <SeedCaseAction event={event} />
            </>
          )}
        </div>
      </div>
      <span
        className={cn(
          'shrink-0 rounded-full px-2 py-0.5 text-xs font-medium',
          actionTone(event),
        )}
      >
        {event.detector_error ? 'Check errored' : actionOutcome(event.action)}
      </span>
    </div>
  );
}
