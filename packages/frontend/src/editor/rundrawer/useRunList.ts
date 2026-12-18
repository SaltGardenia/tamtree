/**
 * The flow's runs, for the drawer's list view — owned by the editor rather
 * than by the drawer.
 *
 * Hoisted for the reason `useRunDrawer` and `useRunTree` already are: the
 * drawer has **two mount points** (a row of the canvas column, an overlay of
 * the whole editor grid), so pressing `⌘⇧F` unmounts it and remounts it
 * somewhere else. A cursor stack living inside the drawer would put a reader
 * on page 4 back on page 1 for having expanded the panel to read it.
 *
 * Three decisions are enforced here rather than in the view:
 *
 * - ** — keyset, not offset.** `GET /api/runs` pages by `r.id < :cursor` over
 *   time-ordered uuid7 and returns no total, so this is `Pager` (Prev/Next)
 *   over `useCursorPager` — never numbered pages. `pagination.tsx` states the
 *   rule: if you cannot answer "which page of how many" truthfully, you want
 *   `Pager`. The cost is accepted and named: the drawer cannot say "248 runs".
 * - ** — the filters are URL params**, prefixed so they cannot collide with
 *   the editor's own (`?run=`, `?node=`). Same reason `/runs` does it: a
 *   filtered list is a link you can send someone.
 * - ** — the list never moves under the cursor.** A run that starts while
 *   you are reading does not shove the page down; it becomes a quiet
 *   affordance you click. That affordance is the honest version of the
 *   substitution the editor used to perform silently.
 * - ** — a crew's list is its conversations.** A crew leaves one run per
 *   chat turn, so for a `groupable` flow the list always asks
 *   `/api/runs/grouped` and a row is a whole conversation. There is no "Group
 *   chats" toggle here (`/runs` keeps its own): in a crew's editor the chat is
 *   the unit its author tests with, and a flat page of `Chat · 1 turn` rows
 *   said nothing about which chat was which. Both endpoints come back as
 *   `StudioRunGroupItem`s, so the view has one shape to draw. A chat written
 *   to mid-read rises above the anchor and is offered like a new run, never
 *   inserted.
 */

import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useRef } from 'react';

import { RUN_WINDOW_DEFAULT_DAYS } from '../../components/runs/run-filters';
import {
  listRuns,
  listRunsGrouped,
  type StudioRunGroupItem,
  type StudioRunGroupPage,
} from '../../lib/api/flows';
import { runPollInterval } from '../../lib/run-poll';
import { useCursorPager } from '../../lib/ui/use-cursor-pager';
import { useEditorParams } from '../run/use-editor-run';
import { MOVING_STATUSES } from './run-list';

/** Prefixed, so the drawer's filters can never be mistaken for the editor's
 *  own params — and so `?run=` survives every one of them. */
export const STATUS_PARAM = 'runStatus';
export const TRUST_PARAM = 'runTrust';
export const SINCE_PARAM = 'runSince';
/** What to search a crew's conversations for. */
export const SEARCH_PARAM = 'runQ';

/** The cadence while the list is on screen with nothing moving on it.
 *
 *  There has to be one. Polling only while a *visible* row is unfinished reads
 *  as thrift — "a page of finished runs is finished" — but it is circular: the
 *  runs this exists to notice are precisely the ones not on the page yet. A
 *  settled list stopped asking, so nothing ever arrived, so it stayed settled.
 *  The e2e journey walked into the sharpest form of it: a new flow's list
 *  loaded empty, polling never started (an empty page has nothing moving on
 *  it), and no invalidation reaches this key from anywhere — so pressing Run
 *  and coming back to the list showed `No runs yet.` over a flow with runs.
 *
 *  Slower than the live poll (`runPollInterval`, shared with `/runs`) because the question is different: not "how far
 *  along is this run" but "has anything happened since I looked". */
const IDLE_POLL_MS = 10_000;

export interface RunListFilterState {
  status: string;
  trust: string;
  /** Days ago, or `null` for "any time". Defaults to 30 — the resting window,
   *  which is why a chip does not light up for it. */
  since: number | null;
  /** The search over what was said in a crew's chats; `''` for none. */
  query: string;
  /** Whether anything is narrowing the list, which decides which empty state
   *  is the truthful one. */
  active: boolean;
  setStatus: (value: string) => void;
  setTrust: (value: string) => void;
  setSince: (value: string) => void;
  setQuery: (value: string) => void;
  clear: () => void;
}

/** A row's identity: its run, or its conversation. */
export function runListItemKey(item: StudioRunGroupItem): string {
  return item.kind === 'run' ? item.run.id : item.conversation.conversation_id;
}

export interface UseRunListArgs {
  flowId: string;
  /** Whether this flow's runs can be chats — a crew. A pipeline has no
   *  conversations, so it is never grouped and offers no toggle. */
  groupable?: boolean;
  /** How many rows the drawer has room for — `runListPageSize`. */
  pageSize: number;
  /** Off while the drawer is collapsed: a surface nobody can see must not
   *  fetch, and must not poll. */
  enabled: boolean;
  /** Whether the list is the surface on screen, as opposed to loaded only to
   *  back Newer/Older behind a run. Being looked at is what earns the
   *  idle poll and the refetch on arrival. */
  visible: boolean;
}

export interface RunListController {
  items: StudioRunGroupItem[];
  /** First load only. A page *change* keeps the rows it has. */
  loading: boolean;
  isFetching: boolean;
  error: boolean;
  /** Rows from a previous successful page, still on screen behind an error. */
  hasStaleRows: boolean;
  refetch: () => void;
  hasPrev: boolean;
  hasNext: boolean;
  prev: () => void;
  next: () => void;
  filters: RunListFilterState;
  /** Whether the rows are conversations — always, for a crew. */
  grouped: boolean;
}

export function useRunList({
  flowId,
  groupable = false,
  pageSize,
  enabled,
  visible,
}: UseRunListArgs): RunListController {
  const { params, setParams } = useEditorParams();
  const pager = useCursorPager();
  const grouped = groupable;

  const status = params.get(STATUS_PARAM) ?? '';
  const trust = params.get(TRUST_PARAM) ?? '';
  const sinceParam = params.get(SINCE_PARAM);
  const since =
    sinceParam === null ? RUN_WINDOW_DEFAULT_DAYS : sinceParam === '' ? null : Number(sinceParam);
  // Only a crew's list searches: the flat list has no chats to search in.
  const query = grouped ? (params.get(SEARCH_PARAM) ?? '').trim() : '';
  const filtersActive =
    Boolean(status) || Boolean(trust) || since !== RUN_WINDOW_DEFAULT_DAYS || Boolean(query);

  /* Page size and filters are both minted into the cursors on the stack, so
     changing either invalidates every one of them. Resetting is the only
     honest response — `reset` is `useCallback`-stable precisely so it can sit
     in a dependency array without firing every render. */
  const { reset } = pager;
  useEffect(() => reset(), [pageSize, flowId, status, trust, since, query, grouped, reset]);

  const runs = useQuery({
    queryKey: [
      'editor-runs',
      flowId,
      grouped ? 'grouped' : 'flat',
      pageSize,
      status,
      trust,
      since,
      query,
      pager.cursor ?? null,
    ],
    queryFn: async (): Promise<StudioRunGroupPage> => {
      const filters = {
        flowId,
        limit: pageSize,
        cursor: pager.cursor,
        status: status || undefined,
        trustStatus: trust || undefined,
        since: since ?? undefined,
      };
      if (grouped) return listRunsGrouped({ ...filters, q: query || undefined });
      const page = await listRuns(filters);
      return {
        items: page.items.map((run) => ({ kind: 'run' as const, run })),
        next_cursor: page.next_cursor,
      };
    },
    enabled: enabled && Boolean(flowId),
    /* A key of its own rather than `/runs`'s: that page pages with
       `useInfiniteQuery` over a different shape, and two consumers sharing a
       key while disagreeing about what a "page" is would hand one of them the
       other's rows. */
    staleTime: 30_000,
    /* Keeps the previous page's rows on screen while the next one loads, so
       Next does not blink the table out and back. */
    placeholderData: (previous) => previous,
    /* Quickly while something in view is still moving, gently while the
       reader is looking at a settled list, not at all while the list is only
       backing Newer/Older behind a run. */
    refetchInterval: (query) => {
      const runsInView = (query.state.data?.items ?? []).map((item) =>
        item.kind === 'run' ? item.run : item.conversation.latest,
      );
      const moving = runsInView.some((run) => MOVING_STATUSES.has(run.status));
      /* Live while a row in view is moving, as on `/runs`; a stuck one stops
         the live poll after a quiet spell and leaves the idle one. React
         Query does not poll a hidden tab, the other half. */
      if (moving) {
        const live = runPollInterval(query, {
          moving,
          pages: 1,
          signature: runsInView.map((run) => `${run.id}:${run.status}`).join(','),
        });
        if (live !== false) return live;
      }
      return visible ? IDLE_POLL_MS : false;
    },
  });

  /* The last page that actually loaded. `placeholderData` covers a page still
     in flight, but a page that *fails* leaves react-query with no data at all
     — and blanking the table because one request failed throws away the thing
     the reader was looking at. Written during render the way `FlowEditorPage`
     already tracks the active run: idempotent, and nothing subscribes to it. */
  const lastGood = useRef<StudioRunGroupItem[]>([]);
  if (runs.data) lastGood.current = runs.data.items;
  const fetched = runs.data?.items ?? (runs.isError ? lastGood.current : []);

  /* Coming back to the list — from a run, or from a drawer that was folded
     away — is the reader asking for it *now*, so it is answered now rather
     than on the next tick. Without this, the first thing someone sees after
     their first run finishes is the list as it was before they pressed Run:
     the empty state, over a flow that has just run. */
  const refetchRef = useRef(runs.refetch);
  refetchRef.current = runs.refetch;
  useEffect(() => {
    if (visible) void refetchRef.current();
  }, [visible]);

  /* New runs go straight into the list. The list used to hold anything newer than
     the first page the reader saw behind a "1 new run" pill, so a row could
     not move under the pointer; in practice it hid the run the reader had
     just started from this editor until they clicked for it. */
  const items = fetched;

  const next = useCallback(() => pager.next(runs.data?.next_cursor), [pager, runs.data]);

  const setParam = useCallback(
    (key: string, value: string | null) => setParams({ [key]: value }),
    [setParams],
  );

  return {
    items,
    loading: runs.isLoading,
    isFetching: runs.isFetching,
    error: runs.isError,
    hasStaleRows: runs.isError && lastGood.current.length > 0,
    refetch: () => void runs.refetch(),
    hasPrev: pager.hasPrev,
    hasNext: Boolean(runs.data?.next_cursor),
    prev: pager.prev,
    next,
    filters: {
      status,
      trust,
      since,
      query,
      active: filtersActive,
      setStatus: (value) => setParam(STATUS_PARAM, value || null),
      setTrust: (value) => setParam(TRUST_PARAM, value || null),
      // "" is a real choice here — "any time" — so it is written, not dropped.
      setSince: (value) =>
        setParams({ [SINCE_PARAM]: value === String(RUN_WINDOW_DEFAULT_DAYS) ? null : value }),
      // Typing is not navigating: each keystroke replaces the entry.
      setQuery: (value) => setParams({ [SEARCH_PARAM]: value.trim() || null }, { replace: true }),
      clear: () =>
        setParams({
          [STATUS_PARAM]: null,
          [TRUST_PARAM]: null,
          [SINCE_PARAM]: null,
          [SEARCH_PARAM]: null,
        }),
    },
    grouped,
  };
}
