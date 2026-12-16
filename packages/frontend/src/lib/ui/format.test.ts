import { describe, expect, it } from 'vitest';

import {
  compactAge,
  costSourceNote,
  formatDuration,
  formatRunCost,
  formatTimestamp,
  formatUsd,
  relativeTime,
  runCostNote,
  runDurationMs,
  tableAge,
  weakestCostSource,
} from './format';

const NOW = new Date('2026-07-06T18:00:00');

describe('relativeTime', () => {
  it('walks the ladder from "just now" to a date', () => {
    expect(relativeTime('2026-07-06T17:59:30', NOW.getTime())).toBe('just now');
    expect(relativeTime('2026-07-06T17:45:00', NOW.getTime())).toBe('15 min ago');
    expect(relativeTime('2026-07-06T13:00:00', NOW.getTime())).toBe('5 h ago');
    expect(relativeTime('2026-06-01T18:00:00', NOW.getTime())).toMatch(/2026|6\/1|01/);
  });
});

describe('formatTimestamp', () => {
  it('labels today and yesterday in plain language', () => {
    expect(formatTimestamp('2026-07-06T06:42:00', NOW)).toMatch(/^Today /);
    expect(formatTimestamp('2026-07-05T16:20:00', NOW)).toMatch(/^Yesterday /);
    expect(formatTimestamp('2026-07-01T09:00:00', NOW)).not.toMatch(/Today|Yesterday/);
  });
});

describe('formatDuration', () => {
  it('matches the demo vocabulary at every scale', () => {
    expect(formatDuration(null)).toBe('—');
    expect(formatDuration(400)).toBe('0.4 s');
    expect(formatDuration(1800)).toBe('1.8 s');
    expect(formatDuration(42_000)).toBe('42 s');
    expect(formatDuration(124_000)).toBe('2 m 04 s');
    expect(formatDuration(59_800)).toBe('1 m 00 s'); // rounds up, never "60 s"
  });

  it('rolls into hours and days instead of counting minutes past 60', () => {
    expect(formatDuration(3_599_400)).toBe('59 m 59 s');
    expect(formatDuration(3_599_600)).toBe('1 h 00 m'); // never "60 m 00 s"
    expect(formatDuration(29_265_000)).toBe('8 h 07 m'); // 487 m 45 s
    expect(formatDuration(86_399_600)).toBe('1 d 0 h'); // never "24 h 00 m"
    expect(formatDuration(90_000_000)).toBe('1 d 1 h');
  });
});

describe('runDurationMs', () => {
  it('spans start → finish, or start → now while live', () => {
    expect(runDurationMs({ started_at: null, completed_at: null })).toBeNull();
    expect(
      runDurationMs({ started_at: '2026-07-06T17:59:00', completed_at: '2026-07-06T17:59:42' }),
    ).toBe(42_000);
    expect(
      runDurationMs({ started_at: '2026-07-06T17:59:00', completed_at: null }, NOW.getTime()),
    ).toBe(60_000);
  });
});

describe('formatUsd — the three zeros', () => {
  it('tells a free call apart from one nothing could price', () => {
    // The bug in one assertion: before both of these were `0` in the
    // database and both rendered `free`, which is how 464,710 real tokens came
    // to be reported as costing nothing.
    expect(formatUsd(0, 'free')).toBe('Free');
    expect(formatUsd(null, 'unpriced')).toBe('—');
  });

  it('marks an estimate as one, and never rounds a fraction of a cent to zero', () => {
    // A fraction of a cent keeps four decimals — the earlier rule, unchanged;
    // the source only decides the `~`. (The fix plan illustrated this
    // with `$0.0134`, which is 1.34 *cents* and formats at two decimals like
    // any other above-a-cent figure. The rule it was reaching for is this one.)
    expect(formatUsd(0.00134, 'catalog')).toBe('~$0.0013');
    expect(formatUsd(0.00134, 'billed')).toBe('$0.0013');
    expect(formatUsd(0.00134, 'listed')).toBe('$0.0013');
    expect(formatUsd(0.0134, 'catalog')).toBe('~$0.01');
    // Not `$0.0000`: the money columns hold ten decimals, and a rounded-down
    // zero is the exact claim this formatter exists to stop making.
    expect(formatUsd(0.0000041, 'billed')).toBe('<$0.0001');
    expect(formatUsd(0.0000041, 'catalog')).toBe('<~$0.0001');
    expect(formatUsd(12.5, 'billed')).toBe('$12.50');
  });

  it('keeps its earlier behaviour where no source is known', () => {
    expect(formatUsd(null)).toBe('—');
    expect(formatUsd(undefined)).toBe('—');
    expect(formatUsd(0)).toBe('Free');
    expect(formatUsd(0.42)).toBe('$0.42');
  });

  it('says "—" for an unpriced row even if some cost came with it', () => {
    // Defensive: `unpriced` should always arrive with a null cost, and a
    // partial figure presented as the total is the failure mode being avoided.
    expect(formatUsd(0.5, 'unpriced')).toBe('—');
  });

  it('does not call a rolled-up total free just because a free call is in it', () => {
    // `free` is the weakest source in {billed, free}, and the total is real
    // money. Keying the word on the amount rather than the source is what
    // keeps the two facts from contradicting each other.
    expect(formatUsd(0.42, 'free')).toBe('$0.42');
  });
});

describe('weakestCostSource', () => {
  it('reports the least trustworthy rung present, not the ladder order', () => {
    expect(weakestCostSource(['billed', 'catalog'])).toBe('catalog');
    expect(weakestCostSource(['billed', 'listed', 'unpriced'])).toBe('unpriced');
    // `free` is an exact zero, so it sits beside `billed` and never drags a
    // mixed total down to a caveat it does not deserve.
    expect(weakestCostSource(['billed', 'free'])).toBe('free');
    expect(weakestCostSource(['listed', 'free'])).toBe('listed');
  });

  it('is null when nobody said — an unknown total is not an exact one', () => {
    expect(weakestCostSource([])).toBeNull();
    expect(weakestCostSource([null, null])).toBeNull();
    expect(weakestCostSource([null, 'catalog'])).toBe('catalog');
  });
});

describe('costSourceNote', () => {
  it('explains only the sources a reader needs explained', () => {
    expect(costSourceNote('catalog')).toMatch(/public price list/);
    expect(costSourceNote('unpriced')).toMatch(/not counted/);
    expect(costSourceNote(null)).toBeUndefined();
  });
});

describe('formatRunCost', () => {
  const basis = (over: Partial<Parameters<typeof formatRunCost>[1]> = {}) => ({
    meteredSteps: 1,
    pinnedSteps: 0,
    unpricedSteps: 0,
    ...over,
  });

  it('never says free for a run where nothing metered ran, pinned or not', () => {
    // Run 01a0d34d replayed eight pinned steps and read `free`.
    expect(formatRunCost(0, basis({ meteredSteps: 0, pinnedSteps: 8 }))).toBe('No spend');
    expect(formatRunCost(0, basis({ meteredSteps: 0 }))).toBe('No spend');
  });

  it('says free only for a metered run a provider charged nothing for', () => {
    expect(formatRunCost(0, basis(), 'free')).toBe('Free');
  });

  it('marks a total with unpriced calls beside it as a floor, and a bare one as unknown', () => {
    expect(formatRunCost(2.88, basis({ meteredSteps: 8, unpricedSteps: 1 }))).toBe('$2.88+');
    expect(formatRunCost(0, basis({ unpricedSteps: 1 }))).toBe('—');
  });

  it('explains pinned and unpriced steps in one line', () => {
    expect(runCostNote(basis({ meteredSteps: 0, pinnedSteps: 8 }))).toBe(
      '8 steps replayed pinned data and did not re-run',
    );
    expect(runCostNote(basis())).toBeUndefined();
  });

  it('never says nothing reported usage over a run that spent tokens', () => {
    // Crew usage rows before c5c7ed11 had no cost_source, so no metered step.
    expect(runCostNote(basis({ meteredSteps: 0, tokens: 1200 }))).toBe(
      'This run used tokens, but what they cost was not recorded',
    );
    expect(runCostNote(basis({ meteredSteps: 0, tokens: 0 }))).toBe('Nothing in this run reports usage');
    expect(runCostNote(basis({ meteredSteps: 0 }))).toBe('Nothing in this run reports usage');
  });
});

describe('compactAge', () => {
  const now = Date.parse('2026-11-09T12:00:00Z');
  const ago = (minutes: number) => new Date(now - minutes * 60_000).toISOString();

  it('says a list row’s age in as few characters as it can be read', () => {
    expect(compactAge(ago(0.5), now)).toBe('now');
    expect(compactAge(ago(5), now)).toBe('5m');
    expect(compactAge(ago(3 * 60), now)).toBe('3h');
    expect(compactAge(ago(24 * 60), now)).toBe('1d');
    expect(compactAge(ago(5 * 24 * 60), now)).toBe('5d');
    expect(compactAge(ago(15 * 24 * 60), now)).toBe('2w');
  });
});

describe('tableAge — a table date cell', () => {
  it('is relative within a day, then a short date with no numeric month', () => {
    expect(tableAge('2026-07-06T17:45:00', NOW.getTime())).toBe('15 min ago');
    const older = tableAge('2026-06-01T18:00:00', NOW.getTime());
    expect(older).toMatch(/Jun/);
    expect(older).not.toMatch(/2026|\//);
  });

  it('names the year only when it is not this one', () => {
    expect(tableAge('2025-12-24T09:00:00', NOW.getTime())).toMatch(/Dec.*2025|2025.*Dec/);
  });
});
