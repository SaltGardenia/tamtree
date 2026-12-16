import { describe, expect, it } from 'vitest';

import { deletesInLabel, soonestDeletesAt } from './assets';

const NOW = new Date('2026-10-30T12:00:00Z');
const later = (hours: number) => new Date(NOW.getTime() + hours * 3_600_000).toISOString();

describe('deletesInLabel', () => {
  it('says nothing for a file that stays', () => {
    expect(deletesInLabel(null, NOW)).toBeNull();
    expect(deletesInLabel(undefined, NOW)).toBeNull();
  });

  it('counts hours inside two days, and days after', () => {
    expect(deletesInLabel(later(23.5), NOW)).toBe('Deletes in 23 hours');
    expect(deletesInLabel(later(1), NOW)).toBe('Deletes in 1 hour');
    expect(deletesInLabel(later(0.5), NOW)).toBe('Deletes in under an hour');
    expect(deletesInLabel(later(24 * 30), NOW)).toBe('Deletes in 30 days');
  });

  it('reads a time already passed as soon — the sweep has not reached it', () => {
    expect(deletesInLabel(later(-2), NOW)).toBe('Deletes soon');
  });
});

describe('soonestDeletesAt', () => {
  it('takes the first file to go, ignoring files that stay', () => {
    expect(
      soonestDeletesAt([{ deletes_at: later(48) }, { deletes_at: null }, { deletes_at: later(5) }]),
    ).toBe(later(5));
    expect(soonestDeletesAt([{ deletes_at: null }])).toBeNull();
  });
});
