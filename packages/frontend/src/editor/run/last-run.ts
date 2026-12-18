/**
 * Per-step last-run telemetry: "ran 2m ago · 180ms · $0.002" — the one
 * fact none of n8n/Zapier/Make put next to the step that produced it. Pure
 * and history-only: this reads a *finished* run's steps, never the live one
 * (`run.ts`'s `NodeRunState` owns that — see `TamtreeNode`'s precedence rule).
 */

import type { StepOut } from '../../lib/api/flows';

export type LastRunTone = 'normal' | 'danger';

export interface LastRunTelemetry {
  label: string;
  tone: LastRunTone;
}

/** `just now` <60s, else `Nm ago` / `Nh ago` / `Nd ago`. Floors rather than
 *  rounds — "1m ago" should mean at least a minute really passed. Clock skew
 *  (a `finished_at` in the future) reads as `just now` rather than negative. */
export function formatRelativeTime(finishedAt: string, now: number): string {
  const ms = Math.max(0, now - new Date(finishedAt).getTime());
  const seconds = Math.floor(ms / 1000);
  if (seconds < 60) return 'just now';
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

/**
 * `N ms` under a second, else `N.N s` — finer-grained than `formatElapsed`
 * (whole seconds) because most steps live in the 100ms–2s range, where a
 * floored "1 s" would flatten every step in that band to the same label.
 *
 * **The space is**, and it is not a preference: the design writes
 * `277 ms` and `4.2 s` (`tamtreerundetail.html:1112` and every `.sr-num`), and
 * `lib/ui/format.ts`'s `formatDuration` — the *other* duration in this product —
 * has always spaced its unit. This one was the outlier, so a run's tree row
 * said `60ms` two inches from a fold saying `4.2 s`.
 */
export function formatStepDuration(ms: number): string {
  const clamped = Math.max(0, ms);
  if (clamped < 1000) return `${Math.round(clamped)} ms`;
  return `${(clamped / 1000).toFixed(1)} s`;
}

/** `$0.001`-style 3 decimals; below half a tenth-of-a-cent reads `<$0.001`
 *  rather than `$0.000`, which would claim the step was free when it wasn't.
 *  A step that spent nothing gets no cost segment at all — `null`.
 *
 *  `null` in, `not priced` out. A step whose model has no price spent real
 *  money, and dropping its segment the way a free step's is dropped is the
 *  same "it cost nothing" claim the three-decimal rule above exists to avoid. */
export function formatCostUsd(costUsd: number | null): string | null {
  if (costUsd == null) return 'not priced';
  if (!(costUsd > 0)) return null;
  if (costUsd < 0.001) return '<$0.001';
  return `$${costUsd.toFixed(3)}`;
}

/**
 * The pill for one node, given the finished run's steps. `null` for a node
 * the run never reached — added since, or on a branch it didn't take — so the
 * tile renders nothing rather than an invented "never ran".
 */
export function lastRunTelemetry(
  steps: StepOut[],
  nodeId: string,
  now: number,
): LastRunTelemetry | null {
  const step = steps.find((candidate) => candidate.node_id === nodeId);
  if (!step || !step.finished_at) return null;

  const failed = step.status === 'failed';
  const segments = [`${failed ? 'failed' : 'ran'} ${formatRelativeTime(step.finished_at, now)}`];
  if (step.duration_ms != null) segments.push(formatStepDuration(step.duration_ms));
  const cost = formatCostUsd(step.cost_usd);
  if (cost) segments.push(cost);

  return { label: segments.join(' · '), tone: failed ? 'danger' : 'normal' };
}
