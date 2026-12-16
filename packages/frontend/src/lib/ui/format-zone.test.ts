import { afterEach, describe, expect, it } from 'vitest';

import {
  daysAgo,
  displayTimeZone,
  formatDateTime,
  formatFullMoment,
  formatInZone,
  formatTime,
  formatTimestamp,
  formatWith,
  isValidTimeZone,
  setDisplayPreferences,
  zoneDay,
} from './format';

/** The account's timezone and clock drive every helper (user-profile). */
describe('display timezone', () => {
  afterEach(() => setDisplayPreferences({}));

  it('shows the same moment in the account’s zone, not the device’s', () => {
    const moment = '2026-11-16T12:00:00Z';
    setDisplayPreferences({ timezone: 'Asia/Tokyo', timeFormat: '24h' });
    expect(formatTime(moment)).toBe('21:00');
    setDisplayPreferences({ timezone: 'America/New_York', timeFormat: '24h' });
    expect(formatTime(moment)).toBe('07:00');
  });

  it('honours the 12- or 24-hour clock', () => {
    setDisplayPreferences({ timezone: 'UTC', timeFormat: '12h' });
    expect(formatTime('2026-11-16T18:42:00Z')).toMatch(/6:42\s?PM/);
    setDisplayPreferences({ timezone: 'UTC', timeFormat: '24h' });
    expect(formatTime('2026-11-16T18:42:00Z')).toBe('18:42');
    expect(formatDateTime('2026-11-16T18:42:00Z')).toContain('18:42');
  });

  it('falls back to the device for a missing or unknown zone', () => {
    setDisplayPreferences({ timezone: 'Mars/Olympus' });
    expect(isValidTimeZone(displayTimeZone())).toBe(true);
    expect(isValidTimeZone('Mars/Olympus')).toBe(false);
  });

  it('measures Today and Yesterday on the zone’s calendar', () => {
    // 23:30 UTC on the 15th is already the 16th in Tokyo.
    const event = '2026-11-15T23:30:00Z';
    const now = new Date('2026-11-16T03:00:00Z');
    setDisplayPreferences({ timezone: 'Asia/Tokyo' });
    expect(zoneDay(event)).toEqual({ year: 2026, month: 11, day: 16 });
    expect(formatTimestamp(event, now)).toMatch(/^Today /);
    setDisplayPreferences({ timezone: 'UTC' });
    expect(formatTimestamp(event, now)).toMatch(/^Yesterday /);
  });

  it('counts a daylight-saving day as one day', () => {
    setDisplayPreferences({ timezone: 'America/New_York' });
    // Clocks went back on 1 Nov 2026: that calendar day is 25 hours long.
    expect(daysAgo('2026-11-01T04:30:00Z', '2026-11-02T05:30:00Z')).toBe(1);
    // Clocks go forward on 8 Mar 2026: 23 hours long.
    expect(daysAgo('2026-03-08T05:30:00Z', '2026-03-09T04:30:00Z')).toBe(1);
  });

  it('names the zone in the tooltip form', () => {
    setDisplayPreferences({ timezone: 'UTC', timeFormat: '24h' });
    expect(formatFullMoment('2026-11-16T18:42:00Z')).toMatch(/18:42.*UTC/);
  });

  it('an explicit zone overrides the account’s, for things that have their own', () => {
    setDisplayPreferences({ timezone: 'Asia/Tokyo', timeFormat: '24h' });
    expect(
      formatWith('2026-11-16T12:00:00Z', { hour: '2-digit', minute: '2-digit' }, { timeZone: 'UTC' }),
    ).toBe('12:00');
  });

  it('previews a form’s zone and clock without touching the saved ones', () => {
    setDisplayPreferences({ timezone: 'UTC' });
    const when = new Date('2026-11-16T12:00:00Z');
    expect(formatInZone(when, 'Asia/Colombo', '24h')).toMatch(/17:30/);
    expect(formatInZone(when, 'Mars/Olympus')).toBe('');
    expect(displayTimeZone()).toBe('UTC');
  });
});

describe('a new schedule trigger', () => {
  afterEach(() => setDisplayPreferences({}));

  it('starts in the author’s timezone, not the manifest’s UTC', async () => {
    const { newNodeInstance } = await import('../../editor/convert');
    setDisplayPreferences({ timezone: 'Asia/Colombo' });
    const manifest = {
      name: 'tamtree.schedule_trigger',
      params: [
        { name: 'cron', default: '0 9 * * *' },
        { name: 'timezone', default: 'UTC' },
      ],
    } as unknown as Parameters<typeof newNodeInstance>[0];
    const node = newNodeInstance(manifest, { x: 0, y: 0 }, new Set());
    expect(node.params.timezone).toBe('Asia/Colombo');
    expect(node.params.cron).toBe('0 9 * * *');
  });
});
