/**
 * The run, as one panel that does not move: **tree left, one answer right.**
 *
 * The page this replaces stacked a flat list of steps above a detail card in a
 * two-column media grid. Two things were wrong with it, and only one was
 * cosmetic. The flat list did not so much hide a run's nesting as lie about it
 * — but worse, picking a step re-laid the page
 * out under the reader: the card on the right grew or shrank with whatever the
 * step had produced, so choosing step 4 to read it could push step 4 off screen.
 *
 * So the panel has a **fixed height** and each pane scrolls inside it. Selecting
 * a step changes the right-hand pane and nothing else — the page's own scroll
 * offset is unchanged, which `RunDetailPage.test.tsx` asserts rather than
 * assumes. `clamp()` is what keeps that honest across viewports: tall enough to
 * be a workspace on a laptop, capped so it does not become the whole page on a
 * monitor.
 *
 * **Expand** is the escape hatch for the long run. Forty steps in a 740px panel
 * is a keyhole, and the answer is more height rather than letting the panel grow
 * without limit — an unbounded panel is the stacked layout again with extra
 * steps.
 *
 * **Narrow, it drills down** (`workspace-layout.ts`). Below 640px of
 * *this container* the split stops fitting, so the panes take turns: the tree
 * fills the width, picking a step slides the detail in over it, and a back
 * arrow returns. The prototype lets both panes flow into the page at that width
 * and this deliberately does not — the tree manages its own scroller (focus is
 * taken with `preventScroll` and the row is revealed inside that one element,
 * which is what keeps the promise that picking a step never moves the page),
 * and a pane with `overflow: visible` has no scroller to reveal into. So the
 * panel stays a panel and the visible pane takes all of it, which at these
 * widths is most of the window anyway.
 *
 * This is the page's assembly of the same two components the drawer's `RunBody`
 * assembles. They are deliberately separate files: what differs is not the model
 * but the frame — a 300px dock beside a canvas and a 1280px page column want
 * different heights, different chrome and different empty states, and one
 * component with an `isPage` flag would be both of them badly.
 *
 * **Separate shells, shared parts.** What that argument does *not* license is
 * two answers to the same question, which is what had accumulated: the three
 * empty states written twice, the split's widths in two files, the banner stack
 * in two shapes. Those now live in `RunTreeStates`, `workspace-layout.ts` and
 * `RunBannerStrip`, and what is left in here is composition — the frame, the
 * drill-down, and the props only a page can supply.
 */

import { useCallback, useState } from 'react';

import type { Connection } from '../../../editor/types';
import type { RunTreeController } from '../../../editor/rundrawer/useRunTree';
import { RunDetail } from './RunDetail';
import type { ManifestLookup } from './RunNodeTile';
import { RunTree } from './RunTree';
import { RunTreeState, runTreeState } from './RunTreeStates';
import type { RunNode } from './run-tree';
import {
  WORKSPACE_DETAIL_PANE,
  WORKSPACE_DETAIL_SHOWN,
  WORKSPACE_DETAIL_STOWED,
  WORKSPACE_DRILLDOWN_ONLY,
  workspaceHeight,
  WORKSPACE_SPLIT,
  WORKSPACE_TREE_PANE,
  WORKSPACE_TREE_SHOWN,
  WORKSPACE_TREE_STOWED,
} from './workspace-layout';
import { cn } from '../../../lib/ui/utils';
import type { RunEventOut } from '../../../lib/api/flows';

export interface RunWorkspaceProps {
  runId: string;
  tree: RunTreeController;
  /**
   * **the heading is the page's, not this panel's.**
   *
   * This drew its own 14px `<h2>` and a hint inside its own card, which is the
   * pattern `Section`'s docstring says it exists to replace: every section
   * carrying the same visual weight and none of them explaining itself. The
   * page now wraps this in a `Section` (`Step by step · 6 steps`, with the
   * sentence under it), so the only thing left that has to cross the boundary
   * is **Expand** — the control belongs on the section's actions row and the
   * height it changes belongs here.
   *
   * Controlled rather than internal for exactly that reason, and for one more:
   * a panel that owns a piece of state its own heading has to render is a panel
   * whose heading cannot move out.
   */
  expanded: boolean;
  /** This flow's wiring, for naming where a step's input came from. Empty on a
   *  page that has not fetched the executed definition — the pane degrades to
   *  not naming sources, which is honest, rather than naming the wrong ones. */
  connections?: readonly Connection[];
  /** Page-only content for the bottom of the detail pane — see `RunDetail.slot`. */
  detailSlot?: React.ReactNode;
  /** Drawn across the top of the frame, above the split — the run page's
   *  map, docked on the steps it selects. The frame grows by `WORKSPACE_DOCKED_H`
   *  to hold it; expanded, the header steps aside for the steps. */
  header?: React.ReactNode;
  /** The run's event log, for the pane's `What the agent did` view.
   *  Passed straight through — see `RunDetail.traceEvents` for why it is the
   *  whole list rather than one row's slice. */
  traceEvents?: readonly RunEventOut[];
  traceLoading?: boolean;
  /** How to tint a step's tile — the page's `/api/node-types` map, as a
   *  lookup. Absent, the header's tile keeps the glyph and drops the colour. */
  manifestOf?: ManifestLookup;
  /** The footer's **See this step in the workflow**, given the workflow
   *  node the selected row ran. */
  onReveal?: (nodeId: string) => void;
}

export function RunWorkspace({
  runId,
  tree,
  expanded,
  connections = [],
  detailSlot,
  header,
  traceEvents,
  traceLoading,
  manifestOf,
  onReveal,
}: RunWorkspaceProps) {
  /*
   * Which pane the drill-down is showing. Ignored above the threshold —
   * the classes there show both panes whatever this says, so a reader who
   * narrows the window mid-read finds the step they had open rather than a list
   * they have to find it in again.
   */
  const [pane, setPane] = useState<'list' | 'detail'>('list');

  /* Picking a step is what drills in. Wrapped here rather than in the tree,
     because the tree does not know it is half of a split — the drawer mounts
     the same component with no second pane to reveal. */
  const selectAndDrillIn = useCallback(
    (node: RunNode) => {
      tree.select(node);
      setPane('detail');
    },
    [tree],
  );

  /* Every state renders the same frame. A panel that collapses to a sentence
     while it loads and springs back to 600px when it arrives is the reflow this
     component exists to remove, just moved to a different moment. */
  const frame = (body: React.ReactNode) => (
    <div
      className="flex flex-col overflow-hidden rounded border border-line bg-surface"
      style={{ height: workspaceHeight(expanded, Boolean(header)) }}
    >
      {!expanded && header}
      <div className="min-h-0 flex-1">{body}</div>
    </div>
  );

  const { state, ready } = runTreeState(tree);
  if (state) return frame(<RunTreeState state={state} />);

  return frame(
    <div className={WORKSPACE_SPLIT}>
      <div
        data-pane="tree"
        className={cn(
          WORKSPACE_TREE_PANE,
          pane === 'detail' ? WORKSPACE_TREE_STOWED : WORKSPACE_TREE_SHOWN,
        )}
      >
        <RunTree
          rows={tree.rows}
          focusedId={ready.focused.id}
          onSelect={selectAndDrillIn}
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
          /* The page has the width for a second line and no canvas
             printing the names anywhere else. The drawer has neither. */
          subtitles
          /* And the width for a search box, on the surface where a long
             run is actually read end to end. */
          searchable
          query={tree.query}
          onQueryChange={tree.setQuery}
        />
      </div>
      <div
        data-pane="detail"
        className={cn(
          WORKSPACE_DETAIL_PANE,
          pane === 'list' ? WORKSPACE_DETAIL_STOWED : WORKSPACE_DETAIL_SHOWN,
        )}
      >
        <RunDetail
          runId={runId}
          node={ready.focused}
          context={tree.context}
          view={tree.view}
          onViewChange={tree.setView}
          connections={connections}
          traceEvents={traceEvents}
          traceLoading={traceLoading}
          /* The page's pane wears the inspector's header — the tile, the
             name, the id and the walk through this row's siblings. The tree is
             what the walk walks, so the pane needs it. */
          root={ready.root}
          onSelect={tree.select}
          /* The way back to the list, drawn only where the list is gone.
             The pane's own prev/next walk keeps calling `tree.select` above —
             it moves within the detail, so it must not drill anywhere. */
          onBack={() => setPane('list')}
          backClassName={WORKSPACE_DRILLDOWN_ONLY}
          manifestOf={manifestOf}
          onReveal={onReveal}
          slot={detailSlot}
        />
      </div>
    </div>,
  );
}
