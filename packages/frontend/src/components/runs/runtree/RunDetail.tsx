/**
 * The other half of the run workspace: **one plain sentence, then the
 * data.** Written for the drawer, shared with `/runs/:id` since.
 *
 * The sentence is the design. `format produced 2 items in 7 ms` is a thing a
 * person reads once and understands; the same facts as three chips beside a
 * status pill is a thing they assemble. So the pane opens with the sentence
 * (`run-detail.ts` owns the wording, and its cases), and the body underneath is
 * whatever that sentence implies: a table of items for a step that produced
 * some, an error block for one that failed, a line of prose for one that was
 * skipped and has nothing to show but a reason.
 *
 * Four views, and the vocabulary is fixed: **Output, Input, Logs, Values.**
 * Never *Rows*, and never *Table* as a name for the data — a table is one way
 * of drawing items, and naming the data after its rendering is how a product
 * ends up with "the table" and "the JSON" as if they were different answers.
 * Output is always the default and always what a newly-clicked row shows.
 *
 * **Values** is the odd one and last for that reason: the other three
 * are about this step's own data, and Values is about the run's — `$vars` as
 * of the end of the row you are on, with a marker on whatever this step
 * changed. That marker is the feature: it turns the tree into a trace of who
 * wrote what, so selecting a loop's last pass answers *why did it stop*
 * without reading any step's output at all.
 *
 * The items are `ItemRecords`, the renderer the node panel's output card used
 * before that card was removed and this pane became the one place a step's
 * items are read. It draws each item as a record — field names down the left,
 * values beside them — rather than as a row of a grid: "what is in this item"
 * is the question this pane is asked, and a grid answers "how many, and what
 * fields". Sharing it with the code workspace's input and output tabs is
 * deliberate and load-bearing: two renderers is two formats of one answer,
 * drifting a field apart per release.
 *
 * **A header sits above the sentence, on the surfaces that have room for
 * one** (`root`): the type tile, the human name, the description beside the
 * technical id, the status pill, and a named walk through the row's siblings —
 * `‹ Fetch orders · Step 2 of 3 · Enrich with AI ›`. The sentence stays exactly
 * where it was and says exactly what it said; what the header adds is the two
 * questions a sentence about *this* row cannot answer — what kind of step it is,
 * and what is either side of it. The drawer passes no `root` and is unchanged.
 *
 * This pane inherited the panel's **Items | JSON** pair along with it. Two views of one
 * answer: *Items*, because the first question about what came out is "what is
 * in it", and *JSON*, because the second is "what exactly" — the escaping, the
 * nesting, the thing you paste into an expression. Absorbing the card meant
 * absorbing both, or the drawer would have been a strictly worse home for the
 * data than the card it replaced. The choice is one piece of state for the
 * whole pane rather than one per block: it is how the reader wants to read
 * items, not a property of any one list of them, and it holds as they click
 * from row to row.
 */

import { useQuery } from '@tanstack/react-query';
import {
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Download,
  GitBranch,
  Info,
  TriangleAlert,
} from 'lucide-react';
import { useMemo, useState } from 'react';

import { Button, CopyButton, Timestamp, Tooltip } from '../../ui';
import { downloadJson, fileSlug } from '../../../lib/ui/download';
import { getNodeOutput, type RunEventOut } from '../../../lib/api/flows';
import { parseStepFailure } from '../../../lib/run-errors';
import { cn } from '../../../lib/ui/utils';
import { StepUsage } from '../StepUsage';
import { AgentTracePanel, hasAgentTrace } from '../AgentTracePanel';
import type { Connection, PinnedItem } from '../../../editor/types';
import { AttachmentChips } from './AttachmentChips';
import { ItemRecords } from './ItemRecords';
import { RunNodeTile, type ManifestLookup } from './RunNodeTile';
import { RunStatusBadge } from '../RunStatusBadge';
import { InspectorFacts, InspectorRaw, InspectorShell, stepLink } from '../InspectorShell';
import { formatDuration, formatTokens, formatUsd } from '../../../lib/ui/format';
import {
  DETAIL_VIEW_LABEL,
  detailSentence,
  inputSourceLabel,
  inputSources,
  changedCount,
  consequenceCaption,
  isWaitingRow,
  itemCount,
  logFindings,
  logLines,
  parseItemPath,
  valueAtPath,
  variableValueText,
  retryWontHelp,
  stepFindings,
  statusWord,
  stepOutputLog,
  variableRows,
  type DetailContext,
  type DetailView,
  type FindingLevel,
  type ItemShape,
  type LogFinding,
  type RunOverallStatus,
  type StepOutputLog,
  type VariableRow,
} from './run-detail';
import { RUN_STEP_PASS_SEP, RUN_STEP_PATH_SEP } from '../../../lib/api/flows';
import { nodeName, parsePath, siblingsOf, type RunNode, type Siblings } from './run-tree';


export interface RunDetailProps {
  runId: string | null;
  node: RunNode;
  context: DetailContext;
  view: DetailView;
  onViewChange: (view: DetailView) => void;
  /** This flow's wiring, for naming where a step's input came from. */
  connections: readonly Connection[];
  /**
   * The tree this row sits in. **Given one, the pane draws the
   * inspector's header** — type tile, human name, `description · id`, status
   * pill, and the named walk through this row's siblings. Given none, it opens
   * with the sentence, as it always has.
   *
   * A prop rather than a mode flag because it is the honest difference between
   * the two surfaces: the page's pane has a column to itself and nothing else
   * naming the step, while the drawer's sits in a 270px dock beside a canvas
   * that already prints every node's name — spending a third of that dock
   * repeating it would cost the answer the room it was opened for. The drawer
   * opts in by passing `root`, and nothing else has to change.
   */
  root?: RunNode | null;
  /** Walk to another row — the header's prev/next. Without it the walk still
   *  draws, disabled: it is a true statement about where this row sits even on
   *  a surface that cannot move. */
  onSelect?: (node: RunNode) => void;
  /** How this surface turns a node type into its tile (see `RunNodeTile`).
   *  Absent, the tile keeps the type's glyph and drops the tint. */
  manifestOf?: ManifestLookup;
  /**
   * **See this step in the workflow** — the one footer action the pane
   * cannot perform itself, because where the workflow is depends on who is
   * showing the run. Absent, the button is not drawn; nothing is faked.
   *
   * It is handed the **canvas node id**, not the row: `stepId` is set only for
   * a row the *editor's* canvas holds, and `/runs/:id` has no canvas, so every
   * row on the page had an empty one and the button never drew at all — which
   * is what the browser showed and no unit test could. The id comes from the
   * row's path instead, which is where it always was.
   */
  onReveal?: (nodeId: string) => void;
  /** Open the sub-flow a nested row ran inside, at that row's step. Absent when
   *  the editor cannot navigate (a crew, or a step whose child flow is unset). */
  onOpenSubflow?: (stepId: string, childNodeId: string) => void;
  /**
   * Pinning, which used to live on the strip this pane replaces.
   * Carried across rather than dropped: pinned data is the only way to iterate
   * on a step without re-running everything upstream of it, and losing the one
   * control that creates it would have been a silent regression dressed as a
   * redesign. Only a step of *this* flow can be pinned — pinned data is keyed
   * by canvas node id, and a row inside a sub-flow has no such id here.
   */
  isPinned?: (stepId: string) => boolean;
  onPin?: (stepId: string, items: PinnedItem[]) => void;
  onUnpin?: (stepId: string) => void;
  /**
   * Extra content for the bottom of the pane, below whichever body the view
   * chose. A slot rather than props because the two surfaces mounting this pane
   * do not have the same things to put there: `/runs/:id` carries the per-step
   * agent trace and the trace-to-fix actions
   * that the drawer has no equivalent of yet, and the alternative was a second
   * detail pane on the page — the exact duplication this component exists to
   * end. When Bucket 3 gives the editor those actions, it fills the same slot.
   */
  slot?: React.ReactNode;
  /**
   * The run's event log, from which this pane slices the focused
   * row's. **Given, the pane offers a `What the agent did` view on rows that
   * have one** (`hasAgentTrace`); omitted, it does not, which is what keeps a
   * dead tab off a surface that never fetched the events.
   *
   * The whole list, not the slice: a run's trace is one cursor-paged fetch and
   * a step is a window onto it, so slicing per step here costs nothing and
   * fetching per step would turn opening four rows into four round trips for
   * the same data. `AgentTracePanel` was written that way already.
   */
  traceEvents?: readonly RunEventOut[];
  /** True while those events are still in flight. */
  traceLoading?: boolean;
  /**
   * Return to the step list. Set only by a caller whose two panes take
   * turns; the drawer shows both at once and passes nothing, which is what
   * keeps a back arrow off a header that never left anything behind.
   */
  onBack?: () => void;
  /** How the caller hides that arrow once the list is on screen again. The
   *  threshold is the workspace's (`workspace-layout.ts`) and the pane has no
   *  business knowing it, so it arrives as a class. */
  backClassName?: string;
}

export function RunDetail({
  runId,
  node,
  context,
  view: requestedView,
  onViewChange,
  connections,
  traceEvents,
  traceLoading,
  root,
  onSelect,
  manifestOf,
  onReveal,
  onOpenSubflow,
  isPinned,
  onPin,
  onUnpin,
  slot,
  onBack,
  backClassName,
}: RunDetailProps) {
  const isRoot = node.kind === 'run';
  /* The walk, and the blast radius, are the same question asked twice —
     where does this row sit among its siblings — so it is answered once. */
  const nav = root ? siblingsOf(root, node) : null;
  /* A row with no `run_steps` behind it has nothing to fetch and nothing
     to switch views over — Output, Input and Logs are all questions about an
     execution, and there was not one. The sentence above is the whole answer. */
  const neverRan = node.kind === 'never-ran';
  /* The fifth tab, and the only conditional one. It appears on the rows
     that have internals to show and nowhere else: a `set_fields` step with a
     `What the agent did` tab that says "no agent trace was recorded" is a
     question the surface invented and then failed to answer. */
  const showsTrace = traceEvents !== undefined && hasAgentTrace(node.nodeType);
  const views = useMemo<DetailView[]>(
    () =>
      /* Run-view consistency: the crew inspector's order — Input before
         Output, Raw and Metadata last. `output` is still the view a row opens
         on (`useRunTree`); only where each tab sits changed. */
      showsTrace
        ? ['input', 'output', 'logs', 'values', 'trace', 'raw', 'metadata']
        : ['input', 'output', 'logs', 'values', 'raw', 'metadata'],
    [showsTrace],
  );
  /* The view is the *surface's* state, and `trace` is the only one that does
     not exist on every row — so the pane has to be able to be asked for a view
     it cannot draw, and answer with something rather than nothing.

     Both surfaces reset to `output` when the reader picks a different row
     (`useRunTree.select`, on the deliberate rule that carrying *Logs* onto the
     next row answers a question nobody asked), so the common walk never reaches
     this. What reaches it is the row changing *under* a chosen view — a refetch
     that lands a `node_type`, a tree rebuilt mid-run — and there the choice is
     between the default view and a blank pane with no tab to leave by.

     A fallback, not a write: nothing here calls `onViewChange`. Correcting the
     surface's state from inside the render would fight the surface for
     ownership of it, and this pane does not own it. */
  const view = views.includes(requestedView) ? requestedView : 'output';
  const sources = inputSources(node, connections);
  /* For the step a row *received from*, which is the one name on this pane
     the reader did not choose. Read off the tree rather than through a new prop:
     `root` is already here, its top-level children are exactly what a source can
     be (`inputSources` only answers for a row that has a canvas node), and
     taking the name from the same rows the tree draws is what makes the two
     surfaces agree by construction rather than by convention. */
  const sourceName = (stepId: string) => {
    const found = (root?.children ?? []).find((child) => child.path === stepId);
    return found ? nodeName(found) : undefined;
  };
  /* Which step's items the body is showing: its own on Output, its single
     upstream's on Input. Two upstreams have two orders and two shapes, and
     stacking them into one table would invent a dataset that never existed —
     so a joining step's Input names its sources and leaves the items to them. */
  const outputPath = view === 'input' ? (sources.length === 1 ? sources[0].stepId : null) : node.path;

  const output = useQuery({
    queryKey: ['node-output', runId, outputPath],
    queryFn: () => getNodeOutput(runId as string, outputPath as string),
    enabled:
      Boolean(runId) &&
      Boolean(outputPath) &&
      !isRoot &&
      !neverRan &&
      /* Only the two views that draw items. Logs is derived from the row, and
         Values from the row's snapshot — neither has anything to fetch, and a
         request fired for them is a 404 the reader reads as a broken pane. */
      (view === 'output' || view === 'input' || view === 'raw') &&
      // Nothing was written for a step that never produced anything, and asking
      // yields a 404 that reads to the user as a failure of the drawer.
      (node.status === 'succeeded' || node.status === 'failed' || node.status === 'running'),
  });

  const items = (output.data?.ports.main ?? []) as PinnedItem[];
  /* Ports other than `main`, and only the ones that carried something. A
     branch's unused port is written as an empty list, and printing
     `failed → 0 items` with "there are no items to show" under it — which is
     what the browser showed — is a heading for an answer nobody asked about. */
  const otherPorts = Object.entries(output.data?.ports ?? {}).filter(
    ([port, portItems]) => port !== 'main' && (portItems as PinnedItem[]).length > 0,
  );

  /* The finding path the reader followed, kept with the row it belongs to
     so a different row never opens on another row's value. */
  const [focus, setFocus] = useState<{ nodeId: string; path: string } | null>(null);
  const focusPath = focus && focus.nodeId === node.id ? focus.path : null;
  const openPath = (path: string) => {
    setFocus({ nodeId: node.id, path });
    onViewChange('input');
  };
  const tabbed = !isRoot && !neverRan;
  const body = isRoot ? (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-ink-3">
        Pick any row in the tree — including steps inside sub-flows and loop iterations — to see
        what it received and produced.
      </p>
      {/* Where the run's variables ended up — a run-level fact, on the
          run's own row. */}
      <RunValues node={node} context={context} />
    </div>
  ) : neverRan ? (
    <p className="text-sm text-ink-3">
      This step never ran, so there is nothing it received or produced. Its tile on the canvas
      says the same thing.
    </p>
  ) : view === 'trace' ? (
    /* What an agent step did inside, which Logs never claimed to be. */
    <AgentTracePanel
      runId={runId ?? ''}
      stepId={node.path}
      events={traceEvents ?? []}
      loading={Boolean(traceLoading)}
      standalone
    />
  ) : view === 'logs' ? (
    <Logs node={node} context={context} onOpenPath={openPath} />
  ) : view === 'values' ? (
    <Values node={node} />
  ) : view === 'raw' ? (
    <RawView node={node} ports={output.data?.ports} loading={output.isLoading} failed={output.isError} />
  ) : view === 'metadata' ? (
    <StepMetadata node={node} context={context} />
  ) : view === 'input' ? (
    <Input
      node={node}
      sources={sources}
      sourceName={sourceName}
      items={items}
      shape="items"
      loading={output.isLoading}
      failed={output.isError}
      focusPath={focusPath}
    />
  ) : (
    <Output
      node={node}
      items={items}
      otherPorts={otherPorts as [string, PinnedItem[]][]}
      shape="items"
      loading={output.isLoading}
      failed={output.isError}
      onOpenPath={openPath}
    />
  );

  return (
    <InspectorShell<DetailView>
      testId="run-detail"
      label={isRoot ? 'This run' : nodeName(node)}
      title={isRoot ? 'This run' : nodeName(node)}
      subtitle={isRoot ? 'Every step in this run' : stepCrumbs(node.path)}
      /* Expanded: the header — the tile, the status and the walk through
         this row's siblings, which the docked pane has no room for. */
      header={
        root ? (
          <DetailHeader
            node={node}
            nav={nav}
            context={context}
            manifestOf={manifestOf}
            onSelect={onSelect}
            onBack={onBack}
            backClassName={backClassName}
          />
        ) : undefined
      }
      tabs={
        tabbed
          ? views.map((candidate) => ({ value: candidate, label: DETAIL_VIEW_LABEL[candidate] }))
          : []
      }
      tab={view}
      onTabChange={onViewChange}
      link={runId && !isRoot ? () => stepLink(window.location.href, runId, node.id) : undefined}
      aside={
        !isRoot && node.stepId && (isPinned?.(node.stepId) || items.length > 0) ? (
          <PinControl
            stepId={node.stepId}
            pinned={Boolean(isPinned?.(node.stepId))}
            items={items}
            onPin={onPin}
            onUnpin={onUnpin}
          />
        ) : undefined
      }
      above={
        <>
          {/* What happened, in one sentence, over whichever tab is open. */}
          <p className="mb-2 text-sm text-ink-2">{detailSentence(node, context)}</p>
          <InsideStrip node={node} onOpenSubflow={onOpenSubflow} onReveal={onReveal} />
          {/* What this row spent, above whichever view is showing. */}
          <StepUsage node={node} className="mb-2" />
        </>
      }
      footer={
        root ? (
          <DetailFooter
            runId={runId}
            node={node}
            context={context}
            nav={nav}
            ports={output.data?.ports as Record<string, PinnedItem[]> | undefined}
            onReveal={onReveal}
          />
        ) : undefined
      }
    >
      {body}
      {slot}
    </InspectorShell>
  );
}

/** Where a row sits, as the crew inspector's breadcrumb does it: the run, the
 *  sub-flows and loop passes it is inside, then its own id (the name an
 *  expression and a log line use). */
export function stepCrumbs(path: string): string {
  const parts = parsePath(path).map((segment) =>
    segment.iteration === undefined ? segment.nodeId : `${segment.nodeId} · pass ${segment.iteration + 1}`,
  );
  return ['Run', ...parts].join(' › ');
}

/** The Raw tab: what the step stored — its output ports' items as JSON, or
 *  its error when it failed. */
function RawView({
  node,
  ports,
  loading,
  failed,
}: {
  node: RunNode;
  ports?: Record<string, unknown[]>;
  loading: boolean;
  failed: boolean;
}) {
  if (node.status === 'failed') return <InspectorRaw value={node.error ?? null} />;
  if (loading) return <p className="text-sm text-ink-3">Loading this step’s output…</p>;
  if (failed) return <p className="text-sm text-danger-ink">Couldn’t load this step’s output.</p>;
  if (!ports) return <p className="text-sm text-ink-3">This step stored no output.</p>;
  return (
    <InspectorRaw
      value={Object.fromEntries(
        Object.entries(ports).map(([port, items]) => [
          port,
          (items as PinnedItem[]).map((item) => item.json),
        ]),
      )}
    />
  );
}

/** The Metadata tab: the row's own facts, in the crew inspector's layout. */
function StepMetadata({ node, context }: { node: RunNode; context: DetailContext }) {
  const status: RunOverallStatus = isWaitingRow(node, context.waitingStepId)
    ? 'awaiting_human'
    : node.status;
  const tokens = (node.tokensIn ?? 0) + (node.tokensOut ?? 0);
  const reuse = node.reuse
    ? node.reuse.source === 'pinned'
      ? 'Pinned data'
      : node.reuse.source === 'case'
        ? 'A test case'
        : `Recorded${node.reuse.fromRunId ? ` on run ${node.reuse.fromRunId.slice(-6)}` : ''}`
    : null;
  return (
    <InspectorFacts
      rows={[
        ['Step', <span className="font-mono">{node.label}</span>],
        ['Type', node.nodeType ? <span className="font-mono">{node.nodeType}</span> : null],
        ['Status', statusWord(status, context.runFinished)],
        ['Started', node.startedAt ? <Timestamp iso={node.startedAt} /> : null],
        ['Finished', node.finishedAt ? <Timestamp iso={node.finishedAt} /> : null],
        ['Took', node.durationMs !== undefined ? formatDuration(node.durationMs) : null],
        [
          'Items',
          node.itemsIn !== undefined || node.itemsOut !== undefined
            ? `${node.itemsIn ?? 0} in → ${node.itemsOut ?? 0} out`
            : null,
        ],
        [
          'Ports',
          node.ports && Object.keys(node.ports).length > 1
            ? Object.entries(node.ports)
                .map(([port, count]) => `${port} ${count}`)
                .join(' · ')
            : null,
        ],
        ['Model', node.model ? `${node.model}${node.provider ? ` (${node.provider})` : ''}` : null],
        ['Tokens', tokens > 0 ? formatTokens(tokens) : null],
        ['Cost', node.costUsd !== undefined && node.costUsd > 0 ? formatUsd(node.costUsd) : null],
        ['Data from', reuse],
        ['Pass', node.iterationIndex !== undefined ? String(node.iterationIndex + 1) : null],
      ]}
    />
  );
}

/**
 * The pane in the shape of the editor's inspector: **what this row is,
 * and where it sits.**
 *
 * The sentence below it says what happened; this says what it happened *to*.
 * Four facts, in the order a reader needs them — the tile (what kind of step),
 * the name (which step), the description and id (what it does, and what to type
 * to find it again), the status — and then the walk, which is the part the flat
 * list could not have: a step knows its neighbours, so a reader can read a run
 * end to end without going back to the tree between every two rows.
 */
function DetailHeader({
  node,
  nav,
  context,
  manifestOf,
  onSelect,
  onBack,
  backClassName,
}: {
  node: RunNode;
  nav: Siblings | null;
  context: DetailContext;
  manifestOf?: ManifestLookup;
  onSelect?: (node: RunNode) => void;
  onBack?: () => void;
  backClassName?: string;
}) {
  const isRoot = node.kind === 'run';
  /* The run root's own `status` is the tree's rollup of its rows, which is not
     the run's outcome: a cancelled run's rows are whatever they were when it
     stopped, and no row is ever `awaiting_human`. The context carries the run's
     own state for exactly this. */
  /* The run's own state for the root (its rows never carry it), and the gate's
     for the row a parked run is waiting on — whose `run_steps` row says
     `running` throughout the wait. */
  const status: RunOverallStatus = isRoot
    ? context.runStatus
    : isWaitingRow(node, context.waitingStepId)
      ? 'awaiting_human'
      : node.status;

  return (
    <div className="shrink-0 border-b border-line px-3 py-2.5">
      <div className="flex items-center gap-2.5">
        {onBack && (
          /* First in the row, where a back arrow is on every phone screen
             anyone has used — and before the tile, so it is not read as
             something to do with the step's type.

             Icon-only, so it wears a tooltip like every other icon-only action
             (`ui/tooltip.tsx`). The `aria-label` stays: the tooltip is the
             sighted reader's label and the two are the same words, which is the
             convention's shape everywhere else it is applied. */
          <Tooltip content="Back to all steps">
            <button
              type="button"
              onClick={onBack}
              aria-label="Back to all steps"
              className={cn(
                'grid h-7 w-7 shrink-0 place-items-center rounded-btn text-ink-2 hover:bg-surface-2 hover:text-ink',
                backClassName,
              )}
            >
              <ChevronLeft className="h-4 w-4" aria-hidden />
            </button>
          </Tooltip>
        )}
        <RunNodeTile node={node} manifestOf={manifestOf} />
        <div className="min-w-0 flex-1">
          <p className="truncate text-base font-[650] leading-tight text-ink">
            {isRoot ? 'This run' : nodeName(node)}
          </p>
          <p className="truncate text-xs text-ink-3">
            {isRoot ? (
              <>
                Every step in this run · <span className="font-mono">{node.label}</span>
              </>
            ) : (
              <>
                {node.description ? `${node.description} · ` : null}
                {/* The id is retained, never replaced: it is what an
                    expression, a log line and the API all call this step. */}
                <span className="font-mono">{node.label}</span>
              </>
            )}
          </p>
        </div>
        {/* `statusWord`, not the badge's own map: `idle` and `stale` are the two
            states the map cannot name on its own, and both are rows this tree
            draws. */}
        <RunStatusBadge
          status={status}
          label={statusWord(status, context.runFinished)}
          dense
        />
      </div>
      {nav && <StepWalk nav={nav} onSelect={onSelect} />}
    </div>
  );
}

/**
 * `‹ Fetch orders · Step 4 of 6 · Score risk ›`.
 *
 * **Named**, not numbered: "next" is a direction, "Score risk" is a decision.
 * And sibling-aware, which is the whole of `siblingsOf` — a pass walks within
 * its loop and says so (`2 of 3 inside “For each order”`), because the row after
 * Pass 2 is Pass 3 and not the step the loop eventually hands on to.
 */
function StepWalk({ nav, onSelect }: { nav: Siblings; onSelect?: (node: RunNode) => void }) {
  if (nav.index === -1) {
    const steps = nav.list.length;
    return (
      <p className="mt-2 text-xs text-ink-3">
        The whole run · {steps} step{steps === 1 ? '' : 's'}
      </p>
    );
  }
  const where =
    nav.parent && nav.parent.kind !== 'run'
      ? `${nav.index + 1} of ${nav.list.length} inside “${nodeName(nav.parent)}”`
      : `Step ${nav.index + 1} of ${nav.list.length}`;

  return (
    <div className="mt-2 flex items-center gap-2 text-xs">
      <WalkButton to={nav.list[nav.index - 1]} onSelect={onSelect} back />
      <span className="mx-auto truncate font-semibold text-ink-2">{where}</span>
      <WalkButton to={nav.list[nav.index + 1]} onSelect={onSelect} />
    </div>
  );
}

function WalkButton({
  to,
  onSelect,
  back,
}: {
  to: RunNode | undefined;
  onSelect?: (node: RunNode) => void;
  back?: boolean;
}) {
  const Chevron = back ? ChevronLeft : ChevronRight;
  /* Disabled rather than absent at either end: the pair is a position
     indicator as much as a control, and a button that disappears at the last
     step moves the one beside it under the reader's cursor. */
  const label = to ? nodeName(to) : back ? 'Start' : 'End';
  return (
    <button
      type="button"
      disabled={!to || !onSelect}
      onClick={() => to && onSelect?.(to)}
      aria-label={to ? `${back ? 'Previous' : 'Next'} step: ${label}` : undefined}
      className="flex max-w-[38%] items-center gap-1 rounded-btn border border-line-2 px-1.5 py-0.5 font-semibold text-ink-2 hover:bg-surface-2 disabled:cursor-default disabled:opacity-40 disabled:hover:bg-transparent"
    >
      {back && <Chevron className="size-3.5 shrink-0" aria-hidden />}
      <span className="truncate">{label}</span>
      {!back && <Chevron className="size-3.5 shrink-0" aria-hidden />}
    </button>
  );
}

/**
 * The footer: **what you can still do to this row, and what it meant.**
 *
 * The action model is the contentious half of the design, so it is stated
 * plainly here: *nothing in this footer starts work.* No "Run it again", no "Run
 * again from here", no re-run stub on a skipped step. A run is a record of one
 * execution; a button that launches a second one is a button that answers a
 * different question than the page was opened with, and the two get pressed by
 * mistake. What is left either **moves this execution along** (stop it, answer
 * its gate — both of which live where they can be seen from anywhere on the
 * page, not down here) or **takes a copy of what it produced** (download it,
 * copy the error, copy the id) or **navigates** (see this step in the workflow).
 *
 * The room that frees is spent on the caption, which is the question the buttons
 * were never answering: *and then what happened?* `consequenceCaption` owns the
 * wording and its cases; this owns the buttons.
 */
function DetailFooter({
  runId,
  node,
  context,
  nav,
  ports,
  onReveal,
}: {
  runId: string | null;
  node: RunNode;
  context: DetailContext;
  nav: Siblings | null;
  ports?: Record<string, PinnedItem[]>;
  onReveal?: (nodeId: string) => void;
}) {
  const isRoot = node.kind === 'run';
  const failure = node.status === 'failed' ? parseStepFailure(node.error ?? null) : null;
  /* The workflow node this row is an execution of — the first segment of its
     path, pass index stripped, so a loop pass points at its loop. A row nested
     inside a sub-flow has no node on *this* workflow and offers nothing: the
     strip at the top of the pane is where that row goes home. */
  const segments = isRoot ? [] : parsePath(node.path);
  const canvasNodeId = segments.length === 1 ? segments[0].nodeId : null;
  /* What the pane already has in memory, which is the only thing it will offer
     to save: a download that re-requests the data can fail at the click, and a
     button that sometimes fails is a button people stop trusting. */
  const saveable = ports && Object.values(ports).some((items) => items.length > 0);

  return (
    <div className="shrink-0 border-t border-line bg-nested px-3 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        {isRoot && runId && (
          <CopyButton label="Copy run ID" value={runId} />
        )}
        {failure && (
          <CopyButton
            label="Copy the error"
            /* The trace as the pane draws it, not the raw bag: what a person
               pastes into a ticket should be what they were reading. */
            /* `node.label`, not the human name, and deliberately: this is the
               line someone pastes into a ticket or greps a log for, and the log
               is written with the id. The rule is about prose a reader reads,
               and a stack-shaped line is not that. */
            value={[failure.message, `    at step "${node.label}"`, failure.hint]
              .filter(Boolean)
              .join('\n')}
          />
        )}
        {!isRoot && saveable && (
          <Button
            variant="ghost"
            size="sm"
            icon={<Download className="h-4 w-4" aria-hidden />}
            onClick={() =>
              downloadJson(
                `${fileSlug(nodeName(node))}-${(runId ?? 'run').slice(0, 8)}.json`,
                Object.fromEntries(
                  Object.entries(ports ?? {}).map(([port, items]) => [
                    port,
                    items.map((item) => item.json),
                  ]),
                ),
              )
            }
          >
            Download this step’s output
          </Button>
        )}
        {onReveal && canvasNodeId && (
          <Button
            variant="ghost"
            size="sm"
            icon={<GitBranch className="h-4 w-4" aria-hidden />}
            onClick={() => onReveal(canvasNodeId)}
          >
            See this step in the workflow
          </Button>
        )}
      </div>
      <p className="mt-1.5 text-xs text-ink-3">{consequenceCaption(node, context, nav)}</p>
    </div>
  );
}

/** The failure body, the running body, the skipped body — everything a step's
 *  Output can be when it is not a table of items. */
function Output({
  node,
  items,
  otherPorts,
  shape,
  loading,
  failed,
  onOpenPath,
}: {
  node: RunNode;
  items: PinnedItem[];
  otherPorts: [string, PinnedItem[]][];
  shape: ItemShape;
  loading: boolean;
  failed: boolean;
  onOpenPath?: (path: string) => void;
}) {
  if (node.status === 'failed') {
    const failure = parseStepFailure(node.error ?? null);
    return (
      <div className="flex flex-col gap-1.5">
        {failure.field && (
          <p className="text-sm font-semibold text-danger-ink">
            Problem with the “{failure.field}” setting on this step
          </p>
        )}
        {/* The whole trace in one block: what went wrong, where, in which
            expression, and — the half that makes it usable — which item. A
            failure at item 1 of 2 and a failure at item 400 of 400 are
            different bugs. */}
        <pre className="overflow-auto rounded-btn bg-danger-soft p-2.5 font-mono text-xs leading-relaxed whitespace-pre-wrap text-danger-ink">
          {[
            failure.message,
            `    at step "${node.label}"`,
            failure.line != null ? `    on line ${failure.line} of its code` : null,
            failure.expression ? `    expression {{ ${failure.expression.trim()} }}` : null,
            itemScope(node.error),
          ]
            .filter(Boolean)
            .join('\n')}
        </pre>
        {failure.hint && <p className="text-sm text-ink-2">{failure.hint}</p>}
        {retryWontHelp(node) && (
          /* Say it, don't hide anything. The engine already stopped
             retrying; the reader's next move is the input, not another run. */
          <p className="text-sm text-ink-2">
            The function rejected this input and said a retry won’t help. Change the input, then
            run again.
          </p>
        )}
        <FirstLoggedError node={node} onOpenPath={onOpenPath} />
      </div>
    );
  }

  if (node.status === 'skipped' || node.status === 'idle') {
    // No empty table for a step that never ran: a table with headers and no
    // rows says "it produced nothing", which is a different claim.
    return (
      <p className="text-sm text-ink-3">
        {node.status === 'skipped'
          ? 'Nothing came down this branch on this run.'
          : 'Waiting on the steps before it.'}
      </p>
    );
  }

  if (loading) return <p className="text-sm text-ink-3">Loading this step’s output…</p>;
  if (failed) return <p className="text-sm text-danger-ink">Couldn’t load this step’s output.</p>;

  if (items.length === 0 && otherPorts.length === 0) {
    return (
      <p className="text-sm text-ink-3">
        {node.status === 'running'
          ? 'Nothing has come out of this step yet.'
          : 'This step produced no items.'}
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      {items.length > 0 && (
        <Items items={items} shape={shape} label={`${nodeName(node)}’s output items`} />
      )}
      {/* A branch's other ports, each named: "2 went true, 3 went false" is the
          question a branch exists to answer, and one merged table cannot. */}
      {otherPorts.map(([port, portItems]) => (
        <div key={port} className="flex flex-col gap-1">
          <p className="text-sm font-semibold text-ink-2">
            {port} → {itemCount(portItems.length)}
          </p>
          <Items items={portItems} shape={shape} label={`${nodeName(node)}’s ${port} items`} />
        </div>
      ))}
    </div>
  );
}

function Input({
  node,
  sources,
  sourceName,
  items,
  shape,
  loading,
  failed,
  focusPath,
}: {
  node: RunNode;
  sources: ReturnType<typeof inputSources>;
  sourceName?: (stepId: string) => string | undefined;
  items: PinnedItem[];
  shape: ItemShape;
  loading: boolean;
  failed: boolean;
  /** A finding's path to show first, when the reader followed one here. */
  focusPath?: string | null;
}) {
  const received =
    node.itemsIn === undefined
      ? null
      : `${nodeName(node)} received ${itemCount(node.itemsIn)}${
          sources.length > 0 ? ` from ${inputSourceLabel(sources, sourceName)}` : ''
        }.`;

  if (!node.stepId) {
    // A nested row's upstreams live in a definition this editor does not have
    // open. It says what it received rather than naming a step it cannot see.
    return (
      <div className="flex flex-col gap-1.5">
        <p className="text-sm text-ink-2">
          {node.itemsIn === undefined
            ? 'This row ran inside another flow, so its input is not on this canvas.'
            : `${nodeName(node)} received ${itemCount(node.itemsIn)} inside its own flow.`}
        </p>
      </div>
    );
  }

  if (sources.length === 0) {
    return <p className="text-sm text-ink-3">This step starts the flow, so it has no input.</p>;
  }

  return (
    <div className="flex flex-col gap-1.5">
      {received && <p className="text-sm text-ink-2">{received}</p>}
      {sources.length > 1 ? (
        <p className="text-sm text-ink-3">
          It joins {sources.length} branches — open {inputSourceLabel(sources, sourceName)} to see
          what each one sent.
        </p>
      ) : loading ? (
        <p className="text-sm text-ink-3">Loading what it received…</p>
      ) : failed ? (
        <p className="text-sm text-danger-ink">Couldn’t load what this step received.</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-ink-3">Nothing arrived at this step.</p>
      ) : (
        <>
          {focusPath && (
            <PathValue
              path={focusPath}
              items={items}
              source={sources[0] ? (sourceName?.(sources[0].stepId) ?? sources[0].stepId) : null}
            />
          )}
          <Items items={items} shape={shape} label={`what ${nodeName(node)} received`} />
        </>
      )}
    </div>
  );
}

/**
 * The value a finding pointed at, above the items it sits in.
 *
 * Shown as the value itself rather than by scrolling a record into view: the
 * value may be deep inside one field of one item, and a reader who clicked a
 * path wants that value, not the row it is somewhere in. The source step is
 * named because that is where to go to change it. Following the value further
 * back, through an expression in that step, needs the flow definition, which
 * this pane does not have.
 */
function PathValue({
  path,
  items,
  source,
}: {
  path: string;
  items: PinnedItem[];
  source: string | null;
}) {
  const parsed = parseItemPath(path);
  const found = parsed ? valueAtPath(items, parsed) : { found: false as const };
  return (
    <div
      aria-label="The value the finding points at"
      className="flex flex-col gap-1 rounded-btn border border-line p-2.5"
    >
      <p className="text-xs text-ink-3">
        <span className="font-mono">{path}</span>
        {source ? ` — came from step “${source}”` : ''}
      </p>
      {found.found ? (
        <pre className="overflow-auto font-mono text-xs leading-relaxed text-ink">
          {variableValueText(found.value)}
        </pre>
      ) : (
        <p className="text-sm text-ink-3">This step’s input has no value at that path.</p>
      )}
    </div>
  );
}

/**
 * The **Values** view: the run's `$vars` as of the end of this step.
 *
 * A snapshot rather than a diff, because the question a reader brings to a
 * step is "what was true here", and a list of changes makes them reconstruct
 * that from every row above. The diff is not lost, it is *marked*: the
 * variables this step wrote carry a **changed** pill, which is the half that
 * turns the tree into a trace of who wrote what.
 *
 * The three states a value can be in are three different facts and are drawn
 * as three different things — a value, a variable nothing has set yet, and one
 * that had a value too large to keep. Collapsing the last two into a shared
 * "—" would tell a reader their 4 MB document was never written.
 */
function Values({ node }: { node: RunNode }) {
  const rows = variableRows(node);

  if (rows === null) {
    /* Never captured, which is not "no variables". Either the row is still in
       its opening `running` write, or the run predates — and an old run
       cannot be made to remember something nothing recorded. */
    return (
      <p className="text-sm text-ink-3">
        {node.status === 'running'
          ? 'This step hasn’t reported its variables yet.'
          : 'No variables were recorded for this step. Runs from before this was kept don’t have them.'}
      </p>
    );
  }

  if (rows.length === 0) {
    return (
      <p className="text-sm text-ink-3">
        This workflow doesn’t use any variables. You can add them in Flow settings.
      </p>
    );
  }

  const changed = changedCount(rows);
  return (
    <div className="flex flex-col gap-2">
      {/* The lead line is the pane's own rule applied one level down: say the
          thing, then show the data. "changed nothing" is worth saying out
          loud — it is the answer to "was it this step?" and a reader should
          not have to scan twenty rows for the absence of a pill. */}
      <p className="text-sm text-ink-2">
        {changed === 0
          ? `${nodeName(node)} changed none of them.`
          : `${nodeName(node)} changed ${changed} of ${rows.length}.`}
      </p>
      <VariableList rows={rows} label={`variables after ${nodeName(node)}`} />
    </div>
  );
}

/**
 * The run root's own answer: **where its variables ended up.**
 *
 * The last snapshot any step recorded is the run's final state, and it belongs
 * on the run's row rather than above the tab bar: the tabs are step-level, this
 * is not, and `main` had already built the surface the old plan wanted to add
 * chrome for.
 *
 * No **changed** markers here, and that is not an omission — a final state has
 * no step after it to have differed from, and every row would carry a pill
 * that meant nothing.
 *
 * Draws only when there is something to say. A run that recorded no snapshot
 * and a flow that declares no variables both add a line of prose about absence
 * to a pane whose job at this moment is to point at the tree; the per-step
 * view is where those two facts have somewhere to land.
 */
function RunValues({ node, context }: { node: RunNode; context: DetailContext }) {
  const rows = variableRows(node);
  if (rows === null || rows.length === 0) return null;
  return (
    <div className="flex flex-col gap-1.5 border-t border-line pt-3">
      <p className="text-sm font-semibold text-ink-2">
        {context.runFinished ? 'Where its variables ended up' : 'Its variables so far'}
      </p>
      <VariableList rows={rows} label="the run’s variables" />
    </div>
  );
}

/** One snapshot, drawn. Shared by the step view and the run root so the two
 *  cannot drift into two ways of printing the same thing. */
function VariableList({ rows, label }: { rows: readonly VariableRow[]; label: string }) {
  /* A named region, the same way `ItemRecords` names each item: an `aria-label`
     on a bare `dl` names nothing, because a description list carries no role
     for a name to attach to. The `dl` inside is still the right element for
     name/value pairs — this only gives the group something to be called. */
  return (
    <section aria-label={label}>
      <dl className="flex flex-col gap-1.5">
        {rows.map((row) => (
          <div
            key={row.name}
            className="flex flex-col gap-0.5 rounded-btn border border-line bg-surface px-2.5 py-1.5"
          >
            <dt className="flex items-center gap-1.5">
              <span className="truncate font-mono text-xs font-semibold text-ink">{row.name}</span>
              {row.changed && (
                <span className="shrink-0 rounded-full bg-brand-soft-2 px-1.5 py-0.5 text-xs font-semibold text-brand-ink">
                  changed
                </span>
              )}
            </dt>
            <dd className="min-w-0">
              {row.state === 'value' ? (
                /* Text, never HTML — run data is hostile input, the rule
                   `insertpicker/InsertPicker.tsx` states and this view inherits. React's
                   own escaping is what enforces it; the `pre` is only so an
                   object keeps its shape. */
                <pre className="overflow-auto font-mono text-xs leading-relaxed whitespace-pre-wrap text-ink-2">
                  {row.text}
                </pre>
              ) : (
                <p className="text-xs text-ink-3">
                  {row.state === 'unset' ? '\u2014' : 'too big to keep — the value isn’t stored'}
                </p>
              )}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/**
 * The **Logs** view: what the step's code printed, then when the step happened.
 *
 * Until (F) this pane was only the second half — a transcript derived from
 * the row's own timestamps, because the engine sent no stdout. It does now:
 * `report_logs` carries a Code or App step's capture onto the `run_steps` row,
 * so the tab named Logs finally holds logs.
 *
 * Output first, timeline second, and that ordering is the whole layout
 * argument: someone opening this tab is asking what their code said, not when
 * it started. The timeline stays because it is the only answer for the four
 * fifths of node types that run no authored code, and because "finished in
 * 42ms, 1 out" is the frame the output sits in.
 *
 * The lines are **not** interleaved into the transcript. They happened between
 * the start and the finish and nothing recorded when, so giving them
 * timestamps — even the step's own — would be inventing the one fact a log is
 * read for.
 */
function Logs({
  node,
  context,
  onOpenPath,
}: {
  node: RunNode;
  context: DetailContext;
  onOpenPath?: (path: string) => void;
}) {
  const captured = stepOutputLog(node);
  return (
    <div className="flex flex-col gap-3">
      <StepOutputLines
        node={node}
        captured={captured}
        context={context}
        onOpenPath={onOpenPath}
      />
      <div className="flex flex-col gap-1.5">
        <p className="text-sm font-semibold text-ink-2">What happened, and when</p>
        <pre className="overflow-auto rounded-btn bg-surface p-2.5 font-mono text-xs leading-relaxed text-ink">
          {logLines(node, context)
            .map((line) => `${line.time}  ${line.text}`)
            .join('\n')}
        </pre>
      </div>
    </div>
  );
}

/**
 * The captured half, in the four states the API distinguishes.
 *
 * The absent case is the one that has to be careful. `null` on the wire covers
 * a step still running, a node with no stdout to have had, and a run older than
 * this feature — three different reasons, and telling a reader "no output" for
 * a Set node would be answering a question they did not ask while implying
 * something false about a Code node. So the sentence names the reason.
 */
function StepOutputLines({
  node,
  captured,
  context,
  onOpenPath,
}: {
  node: RunNode;
  captured: StepOutputLog;
  context: DetailContext;
  onOpenPath?: (path: string) => void;
}) {
  const label = `what ${nodeName(node)} printed`;

  if (captured.state === 'absent') {
    return (
      <p className="text-sm text-ink-3">
        {node.status === 'running'
          ? 'This step hasn’t reported its output yet.'
          : context.runFinished
            ? 'This step didn’t record any output. Only steps that run your own code — Code and App — capture it; runs from before this was kept don’t have it either.'
            : 'No output recorded for this step yet.'}
      </p>
    );
  }

  if (captured.state === 'empty') {
    /* A measured nothing, and worth saying out loud: it is the answer to "did
       my print run at all", which the absent sentence above cannot give. */
    return <p className="text-sm text-ink-3">This step ran and printed nothing.</p>;
  }

  /* Findings read as rows above the rest: the step's own (SDK 2.8.0), or else
     lines a function wrote as JSON findings. In the run that prompted this, the
     error was the second of four raw JSON strings. */
  const { plain } = logFindings(captured.lines);
  const findings = stepFindings(node);
  return (
    <div className="flex flex-col gap-1.5">
      <p className="text-sm font-semibold text-ink-2">{label}</p>
      {captured.truncated && (
        /* Above the output, not inside it: it is the pane speaking about the
           record, not a line the step printed, and a reader scrolled to the
           bottom of a long log would never find it down there. */
        <p className="text-sm text-ink-3">
          Only the end is kept — earlier output was dropped at 200 lines or 64 KB.
        </p>
      )}
      {findings.length > 0 && <Findings findings={findings} onOpenPath={onOpenPath} />}
      {plain.length > 0 && (
        <pre
          aria-label={label}
          className="overflow-auto rounded-btn bg-surface p-2.5 font-mono text-xs leading-relaxed text-ink"
        >
          {plain.join('\n')}
        </pre>
      )}
    </div>
  );
}

const FINDING_ICON: Record<FindingLevel, { icon: typeof Info; tone: string; word: string }> = {
  error: { icon: CircleAlert, tone: 'text-danger', word: 'Error' },
  warning: { icon: TriangleAlert, tone: 'text-warn', word: 'Warning' },
  info: { icon: Info, tone: 'text-ink-3', word: 'Info' },
};

/**
 * Findings a function logged as JSON lines, one row each: an icon, the
 * message, and the line's other keys as small chips. The level is in the
 * icon's label as well as its colour, so a screen reader hears it too.
 */
function Findings({
  findings,
  onOpenPath,
}: {
  findings: LogFinding[];
  /** Open the Input view at a finding's `path`. Without it the chip is text. */
  onOpenPath?: (path: string) => void;
}) {
  return (
    <ul aria-label="Findings" className="flex flex-col gap-1 rounded-btn bg-surface p-2.5">
      {findings.map((finding, index) => {
        const { icon: Icon, tone, word } = FINDING_ICON[finding.level];
        return (
          <li key={index} className="flex items-start gap-2 text-sm">
            <Icon aria-label={word} className={cn('mt-0.5 size-4 shrink-0', tone)} />
            <div className="flex min-w-0 flex-col gap-1">
              <span className="text-ink">{finding.message}</span>
              {finding.chips.length > 0 && (
                <span className="flex flex-wrap gap-1">
                  {finding.chips.map((chip) =>
                    chip.key === 'path' && onOpenPath && parseItemPath(chip.value) ? (
                      <button
                        key={chip.key}
                        type="button"
                        onClick={() => onOpenPath(chip.value)}
                        className="rounded-full bg-surface-2 px-1.5 py-0.5 font-mono text-xs text-brand-ink underline-offset-2 hover:underline"
                        aria-label={`Show ${chip.value} in this step’s input`}
                      >
                        {chip.key}: {chip.value}
                      </button>
                    ) : (
                      <span
                        key={chip.key}
                        className="rounded-full bg-surface-2 px-1.5 py-0.5 font-mono text-xs text-ink-3"
                      >
                        {chip.key}: {chip.value}
                      </span>
                    ),
                  )}
                </span>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/**
 * The first error a failed step logged as a finding, under its error, so
 * the reason reads without switching to Logs. A function's one-line error
 * ("self-check found 1 error(s)") is a count, and the finding is the sentence.
 * Nothing renders when the step logged no error finding.
 */
function FirstLoggedError({
  node,
  onOpenPath,
}: {
  node: RunNode;
  onOpenPath?: (path: string) => void;
}) {
  const findings = stepFindings(node);
  const errors = findings.filter((finding) => finding.level === 'error');
  if (errors.length === 0) return null;
  const others = findings.length - 1;
  return (
    <div className="flex flex-col gap-1">
      <Findings findings={[errors[0]]} onOpenPath={onOpenPath} />
      {others > 0 && (
        <p className="text-xs text-ink-3">
          {others} more finding{others === 1 ? '' : 's'} in Logs.
        </p>
      )}
    </div>
  );
}

/**
 * One list of items, drawn the way the pane is currently set to read them.
 *
 * The JSON is the items' `json` payloads — the same thing an expression reads
 * as `$json`, so what is on screen is what `{{ }}` will see. The item envelope
 * (its binary refs, its pairing) is not in here: it is machinery of the run,
 * not the data the step produced, and printing it would put two unrelated
 * shapes under one word.
 */
function Items({
  items,
  shape,
  label,
}: {
  items: PinnedItem[];
  shape: ItemShape;
  label: string;
}) {
  /* The files ride beside the data rather than inside it: the JSON stays
     exactly what `$json` reads, and the chips say what `$binary` holds. */
  if (shape === 'json') {
    return (
      <div className="flex flex-col gap-2">
        <pre
          aria-label={label}
          className="overflow-auto rounded-btn bg-surface p-2.5 font-mono text-xs leading-relaxed text-ink"
        >
          {JSON.stringify(
            items.map((item) => item.json),
            null,
            2,
          )}
        </pre>
        <AttachmentChips items={items} />
      </div>
    );
  }
  /* The 50-item cap is `ItemRecords`', and the footer now has somewhere to
     point: the JSON above is every item the run wrote, uncapped. */
  return (
    <div className="flex flex-col gap-2">
      <ItemRecords items={items} label={label} footerHint="the JSON view has them all" />
      <AttachmentChips items={items} />
    </div>
  );
}

/** The pin, carried over from the strip this pane replaced. Pinned data is
 *  what later test runs use in place of running the step, so the button says
 *  what it does to the *next* run rather than what it does to this pane. */
function PinControl({
  stepId,
  pinned,
  items,
  onPin,
  onUnpin,
}: {
  stepId: string;
  pinned: boolean;
  items: PinnedItem[];
  onPin?: (stepId: string, items: PinnedItem[]) => void;
  onUnpin?: (stepId: string) => void;
}) {
  if (pinned) {
    if (!onUnpin) return null;
    return (
      <button
        type="button"
        onClick={() => onUnpin(stepId)}
        className="rounded-full bg-brand-soft-2 px-2 py-0.5 text-xs font-semibold text-brand-ink hover:opacity-80"
      >
        Unpin output
      </button>
    );
  }
  if (!onPin || items.length === 0) return null;
  return (
    <button
      type="button"
      onClick={() => onPin(stepId, items)}
      title="Keep this output as test data: later test runs reuse it instead of running the step"
      className="rounded-full border border-line-2 px-2 py-0.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
    >
      Pin output
    </button>
  );
}

/** The tinted strip on a row with no canvas counterpart. It answers the
 *  question such a row always raises — *where is this on my canvas?* — with the
 *  truthful "it isn't; it ran in here", and offers the way there.
 *
 *  **two ways there, because the two surfaces can reach different
 *  places.** The editor can project the child flow onto its own canvas, which
 *  is `onOpenSubflow` and the better answer where it exists. `/runs/:id` cannot
 *  — resolving a step's child flow means fetching the executed definition, the
 *  job in the phase that draws the run map — but the step that *ran* the
 *  sub-flow or the loop is a node of this workflow, and it is one the page can
 *  already navigate to. So a nested row on the page offers the way out rather
 *  than the way further in, instead of the dead end it was: this strip only
 *  ever draws for a row two or more segments deep, and such a row has no
 *  canvas node of its own, so the footer's **See this step in the workflow**
 *  is absent and there is nothing here to duplicate. */
function InsideStrip({
  node,
  onOpenSubflow,
  onReveal,
}: {
  node: RunNode;
  onOpenSubflow?: (stepId: string, childNodeId: string) => void;
  onReveal?: (nodeId: string) => void;
}) {
  if (node.stepId || node.kind === 'run') return null;
  const segments = node.path.split(RUN_STEP_PATH_SEP);
  if (segments.length < 2) return null;
  const owner = segments[0].split(RUN_STEP_PASS_SEP)[0];
  const childNodeId = segments[segments.length - 1].split(RUN_STEP_PASS_SEP)[0];
  const isLoopPass = node.kind === 'iteration' || segments[0].includes(RUN_STEP_PASS_SEP);

  return (
    <div className="mb-2 flex items-center gap-2 rounded-btn bg-surface-2 px-2.5 py-1.5 text-xs text-ink-2">
      <span className="truncate">
        ↳ Ran inside {isLoopPass ? 'the loop' : 'sub-flow'} <b className="font-semibold">{owner}</b>
      </span>
      {!isLoopPass && onOpenSubflow ? (
        <button
          type="button"
          onClick={() => onOpenSubflow(owner, childNodeId)}
          className="ml-auto shrink-0 rounded-btn px-2 py-0.5 text-xs font-semibold text-brand-ink hover:bg-surface"
        >
          Open sub-flow
        </button>
      ) : onReveal ? (
        /* Named after what it lands on, not after where it came from: the
           reader is looking at a step that has no place on the workflow, and
           the honest offer is the step that does. Drawn for a loop pass's
           children too — `revisions:0.revise` has no canvas node either, and
           its loop does. */
        <button
          type="button"
          onClick={() => onReveal(owner)}
          className="ml-auto shrink-0 rounded-btn px-2 py-0.5 text-xs font-semibold text-brand-ink hover:bg-surface"
        >
          See the step that ran it
        </button>
      ) : null}
    </div>
  );
}

/**
 * How many items went down with the step (`input_items`).
 *
 * The prototype's trace ends `at item 1 of 2`, and that would be the better
 * line — a failure at item 1 of 2 and one at item 400 of 400 are different
 * bugs. The **index is not on the wire**: `_step_error_bag` records the batch
 * size and `ExpressionError.as_node_error()` carries code/expression/field/
 * message/hint, none of which is the position. So this prints the half that is
 * true. Adding `item_index` to the bag is a contract change of the same shape
 * as the port counts and belongs with one, not with a guess here.
 */
function itemScope(error: Record<string, unknown> | undefined): string | null {
  const total = error?.input_items;
  if (total === undefined || total === null) return null;
  const count = Number(total);
  if (!Number.isFinite(count)) return null;
  return `    while handling ${itemCount(count)}`;
}
