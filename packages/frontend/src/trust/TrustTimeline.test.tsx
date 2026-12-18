import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { GuardrailBucketOut } from '../lib/api/guardrails';
import { TrustTimeline, niceStep } from './TrustTimeline';

const POINTS: GuardrailBucketOut[] = [
  { start: '2026-07-19T00:00:00Z', stepped_in: 0, redacted: 0, blocked: 0, to_human: 0, errored: 0 },
  { start: '2026-07-20T00:00:00Z', stepped_in: 3, redacted: 2, blocked: 1, to_human: 0, errored: 0 },
  { start: '2026-07-21T00:00:00Z', stepped_in: 2, redacted: 1, blocked: 0, to_human: 1, errored: 0 },
  { start: '2026-07-22T00:00:00Z', stepped_in: 1, redacted: 1, blocked: 0, to_human: 0, errored: 1 },
];

describe('niceStep', () => {
  it('is strictly increasing (0 < step < 2·step) for every rawMax the plan names', () => {
    for (const rawMax of [0, 1, 2, 3, 4, 7, 12, 50]) {
      const step = niceStep(rawMax);
      expect(step).toBeGreaterThan(0);
      expect(step * 2).toBeGreaterThan(step);
      expect(step * 2).toBeGreaterThanOrEqual(rawMax);
    }
  });

  it('picks a 1/2/5 × 10ⁿ step, matching the mockup\'s own worked example (max ~10 → step 5)', () => {
    expect(niceStep(7)).toBe(5);
    expect(niceStep(50)).toBe(50);
  });
});

describe('TrustTimeline', () => {
  it('shows the flat-zero empty state honestly rather than a blank box', () => {
    const zeroed = POINTS.map((p) => ({
      ...p,
      stepped_in: 0,
      redacted: 0,
      blocked: 0,
      to_human: 0,
      errored: 0,
    }));
    render(<TrustTimeline points={zeroed} bucket="day" />);

    expect(screen.getByText('No checks stepped in during this window.')).toBeTruthy();
    expect(screen.getByRole('img')).toBeTruthy();
  });

  it('makes every day a click target, not just notable ones, reachable by keyboard', () => {
    const onSelectBucket = vi.fn();
    render(<TrustTimeline points={POINTS} bucket="day" onSelectBucket={onSelectBucket} />);

    // The whole column is the hit target now, including the all-allow
    // (zero) day — one per bucket, not one per notable spot.
    const bars = screen.getAllByRole('button');
    expect(bars).toHaveLength(POINTS.length);

    fireEvent.keyDown(bars[1], { key: 'Enter' });
    expect(onSelectBucket).toHaveBeenCalledWith(POINTS[1]);
  });

  it('names the outcome breakdown in each bar\'s accessible label', () => {
    render(<TrustTimeline points={POINTS} bucket="day" />);

    expect(screen.getByRole('button', { name: /blocked or pulled back/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /sent to a human/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /couldn.t run/ })).toBeTruthy();
  });

  it('carries the a11y table with one row per bucket', () => {
    render(<TrustTimeline points={POINTS} bucket="day" />);

    const table = screen.getByText('Messages a check stepped in, per period').closest('table');
    expect(table).toBeTruthy();
    expect(table?.querySelectorAll('tbody tr')).toHaveLength(POINTS.length);
  });
});
