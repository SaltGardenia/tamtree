import { describe, expect, it } from 'vitest';

import type { StepTestResult } from '../lib/api/flows';
import { buildProgress, buildState } from './build-progress';
import type { Attempt } from './steppanel/attempts';

const attempt = (status: StepTestResult['status'], dryRun = false): Attempt => ({
  id: 1,
  at: 0,
  mode: dryRun ? 'dry_run' : 'live',
  config: {},
  source: 'pins',
  result: { status, dry_run: dryRun } as StepTestResult,
});

describe('build progress (8.4)', () => {
  it('reads the newest attempt, else the run on screen, else untested', () => {
    expect(buildState({ id: 'a', attempts: [attempt('succeeded')], changed: false, sideEffecting: false })).toBe('tested');
    expect(buildState({ id: 'a', attempts: [], runStatus: 'failed', changed: false, sideEffecting: false })).toBe('failed');
    expect(buildState({ id: 'a', attempts: [], changed: true, sideEffecting: false })).toBe('stale');
    expect(buildState({ id: 'a', attempts: [], changed: false, sideEffecting: false })).toBe('untested');
  });

  it('counts, lists what is left, and flags side effects only ever dry-run', () => {
    const progress = buildProgress([
      { id: 'draft', attempts: [attempt('succeeded')], changed: false, sideEffecting: false },
      { id: 'send', attempts: [attempt('succeeded', true)], changed: false, sideEffecting: true },
      { id: 'log', attempts: [], changed: false, sideEffecting: false },
    ]);
    expect([progress.tested, progress.total]).toEqual([2, 3]);
    expect(progress.untested).toEqual(['log']);
    expect(progress.onlyDryRun).toEqual(['send']);
  });
});
