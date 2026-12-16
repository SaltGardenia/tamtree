import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { McpServerRollupItem } from './mcp-rollup';
import {
  authTypeLabel,
  serverAttentionItem,
  serverAttentionTone,
  serverCountChips,
  serverIsStale,
  serverNeverSynced,
  serverStatusLabel,
} from './mcp-server-card';
import type { McpServer } from '../api/tools';

function makeServer(overrides: Partial<McpServer> = {}): McpServer {
  return {
    id: 's1',
    name: 'CRM tools',
    url: 'https://mcp.example.com/mcp',
    status: 'healthy',
    description: '',
    last_sync_at: '2026-08-01T00:00:00Z',
    last_error: null,
    tool_count: 3,
    auth_type: 'none',
    credential_id: null,
    auth_status: 'public',
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    ...overrides,
  };
}

function makeItem(overrides: Partial<McpServerRollupItem> = {}): McpServerRollupItem {
  return {
    server_id: 's1',
    tool_count: 3,
    needs_review_count: 0,
    side_effecting_count: 0,
    agents_using: 0,
    calls: 0,
    calls_by_day: [],
    last_call_at: null,
    ...overrides,
  };
}

const NOW = new Date('2026-08-01T00:00:00Z').getTime();

/* `serverAttentionItem` reads the clock; pin it to the fixtures' own day so a
   server synced on 2026-08-01 is not "not synced in 30 days" a month later. */
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('serverCountChips', () => {
  it('is empty for a server with no tools synced', () => {
    expect(serverCountChips(makeServer({ tool_count: 0 }), undefined)).toEqual([]);
  });

  it('shows the tool count from the server record, singular vs plural', () => {
    expect(serverCountChips(makeServer({ tool_count: 1 }), undefined)).toEqual([
      { count: 1, label: 'tool' },
    ]);
    expect(serverCountChips(makeServer({ tool_count: 5 }), undefined)).toEqual([
      { count: 5, label: 'tools' },
    ]);
  });

  it('adds a warning-toned needs-review chip only when the rollup reports one', () => {
    const server = makeServer({ tool_count: 5 });
    expect(serverCountChips(server, makeItem({ needs_review_count: 0 }))).toEqual([
      { count: 5, label: 'tools' },
    ]);
    expect(serverCountChips(server, makeItem({ needs_review_count: 1 }))).toEqual([
      { count: 5, label: 'tools' },
      { count: 1, label: 'needs review', tone: 'warn' },
    ]);
    expect(serverCountChips(server, makeItem({ needs_review_count: 2 }))).toEqual([
      { count: 5, label: 'tools' },
      { count: 2, label: 'need review', tone: 'warn' },
    ]);
  });

  it('reads the tool count even before the rollup has loaded', () => {
    expect(serverCountChips(makeServer({ tool_count: 5 }), undefined)).toEqual([
      { count: 5, label: 'tools' },
    ]);
  });

  it('never renders a gated-tool ("asks a person") chip — that count is detail-page-only', () => {
    const chips = serverCountChips(makeServer(), makeItem({ side_effecting_count: 5 }));
    expect(chips.some((c) => c.label.includes('ask'))).toBe(false);
  });
});

describe('serverNeverSynced / serverIsStale', () => {
  it('never synced when last_sync_at is null', () => {
    expect(serverNeverSynced(makeServer({ last_sync_at: null }))).toBe(true);
  });

  it('never synced when tool_count is zero, even with a sync timestamp', () => {
    expect(serverNeverSynced(makeServer({ tool_count: 0 }))).toBe(true);
  });

  it('reads tool_count from the server record — no rollup fetch required', () => {
    // This is the fix for a real bug: computing it from the (separately
    // fetched) rollup instead flashed a false "never synced" reading for
    // every server during the gap before the rollup landed.
    expect(serverNeverSynced(makeServer({ tool_count: 3 }))).toBe(false);
  });

  it('not stale within 30 days', () => {
    const server = makeServer({ last_sync_at: '2026-07-15T00:00:00Z' });
    expect(serverIsStale(server, NOW)).toBe(false);
  });

  it('stale past 30 days', () => {
    const server = makeServer({ last_sync_at: '2026-06-01T00:00:00Z' });
    expect(serverIsStale(server, NOW)).toBe(true);
  });

  it('never stale when never synced', () => {
    expect(serverIsStale(makeServer({ last_sync_at: null }), NOW)).toBe(false);
  });
});

describe('serverAttentionTone', () => {
  it('critical on an errored server', () => {
    expect(serverAttentionTone(makeServer({ status: 'error' }))).toBe('danger');
  });

  it('warning on pending review', () => {
    expect(serverAttentionTone(makeServer({ status: 'pending_review' }))).toBe('warn');
  });

  it('warning on never synced', () => {
    expect(serverAttentionTone(makeServer({ last_sync_at: null }))).toBe('warn');
  });

  it('neutral on a healthy, synced server', () => {
    expect(serverAttentionTone(makeServer())).toBe('neutral');
  });
});

describe('serverStatusLabel / authTypeLabel', () => {
  it('reads the known status words', () => {
    expect(serverStatusLabel('healthy')).toBe('Healthy');
    expect(serverStatusLabel('error')).toBe('Error');
    expect(serverStatusLabel('pending_review')).toBe('Review changes');
  });

  it('falls back to the raw value for an unknown status', () => {
    expect(serverStatusLabel('mystery')).toBe('mystery');
  });

  it('reads the known auth types', () => {
    expect(authTypeLabel('none')).toBe('No auth');
    expect(authTypeLabel('api_key')).toBe('API key');
    expect(authTypeLabel('bearer')).toBe('Bearer');
    expect(authTypeLabel('oauth2')).toBe('OAuth');
  });
});

describe('serverAttentionItem', () => {
  it('is null for a healthy, synced, fully-approved server', () => {
    expect(serverAttentionItem(makeServer(), makeItem())).toBeNull();
  });

  it('review outranks every other predicate', () => {
    const server = makeServer({ status: 'error', last_sync_at: null });
    const item = makeItem({ needs_review_count: 2 });
    expect(serverAttentionItem(server, item)).toEqual({
      kind: 'review',
      tone: 'warn',
      meta: '2 tools have changed',
    });
  });

  it('singular review copy at count 1', () => {
    const result = serverAttentionItem(makeServer(), makeItem({ needs_review_count: 1 }));
    expect(result?.meta).toBe('1 tool has changed');
  });

  it('error outranks never-synced and stale', () => {
    const server = makeServer({ status: 'error', last_error: 'Connection refused', last_sync_at: null });
    expect(serverAttentionItem(server, makeItem())).toEqual({
      kind: 'error',
      tone: 'danger',
      meta: 'Connection refused',
    });
  });

  it('falls back to a generic message when an errored server has no last_error', () => {
    const server = makeServer({ status: 'error', last_error: null });
    expect(serverAttentionItem(server, makeItem())?.meta).toBe('Sync failed');
  });

  it('never-synced outranks stale', () => {
    const server = makeServer({ last_sync_at: null });
    expect(serverAttentionItem(server, makeItem())).toEqual({
      kind: 'never_synced',
      tone: 'warn',
      meta: 'Never synced',
    });
  });

  it('flags a server not synced in 30 days as neutral-toned stale', () => {
    const fortyDaysAgo = new Date(Date.now() - 40 * 24 * 60 * 60 * 1000).toISOString();
    const server = makeServer({ last_sync_at: fortyDaysAgo });
    expect(serverAttentionItem(server, makeItem())).toEqual({
      kind: 'stale',
      tone: 'neutral',
      meta: 'Not synced in 30 days',
    });
  });
});
