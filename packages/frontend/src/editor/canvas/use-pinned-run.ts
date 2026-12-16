import { useEffect, useMemo, useRef } from 'react';
import { useQuery, type QueryClient } from '@tanstack/react-query';

import { hasAgentTrace } from '../../components/runs/AgentTracePanel';
import type { useToast } from '../../components/ui';
import { ApiError } from '../../lib/api/api';
import { getRun, getRunEvents, getRunSteps, listRuns } from '../../lib/api/flows';
import { pendingApproval } from '../../lib/run-approval';
import { parseRunFailure } from '../../lib/run-errors';
import { isRunInFlight, type useEditorRun } from '../run/use-editor-run';
import { isOverlayMode } from '../rundrawer/drawer-layout';
import type { useRunDrawer } from '../rundrawer/useRunDrawer';

/** How often a pinned run's record is re-read while the run is still going.
 *  Same 1 s `RunDetailPage` uses on the same `['run', id]` key — the two
 *  surfaces read one run, so they should notice it finishing at one speed. */
const PINNED_RUN_POLL_MS = 1000;

type EditorRun = ReturnType<typeof useEditorRun>;

/** What the canvas hands the pinned-run reads. */
export interface PinnedRunInput {
  flowId: string;
  pinnedRunId: string | null;
  live: EditorRun['live'];
  isCrew: boolean;
  runDrawer: ReturnType<typeof useRunDrawer>;
  queryClient: QueryClient;
  editorRun: EditorRun;
  toast: ReturnType<typeof useToast>['toast'];
}

/** The run this editor is showing, read from the server: its record (polled
 *  while it runs), its trace when something on screen needs it, the gate it is
 *  parked on, its failure, and the version it ran on. Also the flow's latest
 *  run, for the idle tiles and the runs chip. A `?run=` that cannot be honoured
 *  is dropped with a toast, never substituted. */
export function usePinnedRun({
  flowId,
  pinnedRunId,
  live,
  isCrew,
  runDrawer,
  queryClient,
  editorRun,
  toast,
}: PinnedRunInput) {
  /* Per-step last-run telemetry — a quiet history pill in the tile's
     label stack ("ran 2m ago · 180ms · $0.002"). Read-only and draft-safe: it
     never touches border/edge state, only `data.lastRun`. One fetch per flow
     for the latest run id, then that run's steps; a flow with no runs makes
     the one request and stops — `getRunSteps` stays disabled with no run to
     ask about, so an empty `items` never turns into a retry loop.

     The latest run is still read in build mode (nothing is pinned, and "what
     did this do last time" is the honest thing for an idle tile to say) and to
     tell the chip whether the pinned run is the newest one. What it no
     longer does is decide what the editor is *showing*. */
  const latestRun = useQuery({
    queryKey: ['runs', flowId, 'latest'],
    queryFn: () => listRuns({ flowId, limit: 1 }),
    enabled: Boolean(flowId),
    staleTime: 5 * 60_000,
  });
  const latestRunId = latestRun.data?.items[0]?.id ?? null;

  /* The pinned run's own record — its status (is it still going?), and
     on its `flow_version`. On the same `['run', id]` key `RunDetailPage` uses,
     so arriving from a run page costs no round trip. Only the run's own status
     can answer "has it finished": its rows cannot, because a run killed
     mid-step leaves that step's row open forever. */
  const pinnedRun = useQuery({
    queryKey: ['run', pinnedRunId],
    queryFn: () => getRun(pinnedRunId as string),
    enabled: Boolean(pinnedRunId),
    staleTime: 5 * 60_000,
    /* Polls off its *own* status, not the live stream's. `useRunTree` polls on
       `live` and the drawer's tree is right to — but a run pinned by `?run=` in
       a tab that never streamed it has no `live` at all, and that is exactly the
       cold-arrival case the banner exists for. Without this the record is
       fetched once: answering the gate invalidates it, the refetch races
       Temporal's resume and comes back still `awaiting_human`, and nothing ever
       asks again — so the banner keeps posing a question the run answered
       seconds ago. `POLL_MS` matches `RunDetailPage`, which has always polled
       this same key this way; the interval stops itself the moment the record
       goes terminal. */
    refetchInterval: (query) =>
      isRunInFlight(query.state.data?.status) ? PINNED_RUN_POLL_MS : false,
  });
  /* The live stream is ahead of any fetch, so it answers first where it
     applies; otherwise the record does. */
  const pinnedStatus = live?.status ?? pinnedRun.data?.status ?? null;
  const pinnedInFlight = isRunInFlight(pinnedStatus);

  /* The gate a pinned run is parked on, if it is parked on one.
     `tamtree.approval` publishes what it is asking into the run's trace, and
     the *trace* is what this reads: a run can sit parked for a day, and
     the editor can pin a run it never streamed at all, so component state and
     the live frame are both the wrong place to keep the ask. The stream only
     invalidates this — two readers of one gate is how the drawer and
     `/runs/:id` would end up disagreeing about whether it has been answered.

     Enabled off the run *record*, not `pinnedStatus`: the record is the thing
     that survives a reload, and answering the gate refetches it, which is what
     takes the banner away. The default `TRACE_EVENT_TYPES` is deliberate — the
     detail page reads this key with the same filter, and a narrower set here
     would poison its cache. */
  const parked = pinnedRun.data?.status === 'awaiting_human';
  /* The second reason to want this run's events: the detail pane's
     **What the agent did** view. Two conditions, and the second needs
     explaining.

     A run's event list is one fetch, but it is not free, and a drawer being
     open is not on its own a reason to want it — most runs have no agent step
     and their trace tab never appears. What says it is wanted is the run
     having a `crew.*` or `tamtree.agent` row at all.

     Those rows are `useRunTree`'s query, which is declared *below* this one
     because the gate this query answers feeds it (`waitingStepId`). So this
     reads the same cache entry through an observer that never fetches:
     `enabled: false` subscribes to `['run-steps', id]` and returns whatever is
     there, updating when `useRunTree`'s own fetch lands. No second request, no
     duplicated fetch policy, and no ordering to unpick. */
  const cachedSteps = useQuery({
    queryKey: ['run-steps', pinnedRunId],
    queryFn: () => getRunSteps(pinnedRunId as string),
    enabled: false,
  });
  const hasAgentStep = useMemo(
    () => (cachedSteps.data?.items ?? []).some((step) => hasAgentTrace(step.node_type)),
    [cachedSteps.data],
  );
  const runEvents = useQuery({
    queryKey: ['run-events', pinnedRunId],
    queryFn: () => getRunEvents(pinnedRunId as string),
    /* `parked` keeps its old, unconditional enablement on purpose. The header
       announcement — "Waiting for you — Review" — renders in *every* drawer
       mode, and collapsed it is the only thing on screen saying this run wants
       a person; gating the gate's own query on the drawer being open would have
       taken that away. The trace is otherwise read inside a body nobody can
       see while collapsed, with two exceptions. A crew's canvas tiles take
       their state from it (a crew run writes no step row for the lead or a
       member), so a crew reads it in every mode, or the tiles would go idle
       when the drawer closes. And the Run details fold reads its checks from
       it, so any run reads it while that fold is on screen. */
    enabled:
      Boolean(pinnedRunId) &&
      (parked ||
        isCrew ||
        isOverlayMode(runDrawer.mode) ||
        (runDrawer.mode !== 'collapsed' && hasAgentStep)),
    /* The trace keeps growing while the run does. Fetched once, a crew run's
       events froze at the delegations: the members' returns landed after, the
       record went terminal, and every delegation read as one that never came
       back — "Failed" on a run that succeeded. So it polls alongside the
       record, and the terminal flip below takes the last frame. */
    refetchInterval: pinnedInFlight ? PINNED_RUN_POLL_MS : false,
  });
  const wasInFlight = useRef(pinnedInFlight);
  useEffect(() => {
    if (wasInFlight.current && !pinnedInFlight && pinnedRunId) {
      void queryClient.invalidateQueries({ queryKey: ['run-events', pinnedRunId] });
    }
    wasInFlight.current = pinnedInFlight;
  }, [pinnedInFlight, pinnedRunId, queryClient]);
  const pendingGate = useMemo(
    () =>
      pinnedRun.data && runEvents.data
        ? pendingApproval(pinnedRun.data, runEvents.data.items)
        : null,
    [pinnedRun.data, runEvents.data],
  );

  /* Bucket 4 — the run-level verdict, off the record the drawer already holds.
     No new fetch: `pinnedRun` is the same `['run', id]` query `/runs/:id` uses,
     and `error` / `error_details` are fields it has always returned and this
     surface has never read.

     Gated on `failed` exactly as the page gates it: a *cancelled* run puts its
     reason in the same `error` column, and a cancel is a decision somebody
     made, not a fault to assign blame for. */
  const pinnedFailure = useMemo(
    () =>
      pinnedRun.data?.status === 'failed' ? parseRunFailure(pinnedRun.data.error) : null,
    [pinnedRun.data],
  );

  /* The canvas is the draft, and a pinned run may not be. `flow_version`
     is 0 for a manual test (the draft is exactly what it ran, so there is
     nothing to say) and the published version otherwise — which the canvas is
     not showing, whatever else is true. Undefined means "no disagreement to
     report", which is also the answer while the record is still loading. */
  const ranOnVersion =
    pinnedRun.data && pinnedRun.data.flow_version > 0 ? pinnedRun.data.flow_version : undefined;

  /* Never substitute. A `?run=` that cannot be honoured drops to build
     mode and *says so*; it does not quietly fall through to some other run,
     which is the whole behaviour this change exists to end. Two ways it can
     happen, and they need different sentences: a run purged by retention
     (`settings.retention_days`, 365 days by default) or a mistyped link 404s,
     and a link pasted from a *different* workflow resolves to a run that is
     not this flow's. Either way the param goes — `replace`, so Back does not
     walk straight into the dead link again.

     A run that fails to load for any other reason (offline, a 500) is left
     alone: the id is not known to be wrong, and dropping it would lose the
     reader's place over a transient fetch. */
  useEffect(() => {
    if (!pinnedRunId) return;
    const notFound = pinnedRun.error instanceof ApiError && pinnedRun.error.status === 404;
    const foreign = Boolean(pinnedRun.data && pinnedRun.data.flow_id !== flowId);
    if (!notFound && !foreign) return;
    editorRun.clear({ replace: true });
    toast(
      notFound ? 'That run is no longer available.' : 'That run belongs to a different workflow.',
      'info',
    );
  }, [pinnedRunId, pinnedRun.error, pinnedRun.data, flowId, editorRun, toast]);

  return {
    latestRun,
    latestRunId,
    pinnedRun,
    pinnedStatus,
    pinnedInFlight,
    runEvents,
    pendingGate,
    pinnedFailure,
    ranOnVersion,
  };
}
