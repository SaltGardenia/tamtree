/**
 * /runs/:id — the run detail: what happened, step by step, from
 * `run_steps` — per-node status, durations, token/cost usage, and the
 * persisted output items for any selected step, over a timeline showing where
 * the run's wall-clock actually went.
 *
 * **Live runs follow the stream** rather than polling every second: a
 * `step_start`/`step_complete` refetches the step rows, so the page reacts to
 * the run instead of asking after it. Polling stays as the fallback — if the
 * stream errors, or the browser never opened one, the original 1 s cadence
 * takes over — and a finished run reads the same endpoints with neither
 * (row ⑥).
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bot,
  CircleStop,
  Copy,
  Download,
  Gauge,
  GitBranch,
  ListTree,
  Maximize2,
  MessagesSquare,
  Minimize2,
  MoreHorizontal,
  Pause,
} from 'lucide-react';
import { Link, useNavigate, useParams } from 'react-router';

import { AgentTracePanel, isConversationRun } from '../components/runs/AgentTracePanel';
import { CrewRunBody, crewAnswer, type CrewFocus, type CrewPicked } from '../components/runs/CrewRunBody';
import { ApprovalBanner } from '../components/runs/ApprovalBanner';
import { RunAnnouncer } from '../components/runs/RunAnnouncer';
import { runAnnouncement } from '../components/runs/run-announcement';
import { RunFailureBanner } from '../components/runs/RunFailureBanner';
import { RunResult } from '../components/runs/RunResult';
import { RunBannerStrip } from '../components/runs/runtree/RunBannerStrip';
import { StopRunDialog } from '../components/runs/StopRunDialog';
import { RunDetailsFold, checkCounts } from '../components/runs/RunDetailsFold';
import { RunStatusBadge, startedByLabel } from '../components/runs/RunStatusBadge';
/* The hero the phase table dropped. The words and the tiles
   are arithmetic over the run, in a module of their own, because four states of
   a sentence are cheap to unit-test and expensive to eyeball. */
import { runHeroTiles, runLede, runProgress, type RunHeroInput } from '../components/runs/run-hero';
import { RunProgressTrack } from '../components/runs/RunProgressTrack';
import { RunSwitcher } from '../components/runs/RunSwitcher';
import { TrustStatusBadge, hasTrustBadge } from '../trust/TrustStatusBadge';
import { CrewTimeline, crewTimelineSpan, RunTimeline } from '../components/runs/RunTimeline';
import { MAP_DOCKED_MAX_H, RunMap, useMapFits } from '../components/runs/runmap/RunMap';
import { loopPasses, stepDurations } from '../components/runs/runmap/run-map';
import { crewMapOverlay } from '../components/runs/runmap/crew-map';
import { crewStepSegments, turnStrip, turnTimeline, turnTree } from '../components/runs/step-tree';
import { readCrewLayout } from '../editor/editor-prefs';
import { RunMapFoot, RunMapLegend } from '../components/runs/runmap/RunMapLegend';
import {
  Button,
  CopyButton,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  Field,
  Label,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  MetaBar,
  Modal,
  Skeleton,
  PageHeader,
  Section,
  SegmentedTabs,
  StatStrip,
  StatTile,
  Textarea,
  Timestamp,
  Tooltip,
  buttonClass,
  fieldClass,
} from '../components/ui';
import type { SegmentedTabOption } from '../components/ui';
import { usePageHeader } from '../layouts/AppShell';
import { crewDefinitionStates, crewTileId } from '../components/runs/crew-node-state';
import { useRunTree } from '../editor/rundrawer/useRunTree';
import { isRunInFlight } from '../editor/run/use-editor-run';
import { humaniseNodeId, nodeName, parsePath } from '../components/runs/runtree/run-tree';
import { rowItemLabel, type RunOverallStatus } from '../components/runs/runtree/run-detail';
import { RunWorkspace } from '../components/runs/runtree/RunWorkspace';
import { workspaceHeight } from '../components/runs/runtree/workspace-layout';
import type { Connection, FlowDefinition, NodeManifest } from '../editor/types';
import { edgeId } from '../editor/convert';
import type { RunGraphEdge } from '../editor/run/run-graph';
import { useRunStream } from '../hooks/useRunStream';
import { api } from '../lib/api/api';
import { useRecordOpen } from '../lib/api/search';
import { listEvalSuites, seedCaseFromRun } from '../lib/api/evals';
import { runTraceLinks } from '../lib/api/observability';
import { downloadJson } from '../lib/ui/download';
import { pendingApproval } from '../lib/run-approval';
import {
  cancelRun,
  getRunDefinition,
  getRun,
  getRunEvents,
  getRunOutput,
  getRunSteps,
  type StepOut,
} from '../lib/api/flows';
import { formatDuration, runDurationMs } from '../lib/ui/format';
import { createProposal, type CreateProposalBody } from '../lib/api/proposals';
import { parseRunFailure } from '../lib/run-errors';
import { conversationCrumb, useConversationTurns } from '../lib/run-grouping';
/* `runUsage` and its `TERMINAL_RUN` moved to `components/runs/`, so the
   editor's drawer reports the same cost this page does rather than a second
   arithmetic that agrees until it doesn't. */
import { runUsage, TERMINAL_RUN } from '../components/runs/run-usage';
import { cn } from '../lib/ui/utils';

/** A stable empty for the run's wiring while it is loading, or where the
 *  version that ran can no longer be fetched. Module-level so it keeps its
 *  identity across renders — a fresh `[]` each render is a new prop identity,
 *  and the tree it feeds is rebuilt on one. */
const EMPTY_CONNECTIONS: Connection[] = [];
const noopSelect = () => {};
const POLL_MS = 1000;

/* The design's own frame, as a page-local override of the shared constants..
 * `tamtreerundetail.html` draws
 * `.frame{padding:28px 32px 96px}` inside a `.wrapper{max-width:1320px}` whose
 * `.stack` is `gap:20px` — three measurements the shared constants round to
 * 32/1280/24. Overridden here rather than in `detail-layout.ts` because every
 * other detail page is built to those roundings and moving them moves all of
 * them; `cn`'s `twMerge` is what makes an override of a shared constant win
 * rather than merely follow it in the class list.
 *
 * The 96px bottom is not decoration: without it the last section butts against
 * the viewport edge and the page has no run-out to scroll into.
 */
const RUN_PAGE_FRAME = cn(DETAIL_PAGE_FRAME, 'pt-7 pb-24');

/* …and the 20px rhythm. **No `<Section>` on this page may carry `mt-6`.** The
 * wrapper is a flex column, so a margin on a child *adds* to the container's
 * gap: with both, the measured rhythm was 24/48/24/48px — two different section
 * spacings on one page, and neither of them the design's flat 20. */
const RUN_PAGE_WRAPPER = cn(DETAIL_PAGE_WRAPPER, 'max-w-[1320px] gap-5');

/** Stream frames that mean the step rows have changed underneath us. */
const STEP_EVENTS = new Set(['step_start', 'step_complete', 'run_complete', 'run_failed']);

/** The two answers to one question, as the segmented tray draws them. At
 *  module scope so the array is not a new object on every render — `map` and
 *  `timing` are as fixed as the two components behind them. */
const MAP_VIEW_OPTIONS: SegmentedTabOption<'map' | 'timing'>[] = [
  { value: 'map', label: 'Map' },
  { value: 'timing', label: 'Timing' },
];

/** Where a "suggest a fix" on this step should land (trace-to-fix):
 *  a crew delegation step targets that member's instructions, any other crew
 *  step targets the lead, and an LLM Chat step targets its system prompt.
 *  Steps with no instruction surface (triggers, data nodes) return null. */
export function proposalTarget(
  step: StepOut,
): { body: Omit<CreateProposalBody, 'run_id' | 'proposed_value' | 'rationale'>; label: string } | null {
  if (step.node_type === 'crew.delegate') {
    const member = step.node_id?.split(':').slice(2).join(':');
    if (member) return { body: { member_name: member }, label: `${member}’s instructions` };
    return { body: {}, label: 'the crew’s instructions' };
  }
  if (step.node_type.startsWith('crew.')) {
    return { body: {}, label: 'the crew’s instructions' };
  }
  if (step.node_type === 'tamtree.llm_chat' && step.node_id) {
    return {
      body: { node_id: step.node_id, param: 'system_prompt' },
      label: 'this step’s system prompt',
    };
  }
  return null;
}

function AddToSuiteDialog({
  runId,
  step,
  onClose,
}: {
  runId: string;
  step: StepOut;
  onClose: () => void;
}) {
  const suites = useQuery({ queryKey: ['eval-suites'], queryFn: listEvalSuites });
  const [suiteId, setSuiteId] = useState('');
  const add = useMutation({
    mutationFn: () => seedCaseFromRun(suiteId, runId, { nodeId: step.node_id ?? undefined }),
  });
  const items = suites.data?.items ?? [];
  const savedTo = items.find((suite) => suite.id === suiteId)?.name ?? 'the suite';

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Add to eval suite"
      description="Turns what this step saw into a repeatable test case."
      maxWidth={480}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onClose}>
            {add.isSuccess ? 'Done' : 'Cancel'}
          </Button>
          {!add.isSuccess && (
            <Button size="sm" disabled={!suiteId || add.isPending} onClick={() => add.mutate()}>
              {add.isPending ? 'Saving…' : 'Save as test case'}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-3">
        {add.isSuccess ? (
          <p className="text-sm text-ink-2">
            Saved — this run is now a test case in <span className="font-semibold">{savedTo}</span>
            . Attach the suite as a publish gate to guard against regressions.
          </p>
        ) : (
          <>
            <Label htmlFor="case-suite">Which suite should test it?</Label>
            <select
              id="case-suite"
              className={fieldClass}
              value={suiteId}
              onChange={(event) => setSuiteId(event.target.value)}
            >
              <option value="">Choose a suite…</option>
              {items.map((suite) => (
                <option key={suite.id} value={suite.id}>
                  {suite.name}
                </option>
              ))}
            </select>
            {items.length === 0 && !suites.isLoading && (
              <p className="text-sm text-ink-3">
                No eval suites yet — create one on the Evaluations page first.
              </p>
            )}
            {add.isError && (
              <p className="text-sm text-danger-ink">
                {add.error instanceof Error ? add.error.message : 'Couldn’t save the case.'}
              </p>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}

function SuggestFixDialog({
  runId,
  target,
  onClose,
}: {
  runId: string;
  target: NonNullable<ReturnType<typeof proposalTarget>>;
  onClose: () => void;
}) {
  const [proposed, setProposed] = useState('');
  const [why, setWhy] = useState('');
  const suggest = useMutation({
    mutationFn: () =>
      createProposal({ run_id: runId, proposed_value: proposed, rationale: why, ...target.body }),
  });

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Suggest a fix"
      description={`Propose new wording for ${target.label}.`}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onClose}>
            {suggest.isSuccess ? 'Done' : 'Cancel'}
          </Button>
          {!suggest.isSuccess && (
            <Button
              size="sm"
              disabled={!proposed.trim() || suggest.isPending}
              onClick={() => suggest.mutate()}
            >
              {suggest.isPending ? 'Saving…' : 'Save suggestion'}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-3">
        {suggest.isSuccess ? (
          <p className="text-sm text-ink-2">
            Suggestion saved. Review and apply it under{' '}
            <Link to="/proposals" className="font-semibold text-brand-ink hover:underline">
              Suggested fixes
            </Link>
            &nbsp;— it only goes live when the workflow is published (which runs its eval gate).
          </p>
        ) : (
          <>
            <Field htmlFor="fix-proposed" label={`What should ${target.label} say instead?`}>
              {(field) => (
                <Textarea
                  {...field}
                  rows={6}
                  value={proposed}
                  onChange={(event) => setProposed(event.target.value)}
                />
              )}
            </Field>
            <Field
              htmlFor="fix-why"
              label={
                <>
                  Why? <span className="font-normal normal-case">(optional)</span>
                </>
              }
            >
              {(field) => (
                <Textarea
                  {...field}
                  rows={2}
                  placeholder="What went wrong in this run?"
                  value={why}
                  onChange={(event) => setWhy(event.target.value)}
                />
              )}
            </Field>
            {suggest.isError && (
              <p className="text-sm text-danger-ink">
                {suggest.error instanceof Error
                  ? suggest.error.message
                  : 'Couldn’t save the suggestion.'}
              </p>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}

/**
 * What a step spent. Silent for steps that never called a model —
 * a data node showing "0 tokens · free" is noise, not information.
 */
/**
 * The two authoring actions a step carries, and nothing else.
 *
 * What is left of `StepInspector` after: the output body, the failure notice
 * and the status header all moved to the shared `RunDetail`, which was already
 * drawing better versions of each. These two did not move, because the drawer
 * has no equivalent — the gap analysis wants "Suggest a fix" in the
 * editor and that is later work. Until then they mount
 * through `RunDetail`'s slot, so there is still exactly one detail pane.
 *
 * Their futures are already ruled on: **Add to eval suite stays** (it
 * takes a copy of what this execution produced, which starts no work and
 * changes no workflow), **Suggest a fix goes** — but only once the editor can
 * receive it, since removing it here first would simply lose the feature.
 */
/** Where a "suggest a fix" on a crew step lands: a member's step (or the
 *  delegation that asked it) targets that member's instructions, the lead's
 *  and the turn's target the crew's. The crew's twin of `proposalTarget`, off
 *  the step tree rather than a step row. */
export function crewProposalTarget(node: CrewPicked['node']): {
  body: Omit<CreateProposalBody, 'run_id' | 'proposed_value' | 'rationale'>;
  label: string;
} {
  const member = node.depth === 2 || node.kind === 'delegation' ? node.member : null;
  if (member) return { body: { member_name: member }, label: `${member}’s instructions` };
  return { body: {}, label: 'the crew’s instructions' };
}

/** The crew pane's one page-only action: suggest a fix to whoever did the
 *  picked step, once its turn has finished. No "Add to eval suite": a crew
 *  has no test case yet (`FlowEditorPage`). */
function CrewStepActions({ runId, status, node }: CrewPicked) {
  const [open, setOpen] = useState(false);
  if (status !== 'succeeded' && status !== 'failed') return null;
  const target = crewProposalTarget(node);
  return (
    <div data-testid="crew-step-actions" className="mt-3 border-t border-line pt-3">
      <Button variant="secondary" size="sm" onClick={() => setOpen(true)}>
        Suggest a fix
      </Button>
      {open && <SuggestFixDialog runId={runId} target={target} onClose={() => setOpen(false)} />}
    </div>
  );
}

function StepActions({ runId, step }: { runId: string; step: StepOut }) {
  const [action, setAction] = useState<'case' | 'fix' | null>(null);
  const fixTarget = proposalTarget(step);
  const finished = step.status === 'succeeded' || step.status === 'failed';
  if (!finished) return null;

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="secondary" size="sm" onClick={() => setAction('case')}>
          Add to eval suite
        </Button>
        {fixTarget && (
          <Button variant="secondary" size="sm" onClick={() => setAction('fix')}>
            Suggest a fix
          </Button>
        )}
      </div>
      {action === 'case' && (
        <AddToSuiteDialog runId={runId} step={step} onClose={() => setAction(null)} />
      )}
      {action === 'fix' && fixTarget && (
        <SuggestFixDialog runId={runId} target={fixTarget} onClose={() => setAction(null)} />
      )}
    </>
  );
}

export function RunDetailPage() {
  const { id = '' } = useParams();
  useRecordOpen('run', id || undefined);
  const navigate = useNavigate();
  // Flips on any stream error, and never back: once we have fallen back to
  // polling, staying there is cheaper than flapping between the two.
  const [streamFailed, setStreamFailed] = useState(false);

  const runQuery = useQuery({
    queryKey: ['run', id],
    queryFn: () => getRun(id),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && TERMINAL_RUN.has(status) ? false : POLL_MS;
    },
  });
  const terminal = TERMINAL_RUN.has(runQuery.data?.status ?? '');

  /* The shell owns the header; `back` is what makes its bar the "Runs › …"
     breadcrumb, which is why this page renders no in-page one. A run has no
     name of its own, so the flow it ran is the closest thing to one — the
     same label the in-page hero carries. Declared after `runQuery` because it
     reads from it. */
  /* A chat turn sits inside its conversation, so its trail says so —
     `Runs › Support crew (conversation) › Turn 3` — and the middle crumb is
     the way back to the whole chat. */
  const chatId = runQuery.data?.conversation_id;
  usePageHeader(
    chatId
      ? {
          title: runQuery.data?.turn ? `Turn ${runQuery.data.turn}` : 'Turn',
          icon: Gauge,
          back: '/runs',
          trail: [
            {
              to: `/conversations/${chatId}`,
              label: conversationCrumb(runQuery.data?.flow_name),
            },
          ],
        }
      : { title: runQuery.data?.flow_name || 'Run Details', icon: Gauge, back: '/runs' },
  );

  const stepsQuery = useQuery({
    queryKey: ['run-steps', id],
    queryFn: () => getRunSteps(id),
    // The stream drives refetches while it is healthy; polling is the fallback.
    refetchInterval: terminal || !streamFailed ? false : POLL_MS,
  });
  // The run can flip terminal between two step polls; fetch the final rows.
  const refetchSteps = stepsQuery.refetch;
  const refetchRun = runQuery.refetch;
  useEffect(() => {
    if (terminal) void refetchSteps();
  }, [terminal, refetchSteps]);

  // A person can stop a run — the engine already modelled `cancelled`,
  // this is what lets someone actually ask for it. Fire-and-poll, not
  // fire-and-forget: cancelling is a request, so the badge only flips once
  // the run's own status says so.
  const [confirmingStop, setConfirmingStop] = useState(false);
  /* The workspace panel's height, lifted out of `RunWorkspace` when its
     heading moved into a `Section` — the button that changes it now sits on
     that section's actions row. */
  const [workspaceExpanded, setWorkspaceExpanded] = useState(false);
  /* The Map / Timing. Map is the default: "where in my workflow" is the
     question a reader who did not write the workflow arrives with, and the
     timeline answers a follow-up. */
  const [mapView, setMapView] = useState<'map' | 'timing'>('map');
  /* Has no narrow behaviour, so this is the same judgement made for
     the workspace: below the width a picture needs, offer the view that fits
     rather than a shrunken version of the one that does not. */
  const mapFits = useMapFits();
  const cancel = useMutation({
    mutationFn: () => cancelRun(id),
    /* Close on success only. The old inline popover could close on *settled*
       because its error rendered outside it, beside the trigger; the dialog
       carries its own error, so closing on failure would take the explanation
       with it and leave the run looking untouched. */
    onSuccess: () => setConfirmingStop(false),
    onSettled: () => void refetchRun(),
  });

  // One fetch per run, sliced per step in the panel. Pre-feature runs
  // and runs with no agent steps simply come back empty — never an error.
  const traceQuery = useQuery({
    queryKey: ['run-events', id],
    queryFn: () => getRunEvents(id),
    refetchInterval: terminal ? false : POLL_MS * 3,
  });
  const refetchTrace = traceQuery.refetch;

  const onStreamEvent = useCallback(
    (data: unknown) => {
      const name =
        typeof data === 'object' && data !== null && 'event' in data
          ? (data as { event?: unknown }).event
          : undefined;
      if (typeof name !== 'string') return;
      // Token deltas are the chat surface's business, not this page's.
      if (STEP_EVENTS.has(name)) {
        void refetchSteps();
        if (name === 'run_complete' || name === 'run_failed') void refetchRun();
      } else if (name === 'awaiting_human' || name === 'human_message') {
        // The gate parked or was answered: the run row's status and the trace
        // frame the banner is built from both moved.
        void refetchRun();
        void refetchTrace();
      } else if (name === 'usage') {
        void refetchRun();
      }
    },
    [refetchSteps, refetchRun, refetchTrace],
  );

  useRunStream(terminal ? null : id, {
    onEvent: onStreamEvent,
    onTerminal: () => {
      void refetchRun();
      void refetchSteps();
    },
    onError: () => setStreamFailed(true),
    enabled: !terminal && !streamFailed,
  });

  /* The run's assembled output, for the hero primary that saves it — the one
     thing left that needs it. The page-level **Output** section that printed it
     inline is gone: the prototype has no such section, because a run's output
     is its last step's output and the tree already draws every step's. Keeping
     both meant the same JSON twice on one page, once above the map and once in
     the workspace below it. `succeeded` only, because that is when
     `runs.output_ref` is written. */
  const runOutput = useQuery({
    queryKey: ['run-output', id],
    queryFn: () => getRunOutput(id),
    enabled: runQuery.data?.status === 'succeeded',
  });

  /* Where the two navigating primaries land. Refs rather than anchors: both
     are "show me the thing on this page", and a URL fragment for a position
     inside a page is a link that means nothing when it is sent to someone. */
  const bannerRef = useRef<HTMLDivElement>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);

  // Empty unless this workspace exports to a platform whose trace page
  // can be addressed. `retry: false` because the common non-answer is a 404
  // (the operator never enabled workspace export) and retrying it is noise.
  const traceLinksQuery = useQuery({
    queryKey: ['run-trace-links', id],
    queryFn: () => runTraceLinks(id),
    retry: false,
    staleTime: 60_000,
  });

  /**
   * **the workflow that actually ran**, not the one it would run today.
   *
   * One query, because "which workflow did this run" is one question. It used
   * to be asked in two halves — `getFlowVersion` for a published run, and the
   * *live draft* for a test run — and the second half was an approximation the
   * page could not stand behind: a draft edited a dozen times since the run is
   * not the workflow that ran. So the map declined to draw for every draft
   * test-run, which is the commonest kind of run there is while a workflow is
   * being built, and the page explained itself only in a widget at the bottom
   * of the details fold.
   *
   * `GET /api/runs/{id}/definition` answers both cases: the immutable version,
   * or the snapshot a test-run froze at launch and the worker executed. Both
   * are exact, `source` says which, and the map can draw either.
   *
   * Whatever it returns is immutable — a published version by definition, a
   * snapshot because it is a record of a past event — so `staleTime: Infinity`
   * is a statement about the data rather than cache tuning.
   */
  const definitionQuery = useQuery({
    queryKey: ['run-definition', id],
    queryFn: () => getRunDefinition(id as string),
    enabled: Boolean(id),
    staleTime: Infinity,
    // A pruned version, or a draft run from before snapshots: there is no
    // record of what ran, and the page's job is the run, which is unaffected.
    // It degrades to what it did before this query existed rather than
    // reporting a failure.
    retry: false,
  });
  const ranDefinition = definitionQuery.data?.definition;
  const ranConnections = ranDefinition?.connections ?? EMPTY_CONNECTIONS;
  /* The three things `useRunTree` was built to take from a canvas, taken here
     from the workflow that ran instead. Memoised on the query's own data, which
     react-query keeps referentially stable, so the tree is not rebuilt each
     render — the tree owns the reader's expand state and selection. */
  const ranNodeIds = useMemo(
    () => (ranDefinition?.nodes ?? []).map((node) => node.id),
    [ranDefinition],
  );
  const ranEdges = useMemo<RunGraphEdge[]>(
    () =>
      ranConnections.map((connection) => ({
        id: edgeId(connection),
        source: connection.from_node,
        target: connection.to_node,
        // `run-graph.ts` reads the handle, not the port, because it was written
        // for React Flow's edges — `portOf` strips the prefix back off.
        sourceHandle: `out-${connection.from_port}`,
      })),
    [ranConnections],
  );

  const manifestsQuery = useQuery({
    queryKey: ['node-types'],
    queryFn: () => api<{ items: NodeManifest[] }>('/api/node-types'),
    staleTime: 5 * 60_000,
  });
  /* Memoised, and it has to be: `describe` below is a dependency of the run
     tree's memo, so a Map rebuilt each render would rebuild the whole tree each
     render — and the tree owns the reader's expand state and selection. */
  const manifests = useMemo(
    () => new Map((manifestsQuery.data?.items ?? []).map((manifest) => [manifest.name, manifest])),
    [manifestsQuery.data],
  );
  /**
   * The page's half of the plain-language layer, and it names a step
   * after **the step**, not after its type.
   *
   * The plan said the manifest already had the names, and a browser
   * check of the first version built on it showed why that is only half true: a
   * manifest name belongs to a node *type*, and a workflow with two Set Fields
   * steps drew two rows reading `Set Fields` over the same one-line description
   * — identical rows for different steps, in the change meant to make them
   * legible. The flat list this replaced never hit it because it numbered its
   * rows (`1 ·`, `2 ·`); a tree has nesting where that index went.
   *
   * The node's id **is** its per-step name — `refund`, `pay`, `fetch_orders`,
   * unique by construction and chosen by whoever drew the canvas — and it is
   * what the prototype keys its names off. So the id becomes the name and the
   * manifest describes what kind of step it is, which is the half a type
   * genuinely knows. `NodeInstance` carries no display name of its own; if one
   * is ever added, it belongs here, ahead of the id.
   */
  const describe = useCallback(
    ({ nodeId, nodeType }: { nodeId: string; nodeType: string }) => {
      const manifest = manifests.get(nodeType);
      return {
        name: humaniseNodeId(nodeId),
        // The type's name where it has no sentence, so a row never loses what
        // kind of step it is: `Set Fields` under `Refund` still says more than
        // a blank line.
        description: manifest?.description || manifest?.display_name,
      };
    },
    [manifests],
  );

  /* The workspace's model, from the same hook the editor's drawer uses.
     Hooks cannot sit below the early returns, so everything it needs is read
     off `runQuery.data` defensively here and re-read as plain values below.

     The canvas arguments are empty, and that is honest rather than lazy: they
     exist so the drawer can synthesise rows for steps that never ran and sync
     the canvas selection, and this page has no canvas. Fetching the executed
     definition to fill them is the job, in the phase that draws the run map —
     until then the tree shows the steps that ran, which is exactly what the
     flat list it replaces showed.

     `['run-steps', id]` is deliberately the key `stepsQuery` above already
     holds: two observers of one query dedupe, and the alternative is the page
     and its own workspace disagreeing about a run they are both looking at. */
  const runRecord = runQuery.data ?? null;
  const traceEventsAll = traceQuery.data?.items ?? [];
  const pendingGate = runRecord ? pendingApproval(runRecord, traceEventsAll) : null;
  /* A crew's lead records no step row, so its card takes the run's own
     status (and a member's its delegations) rather than "not started". */
  /*  on this page: the turn the crew pane has picked a step of, when it is
     not this page's own run, puts its tiles on the map, and the agent that did
     the picked step is lit. Tied to the run it was picked under, so following
     a link to another run drops it (the pane remounts, `key={run.id}`). */
  const [crewFocus, setCrewFocus] = useState<(CrewFocus & { page: string }) | null>(null);
  const pageFocus = crewFocus && crewFocus.page === id ? crewFocus : null;
  const focusedTurn = pageFocus && pageFocus.runId !== id ? pageFocus : null;
  /* The events the crew surfaces read (the map's tiles and members, the Timing
     view): the picked turn's when the pane has picked another turn, this run's
     otherwise. One choice, so the three cannot read different turns. */
  const crewEvents = focusedTurn ? focusedTurn.events : traceQuery.data?.items;
  const crewTurnId = focusedTurn ? focusedTurn.runId : id;
  const crewFacts = useMemo(
    () =>
      crewDefinitionStates(
        ranDefinition,
        crewEvents,
        focusedTurn ? focusedTurn.status : runRecord?.status,
      ),
    [ranDefinition, crewEvents, focusedTurn, runRecord?.status],
  );
  /* A crew's members, drawn beside the lead where the editor draws them
     (including where this browser's author dragged them). */
  const crewFlowId = runRecord?.flow_id;
  const crewOverlay = useMemo(
    () =>
      crewFlowId ? crewMapOverlay(ranDefinition, crewEvents, readCrewLayout(crewFlowId)) : null,
    [ranDefinition, crewEvents, crewFlowId],
  );
  /* The crew's steps on the turn's span, from the same step tree. */
  const crewTree = useMemo(() => turnTree(crewEvents ?? []), [crewEvents]);
  const crewBars = useMemo(() => turnTimeline(crewTree), [crewTree]);
  /* A step the map or the timing view asks the crew pane to open. Tied to the
     page it was asked on, like `crewFocus`, so another run's pane never opens
     on it. */
  const [crewAsk, setCrewAsk] = useState<{ runId: string; stepId: string; page: string } | null>(
    null,
  );
  const crewOpen = useMemo(
    () => (crewAsk && crewAsk.page === id ? { runId: crewAsk.runId, stepId: crewAsk.stepId } : null),
    [crewAsk, id],
  );
  /* The lit tile, until the reader clicks one on the map themselves. `undefined`
     when the picked step is the whole turn's: no one agent did it. */
  const [crewLit, setCrewLit] = useState<string | null | undefined>(undefined);
  const onCrewFocus = useCallback(
    (focus: CrewFocus) => {
      if (!id) return;
      setCrewFocus({ ...focus, page: id });
      if (focus.agent === undefined) {
        setCrewLit(undefined);
        return;
      }
      // The map draws the members, so the one who did the step is lit. A
      // member renamed or removed since the run has no tile, and lights the
      // lead it worked for.
      setCrewLit(crewTileId(ranDefinition, focus.agent) ?? crewTileId(ranDefinition, null));
    },
    [id, ranDefinition],
  );
  const tree = useRunTree({
    runId: id,
    live: null,
    canvasNodeIds: ranNodeIds,
    edges: ranEdges,
    /* **true by construction here**, which is the whole reason this page
       can afford the synthesised rows and the editor cannot. `versionMatches`
       guards a claim — that the graph being read is the graph that ran — and
       the editor's canvas *is* the draft, so it can only ever hope. This page
       fetched the executed version, so the claim is a fact.

       That now includes a draft test run, whose snapshot is as exact a record
       as a published version's row — it is what the worker was handed. What
       still declines is a run with *no* recorded definition (a pruned version,
       or a draft run from before snapshots): there the page is in exactly the
       editor's position and says so by showing the rows the run recorded and
       nothing invented around them. */
    versionMatches: Boolean(ranDefinition),
    /* Reaches the rows too, now that this page can draw them: a step the
       run went around is a step, and `refuse` beside *Pay* is the inconsistency
       that rule exists to remove. `humaniseNodeId` alone, because a row the run
       never recorded has no node type to look a description up by. */
    nameOf: humaniseNodeId,
    selectedId: null,
    onSelectStep: noopSelect,
    runLabel: runRecord ? `run_${runRecord.id.slice(0, 8)}` : undefined,
    describe,
    finished: terminal,
    /* The run's own status, not the tree's rollup of its rows. This page opens
       no live stream, so without it the pane read a parked run's `running`
       rollup and called the run finished — the browser's finding. */
    status: runRecord?.status as RunOverallStatus | undefined,
    inFlight: isRunInFlight(runRecord?.status),
    waitingStepId: pendingGate?.nodeId ?? null,
    crewFacts,
  });

  /* Where the page lands. `useRunTree` defaults to the run root, which is the
     honest default *for the drawer* — it opens beside a canvas that is already
     showing the run, so "pick a row" is a reasonable first screen. This page is
     the run, and the flat list it replaces always opened on a step. The hook
     already opens itself on a failure and walks into sub-flows to find one, so
     this only has to cover the run that did not fail: land on the last step,
     which is what `autoPickStep` did and what a reader arriving at a finished
     run is almost always there to see.

     Once, guarded by a ref rather than by state, so it cannot argue with a
     reader who has since picked something else. */
  const landed = useRef(false);
  useEffect(() => {
    if (landed.current || !tree.root || tree.failure) return;
    const last = [...tree.rows]
      .reverse()
      .find((row) => row.kind === 'node' && row.node.kind === 'step');
    if (last?.kind !== 'node') return;
    landed.current = true;
    tree.select(last.node);
  }, [tree]);

  if (runQuery.isLoading) {
    /* Same frame and wrapper as the loaded page, so the swap cannot reflow.
       This page is read-only with no measurable rail content, so per the
       detail-page skill's zone 4 it is a single column inside the wrapper —
       no `DETAIL_GRID`. That is conformance, not an exception. */
    return (
      <div className={RUN_PAGE_FRAME}>
        <div className={RUN_PAGE_WRAPPER}>
          <div className="flex flex-col gap-3">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="h-8 w-72" />
          </div>
          <Skeleton className="h-24 w-full rounded" />
          <Skeleton className="h-64 w-full rounded" />
          <Skeleton className="h-40 w-full rounded" />
        </div>
      </div>
    );
  }
  if (runQuery.isError || !runQuery.data) {
    /* The skill's error shape — the sentence, and a ghost Retry. A page
       whose only exit was the browser's back button treated every transient
       fetch failure as terminal. */
    return (
      <div className="flex flex-col items-start gap-3 p-8">
        <p className="text-sm text-danger-ink">
          Couldn’t load this run — it may belong to another workspace.
        </p>
        <Button variant="ghost" onClick={() => void refetchRun()}>
          Retry
        </Button>
      </div>
    );
  }

  const run = runQuery.data;
  const steps = stepsQuery.data?.items ?? [];
  const usage = runUsage(run, steps);
  const traceEvents = traceQuery.data?.items ?? [];
  const crewRun = ranDefinition
    ? ranDefinition.flow_type === 'crew'
    : steps.length === 0 && isConversationRun(steps, traceEvents);
  const traceLinks = Array.isArray(traceLinksQuery.data) ? traceLinksQuery.data : [];
  const pending = pendingApproval(run, traceEvents);
  const runOutputPorts = Object.entries(runOutput.data?.ports ?? {}).filter(
    ([, items]) => items.length > 0,
  );
  /* The two halves for a crew: the lead's answer (the run's output) and what
     it was asked (the turn's first human message). */
  const crewResult = crewRun ? crewAnswer(runOutput.data) : null;
  const askedEvent = crewRun ? traceEvents.find((event) => event.event === 'human_message') : undefined;
  const crewAsked = askedEvent ? String(askedEvent.payload.content ?? '') || null : null;
  /* The timeline's bar labels, from the same `describe` the tree reads — it sits
     directly above the tree and drew `Set Fields` twice for two different steps
     while the tree beside it had already stopped doing that. A run has one set
     of names or it has none. */
  const stepLabel = (step: StepOut) => {
    // `node_id` is nullable on the wire, and a step without one has no name to
    // give: the type is the only true thing left to say about that bar.
    const path = step.node_id;
    if (!path) return step.node_type;
    // The step's own id, not its path: a bar for a step inside a sub-flow is
    // labelled `Inner`, the same word its row in the tree carries.
    return describe({
      nodeId: parsePath(path).at(-1)?.nodeId ?? path,
      nodeType: step.node_type,
    }).name ?? path;
  };
  /* The focused row's `StepOut`, when the row is a real step of this run — the
     tree also focuses the run root, loop groups and never-ran rows, none of
     which have one. `path` is the qualified node id, which for a top-level step
     is the step's own. */
  const selectedStep =
    tree.focused?.kind === 'step'
      ? (steps.find((step) => step.node_id === tree.focused?.path) ?? null)
      : null;
  /* The timeline still selects, and now it selects *through the tree* rather
     than through a second piece of page state that could disagree with it. */
  const selectByNodeId = (nodeId: string) => {
    const row = tree.rows.find(
      (candidate) => candidate.kind === 'node' && candidate.node.path === nodeId,
    );
    if (row?.kind === 'node') tree.select(row.node);
  };
  /* The map needs the workflow that ran, so it is offered wherever the run detail found
     one — a published version or a draft run's snapshot alike. Only a run with
     no recorded definition keeps the timeline alone, which is the one case
     where a map really would be a picture of something that did not happen. */
  const canMap = mapFits && Boolean(ranDefinition?.nodes.length);
  /* What is on screen, which is not the same as what the reader last chose: a
     window narrowed below the map's width keeps their choice and shows the
     timeline. The browser once found the heading saying "Where the run went"
     over a list of bars because of it; the single heading removes the class
     of bug rather than the instance, and this still decides the *description*
     and the legend, which do have to follow what is drawn. */
  const showingMap = canMap && mapView === 'map';
  /* What the legend has to explain: the state of every tile actually on the
     map, which is the executed version's nodes seen through the run graph. */
  const mapStates = [
    ...(ranDefinition?.nodes ?? []).map((node) => tree.graph.nodes[node.id] ?? 'idle'),
    ...(crewOverlay?.members ?? []).map((member) => tree.graph.nodes[member.id] ?? 'idle'),
  ];
  const crewMap = crewRun && Boolean(crewOverlay);
  /* A member's tile opens the first time the lead asked it, in the turn
     the map is showing. A member nobody asked has nothing to open. */
  const selectOnMap = (nodeId: string) => {
    const member = crewOverlay?.members.find((each) => each.id === nodeId);
    if (!member) {
      setCrewLit(undefined);
      selectByNodeId(nodeId);
      return;
    }
    setCrewLit(nodeId);
    const asked = crewTree.nodes.find(
      (node) => node.kind === 'delegation' && node.member === member.name,
    );
    if (asked && crewTurnId && id) setCrewAsk({ runId: crewTurnId, stepId: asked.id, page: id });
  };
  const selectBar = (stepId: string) => {
    if (crewTurnId && id) setCrewAsk({ runId: crewTurnId, stepId, page: id });
  };
  const crewSpan = crewTimelineSpan(crewBars);
  const failedIndex = steps.findIndex((step) => step.status === 'failed');
  // Null unless the run row carries a classified failure — a cancel's
  // reason lives in the same column and is not a fault to assign blame for.
  const failure = run.status === 'failed' ? parseRunFailure(run.error) : null;
  /* Loop ramp: how many items the failed step was working through, read off
     that step's own error bag. The failed `run_steps` row is the only place
     that count exists — the run row records which node failed, never how much
     it was carrying — and a run from before the field simply has none, which
     reads as "no hint" rather than as "zero items". */
  const failedItems = Number(steps[failedIndex]?.error?.input_items);
  /* The overflow's one occupant, and it is only ever there when the state did
     not already put it in the primary's slot: downloading a run's output
     is a real action on a run that failed or is still going, and it is far too
     rare to spend a button on beside the thing that state is actually for. */
  const downloadOutput = () =>
    downloadJson(
      `run-${run.id.slice(0, 8)}.json`,
      Object.fromEntries(
        runOutputPorts.map(([port, items]) => [port, items.map((item) => item.json)]),
      ),
    );
  /**
   * **exactly one primary, and the state picks it.**
   *
   * The page used to offer the same three controls whatever the run had done,
   * which meant the one thing worth doing next was never the one thing on
   * offer. Each state has a different next move and only one: a running run can
   * only be stopped, a parked one is *asking a question* and the page exists to
   * answer it, a failed one is read for its failure, and a finished one has
   * nothing left but its output.
   *
   * What is **not** here is as much of the design as what is: no "Run it
   * again". Re-running is starting new work, and this page is the record of one
   * execution — see the detail pane's footer, which makes the same argument for
   * every step.
   */
  /**
   * Reveal the step that failed: select its row and bring the workspace to it.
   *
   * Named once because two controls do it — the hero primary and the failure
   * banner's own button, which is exactly the pair the design draws on a failed
   * run. The tree walks children-first, so on a run that died three levels down
   * this lands on the step that actually threw rather than the sub-flow row
   * that reported it.
   */
  const showTheFailure = () => {
    if (!tree.failure) return;
    tree.select(tree.failure);
    workspaceRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  };

  /* The name for the step a gate has parked on — `Approve refund`, not
     `approve_refund`. Only this page holds both the gate and the tree, and the
     banner's identity line is the design's one place that says where the
     decision is being asked. */
  const waitingStepName = pending
    ? (tree.root?.children ?? []).find((node) => node.path === pending.nodeId)?.displayName
    : undefined;

  const heroPrimary = !terminal ? (
    run.status === 'awaiting_human' ? (
      <Button
        size="sm"
        icon={<Pause className="h-4 w-4" aria-hidden />}
        onClick={() => bannerRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })}
      >
        {/* "Review the 1 items" is what the browser showed. A gate over one
            item and a gate over four hundred are different decisions, which is
            why the count is here at all — so it has to be able to say one. */}
        {!pending?.itemsCount
          ? 'Review the decision'
          : pending.itemsCount === 1
            ? 'Review the item'
            : `Review the ${pending.itemsCount} items`}
      </Button>
    ) : (
      /* and now also the primary for a running run: it is the only control
         that applies to one. A `danger` variant in the primary's slot rather
         than a bare destructive button beside it — stopping a run is what the
         reader of a running run came here to be able to do. */
      <Button
        variant="danger"
        size="sm"
        icon={<CircleStop className="h-4 w-4" aria-hidden />}
        onClick={() => setConfirmingStop(true)}
      >
        Stop run
      </Button>
    )
  ) : run.status === 'failed' && tree.failure ? (
    <Button
      variant="danger"
      size="sm"
      icon={<AlertTriangle className="h-4 w-4" aria-hidden />}
      /* Navigational, not destructive. */
      onClick={showTheFailure}
    >
      Take me to the problem
    </Button>
  ) : (
    /* Disabled, never hidden (the detail-page skill's rule): a run that
       produced nothing — a cancelled one, a flow shape with no assembled
       output — keeps the cluster the same width and says why in the tooltip,
       rather than moving every button beside it. */
    <Button
      size="sm"
      icon={<Download className="h-4 w-4" aria-hidden />}
      disabled={!runOutputPorts.length}
      title={runOutputPorts.length ? undefined : 'This run assembled no output'}
      onClick={downloadOutput}
    >
      Download the output
    </Button>
  );

  /* One description of the run, read three ways: the lede's
     sentence, the progress track's segments and the four tiles. One input so
     they cannot disagree about the same run, which is exactly how the old strip
     came to say "9 steps · all steps finished" over a run that had failed. */
  const hero: RunHeroInput = {
    status: run.status as RunOverallStatus,
    root: tree.root,
    durationMs: runDurationMs(run),
    usage,
    waitingStepId: pending?.nodeId ?? null,
    waitingItems: pending?.itemsCount ?? null,
    /* This page's run, so `traceEvents`, not the turn the pane picked. */
    crew: crewRun
      ? {
          asked: turnStrip(turnTree(traceEvents)).members,
          total: crewOverlay?.members.length ?? 0,
        }
      : null,
    /* The same counts Run details' Safety checks widget prints. */
    checks: { ...checkCounts(traceEvents), trust: run.trust_status },

    /* A workflow counts against the steps of the definition that ran, as
       the map judges them, not only the rows written so far. A crew's map is
       its members, not steps, so it has none. */
    /* A crew's steps are its step tree's work rows. A trace retention has
       pruned has none, and the rows are then all there is to count. */
    crewSteps:
      crewRun && traceEvents.length > 0
        ? crewStepSegments(turnTree(traceEvents), run.status)
        : null,
    ahead: crewRun
      ? null
      : ranNodeIds.flatMap((nodeId) => {
          const state = tree.graph.nodes[nodeId];
          if (state !== 'queued' && state !== 'skipped') return [];
          return [
            {
              id: nodeId,
              name: humaniseNodeId(nodeId),
              state: state === 'queued' ? ('idle' as const) : ('skipped' as const),
            },
          ];
        }),
  };
  const progress = runProgress(hero);
  const tiles = runHeroTiles(hero);

  /* The map docks on top of the step pane, in the same box, instead of
     being a section of its own above it. Clicking a tile changes the pane
     directly under it, so both are on screen together; apart, the pane sat
     below the fold and a click changed something the reader could not see.
     Not sticky: the hero above already sticks, at a height that changes as it
     condenses, and a second bar pinned under it would need that height. */
  const mapPanel =
    steps.length > 0 ? (
      <div className="shrink-0 border-b border-line">
        {showingMap ? (
          <RunMap
            /* No height here: `RunMap` sizes its own box to the picture
               inside it (`mapContentHeight`). `clamp(240px,36vh,420px)`
               measured the *window*, so a five-step run in a straight line
               was centred in 360px of panel with two thirds of it dotted
               background. */
            className="bg-nested"
            maxHeight={MAP_DOCKED_MAX_H}
            definition={ranDefinition as FlowDefinition}
            graph={tree.graph}
            passes={loopPasses(tree.root)}
            /* How long each step took, under its tile. Off the tree,
               which already rolled a loop's passes and a sub-flow's rows
               into one duration per step. */
            durations={stepDurations(tree.root)}
            manifestOf={(type) => manifests.get(type)}
            nameOf={humaniseNodeId}
            crew={crewRun ? crewOverlay : null}
            runFinished={terminal}
            selectedId={crewRun && crewLit ? crewLit : (tree.focused?.path ?? null)}
            onSelect={selectOnMap}
          />
        ) : crewRun ? (
          <CrewTimeline
            className="bg-surface"
            bars={crewBars}
            selectedId={crewOpen && crewOpen.runId === crewTurnId ? crewOpen.stepId : null}
            onSelect={selectBar}
          />
        ) : (
          <RunTimeline
            className="bg-surface"
            steps={steps}
            label={stepLabel}
            /* The axis's right-hand mark — the design's `.tl-axis`, which
               labels the span the bars are drawn against. Without it a bar
               two thirds of the way along the track is a proportion of
               nothing a reader can name. */
            totalLabel={formatDuration(runDurationMs(run))}
            selectedNodeId={selectedStep?.node_id ?? null}
            onSelect={selectByNodeId}
          />
        )}
        {/* The design's `.legend`: a strip on the panel's bottom edge, and
            the same strip whichever view is showing. */}
        <RunMapFoot>
          {showingMap ? (
            <RunMapLegend states={mapStates} runFinished={terminal} crew={crewMap} />
          ) : crewRun ? (
            <span>
              Gaps are time nobody spent working.
              {/* The turn's span, off its bars: a picked turn is not this
                  run, and the run's wall clock would be another turn's. */}
              {crewSpan > 0 && ` The turn took ${formatDuration(crewSpan)} in all.`}
            </span>
          ) : (
            <span>
              Gaps are time nobody spent working. The run took{' '}
              {formatDuration(runDurationMs(run))} in all.
            </span>
          )}
        </RunMapFoot>
      </div>
    ) : null;
  const mapViewTabs = canMap ? (
    <SegmentedTabs aria-label="View" value={mapView} onChange={setMapView} options={MAP_VIEW_OPTIONS} />
  ) : null;

  return (
    <div className={RUN_PAGE_FRAME}>
      <div className={RUN_PAGE_WRAPPER}>
      {/* The one thing on this page that a reader who cannot see it
          change would otherwise miss — that the run parked, failed or
          finished while they were reading it. First in the wrapper because a
          live region's position in the DOM is the one thing about it a reader
          never perceives, and the top is where it is easiest not to move. */}
      <RunAnnouncer
        sentence={runAnnouncement({
          status: run.status,
          steps: steps.map((step) => ({ label: stepLabel(step), status: step.status })),
          waitingFor: pending?.title ?? null,
        })}
        /* The two queries the sentence reads besides the run row itself. The
           page renders as soon as the run arrives, so without this the region
           announced the steps landing and the gate's prompt resolving as though
           they were things the run had just done — which is what the browser
           showed on a run that had been finished for days. */
        ready={!stepsQuery.isPending && !traceQuery.isPending}
      />
      {/* `sticky` is the whole of it: on a 40-step run **Stop run** and
          **Open workflow** used to scroll off and never come back, and Stop is
          time-sensitive in a way even Save is not.

          The frame stays `DETAIL_PAGE_FRAME`, *not* `_STICKY`, and `03`'s
          asked for both. `_STICKY`'s `pb-28` clears a `StickyActionBar` — read
          its docstring — and this page is read-only, with nothing to be dirty
          against and no bar to clear. `SkillNewPage` is the precedent and says
          so in as many words. A sticky hero and a sticky action bar are two
          different stickies; only one of them is on this page. */}
      <PageHeader
        sticky
        back={{ to: '/runs', label: 'Runs' }}
        eyebrow={
          <MetaBar
            items={[
              <RunStatusBadge key="status" status={run.status} />,
              /* What the checks did to this run, next to how it ended —
                 the two are independent, and a blocked run that still succeeded
                 is exactly the case a single badge would misreport. Asked
                 first, because a clean run's badge is an element that draws
                 nothing, and the row would put a separator around it. */
              hasTrustBadge(run.trust_status) ? (
                <TrustStatusBadge key="trust" status={run.trust_status} />
              ) : null,
              `Started by ${startedByLabel(run)}`,
              /* A chat turn says which, and links to the chat it is in. */
              run.conversation_id ? (
                <TurnOfConversation
                  key="turn"
                  conversationId={run.conversation_id}
                  turn={run.turn ?? null}
                />
              ) : null,
              <Timestamp key="at" iso={run.created_at} />,
              /* One unit, so the short id never wraps away from its copy
                 control. The control copies the full id: the short one is for
                 reading, and nothing can be looked up by it. Icon only: a
                 labelled button pushed the line past the column beside the
                 action cluster and wrapped the id onto a second line. */
              <span key="id" className="inline-flex items-center gap-0.5 whitespace-nowrap">
                <span className="font-mono">run_{run.id.slice(0, 8)}</span>
                <CopyButton iconOnly label="Copy the full run ID" value={run.id} />
              </span>,
            ]}
          />
        }
        title={run.flow_name}
        /* The lede — the run in one sentence, four states of it. **Not** the
           flow's description: this hero is a record, and what orients a reader
           of one execution is what that execution did.

           No flow avatar before the title. The prototype draws an `EL`
           tile there; `PageHeader` paints the destination's own icon as a
           watermark *behind* the title (`navIconFor`), and a tile in front of
           the words plus a mark behind them is two things competing in one
           line. The prototype was drawn before the watermark existed. */
        lede={runLede(hero)}
        /* The progress track, inside the hero and folding with it — a
           picture of the run, above the fold, where "did all of it run" is
           answered before a word is read. */
        below={<RunProgressTrack progress={progress} status={run.status as RunOverallStatus} />}
        actions={
          <>
            {/* The `‹ Newer · Older ›`. First in the cluster: it is
                navigation between records rather than an action on this one,
                which is the quietest thing here and belongs furthest from the
                primary. */}
            <RunSwitcher
              flowId={run.flow_id}
              runId={run.id}
              conversationId={run.conversation_id}
            />
            {/* A parked run can still be stopped, but stopping is not what
                the page is for while it is holding a question — the decision
                is. So Stop keeps its place among the secondaries here and takes
                the primary's slot only for a run that is actually running.

                A `ConfirmDialog`, not the inline popover this had: that one
                grew inside the action cluster and pushed everything beside it
                sideways as it appeared, and it trapped no focus, so the
                destructive button it revealed was reachable by a Tab that had
                no idea a question had been asked. */}
            {run.status === 'awaiting_human' && (
              <Button
                variant="danger"
                size="sm"
                icon={<CircleStop className="h-4 w-4" aria-hidden />}
                onClick={() => setConfirmingStop(true)}
              >
                Stop run
              </Button>
            )}
            {/* The deep links used to sit here, one ghost button per
                platform. They moved into the fold's **Related**: they are
                a place to go *after* reading the run, and a hero that grows a
                button per connector is a hero whose one primary is one of five
                things. */}
            {/* With the run, not just the workflow. This link used to drop
                it, so the editor fell through to "the flow's latest run" — and
                a reader who arrived from *this* run was shown another one,
                with nothing saying so. */}
            {/* The chat this turn is one of, said as a button and not only
                as the meta line's one linked word. */}
            {run.conversation_id && (
              <Link
                to={`/conversations/${run.conversation_id}`}
                className={buttonClass({ variant: 'secondary' })}
              >
                <MessagesSquare className="h-4 w-4" aria-hidden />
                Open conversation
              </Link>
            )}
            {!run.generated_flow && (
              <Link
                to={`/flows/${run.flow_id}/edit?run=${run.id}`}
                className={buttonClass({ variant: 'secondary' })}
              >
                <GitBranch className="h-4 w-4" aria-hidden />
                Open workflow
              </Link>
            )}
            {/* ** — the overflow goes before the primary, not after it.**
                The prototype draws `⋯` last, hard against the edge;
                `PageHeaderProps.actions` states the order the whole product
                follows — secondaries, then any overflow, then the one primary,
                last — and a hero whose cluster orders differently from every
                other detail page is a worse outcome than one that differs from
                a mockup. This is the single place in the parity plan where the
                design system wins over the prototype. */}
            <Menu>
              <Tooltip content="More actions for this run">
                <MenuTrigger asChild>
                  <button
                    type="button"
                    aria-label="More actions for this run"
                    className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                  >
                    <MoreHorizontal size={15} aria-hidden />
                  </button>
                </MenuTrigger>
              </Tooltip>
              <MenuContent align="end">
                {/* Only where the state put something else in the primary's
                    slot — the same action twice in one cluster is worse than
                    a short menu. */}
                {(!terminal || run.status === 'failed') && (
                  <MenuItem
                    icon={<Download className="h-4 w-4" aria-hidden />}
                    disabled={!runOutputPorts.length}
                    onSelect={downloadOutput}
                  >
                    Download the output
                  </MenuItem>
                )}
                <MenuItem
                  icon={<Copy className="h-4 w-4" aria-hidden />}
                  onSelect={() => void navigator.clipboard?.writeText(run.id)}
                >
                  Copy the run ID
                </MenuItem>
              </MenuContent>
            </Menu>
            {/* Last child, hard against the edge — the cluster's one primary,
                whichever it turned out to be. */}
            {heroPrimary}
          </>
        }
      />

      {/* **Above the tiles, as the design stacks it** (`banner → stats → map`).
          The tiles are four measurements; the banner is the question the run is
          asking or the reason it stopped, and it is why the page was opened.
          Under the strip it was the fifth thing read.

          The strip is the drawer's too — it is what fixes *approval before
          failure* in one place. Uncapped here: a page column scrolls, so a long
          traceback is simply long, where in a 229px drawer body it would push
          the tree off the bottom. */}
      <RunBannerStrip
        approval={
          pending ? (
            <div ref={bannerRef}>
              <ApprovalBanner
                runId={run.id}
                pending={pending}
                stepName={waitingStepName}
                onAnswered={() => {
                  void refetchRun();
                  void refetchSteps();
                  void refetchTrace();
                }}
              />
            </div>
          ) : undefined
        }
        failure={
          failure ? (
            /* "Whose fault was this" is the question a reader arrives with —
               the steps answer "where", which only matters once they know the
               run was not theirs to fix (or that it was). */
            <RunFailureBanner
              failure={failure}
              runId={run.id}
              stepName={tree.failure ? nodeName(tree.failure) : undefined}
              /* The design's banner button reveals the step *on this page*
                 rather than navigating to the editor for it — the same move the
                 hero primary makes, which is also how the design draws the
                 pair. The `flowId` link stays the fallback for a surface with no
                 workspace to scroll to. */
              onFocusStep={tree.failure ? showTheFailure : undefined}
              flowId={run.flow_id}
              // Only ever populated by a deployment that set
              // `TAMTREE_SHOW_ERROR_DETAILS`; elsewhere the API does not send it.
              details={run.error_details}
              inputItems={Number.isFinite(failedItems) ? failedItems : undefined}
            />
          ) : undefined
        }
      />

      {/* The answer first, then the measurements of it. */}
      {run.status === 'succeeded' &&
        (crewRun ? (
          crewResult && <RunResult kind="crew" asked={crewAsked} answer={crewResult} />
        ) : (
          runOutputPorts.length > 0 && <RunResult kind="workflow" ports={runOutputPorts} />
        ))}

      {/* `StatTile`, not the private `Stat` this page used to declare. That
          fork was visible, not merely structural — its label was
          `text-xs font-semibold uppercase tracking-wide` against the tile's
          `text-xs font-medium`, and its value `text-lg` against the tile's 26px
          — so a run's tiles were a different size from every other page's. */}
      {/* **`Result · Time taken · Items produced · Cost`**, in place of
          `Progress · Duration · Usage`. Three measurements became four answers:
          the first tile now says what happened in words (*Finished*, *Stopped
          at step 4*, *Waiting for you*) rather than counting the steps, which
          is a number the progress track above already draws.

          The labels move with the state — a run still going has spent *time so
          far*, and `Time taken` over a number still climbing is the same lie as
          a full progress bar. `run-hero.ts` owns every word of it. */}
      <StatStrip>
        {tiles.map((tile) => (
          <StatTile
            key={tile.label}
            label={tile.label}
            value={tile.value}
            detail={tile.detail}
            tone={tile.tone}
          />
        ))}
        {/* **Version left this strip** for the fold below, where it can
            say what a draft run or a published one actually means. A tile can
            print `v3`; the question a reader has is whether the workflow has
            changed since, and that needs a sentence. */}
      </StatStrip>

      <StopRunDialog
        isOpen={confirmingStop}
        isStopping={cancel.isPending}
        error={
          cancel.isError
            ? cancel.error instanceof Error
              ? cancel.error.message
              : 'Couldn’t stop this run.'
            : null
        }
        onClose={() => setConfirmingStop(false)}
        onConfirm={() => cancel.mutate()}
      />

      {/* The map is no longer a section of its own — see `mapPanel`. */}

      {/* A crew segment writes no StepRecord of its own, so its trace has no
          step to hang off. Without this the agent's whole story would be
          unreachable for exactly the runs it was written for. A crew run does
          now carry bookkeeping rows (`crew-usage:…`, `delegate:…`), but their
          Agent view shows only their own model calls, so a run with crew
          events (`step_id: "crew"`) gets the transcript whatever its rows. */}
      {/* A **crew** reads here as it does in
          the editor's drawer — the whole conversation, each turn opening into
          its step tree, and the picked step in an inspector — in place of the
          transcript and the bookkeeping rows ("Step by step") it had. One
          component on both surfaces, so the two cannot tell a crew's story
          two ways. The definition says it is a crew; until it loads (or if
          the version is gone) a stepless run with events is one. */}
      {crewRun ? (
        <Section
          icon={Bot}
          title="What the agent did"
          description={
            run.conversation_id
              ? 'Every turn of this conversation. Open a turn to see its steps, and pick a step to read what it was given and what it did.'
              : 'Pick a step on the left to read what it was given and what it did.'
          }
          frame={false}
          actions={
            <>
            {!workspaceExpanded && mapViewTabs}
            <Button
              variant="secondary"
              size="sm"
              aria-expanded={workspaceExpanded}
              onClick={() => setWorkspaceExpanded((open) => !open)}
              icon={
                workspaceExpanded ? (
                  <Minimize2 className="h-4 w-4" aria-hidden />
                ) : (
                  <Maximize2 className="h-4 w-4" aria-hidden />
                )
              }
            >
              {workspaceExpanded ? 'Shrink' : 'Expand'}
            </Button>
            </>
          }
        >
          <div
            className="flex flex-col overflow-hidden rounded border border-line bg-surface"
            style={{ height: workspaceHeight(workspaceExpanded, Boolean(mapPanel)) }}
          >
            {!workspaceExpanded && mapPanel}
            <div className="min-h-0 flex-1">
            <CrewRunBody
              key={run.id}
              runId={run.id}
              conversationId={run.conversation_id ?? null}
              events={traceEvents}
              loading={traceQuery.isLoading}
              runStatus={run.status}
              expanded={workspaceExpanded}
              steps={steps}
              onFocus={onCrewFocus}
              openStep={crewOpen}
              actions={(picked) => <CrewStepActions key={`${picked.runId}:${picked.node.id}`} {...picked} />}
            />
            </div>
          </div>
        </Section>
      ) : isConversationRun(steps, traceEvents) && (
        <Section
          icon={Bot}
          title="What the agent did"
          description="This run worked as one agent rather than as steps, so there is a transcript here instead of a list — what it was asked, what it reached for, and what it decided."
        >
          <div className="p-5">
            <AgentTracePanel
              runId={run.id}
              stepId={null}
              events={traceEvents}
              loading={traceQuery.isLoading}
              standalone
              steps={steps}
            />
          </div>
        </Section>
      )}

      {/* The split workspace, in place of the flat list beside a detail
          card in a hand-rolled `lg:` grid. Two fixes in one: the tree
          stops lying about a run's nesting, and picking a step no longer relays
          the page out under the reader. The old grid was a *media* query, so it
          measured the window rather than this column and gave a different
          layout depending on shell chrome it could not see. */}
      {/* A run with no rows gets a sentence, not an empty split panel. The
          three cases are the flat list's, kept word for word: a run still
          starting, a **crew** run whose story is the trace above (per
          the crew-run gap analysis, this page's one remaining reason to exist — an
          empty workspace saying "no steps recorded" would read as a failure of
          the page rather than the shape of the run), and a genuinely empty
          one. */}
      {crewRun ? null : steps.length === 0 ? (
        <Section icon={ListTree} title="Step by step">
          <p className="px-5 py-5 text-sm text-ink-3">
            {!terminal
              ? 'Waiting for the first step…'
              : traceEvents.length > 0
                ? 'This run worked as a single agent — see what it did above.'
                : 'No steps were recorded for this run.'}
          </p>
        </Section>
      ) : (
      <div ref={workspaceRef}>
      {/* The heading is out here now, where every other section on the
          page keeps its own: a 22px title with the glyph, the count beside it
          and the sentence under it. `RunWorkspace` drew a 14px `<h2>` and a
          hint *inside* its card, which is the treatment `Section`'s docstring
          says it replaced. `frame={false}` because the panel is already a
          bordered box with a measured height, and a second border round a
          first is what that prop exists to avoid. */}
      <Section
        icon={ListTree}
        title="Step by step"
        /* The tree's own count, not a second one: `rowItemLabel` is what the
           root row prints, so the heading and the first row under it cannot
           disagree about how big this run is. */
        count={tree.root ? `· ${rowItemLabel(tree.root)}` : undefined}
        description="Pick a step on the left and read what it received and produced on the right. Nothing moves off screen when you change your mind."
        frame={false}
        actions={
          /* The one control that has to cross the boundary — it belongs on this
             row and the height it changes belongs to the panel, so the state is
             the page's and the panel takes it as a prop. */
          <>
          {!workspaceExpanded && mapViewTabs}
          <Button
            /* The design's `.btn.sm` — a bordered 28px button, not a ghost.
               Beside a section heading with nothing else on the row, a
               borderless label reads as part of the copy; the box is what says
               it is a control. */
            variant="secondary"
            size="sm"
            aria-expanded={workspaceExpanded}
            onClick={() => setWorkspaceExpanded((open) => !open)}
            icon={
              workspaceExpanded ? (
                <Minimize2 className="h-4 w-4" aria-hidden />
              ) : (
                <Maximize2 className="h-4 w-4" aria-hidden />
              )
            }
          >
            {workspaceExpanded ? 'Shrink' : 'Expand'}
          </Button>
          </>
        }
      >
      <RunWorkspace
        runId={run.id}
        tree={tree}
        expanded={workspaceExpanded}
        header={mapPanel}
        /* The wiring of the version that ran, so the pane can say *where*
           a step's input came from. Empty while it loads, and empty for good
           if the version is gone — which is what the pane already degraded to
           and says so at its prop. */
        connections={ranConnections}
        /* The tile, from the same `/api/node-types` the names come from —
           one fetch, both halves of what a type knows. */
        manifestOf={(nodeType) => manifests.get(nodeType)}
        /* The one navigating action: `?node=` says "the problem is here", `?run=`
           pins the editor to this run. Ask's runs have no editor. */
        onReveal={run.generated_flow ? undefined : (nodeId) => void navigate(`/flows/${run.flow_id}/edit?run=${run.id}&node=${nodeId}`)}
        /* The per-step trace is now a **view** of the shared pane
           (`What the agent did`), not a block under it, which is what put it
           in the editor's drawer too. It shows on the rows that have internals
           and nowhere else. The slot below keeps only what is genuinely this
           page's. */
        traceEvents={traceEvents}
        traceLoading={traceQuery.isLoading}
        detailSlot={
          /* What this page has and the drawer does not — **one** thing now,
             where there were three. Bucket 2 took the other two into the shared
             pane, which is what put them in the editor: the usage line moved
             (drawn off the tree's own rollup) and the agent trace turned
             into a view. What is left is the trace-to-fix pair, and later work
             will move those through this same slot. */
          selectedStep && (
            <div
              data-testid="step-extras"
              className="mt-3 flex flex-col gap-3 border-t border-line pt-3"
            >
              <StepActions runId={run.id} step={selectedStep} />
            </div>
          )
        }
      />
      </Section>
      </div>
      )}

      {/* last on the page: the run's own record, folded. Everything in it
          was already here — in the stat strip, in the hero's eyebrow, in a
          cluster of ghost buttons — competing with the answer for the reader's
          attention. */}
      <RunDetailsFold
        run={run}
        steps={steps}
        usage={usage}
        traceLinks={traceLinks}
        events={traceQuery.data?.items}
      />
      </div>
    </div>
  );
}

/** "Turn 3 of 12 · conversation", the last word linking to the chat. The
 *  total is the newest turn's own number, so it stays right past the window
 *  the turns query loads. */
function TurnOfConversation({
  conversationId,
  turn,
}: {
  conversationId: string;
  turn: number | null;
}) {
  const { turns } = useConversationTurns(conversationId);
  const total = turns.at(-1)?.turn;
  return (
    <span>
      {turn ? `Turn ${turn}` : 'Turn'}
      {total ? ` of ${total}` : ''} ·{' '}
      <Link to={`/conversations/${conversationId}`} className="font-medium text-brand-ink hover:underline">
        conversation
      </Link>
    </span>
  );
}

