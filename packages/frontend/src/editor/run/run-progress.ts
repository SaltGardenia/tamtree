/**
 * What a run's progress can honestly be said to be.
 *
 * The one rule here is negative: **there is no percentage of time.** A run's
 * total duration is unknowable — a step can call a model, wait on a human, or
 * poll for an hour — so any "63%" derived from elapsed time is a number the UI
 * made up. The mock could do it because its runs were scripted with known
 * durations; real ones aren't.
 *
 * What *is* knowable, and so what this reports:
 *
 * - **elapsed** — the client's own clock since the run started. A fact.
 * - **completed of total** — steps that reached a terminal state, over the
 *   steps in the flow. Also a fact, and the number people actually want.
 * - **fraction** — completed/total, for the hairline bar. It is a fraction *of
 *   steps*, never of time, and the bar stops where the run stopped.
 *
 * Every consumer (the toolbar chip, the canvas bar) reads this, so they can
 * never disagree about how far along a run is.
 */

import { formatCostUsd } from './last-run';
import type { RunProgress } from './run';

export interface RunSummary {
  status: RunProgress['status'];
  /** Steps that reached a terminal state (succeeded or failed). */
  completed: number;
  /** Steps in the flow. Zero when the caller doesn't know yet. */
  total: number;
  /** Completed / total, clamped to 0–1. The hairline bar's width. */
  fraction: number;
  /** Milliseconds since the run started, by the client's clock. */
  elapsedMs: number;
  /** True once a step has failed — the bar stops here and turns critical. */
  failed: boolean;
  /** The step the run failed at, when one reported a failure. `null` when
   *  nothing did — a run can fail before any step does (a trigger error, a
   *  worker that died), and naming a step then would be inventing one. */
  failedStep: string | null;
  /** Plain-language elapsed, e.g. `4s`, `1m 12s`. */
  elapsed: string;
  /** Short status for the toolbar trigger: `Failed at "even"`, `Run finished`. */
  headline: string;
  /** Facts that belong in the dropdown, not the rail: elapsed, steps, cost. */
  detail: string;
  /** The whole chip in one string, e.g. `12s · 3 of 5 steps`, or
   *  `Ran in 12s · 5 steps · $0.012` once the run has stopped and spent
   *  something — never mid-run, and never when it spent nothing.
   *
   *  Stays `Run failed · 5s` where `headline` now names the step: this is the
   *  canvas hairline's `aria-valuetext`, a sentence about the *run's* progress,
   *  and a screen reader reading "Failed at even, 40%" off a progress bar is
   *  being told about a step it is not measuring. */
  label: string;
}

/** `4s`, `59s`, `1m 12s`, `2h 5m`. Never a bare number of milliseconds — the
 *  chip is read at a glance and a unit is what makes that possible. */
export function formatElapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  // A run that finished in 400ms reading "Ran in 0s" says it took no time at
  // all, which is both wrong and slightly unnerving. Sub-second gets its own
  // phrasing; rounding up to 1s would be a small lie told constantly.
  if (ms > 0 && seconds === 0) return '<1s';
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

/** How much of a step's name the headline will carry. Twenty-four characters
 *  is longer than every step id in the sample flows and short enough that the
 *  chip cannot grow past the space the toolbar has for it. */
const STEP_NAME_MAX = 24;

function clipStepName(name: string): string {
  // An ellipsis character, not three dots: three dots inside quotes read as
  // part of the name.
  return name.length > STEP_NAME_MAX ? `${name.slice(0, STEP_NAME_MAX - 1)}…` : name;
}

/**
 * Fold a live `RunProgress` into what the UI is allowed to claim.
 *
 * `total` is the number of steps in the flow, which `RunProgress` cannot know
 * — it only holds the steps that have reported. Pass the canvas's node count.
 */
export function runSummary(
  progress: RunProgress,
  total: number,
  startedAt: number,
  now: number = Date.now(),
): RunSummary {
  // A finished run's elapsed time is fixed. `endedAt` is stamped when the
  // terminal event arrives, so the readout stops the moment the run does
  // rather than drifting on every unrelated re-render.
  const at = progress.endedAt ?? now;
  const states = Object.values(progress.nodes);
  const completed = states.filter(
    (state) => state.status === 'succeeded' || state.status === 'failed',
  ).length;
  const failed = states.some((state) => state.status === 'failed') || progress.status === 'failed';
  // A run that reports more steps than the flow has (a loop's inner steps, a
  // stale count) must not drive the bar past full or below empty.
  const fraction = total > 0 ? Math.min(1, Math.max(0, completed / total)) : 0;
  const elapsedMs = Math.max(0, at - startedAt);
  const elapsed = formatElapsed(elapsedMs);

  const steps = total > 0 ? `${Math.min(completed, total)} of ${total} steps` : `${completed} steps`;
  /* Which step it was. The first node the run recorded as failed — first,
     not last, because `nodes` is in the order the stream reported them and the
     failure that stopped the run is the one that came first; anything after it
     failed *because* of it. */
  const failedStep =
    Object.entries(progress.nodes).find(([, state]) => state.status === 'failed')?.[0] ?? null;
  /* A run parked on an approval gate has stopped and is waiting for a person.
     It is not terminal — it will run again the moment someone answers — so it
     is neither "Running" nor an outcome, and it needs to say which step it is
     parked at: on a five-step flow the next question after "it's waiting" is
     the same "where" a failure prompts. */
  const parked = progress.status === 'awaiting_human';
  const parkedStep = progress.awaitingHuman?.nodeId ?? null;
  const headline =
    progress.status === 'failed'
      ? /* "Failed at" and the step, not a bare "Run failed": on a five-step
           flow the next question after "it failed" is always "where", and the
           run's own state already knows. The name is clipped because this sits
           on the toolbar rail beside Save and Publish, and a step called
           `fetch_customer_invoices_for_reconciliation` must not be able to
           push them off it — the untruncated name is one row down in the
           drawer's tree. */
        failedStep
        ? `Failed at "${clipStepName(failedStep)}"`
        : 'Run failed'
      : parked
        ? parkedStep
          ? `Waiting for you at "${clipStepName(parkedStep)}"`
          : 'Waiting for you'
      : progress.status === 'cancelled'
        ? 'Run stopped'
        : progress.status === 'succeeded'
          /* Not "Run succeeded". This is the same toolbar slot that shows
             `RUN_STATUS_WORD` — now *Done* — whenever there is no live stream to
             read, so a reader who reloaded the page saw one word and a reader
             who did not saw another, for one run in one state. A verb rather
             than the badge word for the same reason `detailSentence` takes one:
             "Run done" is not a sentence. */
          ? 'Run finished'
          : 'Running';
  const label =
    progress.status === 'failed'
      ? `Run failed · ${elapsed}`
      /* No elapsed. The clock only ticks while the status is `running`, so on a
         parked run it would freeze at the moment of parking and then jump on
         the next unrelated re-render — a number that is wrong in both
         directions. What is true is how far the run got. */
      : parked
        ? `Waiting for you · ${steps}`
      : progress.status === 'cancelled'
        ? `Run stopped · ${elapsed}`
        : progress.status === 'succeeded'
          ? `Ran in ${elapsed} · ${steps}`
          : `${elapsed} · ${steps}`;
  // Cost only once the run has actually stopped, and only when it spent
  // something — a mid-run number would imply a precision the event stream
  // (cost arrives via `usage`, not per-step) doesn't guarantee.
  const cost =
    progress.status !== 'running' && !parked ? formatCostUsd(progress.usage?.costUsd ?? 0) : null;
  const detail = [elapsed, steps, cost].filter(Boolean).join(' · ');

  return {
    status: progress.status,
    completed,
    total,
    fraction,
    elapsedMs,
    failed,
    failedStep,
    elapsed,
    headline,
    detail,
    label: cost ? `${label} · ${cost}` : label,
  };
}
