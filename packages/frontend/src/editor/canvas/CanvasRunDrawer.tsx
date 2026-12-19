import { useCallback, useMemo, useRef } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronLeft } from 'lucide-react';

import { ApprovalBanner } from '../../components/runs/ApprovalBanner';
import type { CrewFocus } from '../../components/runs/CrewRunBody';
import { RunDetailsFold } from '../../components/runs/RunDetailsFold';
import { RunFailureBanner } from '../../components/runs/RunFailureBanner';
import { RunSwitcher } from '../../components/runs/RunSwitcher';
import { runUsage } from '../../components/runs/run-usage';
import { runTraceLinks } from '../../lib/api/observability';
import type { Connection } from '../types';
import { SaveRunAsCase } from '../publish/SaveRunAsCase';
import { shortRunId, type useEditorRun } from '../run/use-editor-run';
import { RunBody, type RunBodyProps } from '../rundrawer/RunBody';
import { RunDrawer } from '../rundrawer/RunDrawer';
import { RunHeadline } from '../rundrawer/RunHeadline';
import { RunListView } from '../rundrawer/RunListView';
import { RunsSummary } from '../rundrawer/RunsSummary';
import { drawerRightInset, isOverlayMode } from '../rundrawer/drawer-layout';
import { RUN_HISTORY_ENABLED } from '../rundrawer/run-list';
import type { RunListController } from '../rundrawer/useRunList';
import type { useRunDrawer } from '../rundrawer/useRunDrawer';
import type { RunTreeController } from '../rundrawer/useRunTree';
import type { usePinnedRun } from './use-pinned-run';

type EditorRun = ReturnType<typeof useEditorRun>;
type PinnedRun = ReturnType<typeof usePinnedRun>;

/** What the canvas hands its run drawer. */
export interface CanvasRunDrawerProps {
  flowId: string;
  isCrew: boolean;
  runDrawer: ReturnType<typeof useRunDrawer>;
  /** Whether the step panel is open, which the docked drawer insets for. */
  panelOpen: boolean;
  pinnedRunId: string | null;
  editorRun: EditorRun;
  live: EditorRun['live'];
  runTree: RunTreeController;
  pinnedRun: PinnedRun['pinnedRun'];
  latestRun: PinnedRun['latestRun'];
  runEvents: PinnedRun['runEvents'];
  pendingGate: PinnedRun['pendingGate'];
  pinnedFailure: PinnedRun['pinnedFailure'];
  ranOnVersion: PinnedRun['ranOnVersion'];
  onViewVersion?: (version: number) => void;
  saveRunAsCase: boolean;
  onTestRun?: () => void;
  runPending?: boolean;
  connections: readonly Connection[];
  manifestOf: RunBodyProps['manifestOf'];
  /** Select and pan to a top-level step (the gate's). */
  onFocusStep: (stepId: string) => void;
  /** The ⚑ action: reveal the failing row and pan to its tile. */
  jumpToFailure: () => void;
  /** A crew run's turns are in the dock's conversation panel. */
  runConversationShown: boolean;
  onCrewFocus: (focus: CrewFocus) => void;
  onOpenSubflow: (stepId: string, childNodeId: string) => void;
  caseMocked: ReadonlySet<string>;
  runList: RunListController;
  sessionRunId: string | null;
  liveConversationIds: readonly string[];
}

/** The canvas's run drawer: the pinned run's detail, or the flow's run list. */
export function CanvasRunDrawer({
  flowId,
  isCrew,
  runDrawer,
  panelOpen,
  pinnedRunId,
  editorRun,
  live,
  runTree,
  pinnedRun,
  latestRun,
  runEvents,
  pendingGate,
  pinnedFailure,
  ranOnVersion,
  onViewVersion,
  saveRunAsCase,
  onTestRun,
  runPending,
  connections,
  manifestOf,
  onFocusStep,
  jumpToFailure,
  runConversationShown,
  onCrewFocus,
  onOpenSubflow,
  caseMocked,
  runList,
  sessionRunId,
  liveConversationIds,
}: CanvasRunDrawerProps) {
  const queryClient = useQueryClient();

  /* What this run has cost so far. `runUsage` is `/runs/:id`'s own
     arithmetic, extracted rather than reimplemented: the run row's rollup
     is server truth but is only written in the terminal transition, so a run
     still going sums the rows it has and switches to the authoritative total
     when it lands. Both surfaces now answer this question the same way.

     No new fetch: `pinnedRun` is the same `['run', id]` query, and the rows are
     the ones the tree is already built from. */
  const pinnedUsage = useMemo(
    () => (pinnedRun.data ? runUsage(pinnedRun.data, runTree.steps) : null),
    [pinnedRun.data, runTree.steps],
  );

  /* The vendor trace pages this workspace exports to.
     `retry: false` because the common non-answer is a 404: most workspaces
     never enabled export, and retrying that is noise.

     **The one fetch in Bucket 2 that is gated on expanded mode**, and the only
     one that buys nothing at docked scale: the links are rendered by the
     `Run details` fold, which only expanded mode draws. Fetching them for a
     drawer that will not show them would make a docked drawer pay for a
     surface it never opens. */
  const detailsVisible = Boolean(pinnedRunId) && isOverlayMode(runDrawer.mode);
  const traceLinksQuery = useQuery({
    queryKey: ['run-trace-links', pinnedRunId],
    queryFn: () => runTraceLinks(pinnedRunId as string),
    enabled: detailsVisible,
    retry: false,
    staleTime: 60_000,
  });

  /* Bucket 4's loop-ramp hint: how many items the step that threw was working
     through, read off that node's own error bag — the run record says which
     node failed, never how much it was carrying. A run from before the field
     has none, which must read as "no hint" rather than as "zero items", so the
     guard is `Number.isFinite` on a value that is `NaN` when absent. */
  const itemsLostToFailure = useMemo(() => {
    const count = Number(runTree.failure?.error?.input_items);
    return Number.isFinite(count) ? count : undefined;
  }, [runTree.failure]);

  /* The parked run's two moves.

     `showApproval` is what the header button does: open the drawer if it is
     folded away and put the keyboard on the banner, so the decision is one
     click and no hunting. It is a jump-to, never a second copy of the control —
     there is exactly one thing on this screen that can approve or reject.

     `focusGateStep` is the banner's own "show me the step": selecting the tile
     is enough for both surfaces, because the tree already follows the canvas
     selection (`useRunTree`'s effect). The gate's node is always a top-level
     node of the open flow — the engine refuses to park inside a sub-flow or a
     loop body — so this mapping never misses. */
  const approvalRef = useRef<HTMLDivElement | null>(null);
  const showApproval = useCallback(() => {
    if (runDrawer.mode === 'collapsed') runDrawer.setMode('docked');
    requestAnimationFrame(() => approvalRef.current?.focus());
  }, [runDrawer]);
  const focusGateStep = useCallback(() => {
    if (pendingGate) onFocusStep(pendingGate.nodeId);
  }, [pendingGate, onFocusStep]);

  /* Answering a gate moves three things at once: the run's status, its rows
     (the downstream steps start existing) and the trace frame the banner is
     read from. The tree is driven by the second. */
  const onGateAnswered = useCallback(() => {
    if (!pinnedRunId) return;
    void queryClient.invalidateQueries({ queryKey: ['run', pinnedRunId] });
    void queryClient.invalidateQueries({ queryKey: ['run-steps', pinnedRunId] });
    void queryClient.invalidateQueries({ queryKey: ['run-events', pinnedRunId] });
  }, [queryClient, pinnedRunId]);

  /* The run drawer, built once and mounted in one of two places — a row at
     the foot of the canvas column, or an overlay of the whole editor grid when
     expanded (which is how it covers the side panel too). One element, two
     mount points; its state lives in `useRunDrawer` precisely because moving
     between them unmounts it.

     **two views, one derived state.** `?run=` present ⇒ the run's detail;
     absent ⇒ the flow's run list. Derived, never stored: two pieces of state
     could disagree about which view is showing, and the back button walks a
     derived one for free. It also keeps the build-and-test loop exactly as it
     was — pressing Run pins the new run, so the drawer lands on it. */
  if (!pinnedRunId && !RUN_HISTORY_ENABLED) return null;
  return (
    <RunDrawer
      mode={runDrawer.mode}
      height={runDrawer.height}
      resizing={runDrawer.resizing}
      onModeChange={runDrawer.setMode}
      onToggleExpand={runDrawer.toggleExpand}
      onStartResize={runDrawer.startResize}
      onResetLayout={runDrawer.resetLayout}
      rightInset={drawerRightInset(runDrawer.mode, panelOpen)}
      title={pinnedRunId ? 'Run' : isCrew ? 'Conversations' : 'Runs'}
      ariaLabel={pinnedRunId ? 'Run' : isCrew ? 'Conversations' : 'Runs'}
      subtitle={
        pinnedRunId ? (
          <RunHeadline
            label={`#${shortRunId(pinnedRunId)}`}
            startedIso={
              live ? new Date(live.startedAt).toISOString() : (pinnedRun.data?.created_at ?? undefined)
            }
            status={runTree.context.runStatus}
            runFinished={runTree.context.runFinished}
            durationMs={runTree.context.runDurationMs}
            itemsOut={runTree.root?.itemsOut}
            /* both off the record the drawer already holds. Each
               renders only when it has something to say — `$0` and `clean` say
               nothing a reader could act on, and this line is five facts long
               already. */
            costUsd={pinnedUsage?.cost}
            trustStatus={pinnedRun.data?.trust_status}
            ranOnVersion={ranOnVersion}
            onViewVersion={onViewVersion}
          />
        ) : runDrawer.mode === 'collapsed' ? (
          // Folded, "Newest first" is a fact about a list nobody can see.
          // What is worth a glance without opening the drawer is the same
          // thing a run detail page opens with: the last run's own status.
          <RunsSummary latest={latestRun.data ? (latestRun.data.items[0] ?? null) : undefined} />
        ) : (
          <span className="truncate text-xs text-ink-3">Newest first</span>
        )
      }
      headerAccessory={
        pinnedRunId ? (
          <PinnedRunActions
            flowId={flowId}
            runId={pinnedRunId}
            conversationId={pinnedRun.data?.conversation_id}
            runFinished={runTree.context.runFinished}
            gateWaiting={Boolean(pendingGate)}
            onReview={showApproval}
            editorRun={editorRun}
            saveRunAsCase={saveRunAsCase}
            crew={isCrew}
            onTestRun={onTestRun}
            runPending={runPending}
          />
        ) : undefined
      }
    >
      {pinnedRunId ? (
        <RunBody
          runId={pinnedRunId}
          tree={runTree}
          connections={connections}
          expanded={isOverlayMode(runDrawer.mode)}
          /* The editor holds the manifests the canvas paints from, so the
             pane's header tile wears the step's category hue rather than
             drawing grey beside the canvas tile for the same step. */
          manifestOf={manifestOf}
          /* The one control that can answer the gate, at the drawer's
             scale. The same component `/runs/:id` mounts: the 409 "someone
             already answered" path is subtle, already correct, and a second
             hand-rolled copy is where the two surfaces would first disagree.
             `tabIndex={-1}` so the header button has somewhere to land. */
          approval={
            pendingGate ? (
              <div ref={approvalRef} tabIndex={-1} className="outline-none">
                <ApprovalBanner
                  dense
                  runId={pinnedRunId}
                  pending={pendingGate}
                  onAnswered={onGateAnswered}
                  onFocusStep={focusGateStep}
                />
              </div>
            ) : undefined
          }
          /* Bucket 4 — the run-level "whose fault was this", which the drawer
             has never shown. The tree already opens itself on the step that
             threw and the pane prints that step's trace, so what is missing is
             never *where*: it is the classification, the support ref, and the
             `error_details` capture an operator debugging someone else's
             workflow actually wants.

             `dense`, and `onFocusStep` instead of `flowId` — in here the link
             "Open the step that failed" is a navigation to the page you are
             already on. `jumpToFailure` is the ⚑ action already built, which
             reveals the row (possibly inside a sub-flow, where the canvas has
             no tile) *and* pans to the outermost tile standing in for it. One
             behaviour, two entry points, rather than a second dialect of it.

             `inputItems` comes off the tree's **deepest** failure, where the
             page reads the first flat `failed` row. For a failure inside a loop
             body they are different rows, and the deep one is the correct one:
             `input_items` is recorded by the step that was actually iterating. */
          failure={
            pinnedFailure ? (
              <RunFailureBanner
                dense
                failure={pinnedFailure}
                runId={pinnedRunId}
                details={pinnedRun.data?.error_details}
                inputItems={itemsLostToFailure}
                onFocusStep={jumpToFailure}
              />
            ) : undefined
          }
          /* **What the agent did**, the largest gap in the audit and the
             one that matters most for an agent-first product. The pane offers
             it as a view on the rows that have internals and nowhere else; the
             drawer's job is only to hand over the events it fetched. */
          traceEvents={runEvents.data?.items}
          traceLoading={runEvents.isLoading}
          /* A crew run's story is its trace, in parts, not a tree. */
          conversation={isCrew}
          /* And the conversation it is a turn of, read whole. */
          conversationId={pinnedRun.data?.conversation_id ?? null}
          /* Its turns are in the dock's conversation panel when that is shown;
             the drawer then lists this run's steps alone. */
          crewTurns={runConversationShown ? 'own' : 'all'}
          onCrewFocus={onCrewFocus}
          /* The fold, the same component `/runs/:id` mounts at the
             foot of its page: what the run cost, what the checks did to it,
             which version ran, what triggered it, where the time went and the
             vendor trace pages it can be opened in. It closes three of this
             bucket's gaps in one mount, and it fetches
             nothing — everything it draws is a prop.

             Expanded only. Docked, the same two facts a reader would look for
             are already in the headline, and six tiles of run record under
             a 229px body would be the surface competing with the tree instead
             of supporting it. This is the reading room; that is the glance. */
          details={
            detailsVisible && pinnedRun.data ? (
              <RunDetailsFold
                run={pinnedRun.data}
                steps={runTree.steps}
                usage={
                  pinnedUsage ?? {
                    tokens: 0,
                    cost: 0,
                    source: null,
                    unpricedSteps: 0,
                    meteredSteps: 0,
                    pinnedSteps: 0,
                    reusedSteps: 0,
                  }
                }
                traceLinks={Array.isArray(traceLinksQuery.data) ? traceLinksQuery.data : []}
                events={runEvents.data?.items}
              />
            ) : undefined
          }
          /* A nested row's "Open sub-flow" is the same navigation an expanded
             frame's step already offers — one drill-in, not two that differ. */
          onOpenSubflow={onOpenSubflow}
          /* Evals-only test data: a pin is a mock of the picked test case,
             set from the workbench's Pin output; the trace only shows it. */
          isPinned={(stepId) => caseMocked.has(stepId)}
        />
      ) : (
        <RunListView
          flowId={flowId}
          list={runList}
          pinnedRunId={pinnedRunId}
          liveRunId={sessionRunId}
          liveConversationIds={liveConversationIds}
          canTestRun={Boolean(onTestRun)}
          onSelect={(runId) => editorRun.pin(runId)}
        />
      )}
    </RunDrawer>
  );
}

/** The pinned run's header buttons: the gate's Review, back to the list, the
 *  run switcher, save as a test case, and Re-run. */
function PinnedRunActions({
  flowId,
  runId: pinnedRunId,
  conversationId,
  runFinished,
  gateWaiting,
  onReview,
  editorRun,
  saveRunAsCase,
  crew,
  onTestRun,
  runPending,
}: {
  flowId: string;
  runId: string;
  conversationId: string | null | undefined;
  runFinished: boolean;
  gateWaiting: boolean;
  onReview: () => void;
  editorRun: EditorRun;
  saveRunAsCase: boolean;
  crew: boolean;
  onTestRun?: () => void;
  runPending?: boolean;
}) {
  return (
    <>
      {/* The announcement. `headerAccessory` renders in every drawer
          mode, and collapsed it is the only thing on screen saying this
          run is waiting on a person. It does not grab the drawer open by
          itself: the drawer's height and mode are the reader's own
          state, and a run parking is not the reader's action. */}
      {gateWaiting && (
        <button
          type="button"
          onClick={onReview}
          className="flex items-center gap-1 rounded-btn border border-warn-ink/30 bg-warn-soft px-2 py-0.5 text-xs font-semibold text-warn-ink hover:bg-warn-soft/70"
        >
          Waiting for you — Review
        </button>
      )}
      {/* The way back to the list. It clears `?run=` rather than
          navigating, so the view follows from the one piece of state
          everything else here follows from. */}
      {RUN_HISTORY_ENABLED && (
        <button
          type="button"
          onClick={() => editorRun.clear()}
          className="flex items-center gap-1 rounded-btn px-2 py-0.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
        >
          <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
          Runs
        </button>
      )}
      {/* Stepping between runs without leaving the canvas.
          `RunSwitcher` is the page's control, at the strip's size, and
          adopting it settles three disagreements this header had with
          `/runs/:id`: the walk had been over the drawer list's *current
          page* — whose size follows the drawer's **height** and whose rows
          follow the drawer's **filters** — and the pair **vanished** at the
          edge where the page disables it. One window of 50, one rule, and
          `onGo` pins rather than navigating: the canvas stays, repainted
          for the run you stepped to. */}
      {RUN_HISTORY_ENABLED && flowId && (
        <RunSwitcher
          flowId={flowId}
          runId={pinnedRunId}
          // A chat turn walks its conversation, not the flow.
          conversationId={conversationId}
          size="sm"
          onGo={(id) => editorRun.pin(id)}
        />
      )}
      {/* A test case is saved from a whole
          run — its input, and its final output as suggested checks. */}
      {flowId && runFinished && saveRunAsCase && (
        <SaveRunAsCase flowId={flowId} runId={pinnedRunId} crew={crew} />
      )}
      {onTestRun && !runPending ? (
        <button
          type="button"
          onClick={onTestRun}
          className="rounded-btn px-2 py-0.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
        >
          Re-run
        </button>
      ) : undefined}
    </>
  );
}
