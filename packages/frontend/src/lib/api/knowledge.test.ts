import { describe, expect, it } from 'vitest';

import { lastSyncedLabel, syncFrequencyLabel } from './knowledge';

const NOW = new Date('2026-08-02T12:00:00Z');

describe('lastSyncedLabel', () => {
  it('reads a KB that has never been swept as “Never synced”', () => {
    // `null` is what the column holds until the first tick stamps it, and it is
    // the same state a KB left on “Manually” stays in forever.
    expect(lastSyncedLabel(null, NOW)).toBe('Never synced');
  });

  it('degrades to “Never synced” on an unparseable timestamp', () => {
    // Rather than rendering “Last synced NaNm ago” in the one place a user
    // looks to check the feature is working at all.
    expect(lastSyncedLabel('not a date', NOW)).toBe('Never synced');
  });

  it('coarsens the age to the grain the schedule actually has', () => {
    // The sweep ticks every 30 minutes, so anything finer than minutes would
    // claim a precision the schedule cannot deliver.
    expect(lastSyncedLabel('2026-08-02T11:59:30Z', NOW)).toBe('Last synced just now');
    expect(lastSyncedLabel('2026-08-02T11:15:00Z', NOW)).toBe('Last synced 45m ago');
    expect(lastSyncedLabel('2026-08-02T09:00:00Z', NOW)).toBe('Last synced 3h ago');
    expect(lastSyncedLabel('2026-07-30T12:00:00Z', NOW)).toBe('Last synced 3d ago');
  });

  it('never reports a negative age from a clock skewed ahead', () => {
    expect(lastSyncedLabel('2026-08-02T12:05:00Z', NOW)).toBe('Last synced just now');
  });
});

describe('syncFrequencyLabel', () => {
  it('names each cadence in plain language', () => {
    expect(syncFrequencyLabel('manual')).toBe('Manually');
    expect(syncFrequencyLabel('6h')).toBe('Every 6 hours');
    expect(syncFrequencyLabel('weekly')).toBe('Weekly');
  });

  it('falls back to the raw value for a cadence it does not know', () => {
    // A server that grows a cadence before the client does should render the
    // value, not a blank.
    expect(syncFrequencyLabel('fortnightly')).toBe('fortnightly');
  });
});
