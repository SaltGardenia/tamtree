/**
 * The drawer's body: **tree on the left, one answer on the right.**
 *
 * Two regions, not three. The old surface had a strip of ports, a JSON blob and
 * a canvas selection that all described the same run from different angles and
 * none of which agreed; this is one list of what happened and one pane saying
 * what the chosen row did. Everything else in this file is the plumbing that
 * keeps those two regions in step — which is why the state lives one level up,
 * in `useRunTree`, and this component is given it.
 */

import { useState } from 'react';

import { SegmentedTabs } from '../../components/ui';
import type { Connection, PinnedItem } from '../types';
import type { RunEventOut } from '../../lib/api/flows';
import { CrewRunBody, type CrewFocus } from '../../components/runs/CrewRunBody';
import { RunBannerStrip } from '../../components/runs/runtree/RunBannerStrip';
import { RunDetail } from '../../components/runs/runtree/RunDetail';
import { RunTimeline } from '../../components/runs/RunTimeline';
import { RunTree } from '../../components/runs/runtree/RunTree';
import { PaneStrip } from '../../components/runs/StepRow';
import type { ManifestLookup } from '../../components/runs/runtree/RunNodeTile';
import { RunTreeState, runTreeState } from '../../components/runs/runtree/RunTreeStates';
import { parsePath, type RunNode } from '../../components/runs/runtree/run-tree';
import {
  SPLIT_TREE_DOCKED_PX,
  SPLIT_TREE_EXPANDED_W,
} from '../../components/runs/runtree/workspace-layout';
import type { RunTreeController } from './useRunTree';

export interface RunBodyProps {
  runId: string | null;
  tree: RunTreeController;
  connections: readonly Connection[];
  /** Expanded mode: the tree takes a share rather than a fixed width, and
   *  prints the extra columns in the room that frees. */
  expanded?: boolean;
  onOpenSubflow?: (stepId: string, childNodeId: string) => void;
  /**
   * The parked-run banner, above the split. A slot rather than the banner
   * itself because the drawer does not fetch — everything it shows is handed
   * to it — and because it is rendered whatever state the tree is in: a run
   * asking for a decision must not be hidden behind "Loading this run…".
   */
  approval?: React.ReactNode;
  /**
   * Bucket 4: the run-level failure verdict, in the same place and for the same
   * reason as `approval`. A slot, not the banner, because the drawer does not
   * fetch — and rendered outside the tree's own states because *"couldn't load
   * this run's steps"* is exactly the case where the run record's own verdict is
   * the only thing left that can explain anything.
   *
   * A second slot rather than one shared `banner`, though the two states are
   * mutually exclusive today (a run is parked or it is failed, never both):
   * the exclusivity is the *run model's*, not this component's, and encoding it
   * here as a single slot would make a future third banner a rewrite. `framed`
   * stacks whatever it is given.
   */
  failure?: React.ReactNode;
  /**
   * **Run details**, the fold: cost, checks, version, trigger, timing
   * and the vendor trace links. A slot, for the same reason `approval` and
   * `failure` are slots: the drawer does not fetch, and the fold's trace links
   * are the one thing in this bucket that needs a request.
   *
   * **Given only in expanded mode**, which is why there is no `expanded` test
   * around it here. The caller owns that decision because the caller also owns
   * the query behind it — gating the render in one place and the fetch in
   * another is how a docked drawer comes to pay for a surface it never draws.
   *
   * Rendered *below* whichever body applies, including the failed and empty
   * ones, on Bucket 4's argument: "couldn't load this run's steps" is exactly
   * the case where the run record's own facts are the only thing left that can
   * explain anything.
   */
  details?: React.ReactNode;
  /** The run's event log, for the pane's `What the agent did` view.
   *  Passed straight through — see `RunDetail.traceEvents`. */
  traceEvents?: readonly RunEventOut[];
  traceLoading?: boolean;
  /**
   * How the editor turns a node type into its tile — `FlowCanvas`'s own
   * manifest map, as a lookup. It is the editor: it holds the same manifests
   * the canvas paints from, and without this the pane's header tile drew grey
   * beside a canvas tile in the type's category hue, for the same step.
   *
   * Only ever consulted in expanded mode, since that is where the header is
   * drawn at all (see `root` below); passed unconditionally because a lookup
   * that is never called costs nothing and gating it here would be a second
   * place to keep the `expanded` rule.
   */
  manifestOf?: ManifestLookup;
  /** The run worked as one conversation (a crew), so its story is the
   *  trace, in parts — not a tree of steps it never recorded. */
  conversation?: boolean;
  /** The conversation the run is a turn of, so a crew's pane reads the
   *  whole of it. */
  conversationId?: string | null;
  /** A crew's pane lists this run's steps alone: the host shows the
   *  conversation's turns itself (the editor's conversation panel). */
  crewTurns?: 'all' | 'own';
  /** The crew pane's picked turn and step, for the canvas. */
  onCrewFocus?: (focus: CrewFocus) => void;
  /** Pinning, passed through to the detail pane. */
  isPinned?: (stepId: string) => boolean;
  onPin?: (stepId: string, items: PinnedItem[]) => void;
  onUnpin?: (stepId: string) => void;
}

export function RunBody({
  runId,
  tree,
  connections,
  expanded,
  approval,
  failure,
  details,
  traceEvents,
  traceLoading,
  manifestOf,
  conversation,
  conversationId,
  crewTurns,
  onCrewFocus,
  onOpenSubflow,
  isPinned,
  onPin,
  onUnpin,
}: RunBodyProps) {
  /* The banners sit above whichever body applies — the split or one of the
     three states — so they wrap it rather than sitting inside it. */
  /**
   * **Steps or Timing**, over the left column, in expanded mode only.
   *
   * The tree is ordered and indented by *structure*, which is what makes it the
   * right way to find a step and the wrong way to answer two questions: what
   * ran at the same time, and where the gaps are. A run whose wall clock is 40 s
   * of which 38 were spent parked on an approval reads, in the tree, as a set of
   * fast steps and an unexplained total.
   *
   *  put it here rather than in the detail pane: a timeline is a **run**
   * fact — every step on one axis, belonging to no single row — where the pane
   * answers about the row you picked. Replacing the tree rather than sitting
   * above it keeps the split at two regions, and the pane goes on answering
   * while the left side changes what it is showing.
   *
   * Expanded only, and **not remembered** — `drawer-layout.ts`'s rule for
   * expanded itself, for the same reason: it is a thing you switch to in order
   * to look at something, and a drawer that opened on a timeline tomorrow
   * because you looked at one today would be memory that is worse than none.
   * Nothing resets it on the way out; `expanded` simply stops being true, and
   * the tree is what a docked drawer draws.
   */
  const [timing, setTiming] = useState(false);
  const showsTiming = Boolean(expanded) && timing;

  const banners = approval || failure;
  const framed = (body: React.ReactNode) =>
    banners || details ? (
      <div className="flex h-full min-h-0 flex-col">
        <RunBannerStrip capped approval={approval} failure={failure} />
        <div className="min-h-0 flex-1">{body}</div>
        {details && (
          /* `max-h` + `overflow-auto` for the same reason the banner strip has
             them, and a smaller share: this is the run's *record*, consulted
             after the answer, and it must never be able to push the tree it
             sits under off the bottom.

             `@container/detail` is not decoration — it is the fold's layout
             contract, and the browser is the only thing that could have caught
             its absence. `RunDetailsFold`'s grid asks `@[520px]/detail` and
             `@[860px]/detail` how much room it has; on `/runs/:id` that
             question is answered by `DETAIL_PAGE_WRAPPER`, and in here nothing
             was answering it at all. An unmatched container query does not
             error — it simply never fires, so the fold rendered its six tiles
             one per row, three times taller than it should be and scrolling
             inside a strip built to hold it. Declaring the container here is
             the drawer taking on the same obligation the page already had.

             45%, from measuring rather than taste, and the same lesson Bucket 4
             learned in the other direction. On a 1440x900 window the drawer's
             frame is 862px and the fold at three columns is 379px of content —
             44% — so a cap set below that would clip a fold that is merely
             doing its job and make it *scroll to read*, which is worse than the
             crowding a cap exists to prevent. It now sits just clear, so it
             binds only on a short window or a run with more record than usual
             (several models, a list of trace links) — and it still guarantees
             the thing that matters: the record is never the larger half. */
          <div className="@container/detail max-h-[45%] shrink-0 overflow-auto border-t border-line p-2">
            {details}
          </div>
        )}
      </div>
    ) : (
      body
    );

  /* Ahead of the tree's own states — "No steps have been recorded yet" is
     exactly what a crew run would otherwise get. */
  if (conversation && runId) {
    return framed(
      <CrewRunBody
        key={runId}
        runId={runId}
        conversationId={conversationId ?? null}
        turns={crewTurns}
        onFocus={onCrewFocus}
        events={traceEvents}
        loading={Boolean(traceLoading)}
        runStatus={tree.context.runStatus}
        expanded={expanded}
        steps={tree.steps}
      />,
    );
  }

  const { state, ready } = runTreeState(tree);
  if (state) return framed(<RunTreeState state={state} dense />);

  return framed(
    <div className="flex h-full min-h-0">
      <div
        className="flex min-h-0 shrink-0 flex-col border-r border-line bg-surface"
        style={{ width: expanded ? SPLIT_TREE_EXPANDED_W : SPLIT_TREE_DOCKED_PX }}
      >
        {expanded && (
          /* One 26px strip, and only in the mode that has the room for it. The
             labels are the run's two questions rather than the two components'
             names: `Steps` is what happened, `Timing` is where the time went. */
          <PaneStrip
            caption={timing ? 'Each bar is one step, to scale.' : 'What happened, in order.'}
          >
            <SegmentedTabs
              value={timing ? 'timing' : 'steps'}
              onChange={(next) => setTiming(next === 'timing')}
              options={[
                { value: 'steps', label: 'Steps' },
                { value: 'timing', label: 'Timing' },
              ]}
              size="sm"
              aria-label="Left view"
            />
          </PaneStrip>
        )}
        {showsTiming ? (
          <div className="min-h-0 flex-1 overflow-auto">
            <RunTimeline
              /* The rows the tree was built from, which `useRunTree` now
                 exposes for exactly the three shared readers typed over
                 `StepOut`. Rebuilding the bar geometry over `RunNode` would
                 fork arithmetic that is already tested (`timelineRows`) — a
                 second copy of a calculation is a second thing to get wrong. */
              steps={[...tree.steps]}
              label={timelineLabel}
              selectedNodeId={ready.focused.path || null}
              onSelect={(nodeId) => {
                const found = findByPath(tree.root, nodeId);
                if (found) tree.select(found);
              }}
            />
          </div>
        ) : (
          <RunTree
            rows={tree.rows}
            focusedId={ready.focused.id}
            onSelect={tree.select}
            onToggle={tree.toggle}
            onSetExpanded={tree.setExpanded}
            onShowMore={tree.showMore}
            errorsOnly={tree.errorsOnly}
            onErrorsOnlyChange={tree.setErrorsOnly}
            onToggleAll={tree.toggleAll}
            allCollapsed={tree.allCollapsed}
            runFinished={tree.context.runFinished}
            waitingStepId={tree.context.waitingStepId}
            runStatus={tree.context.runStatus}
            columns={expanded}
            /* **The reversal, recorded at the call site as asked.**
               `subtitles`' own doc argues against a second line in the drawer
               on two grounds — the tree is 366px, and a canvas beside it is
               already naming every node. Expanded, both are false: the tree is
               56% of the editor grid and the drawer is covering the canvas it
               was deferring to. Docked, both still hold, and there the owner's
               ruling is the shorter row (2026-08-23): ~6 steps in 229px of
               body rather than 4. */
            subtitles={expanded}
            /* The same width argument, and the same two halves of it: expanded,
               the tree is 56% of the whole workspace and a search box is a strip
               it can afford; docked at 366px the box would take the room the
               rows are for, and a run read in a dock is short enough to scan. */
            searchable={expanded}
            query={tree.query}
            onQueryChange={tree.setQuery}
            /* The crew pane's caption, in the workflow's words. Docked only:
               expanded, the Steps / Timing strip above already says it. */
            caption={expanded ? undefined : stepsCaption(ready.root)}
          />
        )}
      </div>
      <div className="min-h-0 min-w-0 flex-1">
        <RunDetail
          runId={runId}
          node={ready.focused}
          context={tree.context}
          view={tree.view}
          onViewChange={tree.setView}
          connections={connections}
          traceEvents={traceEvents}
          traceLoading={traceLoading}
          manifestOf={manifestOf}
          /* The header — the type tile, the name, the id and the walk
             through this row's siblings — **expanded only**, which is the
             honest reading of the argument `RunDetail` records for withholding
             it. That argument is about the *dock*: a 270px row beside a canvas
             already printing every node's name, where a third of the pane
             spent repeating it costs the answer the room it was opened for.
             Expanded, the drawer is the whole workspace and none of that
             holds — and the sibling walk, which existed on `/runs/:id` and
             nowhere in the editor, is exactly what a reader going step by step
             through a large run reaches for. */
          root={expanded ? ready.root : undefined}
          onSelect={expanded ? tree.select : undefined}
          onOpenSubflow={onOpenSubflow}
          isPinned={isPinned}
          onPin={onPin}
          onUnpin={onUnpin}
        />
      </div>
    </div>,
  );
}

/**
 * A bar's label: the step's **own** id, not its path — plus the loop pass it
 * belongs to, where it belongs to one.
 *
 * A step inside a sub-flow is `format`, the same word its row in the tree
 * carries: a bar labelled `enrich.format` beside a row labelled `format` would
 * read as two different steps.
 *
 * **The pass is not optional here, and the browser is why.** The tree tells
 * four passes apart by nesting them under `Pass 1`…`Pass 4`; a timeline is one
 * flat axis with no nesting to do that, so on a nine-bar run of a four-pass
 * loop it drew four bars labelled `start` and three labelled `revise` and left
 * the reader no way to say which pass was the slow one — which is the single
 * question a loop's timeline exists to answer.
 *
 * **From the path, not from `iteration`.** The run tree put the pass on the row so that
 * "grouping iterations should not need a parser" — but the field reads `null`
 * on every row of a real four-pass run in the dev database, including rows
 * whose `node_id` is plainly `revisions:0.start`. The path is what the tree
 * itself parses and what the engine is *obliged* to get right, because the
 * whole run's nesting is encoded in it. `iteration` is taken when it is there
 * and never depended on.
 *
 * The pass comes from the nearest enclosing segment that carries one: for
 * `revisions:0.start` the pass is on `revisions`, not on `start`.
 *
 * (`/runs/:id`'s own timeline has the same ambiguity. It is not fixed here:
 * that page's `stepLabel` also feeds its screen-reader announcer, so the change
 * is a wider one than this bucket's.)
 */
function timelineLabel(step: {
  node_id: string | null;
  node_type: string;
  iteration?: number | null;
}): string {
  if (!step.node_id) return step.node_type;
  const segments = parsePath(step.node_id);
  const own = segments.at(-1)?.nodeId ?? step.node_id;
  const fromPath = segments.filter((segment) => segment.iteration !== undefined).at(-1)?.iteration;
  const pass = fromPath ?? step.iteration ?? undefined;
  // One-based, as `Pass N` is everywhere else a person reads it.
  return pass === undefined || pass === null ? own : `${own} · pass ${pass + 1}`;
}

/**
 * The tree row a bar stands for, by qualified node id.
 *
 * A walk of the whole tree, not of `tree.rows`: the visible rows are what the
 * reader has expanded, and a timeline draws every step the run recorded —
 * including the ones inside a collapsed loop. Selecting one of those is exactly
 * the case the timeline exists for (*where did the 38 seconds go*), and
 * matching against the visible rows would silently do nothing there.
 */
function findByPath(node: RunNode | null, path: string): RunNode | null {
  if (!node) return null;
  if (node.path === path) return node;
  for (const child of node.children ?? []) {
    const found = findByPath(child, path);
    if (found) return found;
  }
  return null;
}

/** The docked tree's caption: how many steps the run has at its top level. */
function stepsCaption(root: RunNode | null): string {
  const count = root?.children?.length ?? 0;
  return `This run · ${count} ${count === 1 ? 'step' : 'steps'}. Pick one to see what it did.`;
}
