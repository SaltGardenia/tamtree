/**
 * The canvas run progress bar: how far a live run has got.
 */

import { cn } from '../../lib/ui/utils';

/**
 * A hairline across the top of the canvas while a run is in flight.
 *
 * It advances by **completed steps**, never by elapsed time — a run's total
 * duration is unknowable, so a time-based bar is a number the UI invented (see
 * `run-progress.ts`). On failure it stops exactly where the run stopped and
 * turns critical: the position is itself the information, so animating it to
 * full or resetting it to zero would destroy the one thing it has to say.
 *
 * Deliberately a bare 2px line and nothing else. The step count and elapsed
 * time live in the header chip, which is where a number belongs; a second
 * numeric readout on the canvas would compete with the tiles.
 *
 * **: the model is the run's, not the stream's.** This read `runSummary` off
 * the SSE stream, which exists only for a run *this browser session started* —
 * the same hole found under the step panel. So a run opened with `?run=` and
 * still going drew every tile in its true state under a canvas with no progress
 * on it at all. It takes the numbers now, and `FlowCanvas` derives them from
 * whichever source is authoritative: the stream while it is open (it is ahead of
 * any fetch), the fetched tree otherwise. The 2px hairline presentation is
 * unchanged and deliberate — only the model is shared.
 */

export interface CanvasRunProgress {
  /** 0–1, clamped by whoever computed it. */
  fraction: number;
  completed: number;
  total: number;
  /** `4 of 6 steps`, for `aria-valuetext`. */
  label: string;
  failed: boolean;
  /** The run's own state, for the two non-failure paints. */
  status: string;
}

export function RunProgressBar({ progress }: { progress: CanvasRunProgress | null }) {
  // Elapsed is not shown here, so this only needs to re-render when the run
  // does — no timer.
  if (!progress) return null;
  const done = progress.status === 'succeeded';
  const stopped = progress.status === 'cancelled';
  return (
    <div
      role="progressbar"
      aria-label="Run progress"
      aria-valuemin={0}
      aria-valuemax={progress.total}
      aria-valuenow={progress.completed}
      aria-valuetext={progress.label}
      className="pointer-events-none absolute inset-x-0 top-0 z-20 h-[2px] bg-line-2"
    >
      <div
        className={cn(
          'h-full transition-[width] duration-moderate ease-standard',
          progress.failed ? 'bg-danger' : done ? 'bg-good' : stopped ? 'bg-ink-3' : 'bg-brand',
        )}
        style={{ width: `${progress.fraction * 100}%` }}
      />
    </div>
  );
}
