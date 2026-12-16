/**
 * Everything the run drawer's body knows, owned by the editor rather than by
 * the body.
 *
 * Two reasons it is a hook up here and not `useState` down there:
 *
 * 1. **The drawer has two mount points.** Docked it is a row of the canvas
 *    column; expanded it is an overlay of the whole editor grid. Those are
 *    different places in the React tree, so pressing `F` unmounts the drawer and
 *    remounts it — and a tree whose expanded rows, filter and detail view lived
 *    inside it would reset every time someone looked closer. Same argument
 *    `useRunDrawer` already makes for the mode and the height.
 * 2. **Selection is the editor's, not the tree's**. There is exactly one
 *    selection in this editor: clicking a tree row whose step is on this canvas
 *    selects the tile and opens the inspector, and selecting the tile highlights
 *    the row. That only works if the tree reads and writes the canvas's own
 *    selection state rather than keeping a second one that looks like it.
 *
 * The one piece of state the tree *does* own is `focusPath` — which row the
 * detail pane is answering about. It is not the same thing as the canvas
 * selection, because a row can have no canvas node at all: a step inside a
 * sub-flow, a loop pass, the run root. Those rows are readable in full and
 * change nothing on the graph, which is the honest behaviour — selecting a tile
 * that is not the thing you clicked would be worse than selecting nothing.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  getRunSteps,
  RUN_STEP_PASS_SEP,
  RUN_STEP_PATH_SEP,
  type StepOut,
} from '../../lib/api/flows';
import type { NodeRunState, RunProgress } from '../run/run';
import { parseStepFailure } from '../../lib/run-errors';
import { isRunInFlight } from '../run/use-editor-run';
import { runGraph, skippedStepRows, type NodeRunFact, type RunGraph, type RunGraphEdge } from '../run/run-graph';
import type { RunStatus } from '../types';
import { linkedStepId } from '../../components/runs/InspectorShell';
import type {
  DetailContext,
  DetailView,
  RunOverallStatus,
} from '../../components/runs/runtree/run-detail';
import {
  ancestorIds,
  buildRunTree,
  type DescribeStep,
  deepestFailure,
  settleRunningRows,
  withSkippedSteps,
  type RunNode,
} from '../../components/runs/runtree/run-tree';
import {
  CHILD_PAGE,
  groupIds,
  isExpanded,
  visibleRows,
  type ExpandOverrides,
  type VisibleRow,
} from '../../components/runs/runtree/tree-state';

/** How often a live run's step rows are re-read. The SSE stream already drives
 *  the tiles and the progress bar; what it cannot describe is the run's *shape*
 *  — nesting, loop passes, per-step counts — which only `run_steps` carries. A
 *  second and a half is faster than a person can read a new row and slow enough
 *  that a long run is not a poll storm. */
const LIVE_POLL_MS = 1500;

/** What joins the canvas's node ids into the single string the tree memo
 *  depends on. A NUL, because no node id can contain one — but written as an
 *  escape: the literal byte sat in the source until now, which made git treat
 *  this whole file as binary and print `Bin 13636 -> 17545 bytes` where a diff
 *  belongs. Same value, same behaviour, reviewable. */
const ID_SEP = '\0';

/** A stable empty for a drawer with no run pinned. Module-level so it keeps its
 *  identity across renders — the components that take these rows memoise on
 *  them, and a fresh `[]` each render is a new prop every render. */
const EMPTY_STEPS: readonly StepOut[] = [];

/** Stable identity for "this canvas has no edges", so the graph memo does not
 *  rebuild on every render of a flow that is one node long. */
const EMPTY_EDGES: readonly RunGraphEdge[] = [];

/** The canvas's node ids, plus any crew tile the crew facts name. */
function withCrewIds(ids: string[], crewFacts: ReadonlyMap<string, RunStatus> | undefined): string[] {
  if (!crewFacts || crewFacts.size === 0) return ids;
  const known = new Set(ids);
  return [...ids, ...[...crewFacts.keys()].filter((id) => !known.has(id))];
}

export interface UseRunTreeArgs {
  /** The run the drawer is showing: the live one, or the flow's last one. */
  runId: string | null;
  /** The live run, when this session started it. Null when the drawer is
   *  showing history, which is the normal case after a reload. */
  live: RunProgress | null | undefined;
  /** The ids of the nodes on this canvas — what decides whether a row may claim
   *  a selection. A string, not the array, so an unrelated edit to a node's
   *  params does not rebuild the tree. */
  canvasNodeIds: string[];
  /**
   * For the synthesised rows — see `withSkippedSteps`. Separate from
   * `describe` because a step the run never reached has no row and therefore no
   * node type, so the id is the only thing to name it from. Optional, and the
   * drawer passes nothing: it sits beside a canvas already printing the names.
   */
  nameOf?: (nodeId: string) => string | undefined;
  /** The editor's one selection, and how to move it. */
  selectedId: string | null;
  onSelectStep: (stepId: string) => void;
  /** What the run's root row is called — `#a1b2c3`, the run's short id. */
  runLabel?: string;
  /**
   * How a row is turned into words a person reads. Optional, and the
   * drawer passes nothing on purpose — it sits beside a canvas already printing
   * every node's name, where a second copy in a 366px tree costs the width that
   * makes the tree readable. `/runs/:id` has no canvas and passes one.
   *
   * **Must be stable** (`useMemo`/`useCallback`): it is a dependency of the
   * tree memo, and a fresh closure each render rebuilds the tree each render.
   */
  describe?: DescribeStep;
  /**
   * This run has reached a terminal state, as the *run record* says — not
   * as its rows imply. The two disagree exactly when the bug this exists for
   * happens: a run killed mid-step leaves that step's row open forever, so
   * rolling "is it finished" up from the rows would ask the stuck row whether
   * it is stuck. See `settleRunningRows`.
   */
  finished?: boolean;
  /**
   * The run's own status, as its **record** says.
   *
   * Without it the context falls back to the tree's rolled-up root, which is a
   * different question: the rollup is the worst of the rows, and a run parked
   * at a gate rolls up to `running` while no row is `awaiting_human` and no row
   * is ever `cancelled`. The drawer normally has `live` and does not need this;
   * `/runs/:id` has no stream at all, so the fallback was the only thing the
   * page's pane ever read — and it told a parked run it had finished.
   */
  status?: RunOverallStatus;
  /**
   * The canvas's own edges, so this hook can derive the run's whole
   * effect on the graph in one pass — the tile states, the edge states *and*
   * the steps a branch decision went around.
   *
   * The derivation moved in here when needed it, because the alternative was
   * a cycle: the tree's facts feed the graph, and the graph's verdict feeds the
   * tree's synthesised rows. Deriving both in one place makes that an ordering,
   * not a loop — and it is the same argument `run-graph.ts` makes for owning
   * tiles and edges together, one level up.
   */
  edges?: readonly RunGraphEdge[];
  /** The *pinned* run is still going — what separates `queued` (it is coming)
   *  from `idle` (nothing is coming). */
  inFlight?: boolean;
  /**
   * The version guard, from the caller: the pinned run executed the version
   * the canvas is showing. A synthesised row describes the graph **on the
   * canvas**, but the run executed `flow_version = N` — where those differ, a
   * "skipped" row is a claim about a workflow that never ran. The rows are then
   * omitted entirely and the header chip explains why, because omitting is
   * honest and inventing is not.
   */
  versionMatches?: boolean;
  /**
   * The node an approval gate has this run parked on, read off the run's
   * trace by the caller. The engine records that step as `running` for as long
   * as the wait lasts, so without this the one row that is *not* executing is
   * the one that looks busiest.
   */
  waitingStepId?: string | null;
  /**
   * A crew's tile states, from the caller (`crewDefinitionStates`). A crew
   * run writes no step row for its lead or its members, so without these every
   * crew tile reads "Didn't run" on a run that plainly did. A step row, where
   * one exists, wins; the live stream wins over both, as it does for rows.
   */
  crewFacts?: ReadonlyMap<string, RunStatus>;
}

export interface RunTreeController {
  root: RunNode | null;
  /**
   * The rows the tree was built from, verbatim.
   *
   * Exposed reluctantly and for three named readers, all of which are shared
   * components that predate the tree and are typed over `StepOut`: `runUsage`
   * (which sums the steps while a run is still going), `RunDetailsFold`
   * and `RunTimeline`. Rebuilding any of them over `RunNode`
   * would fork arithmetic that is already tested, which is the mistake
   * run-detail parity exists to stop.
   *
   * Not an invitation to read a row where a node would do. Everything the
   * *drawer itself* renders goes through `RunNode`, which is the model that
   * knows about nesting, loop passes and steps that never ran — none of which
   * a flat list of rows can express.
   */
  steps: readonly StepOut[];
  rows: VisibleRow[];
  /** What this run did to each step of *this* canvas, keyed by canvas
   *  node id — the input `run-graph.ts` turns into tile and edge state. */
  canvasFacts: ReadonlyMap<string, NodeRunFact>;
  /**
   * The same run, in the shape the **step panel** reads — keyed by canvas node
   * id, like `canvasFacts`.
   *
   * It exists because the panel had only one source and it was the wrong one.
   * `FlowCanvas` handed it `live?.nodes[selectedId]`, and `live` is the SSE
   * stream: it exists only for a run *this browser session started*. The tiles
   * never had that problem — they paint from `canvasFacts`, off the fetched
   * rows — so opening `?run=<an older id>` in a fresh tab coloured every tile
   * correctly and left the panel's status chip and run banner blank.
   *
   * Derived from `measured` for the same reason `canvasFacts` is: the
   * synthesised never-ran rows are the graph's own verdict, not something the
   * run recorded, and a panel that reported them would be quoting an inference
   * back as evidence.
   */
  nodeStates: ReadonlyMap<string, NodeRunState>;
  /** That input, turned. Every tile's state and every edge's state for
   *  the pinned run — the canvas renders this rather than deriving its own. */
  graph: RunGraph;
  loading: boolean;
  failed: boolean;
  /** The row the detail pane is answering about. */
  focused: RunNode | null;
  /** The row this run actually failed at, walking children-first into
   *  sub-flows and loop passes. `null` when the run did not fail — which is
   *  also what keeps the canvas's ⚑ off screen. */
  failure: RunNode | null;
  /** Focus the drawer on `failure` and return the canvas step to pan to —
   *  the failure's own tile, or the nearest ancestor that has one. `null` when
   *  there is no failure, or none of its ancestors is on this canvas. */
  revealFailure: () => string | null;
  /** Click/Enter on a row: moves the canvas selection too, when the row has a
   *  canvas node behind it. */
  select: (node: RunNode) => void;
  toggle: (node: RunNode) => void;
  setExpanded: (node: RunNode, expanded: boolean) => void;
  showMore: (node: RunNode) => void;
  /** The **Problems only** filter. Named for what it filters on rather than for
   *  the word on the button — the label is the plain vocabulary, this is the
   *  `failed` status it tests. */
  errorsOnly: boolean;
  setErrorsOnly: (value: boolean) => void;
  /** What the reader has typed into the tree's search box. Raw; the
   *  walk in `tree-state.ts` normalises it. */
  query: string;
  setQuery: (value: string) => void;
  /** One control, because "collapse all" and "expand all" are the same button
   *  in every tree anyone has used. */
  toggleAll: () => void;
  allCollapsed: boolean;
  view: DetailView;
  setView: (view: DetailView) => void;
  context: DetailContext;
}

/** The view a row opens on. Output, except for a step still running (which
 *  includes one held at an approval gate): nothing has come out of it yet, and
 *  what it was given is the one thing it can answer. */
export function openingView(node: RunNode): DetailView {
  return node.status === 'running' ? 'input' : 'output';
}

export function useRunTree({
  runId,
  live,
  canvasNodeIds,
  selectedId,
  onSelectStep,
  runLabel,
  describe,
  nameOf,
  finished,
  status,
  edges,
  inFlight = false,
  versionMatches = false,
  waitingStepId = null,
  crewFacts,
}: UseRunTreeArgs): RunTreeController {
  const queryClient = useQueryClient();
  /* In flight, not merely `running`: a run parked on an approval gate is
     stopped and waiting, but it is not over — its rows still change the moment
     someone answers, and a reader watching from another tab has no stream to
     tell them so. Polling it as though it had ended froze the tree at the
     gate. */
  const liveInFlight = isRunInFlight(live?.status);

  const steps = useQuery({
    queryKey: ['run-steps', runId],
    queryFn: () => getRunSteps(runId as string),
    enabled: Boolean(runId),
    // A finished run's rows never change again, so the shared cache entry (the
    // per-tile telemetry pills read the same key) is worth reusing; a live run
    // has to be re-read or the tree would show the shape the run had when the
    // drawer opened.
    staleTime: liveInFlight ? 0 : 5 * 60_000,
    refetchInterval: liveInFlight ? LIVE_POLL_MS : false,
  });

  // The last poll of a run lands *before* the terminal event, so without this
  // the tree keeps the second-to-last shape until something else invalidates
  // it — the final step's duration and counts missing on the row everyone is
  // looking at, which is the row that just failed.
  const wasRunning = useRef(liveInFlight);
  useEffect(() => {
    if (wasRunning.current && !liveInFlight && runId) {
      void queryClient.invalidateQueries({ queryKey: ['run-steps', runId] });
    }
    wasRunning.current = liveInFlight;
  }, [liveInFlight, runId, queryClient]);

  const nodeIdsKey = canvasNodeIds.join(ID_SEP);

  /* The run as its rows describe it. This is the tree before folds in the
     steps that have no rows at all, and the order matters: these rows are the
     *facts*, the facts decide the graph, and the graph decides what to
     synthesise. Deriving them in that order is what keeps it an ordering
     rather than a loop. */
  const measured = useMemo(() => {
    const items = steps.data?.items;
    if (!items) return null;
    const nodes = nodeIdsKey ? nodeIdsKey.split(ID_SEP).map((id) => ({ id })) : [];
    // `nodeIdsKey` rather than the array itself: the ids are all the builder
    // reads, and a string means editing a param does not rebuild the tree.
    return settleRunningRows(
      buildRunTree(items, { nodes }, { runLabel, describe }),
      Boolean(finished),
    );
  }, [steps.data, nodeIdsKey, runLabel, describe, finished]);

  /* The same rows, read as facts about the canvas. Built from
     `run_steps` rather than from the SSE stream, which is what makes a tile
     still know it succeeded after a reload — the stream only exists for a run
     this session started, and before this the canvas went blank-idle the
     moment you refreshed on a finished run.

     The live stream still wins on `status` where it has one: it is ahead of
     the 1.5s poll, and a step going `running` is the transition people watch
     for. It has nothing to say about `ports` (those arrive with the row), so
     the two sources never contradict each other on the same field. */
  const canvasFacts = useMemo(() => {
    const out = new Map<string, NodeRunFact>();
    const walk = (node: RunNode): void => {
      if (node.stepId) out.set(node.stepId, { status: node.status, ports: node.ports });
      (node.children ?? []).forEach(walk);
    };
    /* `measured`, never `root`: a fact is something the run *recorded*, and
       the synthesised rows are not facts. Reading them back here would feed
       the graph its own verdict as evidence — the node would then look
       measured, `skippedStepRows` would drop it, and the row would appear and
       disappear on alternate renders. */
    if (measured) walk(measured);
    for (const [id, status] of crewFacts ?? []) {
      if (!out.has(id)) out.set(id, { status });
    }
    for (const [id, state] of Object.entries(live?.nodes ?? {})) {
      /* the same rule `settleRunningRows` applies to the tree: once the run
         has ended, the stream's last word about a step may not be `running`. A
         run killed mid-step never gets a `step_complete` for it, so the stream's
         final state for that node is `running` forever — which is how a tile
         went on pulsing under a chip reading "Run failed". Every *other* live
         verdict still wins, including the failure `run_failed` pins to the node
         it blamed, which is the one thing the rows do not carry. */
      if (finished && state.status === 'running') continue;
      const known = out.get(id);
      if (known) out.set(id, { ...known, status: state.status });
      else out.set(id, { status: state.status });
    }
    return out;
  }, [measured, crewFacts, live?.nodes, finished]);

  /**
   * The panel's half of the same facts — see `nodeStates` on the controller for
   * why it exists.
   *
   * **`startedAt` is always `null`, and that is the honest answer.** It is a
   * *client* clock (`editor/run/run.ts`), stamped when this browser watched the
   * step begin, and it drives one thing: the running banner's ticking "started
   * 4 s ago". A run we did not stream has no such stamp, and `StepOut` cannot
   * supply one — the server derives `started_at` from the step's finish minus
   * its duration, so a step that is *still running* has neither and reports
   * `null` anyway. The banner already handles the absence by dropping the
   * elapsed clause rather than inventing a start.
   *
   * `error` is flattened to its message through `parseStepFailure`, which is
   * the same function the detail pane and the failure banner read it with — a
   * second way of turning an error bag into a sentence is a second sentence.
   */
  const nodeStates = useMemo(() => {
    const out = new Map<string, NodeRunState>();
    const walk = (node: RunNode): void => {
      if (node.stepId) {
        const failure = node.error ? parseStepFailure(node.error) : null;
        const hash = node.error?.code_hash;
        out.set(node.stepId, {
          status: node.status,
          outputRef: node.outputRef ?? null,
          durationMs: node.durationMs ?? null,
          stepStatus: node.status,
          error: failure?.message ?? null,
          // The same facts the live stream carries (`step_complete`,
          // `run_failed`), read off the stored bag — so a run opened after
          // the fact marks its line and links its field exactly as one watched.
          errorLine: failure?.line ?? null,
          errorCodeHash: typeof hash === 'string' ? hash : null,
          errorField: failure?.field ?? null,
          startedAt: null,
        });
      }
      (node.children ?? []).forEach(walk);
    };
    if (measured) walk(measured);
    return out;
  }, [measured]);

  /* The facts, turned into what the graph draws — every tile's state and
     every edge's state, in one pass (`run-graph.ts` owns the rules). It lives
     here rather than in `FlowCanvas` because the never-ran rows need the same verdict the
     canvas paints from, and one derivation two consumers read is the only
     arrangement in which they cannot disagree. That disagreement is not
     hypothetical: it is the bug were written to fix, one level down. */
  const edgeList = edges ?? EMPTY_EDGES;
  const graph = useMemo(
    () =>
      runGraph({
        /* A crew's member tiles are not canvas nodes of the definition, so
           they join the graph only where the crew facts say something. */
        nodeIds: withCrewIds(nodeIdsKey ? nodeIdsKey.split(ID_SEP) : [], crewFacts),
        edges: [...edgeList],
        facts: canvasFacts,
        inFlight,
        waitingNodeId: waitingStepId,
      }),
    [nodeIdsKey, crewFacts, edgeList, canvasFacts, inFlight, waitingStepId],
  );

  /**
   * The tree as drawn: the rows the run recorded, plus the steps a branch
   * decision went around, which `run_steps` records nothing at all for.
   *
   * **The guard, and why it decides the scope.** A synthesised row describes
   * the graph *on the canvas*, but the run executed some `flow_version`. Where
   * those differ, a "skipped" row is a claim about a workflow that never ran.
   * So it takes both halves: the caller says the version matches (the chip is
   * not showing), and every top-level step the run recorded must exist on this
   * canvas — a run containing a step this canvas has never heard of is a run of
   * a different graph, whatever its version number says. Fail either and the
   * rows are omitted entirely and the header chip explains why. Omitting is
   * honest; inventing is not.
   */
  const root = useMemo(() => {
    if (!measured) return null;
    if (!versionMatches) return measured;
    const canvas = new Set(nodeIdsKey ? nodeIdsKey.split(ID_SEP) : []);
    const ranOnThisGraph = (steps.data?.items ?? []).every(
      (step) =>
        step.node_id === null ||
        step.node_id.includes(RUN_STEP_PATH_SEP) ||
        canvas.has(step.node_id.split(RUN_STEP_PASS_SEP)[0]),
    );
    if (!ranOnThisGraph) return measured;
    return withSkippedSteps(measured, skippedStepRows(graph, edgeList, canvasFacts), nameOf);
  }, [measured, versionMatches, nodeIdsKey, steps.data, graph, edgeList, canvasFacts, nameOf]);

  const byPath = useMemo(() => {
    const index = new Map<string, RunNode>();
    const walk = (node: RunNode): void => {
      index.set(node.id, node);
      (node.children ?? []).forEach(walk);
    };
    if (root) walk(root);
    return index;
  }, [root]);

  /* Which row each row hangs under. Built alongside `byPath` because two
     questions need it and neither can be answered from a row on its own: which
     tile stands in for a failure buried in a sub-flow, and whether the row
     in focus is already inside the step someone just selected (below).  */
  const parents = useMemo(() => {
    const index = new Map<string, RunNode>();
    const walk = (node: RunNode): void => {
      for (const child of node.children ?? []) {
        index.set(child.id, node);
        walk(child);
      }
    };
    if (root) walk(root);
    return index;
  }, [root]);

  /** The row for a canvas node, if this run has one. Only a top-level row can
   *  answer: `stepId` is set exactly where a row is a step of *this* flow. */
  const rowForStep = useCallback(
    (stepId: string) => {
      for (const node of byPath.values()) if (node.stepId === stepId) return node;
      return undefined;
    },
    [byPath],
  );

  const [overrides, setOverrides] = useState<ExpandOverrides>({});
  const [shownChildren, setShownChildren] = useState<Record<string, number>>({});
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [query, setQuery] = useState('');
  const [view, setView] = useState<DetailView>('output');
  const [focusPath, setFocusPath] = useState<string | null>(null);

  const expandTo = useCallback((path: string) => {
    setOverrides((current) => {
      const next = { ...current };
      for (const id of ancestorIds(path)) next[id] = true;
      return next;
    });
  }, []);

  /* The focused row, readable from an effect without making that effect depend
     on it — a dependency here would re-run the follow below every time the
     detail pane moved, which is the loop it exists to break. Same shape as
     `useRunDrawer`'s `latestHeight`. */
  const focusRef = useRef<string | null>(null);
  focusRef.current = focusPath;

  /* the canvas half: selecting a tile highlights and reveals its row. The
     tree never *owns* this — it follows. */
  useEffect(() => {
    if (!selectedId) return;
    const row = rowForStep(selectedId);
    if (!row) return;
    /* Unless the focus is already *inside* that step. A row can be deeper than
       any tile — a step inside a sub-flow, a loop pass — and the jump to
       failure lands on exactly such a row while selecting the outermost tile
       that stands for it. Pulling the focus up to that tile's own row would
       throw away the row the jump was about, one render after landing on it. */
    if (isWithin(focusRef.current, row.id, parents)) return;
    setFocusPath(row.id);
    expandTo(row.id);
  }, [selectedId, rowForStep, expandTo, parents]);

  /* A new run starts a new view of it: the previous run's collapsed rows and
     its "show 50 more" belong to rows that no longer exist. The filter, the
     search box and the detail view are the reader's own preference and survive
     — someone stepping through three runs of one flow looking for the same step
     is the case that makes a self-clearing search box infuriating.
   *
   * **Declared before the auto-reveal below, and that order is load-bearing.**
   * Effects run in declaration order within a commit, and both of these can
   * fire in the same one: re-opening a run whose steps react-query still has
   * cached renders with a complete tree on the very first frame, so the reveal
   * has already chosen the failing row by the time this clears the view. With
   * this second it wiped that choice — the reader came back to a failed run
   * and got the run root, while a *cold* deep link to the same run worked,
   * because there the tree arrived a frame later. */
  const revealedFailure = useRef<string | undefined>(undefined);
  const lastRunId = useRef(runId);
  useEffect(() => {
    if (lastRunId.current === runId) return;
    lastRunId.current = runId;
    setOverrides({});
    setShownChildren({});
    setFocusPath(null);
    revealedFailure.current = undefined;
  }, [runId]);

  /* Auto-open on the failure: a failed run opens itself to the step that
     actually threw, because the first thing anyone does with a failed run is
     look for it, and a tree that makes them click three times to find what it
     already knows is a tree that has answered nothing. Keyed on the failure's
     path, so it fires once per failure rather than fighting a reader who
     collapses it.

     It *focuses* the row too. Expanding alone only made the failure
     visible — the detail pane went on answering about the run root, so a
     reader who followed "open the step that failed" still had to click the row
     the drawer had just scrolled into view for them. Same two lines
     `revealFailure` uses (`setView('output')` because the pane is now
     answering about a different row), and it stays once-per-failure, so it
     cannot pull the focus back off a row someone chose afterwards.

     **`'output'` and not `'logs'`, and that is not an oversight.**  A later
     plan was written to change this line, on the premise that a failed step opens
     "on an empty output table". It does not: `Output` branches on
     `status === 'failed'` and renders the whole trace — message, step,
     expression, and which item of how many (`RunDetail.tsx`, pinned by *shows
     a failure's trace instead of an empty table*). `Logs` is the timeline —
     started, received 2, failed after 3ms — and carries no reason at all. So
     switching to `'logs'` would move the reader from the traceback to a
     summary of the traceback's absence. That plan's goal already holds here;
     the line stays.

     **Once per failure means once per failure of a run**, which is why the
     run id is in the key. A path alone said "boom" for every run that ever
     failed at `boom` — and a step that failed once tends to fail again, so
     the second run of a flow you have not fixed yet is the *common* case, not
     an edge one. This hook outlives the run it is showing (it is hoisted, so
     the drawer can be expanded without losing its place), so that ref carried
     across every run switch and every trip out to the list: the first failed
     run of a session opened on its failure and every one after it opened on
     the run root. */
  const failure = useMemo(() => (root ? (deepestFailure(root) ?? null) : null), [root]);
  const failurePath = failure?.id;
  const failureKey = failurePath && runId ? `${runId}:${failurePath}` : undefined;
  useEffect(() => {
    if (!failureKey || !failurePath || revealedFailure.current === failureKey) return;
    revealedFailure.current = failureKey;
    expandTo(failurePath);
    setFocusPath(failurePath);
    setView('output');
  }, [failureKey, failurePath, expandTo]);

  /* Run-view consistency: a copied step link (`?run=<run>&step=<row id>`, the
     inspector's Link) opens on that row, as it does for a crew. After the
     failure reveal so the link wins, and once per run: picking another row
     afterwards doesn't rewrite the URL, and must not be pulled back to it. */
  const linkedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!root || !runId || linkedFor.current === runId) return;
    linkedFor.current = runId;
    const stepId = linkedStepId(runId);
    if (!stepId) return;
    const found = findRow(root, stepId);
    if (!found) return;
    expandTo(found.id);
    setFocusPath(found.id);
  }, [root, runId, expandTo]);

  /**
   * Jump to the failure, on demand rather than on arrival.
   *
   * The auto-expand above happens once, when the run fails; this is the way
   * back after you have scrolled off, and the canvas's ⚑ button is its only
   * caller so far.
   *
   * It focuses the drawer on the row that *actually* threw — which may be a
   * step inside a sub-flow or a single loop pass, neither of which has a tile —
   * and returns the nearest ancestor that does have one, for the caller to pan
   * to. The two answers are deliberately allowed to differ: the tree can name
   * the real failure and the canvas cannot, so the tree gets it and the canvas
   * gets the closest thing it can honestly select. Returning the id rather than
   * panning here keeps the framing in `FlowCanvas`, where every other pan lives
   * (`jumpToNode`).
   */
  const revealFailure = useCallback((): string | null => {
    if (!failure) return null;
    setFocusPath(failure.id);
    // Same reset `select` does: Input and Logs are questions about the row you
    // were on, and this is a different row.
    setView('output');
    expandTo(failure.id);
    let node: RunNode | undefined = failure;
    while (node && !node.stepId) node = parents.get(node.id);
    return node?.stepId ?? null;
  }, [failure, expandTo, parents]);

  const rows = useMemo(
    () => (root ? visibleRows(root, { overrides, errorsOnly, query, shownChildren }) : []),
    [root, overrides, errorsOnly, query, shownChildren],
  );

  const focused = useMemo(() => {
    if (focusPath && byPath.has(focusPath)) return byPath.get(focusPath) as RunNode;
    // Nothing chosen yet, or the chosen row went away with the last run: the
    // run root is the honest default — it is the one row that is always there
    // and always has something to say.
    return root;
  }, [focusPath, byPath, root]);

  const select = useCallback(
    (node: RunNode) => {
      setFocusPath(node.id);
      // Switching rows resets the view. Input and Logs are questions about a
      // *particular* step, and carrying "Logs" onto the next row you click
      // answers a question nobody asked.
      setView(openingView(node));
      if (node.stepId) onSelectStep(node.stepId);
    },
    [onSelectStep],
  );

  const setExpandedFor = useCallback((node: RunNode, expanded: boolean) => {
    setOverrides((current) => ({ ...current, [node.id]: expanded }));
  }, []);

  const toggle = useCallback(
    (node: RunNode) => setOverrides((current) => ({ ...current, [node.id]: !isExpanded(node, current) })),
    [],
  );

  const showMore = useCallback((node: RunNode) => {
    setShownChildren((current) => ({
      ...current,
      [node.id]: (current[node.id] ?? CHILD_PAGE) + CHILD_PAGE,
    }));
  }, []);

  const groups = useMemo(() => (root ? groupIds(root) : []), [root]);
  const allCollapsed = useMemo(
    () => groups.length > 0 && groups.every((id) => overrides[id] === false),
    [groups, overrides],
  );
  const toggleAll = useCallback(() => {
    setOverrides(() => {
      const next: ExpandOverrides = {};
      for (const id of groups) next[id] = allCollapsed;
      return next;
    });
  }, [groups, allCollapsed]);

  const context = useMemo<DetailContext>(() => {
    return {
      // The live run's own status when there is one; otherwise the tree's
      // rolled-up root, which is the only evidence a re-opened editor has.
      runStatus: live?.status ?? status ?? root?.status ?? 'idle',
      waitingStepId,
      /* A parked run is not a finished one. Reading `!== 'running'` counted
         `awaiting_human` as terminal, which told every unreached row it
         "didn't run" — a fact about a run that is still going to run them.

         `finished` is the caller's record, and it is consulted before the
         `true` that used to be the whole of the no-stream branch: "no live
         stream" is not "the run is over" on a surface that never opens one. */
      runFinished: live ? !isRunInFlight(live.status) : (finished ?? true),
      runDurationMs:
        live && live.endedAt !== null ? live.endedAt - live.startedAt : root?.durationMs,
    };
  }, [live, root, status, finished, waitingStepId]);

  return {
    root,
    steps: steps.data?.items ?? EMPTY_STEPS,
    rows,
    canvasFacts,
    nodeStates,
    graph,
    loading: steps.isLoading,
    failed: steps.isError,
    focused,
    failure,
    revealFailure,
    select,
    toggle,
    setExpanded: setExpandedFor,
    showMore,
    errorsOnly,
    setErrorsOnly,
    query,
    setQuery,
    toggleAll,
    allCollapsed,
    view,
    setView,
    context,
  };
}

/** Whether `path` is `ancestorId` or sits somewhere beneath it. A walk up the
 *  parent chain rather than a string prefix test: a path is not a reliable
 *  prefix of its descendants once loop passes join the ids, and the tree
 *  already knows who hangs under whom. */
function isWithin(
  path: string | null,
  ancestorId: string,
  parents: ReadonlyMap<string, RunNode>,
): boolean {
  let current = path;
  while (current !== null) {
    if (current === ancestorId) return true;
    current = parents.get(current)?.id ?? null;
  }
  return false;
}

/** The row with this id, anywhere in the tree (a linked step may sit inside a
 *  collapsed sub-flow or loop). */
function findRow(node: RunNode, id: string): RunNode | null {
  if (node.id === id) return node;
  for (const child of node.children ?? []) {
    const found = findRow(child, id);
    if (found) return found;
  }
  return null;
}
