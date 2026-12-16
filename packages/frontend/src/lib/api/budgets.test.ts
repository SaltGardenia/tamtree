import { afterEach, describe, expect, it, vi } from 'vitest';

import { deleteBudget, getBudget, getUsageSummary, putBudget } from './budgets';

function mockFetch(status: number, body: unknown) {
  const response = new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
  const spy = vi.fn(async () => response);
  vi.stubGlobal('fetch', spy);
  return spy;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('budgets', () => {
  it('GET /api/budgets returns the envelope', async () => {
    mockFetch(200, {
      budget: {
        monthly_limit_usd: '100.00',
        enabled: true,
        warn_threshold_pct: 80,
        unpriced_block_count: 0,
        created_at: '2026-07-07T10:00:00',
        updated_at: '2026-07-07T10:00:00',
      },
    });
    const result = await getBudget();
    expect(result.budget?.monthly_limit_usd).toBe('100.00');
    expect(result.budget?.enabled).toBe(true);
    expect(result.budget?.warn_threshold_pct).toBe(80);
    expect(result.budget?.unpriced_block_count).toBe(0);
  });

  /* Omitting the two newer fields must send *nothing* for them: the server
     reads absence as "leave as it is", so a client that puts a default here
     would silently reset a threshold the operator had tuned. */
  it('PUT /api/budgets sends monthly_limit_usd and enabled', async () => {
    const spy = mockFetch(200, {
      budget: {
        monthly_limit_usd: '250',
        enabled: false,
        created_at: '2026-07-07T10:00:00',
        updated_at: '2026-07-07T11:00:00',
      },
    });
    await putBudget({ monthly_limit_usd: '250', enabled: false });
    const [, init] = spy.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe('PUT');
    expect(JSON.parse(String(init.body))).toEqual({ monthly_limit_usd: '250', enabled: false });
  });

  it('DELETE /api/budgets issues a DELETE', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 204 })));
    await deleteBudget();
    const spy = vi.mocked(fetch);
    const [, init] = spy.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe('DELETE');
  });

  it('GET /api/usage/summary returns month-to-date totals', async () => {
    mockFetch(200, {
      month: '2026-07',
      tokens_in: 1200,
      tokens_out: 800,
      cost_usd: '3.750000',
      budget: null,
    });
    const result = await getUsageSummary();
    expect(result.month).toBe('2026-07');
    expect(result.tokens_in).toBe(1200);
    expect(result.tokens_out).toBe(800);
    expect(result.cost_usd).toBe('3.750000');
  });
});
