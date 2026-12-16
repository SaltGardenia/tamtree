/**
 * The panel's sticky footer.
 *
 * **Run from here** used to sit in the header, which is the right place for it
 * only while the body is short. On a Code step with a dozen fields the primary
 * action scrolls out of the panel, and the acceptance criterion this task
 * exists to meet is that it never does: reachable without scrolling at any
 * panel height ≥ 480px. So it is pinned to the foot, where a primary action
 * goes, and the header keeps identity.
 *
 * Three things share the strip, in decreasing order of how often they are read:
 *
 * - **Run from here** — the verb.
 * - **`N steps downstream will re-run`** — the consequence. Running from the
 *   middle of a flow is not a local act, and the number is the whole warning:
 *   "1 step" and "14 steps" are different decisions.
 * - **The last-run line** — the context. What happened the last time you
 *   pressed it, so pressing it again is a comparison rather than a guess.
 *
 * Hovering the button asks the canvas to dim everything outside that scope
 * (`onScopeHover`), which is the same statement as the count, drawn. The count
 * is the half you can read without looking away; the dim is the half that says
 * *which* steps.
 */

import { Copy, History, Play, Replace, RotateCw, Trash2 } from 'lucide-react';
import { Button } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { formatElapsed } from '../run/run-progress';
import { DraftSaveLine } from '../publish/SaveStatus';
import type { NodeRunState } from '../run/run';

export interface StepPanelFooterProps {
  onRunFrom?: () => void;
  /** The run button's verb. "Run from here" unless the step names what
   *  running it does — a Cloud Function step says "Call your function". */
  runLabel?: string;
  runFromDisabled?: boolean;
  runFromDisabledReason?: string;
  /** How many steps after this one a run from here would re-run. `0` means
   *  this is a leaf, and the strip says so rather than printing "0 steps". */
  downstreamCount?: number;
  /** Where this step's data comes from — named in the scope caption, because
   *  "run from here" silently reuses the upstream step's last output and that
   *  is the part people are surprised by. */
  upstreamName?: string | null;
  /** This step's state in the last run, for the summary line. */
  runState?: NodeRunState;
  /** Hovering (or focusing) Run from here asks the canvas to dim everything
   *  outside the scope this run would touch. */
  onScopeHover?: (active: boolean) => void;
  onDuplicate?: () => void;
  /** Swap the step for one of another kind, in place (`replace-node.ts`). */
  onReplace?: () => void;
  onDelete?: () => void;
  /** Draft history: this step's saved settings. Omitted on a viewed run. */
  onSettingsHistory?: () => void;
  /** Say once, in the footer, what the red `*` beside a label means,
   *  instead of leaving every author to work it out. `true` when the step has a
   *  required field to mark. Only the workbench passes it, and passing it at
   *  all (even `false`) keeps an action-less footer for the scope line. */
  requiredNote?: boolean;
  readOnly?: boolean;
}

/** What happened last time, in one line. Null when it has never run — an
 *  absent line is a truer answer than "Not run yet" repeated under a button. */
function lastRunLine(state?: NodeRunState): string | null {
  if (!state || state.status === 'idle') return null;
  if (state.status === 'running') return 'Running now';
  const took = state.durationMs != null ? ` in ${formatElapsed(state.durationMs)}` : '';
  if (state.status === 'failed') return `Last run failed${took}`;
  return `Last run succeeded${took}`;
}

export function StepPanelFooter({
  onRunFrom,
  runLabel = 'Run from here',
  runFromDisabled,
  runFromDisabledReason,
  downstreamCount,
  upstreamName,
  runState,
  onScopeHover,
  onDuplicate,
  onReplace,
  onDelete,
  onSettingsHistory,
  requiredNote,
  readOnly,
}: StepPanelFooterProps) {
  const last = lastRunLine(runState);
  const scope =
    downstreamCount == null
      ? null
      : downstreamCount === 0
        ? 'Nothing runs after this step'
        : `${downstreamCount} step${downstreamCount === 1 ? '' : 's'} downstream will re-run`;

  const meta = (scope || last || upstreamName) && (
    <p
      className={cn(
        'flex min-w-0 flex-wrap items-center gap-x-1.5 text-ink-3',
        // 13px in the workbench (the caller that passes `requiredNote`).
        requiredNote !== undefined ? 'justify-end text-sm' : 'text-xs',
      )}
    >
      {scope && (
        // The count is also where the dim is asked for in the workbench,
        // which has no Run button to hover: the same statement, drawn.
        <span
          className={cn('inline-flex items-center gap-1 whitespace-nowrap', onScopeHover && !onRunFrom && 'cursor-default')}
          onMouseEnter={onRunFrom ? undefined : () => onScopeHover?.(true)}
          onMouseLeave={onRunFrom ? undefined : () => onScopeHover?.(false)}
        >
          {!onRunFrom && downstreamCount ? <RotateCw className="size-3.5" aria-hidden /> : null}
          {scope}
        </span>
      )}
      {scope && upstreamName && <span aria-hidden>·</span>}
      {upstreamName && (
        <span className="whitespace-nowrap">
          input from <span className="font-[650] text-ink-2">{upstreamName}</span>
        </span>
      )}
      {last && (scope || upstreamName) && <span aria-hidden>·</span>}
      {last && <span>{last}</span>}
    </p>
  );

  // In the workbench the actions live in the header's ⋯ menu, so its footer
  // stays for what it says rather than for buttons: the scope, the input and
  // the required-field legend. The workbench is the caller that passes
  // `requiredNote` at all; anyone else with no actions gets no footer, as before.
  const hasActions = Boolean(onRunFrom || onDuplicate || onReplace || onDelete || onSettingsHistory);
  if (!hasActions && (requiredNote === undefined || (!meta && !requiredNote))) return null;

  const legend = requiredNote && (
    <p className="shrink-0 text-sm text-ink-3">
      Fields marked <span className="font-semibold text-danger-ink">*</span> are required
    </p>
  );

  // With no Run button (the workbench runs from its header), the footer is
  // housekeeping: one quiet line, the scope on the left and the two icon verbs
  // on the right, instead of 38px boxes and a red square under the form.
  if (!onRunFrom) {
    return (
      <footer className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-t border-line bg-surface px-3 py-1.5">
        {/* The workbench footer — the save receipt and the legend on the
            left, the consequence (what re-runs, where input comes from) on
            the right. */}
        {requiredNote !== undefined && <DraftSaveLine />}
        {legend}
        {/* `basis-64`: below 16rem the line drops to a row of its own instead of
            being squeezed into a column one word wide beside the legend. */}
        <div className={cn('min-w-0 flex-1 basis-64', requiredNote !== undefined && 'flex justify-end text-right')}>{meta}</div>
        {onSettingsHistory && (
          <Button
            variant="icon"
            onClick={onSettingsHistory}
            aria-label="Settings history"
            title="Settings history — this step’s saved settings"
            className="size-8 shrink-0 rounded-btn pointer-coarse:size-11"
            icon={<History className="size-4" aria-hidden />}
          />
        )}
        {onDuplicate && (
          <Button
            variant="icon"
            onClick={onDuplicate}
            disabled={readOnly}
            aria-label="Duplicate step"
            title="Duplicate step"
            className="size-8 shrink-0 rounded-btn pointer-coarse:size-11"
            icon={<Copy className="size-4" aria-hidden />}
          />
        )}
        {onReplace && (
          <Button
            variant="icon"
            onClick={onReplace}
            disabled={readOnly}
            aria-label="Replace step"
            title="Replace step — swap it for another kind, keeping its connections"
            className="size-8 shrink-0 rounded-btn pointer-coarse:size-11"
            icon={<Replace className="size-4" aria-hidden />}
          />
        )}
        {onDelete && (
          <Button
            variant="icon"
            onClick={onDelete}
            disabled={readOnly}
            aria-label="Delete step"
            title="Delete step (⌫)"
            className="size-8 shrink-0 rounded-btn hover:bg-danger-soft hover:text-danger-ink pointer-coarse:size-11"
            icon={<Trash2 className="size-4" aria-hidden />}
          />
        )}
      </footer>
    );
  }

  /* Run from here opens the run panel, which shows the plan,
     so the button no longer previews one or carries a Sends control. */
  const runButton = (
    <Button
      variant="run"
      icon={<Play className="size-3.5 fill-current" aria-hidden />}
      onClick={onRunFrom}
      disabled={runFromDisabled || readOnly}
      // Focus counts as hover here: the dim is an explanation of what the
      // button is about to do, and a keyboard user is owed it too.
      onMouseEnter={() => onScopeHover?.(true)}
      onMouseLeave={() => onScopeHover?.(false)}
      onFocus={() => onScopeHover?.(true)}
      onBlur={() => onScopeHover?.(false)}
      className="h-[38px] flex-1 rounded-md pointer-coarse:h-11"
    >
      {runLabel}
    </Button>
  );

  return (
    <footer className="flex shrink-0 flex-col gap-2 border-t border-line bg-surface px-3 py-2.5">
      {runFromDisabled && (
        <p className="rounded-btn bg-warn-soft px-2.5 py-1.5 text-xs leading-snug text-warn-ink">
          {runFromDisabledReason ?? "This step can't be run from here right now"}
        </p>
      )}

      <div className="flex items-center gap-2">
        {runButton}
        {onSettingsHistory && (
          <Button
            variant="secondary"
            onClick={onSettingsHistory}
            aria-label="Settings history"
            title="Settings history — this step’s saved settings"
            className="size-[38px] shrink-0 rounded-md px-0 pointer-coarse:size-11"
            icon={<History className="size-[18px]" aria-hidden />}
          />
        )}
        {onDuplicate && (
          <Button
            variant="secondary"
            onClick={onDuplicate}
            disabled={readOnly}
            aria-label="Duplicate step"
            title="Duplicate step"
            className="size-[38px] shrink-0 rounded-md px-0 pointer-coarse:size-11"
            icon={<Copy className="size-[18px]" aria-hidden />}
          />
        )}
        {onReplace && (
          <Button
            variant="secondary"
            onClick={onReplace}
            disabled={readOnly}
            aria-label="Replace step"
            title="Replace step — swap it for another kind, keeping its connections"
            className="size-[38px] shrink-0 rounded-md px-0 pointer-coarse:size-11"
            icon={<Replace className="size-[18px]" aria-hidden />}
          />
        )}
        {onDelete && (
          <Button
            variant="danger"
            onClick={onDelete}
            disabled={readOnly}
            aria-label="Delete step"
            title="Delete step (⌫)"
            className="size-[38px] shrink-0 rounded-md px-0 pointer-coarse:size-11"
            icon={<Trash2 className="size-[18px]" aria-hidden />}
          />
        )}
      </div>

      {meta}
    </footer>
  );
}
