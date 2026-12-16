/**
 * run-affordance — the editor header's run control, decided by flow type
 * (DoD-2). A pipeline offers "Plan run": the button opens the run
 * plan panel, and the panel's own button is the one that runs the draft, so a
 * label promising a run the click does not start was wrong
 * (it was "Run draft…"). On a run's data it is "Plan re-run". A crew
 * has no test run — the backend 409s (studio.py) because crews execute through
 * conversations — so its control is "Try your crew", which focuses the always-mounted
 * crew chat panel instead of firing a run. The label is plain text: the icon is the
 * page's to render (lucide, like the pipeline's Play), never an emoji in the string.
 *
 * Pure so the branch is unit-testable without the page: the whole point is that
 * a crew editor can never reach `startTestRun` from a visible control.
 */

import type { FlowDefinition } from '../types';

export type RunAffordanceKind = 'test_run' | 'test_chat';

export interface RunAffordance {
  kind: RunAffordanceKind;
  /** Whether the control accepts a click right now. */
  enabled: boolean;
  /** User-facing button label (plain language). */
  label: string;
}

export interface RunAffordanceState {
  /** A test run is in flight (pipeline only). */
  running?: boolean;
  /** The test-run mutation is pending its 202 (pipeline only). */
  pending?: boolean;
  /** The canvas is the draft on a past run's data (`run-data` mode). */
  onRunData?: boolean;
}

/**
 * The header run control for a flow. Crews always resolve to `test_chat`
 * (always enabled — focusing the chat input is never blocked); pipelines
 * resolve to `test_run`, disabled while a run is already pending or in flight.
 */
export function runAffordance(
  flowType: FlowDefinition['flow_type'],
  state: RunAffordanceState = {},
): RunAffordance {
  if (flowType === 'crew') {
    return { kind: 'test_chat', enabled: true, label: 'Try your crew' };
  }
  const busy = Boolean(state.running || state.pending);
  return { kind: 'test_run', enabled: !busy, label: state.onRunData ? 'Plan re-run' : 'Plan run' };
}
