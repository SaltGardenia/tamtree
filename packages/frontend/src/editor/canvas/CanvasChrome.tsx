import { Plus, Redo2, Repeat2, Undo2 } from 'lucide-react';
import { Button } from '../../components/ui';
import { runModeBanner } from '../run/run-mode';
import { RunModeBanner } from '../run/RunModeBanner';
import { isEmptyOverlay } from '../composer/proposal';
import { extractionEligibility } from '../subflow/extract-loop';
import { FLOAT_TOP_CLASS } from '../steppanel/inspector-layout';
import { cn } from '../../lib/ui/utils';

type Extraction =
  | ReturnType<typeof extractionEligibility>
  | { readonly ok: false; readonly reason: string };

/** The canvas's floating edit cluster: Add, Undo, Redo and (on a pipeline)
 *  Move into a loop. Moved out of `FlowCanvas`. */
export function CanvasEditToolbar({
  focusMode,
  isCrew,
  isPipeline,
  frozen,
  canUndoNow,
  canRedoNow,
  onAdd,
  onUndo,
  onRedo,
  extraction,
  extracting,
  moveIntoLoop,
}: {
  focusMode?: boolean;
  isCrew: boolean;
  isPipeline: boolean;
  frozen: boolean;
  canUndoNow: boolean;
  canRedoNow: boolean;
  onAdd: () => void;
  onUndo: () => void;
  onRedo: () => void;
  extraction: Extraction;
  extracting: boolean;
  moveIntoLoop: () => Promise<void>;
}) {
  return (
    <div
      className={cn(
        'absolute z-10 flex items-center gap-1 rounded-full border border-line bg-surface/95 p-1 backdrop-blur',
        focusMode ? 'bottom-3 left-3' : `left-3 ${FLOAT_TOP_CLASS}`,
      )}
    >
      {/* With the rail gone this is the standing "add" affordance —
          the one that does not require an edge to hover or an empty canvas
          to be looking at. It rides the existing cluster rather than
          becoming a second floating thing: the canvas already has a pill
          here in both modes, and two competing floating clusters is how a
          chrome diet grows its own chrome back.

          **both** flow types, which is the point. This was gated on
          `flow_type === 'pipeline'` and commented "a crew builds from its
          palette column, not from the catalogue" — one sentence that was
          the entire divergence between the two canvases. The column is
          gone; only the label, the title and which catalogue opens differ,
          and those are vocabulary, which is all `flow_type` is allowed to
          decide. */}
      <Button
        type="button"
        variant="accent"
        size="sm"
        title={isCrew ? 'Add to your crew (/)' : 'Add a step (/)'}
        disabled={frozen}
        onClick={onAdd}
        icon={<Plus className="h-4 w-4" aria-hidden />}
        className="pointer-coarse:min-h-[44px]"
      >
        {isCrew ? 'Add member' : 'Add step'}
      </Button>
      <span className="mx-0.5 h-4 w-px bg-line" aria-hidden />
      <button
        type="button"
        aria-label="Undo"
        title="Undo (⌘Z)"
        disabled={frozen || !canUndoNow}
        onClick={onUndo}
        className="rounded-full p-1.5 text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
      >
        <Undo2 className="h-4 w-4" aria-hidden />
      </button>
      <button
        type="button"
        aria-label="Redo"
        title="Redo (⇧⌘Z)"
        disabled={frozen || !canRedoNow}
        onClick={onRedo}
        className="rounded-full p-1.5 text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
      >
        <Redo2 className="h-4 w-4" aria-hidden />
      </button>
      {/* Always on a pipeline canvas, never hidden when it can't
          fire: the disabled tooltip is how an author finds out the action
          exists at all, and then why this particular selection isn't a loop
          body yet. `title` carries the reason verbatim from the pure rule.
          Icon-only (title carries the label) to keep this cluster from
          growing as wide as its longest verb.

          Pipeline-only, and genuinely so: the action takes a
          *selection of steps* and moves them into a sub-workflow that runs
          once per item. A crew's canvas holds a lead and its delegates, not
          a run of steps to lift out, so there is nothing here for the rule
          to be true of. This is the one gate in the cluster `flow_type` is
          deciding *behaviour* with rather than vocabulary. */}
      {isPipeline && (
        <>
          <span className="mx-0.5 h-4 w-px bg-line" aria-hidden />
          <button
            type="button"
            aria-label={extracting ? 'Moving into a loop…' : 'Move into a loop'}
            title={
              extraction.ok
                ? 'Move into a loop — run these steps once per item, in a loop of their own'
                : extraction.reason
            }
            disabled={frozen || extracting || !extraction.ok}
            onClick={() => void moveIntoLoop()}
            className="rounded-full p-1.5 text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
          >
            <Repeat2 className="h-4 w-4" aria-hidden />
          </button>
        </>
      )}
    </div>
  );
}

/** The same action at the pointer. One item, because one action is all
 *  the canvas has — a menu that only ever shows what it can do beats a
 *  list of greyed-out verbs. Moved out of `FlowCanvas`. */
export function CanvasContextMenu({
  at,
  frozen,
  extraction,
  extracting,
  moveIntoLoop,
  menuStep,
  expanded,
  onToggleExpanded,
}: {
  at: { x: number; y: number };
  frozen: boolean;
  extraction: Extraction;
  extracting: boolean;
  moveIntoLoop: () => Promise<void>;
  /** The one selected step, when it has a child flow to expand. */
  menuStep: { id: string } | null;
  expanded: boolean;
  /** Expand or collapse the step, and close the menu. */
  onToggleExpanded: (stepId: string) => void;
}) {
  return (
    <div
      className="absolute z-20 min-w-[210px] rounded-md border border-line bg-surface p-1 shadow-pop"
      style={{ left: at.x, top: at.y }}
      role="menu"
    >
      <button
        type="button"
        role="menuitem"
        title={extraction.ok ? undefined : extraction.reason}
        disabled={frozen || extracting || !extraction.ok}
        onClick={() => void moveIntoLoop()}
        className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-sm font-medium text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
      >
        <Repeat2 className="h-[14px] w-[14px] shrink-0" aria-hidden />
        Move into a loop
      </button>
      {/* The third way into expansion, after the tile's pill and
          double-tap. A menu that only lists what it can do beats a list
          of greyed-out verbs, so this appears only on a step that has a
          child flow to show. */}
      {menuStep && (
        <button
          type="button"
          role="menuitem"
          onClick={() => onToggleExpanded(menuStep.id)}
          className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-sm font-medium text-ink-2 hover:bg-surface-2"
        >
          <Repeat2 className="h-[14px] w-[14px] shrink-0" aria-hidden />
          {expanded ? 'Collapse sub-workflow' : 'Expand sub-workflow'}
        </button>
      )}
      {!extraction.ok && (
        <p className="max-w-[260px] px-2 pb-1 pt-0.5 text-xs leading-snug text-ink-3">
          {extraction.reason}
        </p>
      )}
    </div>
  );
}

/** The strip at the top of the canvas: the run's mode, a run being planned,
 *  the Composer editing, or its proposal on the canvas — one at a time, the
 *  Composer's winning. Moved out of `FlowCanvas`. */
export function CanvasStatusStrip({
  focusMode,
  runBanner,
  planning,
  planStartName,
  composerBusy,
  onStopComposer,
  proposalView,
  proposalChangeCount,
  onOpenDock,
}: {
  focusMode?: boolean;
  runBanner: ReturnType<typeof runModeBanner>;
  planning: boolean;
  planStartName?: string;
  composerBusy: boolean;
  onStopComposer: () => void;
  proposalView: Parameters<typeof isEmptyOverlay>[0] | null;
  proposalChangeCount: number;
  /** Open the Composer dock, if it is closed. */
  onOpenDock: () => void;
}) {
  return (
    <>
    {/* The run's mode for the whole flow, in the strip the
        composer and propose pills use — which win it when they are up. */}
    {runBanner && !planning && !composerBusy && !(proposalView && !isEmptyOverlay(proposalView)) && (
      <RunModeBanner banner={runBanner} className={focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS} />
    )}
    {/* While the run panel holds a plan, the canvas says
        nothing has run yet. It takes the run mode's place in the strip:
        the plan's rows already say what sends. */}
    {planning && !composerBusy && !(proposalView && !isEmptyOverlay(proposalView)) && (
      <div
        data-testid="run-plan-flag"
        className={cn(
          'absolute left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-dashed border-line-2 bg-surface/95 px-3.5 py-1 text-sm text-ink-2 backdrop-blur',
          focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS,
        )}
      >
        <span>
          Planning a run{planStartName ? <> from <b className="font-semibold text-ink">{planStartName}</b></> : null}: nothing
          has run yet
        </span>
      </div>
    )}
    {composerBusy && (
      <div
        className={cn(
          'absolute left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-line bg-surface/95 py-1 pl-3.5 pr-1.5 text-sm text-ink-2 backdrop-blur',
          // Clears the floating pills, which own the top strip in focus mode.
          focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS,
        )}
      >
        <span className="animate-pulse">Composer is editing</span>
        <button
          type="button"
          className="rounded-full px-2 py-0.5 text-sm font-medium text-ink-2 hover:bg-surface-2"
          onClick={onStopComposer}
        >
          ⏹ Stop
        </button>
      </div>
    )}
    {/* The propose bar. It deliberately carries **no Apply button**: the
        decision belongs beside the list of what would change, and two
        Apply buttons in one editor is two places to learn, one of which
        asks you to approve a set of edits you cannot see from there. So
        this says what is on the canvas and points at where to decide —
        opening the dock when it is closed, because otherwise it would be
        pointing at something that is not on screen. */}
    {proposalView && !isEmptyOverlay(proposalView) && !composerBusy && (
      <div
        data-testid="propose-bar"
        className={cn(
          'absolute left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-compose-soft-2 bg-surface/95 py-1 pl-3.5 pr-1.5 text-sm text-ink-2 shadow-sm backdrop-blur',
          focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS,
        )}
      >
        <span className="font-semibold text-compose-ink">
          ✦ {proposalChangeCount === 1 ? '1 change' : `${proposalChangeCount} changes`} proposed
        </span>
        <span className="text-ink-3">· shown dashed</span>
        <button
          type="button"
          className="rounded-full px-2 py-0.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
          onClick={onOpenDock}
        >
          Decide in the Composer
        </button>
      </div>
    )}
    </>
  );
}
