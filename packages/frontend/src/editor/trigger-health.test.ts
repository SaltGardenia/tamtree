import { describe, expect, it } from 'vitest';

import type { TriggerHealth } from '../lib/api/flows';
import { healthBadge, relativeTime } from './trigger-health';

const NOW = new Date('2026-07-17T12:00:00Z');

function health(overrides: Partial<TriggerHealth> = {}): TriggerHealth {
  return {
    trigger_id: 't1',
    kind: 'polling',
    node_id: 'poll',
    enabled: true,
    last_fire_at: '2026-07-17T11:58:00Z',
    last_status: 'ok',
    last_error: null,
    fired_count: 2,
    filtered_count: 0,
    next_fire_at: null,
    last_sample: null,
    ...overrides,
  };
}

describe('healthBadge', () => {
  it('reports a working trigger with when it last checked', () => {
    const badge = healthBadge(health(), NOW);
    expect(badge.tone).toBe('good');
    expect(badge.label).toBe('Working');
    expect(badge.tooltip).toContain('2 minutes ago');
  });

  it('reports an error with the sanitized server message', () => {
    const badge = healthBadge(
      health({ last_status: 'error', last_error: 'the endpoint could not be reached' }),
      NOW,
    );
    expect(badge.tone).toBe('danger');
    expect(badge.label).toBe('Not working');
    expect(badge.tooltip).toContain('the endpoint could not be reached');
  });

  it('warns rather than alarms on skipped and filtered', () => {
    expect(healthBadge(health({ last_status: 'skipped' }), NOW).tone).toBe('warn');
    expect(healthBadge(health({ last_status: 'filtered' }), NOW).tone).toBe('warn');
  });

  it('explains a skip in terms of the limit that caused it, in plain language', () => {
    const badge = healthBadge(health({ last_status: 'skipped' }), NOW);
    expect(badge.tooltip).toContain('run limit');
    expect(badge.tooltip).toContain('budget');
  });

  it('reads a refused crew fire as "Not run", warning tone, plain language', () => {
    const badge = healthBadge(
      health({
        last_status: 'refused',
        last_error:
          'this flow is an AI crew — crews run through conversations, not triggers, so nothing ran',
      }),
      NOW,
    );
    expect(badge.tone).toBe('warn');
    expect(badge.label).toBe('Not run');
    expect(badge.tooltip).toContain('AI crew');
    expect(badge.tooltip).toContain('conversations');
  });

  it('reads a disabled trigger as off, whatever it last did', () => {
    const badge = healthBadge(health({ enabled: false, last_status: 'error' }), NOW);
    expect(badge.tone).toBe('idle');
    expect(badge.label).toBe('Turned off');
  });

  it('distinguishes never-fired from any fired state', () => {
    const badge = healthBadge(health({ last_status: null, last_fire_at: null }), NOW);
    expect(badge.tone).toBe('idle');
    expect(badge.label).toBe('Never fired');
  });

  it('falls back to the raw status for one it does not know', () => {
    const badge = healthBadge(health({ last_status: 'quarantined' }), NOW);
    expect(badge.label).toBe('quarantined');
    expect(badge.tone).toBe('idle');
  });
});

describe('relativeTime', () => {
  it.each([
    ['2026-07-17T11:59:40Z', 'just now'],
    ['2026-07-17T11:59:00Z', '1 minute ago'],
    ['2026-07-17T11:30:00Z', '30 minutes ago'],
    ['2026-07-17T09:00:00Z', '3 hours ago'],
    ['2026-07-15T12:00:00Z', '2 days ago'],
  ])('renders %s as %s', (iso, expected) => {
    expect(relativeTime(iso, NOW)).toBe(expected);
  });

  it('does not pretend to know an unparseable timestamp', () => {
    expect(relativeTime('not a date', NOW)).toBe('at an unknown time');
  });
});
