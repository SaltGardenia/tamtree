import { describe, expect, it } from 'vitest';

import { spendVolumeDelta, volumeDelta } from './stat-delta';

describe('volumeDelta', () => {
  it('is neutral either way and names the window', () => {
    expect(volumeDelta(12, 27)).toEqual({ label: '\u221215 vs prev. 7d', direction: 'down', neutral: true });
    expect(volumeDelta(30, 27)).toEqual({ label: '+3 vs prev. 7d', direction: 'up', neutral: true });
  });

  it('has no badge when both periods are zero', () => {
    expect(volumeDelta(0, 0)).toBeUndefined();
    expect(spendVolumeDelta(0, 0.001)).toBeUndefined();
  });

  it('says no change, still neutral, when the periods match', () => {
    expect(volumeDelta(5, 5)).toEqual({ label: 'No change vs prev. 7d', direction: 'flat', neutral: true });
  });

  it('formats spend in dollars', () => {
    expect(spendVolumeDelta(3.5, 1.2)?.label).toBe('+$2.30 vs prev. 7d');
  });
});
