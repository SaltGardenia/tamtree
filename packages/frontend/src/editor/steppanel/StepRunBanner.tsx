/**
 * The run banners, at the **top of the panel body**.
 *
 * Why the top of the body and not the header: a run is what interrupts
 * authoring. You are typing in a field when a step fails, and the answer to
 * "what just happened" has to be where your eyes already are — above the
 * fields, inside the same scroll, moving with them. The header already carries
 * the step's *identity* and its status chip; the banner carries the *event*,
 * and it carries the one control that acts on it.
 *
 * Three banners, in the order they matter:
 *
 * - **running** — this step, right now.
 * - **failed** — with a link that scrolls to and focuses the failing field.
 *   That link is the half that closes the loop: an error naming an expression
 *   you then have to go and find is a receipt, not a diagnosis.
 * - **another run in flight on a different step** — the one nobody plans for
 *   and everybody hits. You select a step, press Run, and nothing happens,
 *   because something else is already running. Saying so, and offering to take
 *   over, is the whole feature.
 */

import { AlertTriangle, Loader2, Play } from 'lucide-react';

import { Button, noticeBox, noticeInk } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { formatElapsed } from '../run/run-progress';
import type { NodeRunState } from '../run/run';

export interface StepRunBannerProps {
  /** This step's state in the current/last run. */
  state?: NodeRunState;
  /** The step the run is currently executing, when it is **not** this one.
   *  Null whenever nothing is in flight or this step is the one running. */
  otherRunningStep?: string | null;
  /** Take the run over: stop what is in flight and run from this step. */
  onStopAndRun?: () => void;
  /** Scroll to and focus the field the failure names. Omitted when the error
   *  does not name one — a link that lands nowhere is worse than no link. */
  onOpenFailingField?: () => void;
  /** What that link is called, e.g. `condition`. */
  failingFieldLabel?: string | null;
  /** A Code step: the line of its code the run broke on. Said whenever it is
   *  known — it is true of the run either way. */
  failingLine?: number | null;
  /** Scroll the code editor to `failingLine`. Passed only while the editor's
   *  buffer is still the code that ran: otherwise the line may have moved,
   *  so the number is said, flagged as about the earlier code, and not linked. */
  onRevealFailingLine?: () => void;
  /** `Date.now()` at render, so "started 2 s ago" is testable rather than
   *  reading the clock inside the component. */
  now?: number;
}

/* Shape and scale only — the paint comes from `noticeBox`. This file used to
   spell its own tone classes here too, a sixth answer to an edge that five
   other components were already answering differently.
   (Written without quoting the old class: `page-conformance`'s `banner-edge`
   rule scans source text, and a comment naming the thing it forbids trips it.
   That is the rule working, and worth leaving a note about rather than an
   allowlist entry.) */
const FRAME = 'flex items-start gap-2 rounded-md border px-2.5 py-2 text-xs leading-snug';

export function StepRunBanner({
  state,
  otherRunningStep,
  onStopAndRun,
  onOpenFailingField,
  failingFieldLabel,
  failingLine,
  onRevealFailingLine,
  now = Date.now(),
}: StepRunBannerProps) {
  // Precedence is "what is true right now" before "what was true last time":
  // a step running takes the banner from its own previous failure, and another
  // step running is only worth saying when this one is idle about it.
  if (state?.status === 'running') {
    const since = state.startedAt != null ? formatElapsed(Math.max(0, now - state.startedAt)) : null;
    return (
      <div className={cn(FRAME, noticeBox('info'), noticeInk('info'))} role="status">
        <Loader2 className="mt-px size-3.5 shrink-0 motion-safe:animate-spin" aria-hidden />
        <span className="min-w-0 flex-1 font-[650]">
          Running{since ? ` — started ${since} ago` : '…'}
        </span>
      </div>
    );
  }

  if (state?.status === 'failed') {
    return (
      <div
        className={cn(FRAME, 'flex-col', noticeBox('error'), noticeInk('error'))}
        role="alert"
      >
        <span className="flex items-start gap-2">
          <AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1">
            <span className="font-[650]">
              Failed{state.durationMs != null ? ` after ${formatElapsed(state.durationMs)}` : ''}
            </span>
            {state.error && <span className="mt-0.5 block break-words">{state.error}</span>}
            {failingLine != null && !onRevealFailingLine && (
              <span className="mt-0.5 block">
                On line {failingLine} of the code as it ran — it has changed since.
              </span>
            )}
          </span>
        </span>
        {failingLine != null && onRevealFailingLine && (
          <Button
            variant="secondary"
            className="h-7 self-start px-2 text-xs"
            onClick={onRevealFailingLine}
          >
            Go to line {failingLine}
          </Button>
        )}
        {onOpenFailingField && (
          <Button
            variant="secondary"
            className="h-7 self-start px-2 text-xs"
            onClick={onOpenFailingField}
          >
            Open the failing {failingFieldLabel ? `“${failingFieldLabel}”` : 'expression'}
          </Button>
        )}
      </div>
    );
  }

  if (otherRunningStep) {
    return (
      <div className={cn(FRAME, 'flex-col', noticeBox('warn'), noticeInk('warn'))} role="status">
        <span className="flex items-start gap-2">
          <Loader2 className="mt-px size-3.5 shrink-0 motion-safe:animate-spin" aria-hidden />
          <span className="min-w-0 flex-1">
            Another run is in progress — step{' '}
            <span className="font-[650]">“{otherRunningStep}”</span> is executing.
          </span>
        </span>
        {onStopAndRun && (
          <Button
            variant="secondary"
            icon={<Play className="size-3 fill-current" aria-hidden />}
            className="h-7 self-start px-2 text-xs"
            onClick={onStopAndRun}
          >
            Stop it and run this step instead
          </Button>
        )}
      </div>
    );
  }

  return null;
}
