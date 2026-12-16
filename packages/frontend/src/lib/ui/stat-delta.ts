/**
 * The period-over-period delta a stat tile shows next to its label, for a
 * *volume*: runs, workflows, spend. (.)
 *
 * A volume has no good direction. Fifteen fewer runs this week is not a
 * failure and more spend is not a success, so the badge is neutral ink, and
 * red and green stay with figures whose direction is a verdict (a failure
 * rate). It carries its comparison ("−15 vs prev. 7d"), because a bare "−15"
 * beside a total reads as an error count. When both periods are zero there is
 * nothing to compare, and a "$0.00" badge beside "$0.00" is only noise, so
 * there is no badge.
 */

import type { StatTileProps } from '../../components/ui/stat-tile';

export type StatDelta = NonNullable<StatTileProps['delta']>;

const nf = new Intl.NumberFormat('en-US');

export function volumeDelta(
  current: number,
  prev: number,
  {
    format = (value: number) => nf.format(value),
    epsilon = 0,
    context = 'vs prev. 7d',
  }: { format?: (value: number) => string; epsilon?: number; context?: string } = {},
): StatDelta | undefined {
  if (Math.abs(current) <= epsilon && Math.abs(prev) <= epsilon) return undefined;
  const diff = current - prev;
  if (Math.abs(diff) <= epsilon) return { label: `No change ${context}`, direction: 'flat', neutral: true };
  // U+2212, not a hyphen: a hyphen-minus sits too high and too short beside tabular figures.
  const sign = diff > 0 ? '+' : '−';
  return {
    label: `${sign}${format(Math.abs(diff))} ${context}`,
    direction: diff > 0 ? 'up' : 'down',
    neutral: true,
  };
}

/** `volumeDelta` for a dollar figure: cents-level noise counts as no change. */
export function spendVolumeDelta(current: number, prev: number): StatDelta | undefined {
  return volumeDelta(current, prev, { format: (value) => `$${value.toFixed(2)}`, epsilon: 0.005 });
}
