import { describe, expect, it } from 'vitest';

import { runAffordance } from './run-affordance';

describe('runAffordance', () => {
  it('gives a pipeline a Plan run control — it opens the plan, the panel runs', () => {
    const affordance = runAffordance('pipeline');
    expect(affordance.kind).toBe('test_run');
    expect(affordance.label).toBe('Plan run');
    expect(affordance.enabled).toBe(true);
  });

  it('says Plan re-run on a past run’s data', () => {
    expect(runAffordance('pipeline', { onRunData: true }).label).toBe('Plan re-run');
  });

  it('gives a crew a Try your crew control instead — never a test run', () => {
    const affordance = runAffordance('crew');
    expect(affordance.kind).toBe('test_chat');
    expect(affordance.label).toContain('Try your crew');
    expect(affordance.enabled).toBe(true);
  });

  it('disables a pipeline Run while a run is pending or in flight', () => {
    expect(runAffordance('pipeline', { pending: true }).enabled).toBe(false);
    expect(runAffordance('pipeline', { running: true }).enabled).toBe(false);
  });

  it('keeps a crew Try your crew enabled regardless of run state', () => {
    // The state only describes a pipeline test run; a crew never fires one, so
    // focusing its chat input is always available.
    expect(runAffordance('crew', { running: true, pending: true }).enabled).toBe(true);
  });
});
