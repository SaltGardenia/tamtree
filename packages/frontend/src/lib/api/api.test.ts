import { afterEach, describe, expect, it, vi } from 'vitest';

import { api, ApiError, runTriggerErrorMessage } from './api';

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

describe('api', () => {
  it('sends the CSRF header on state-changing requests only', async () => {
    const spy = mockFetch(200, { ok: true });
    await api('/api/auth/login', { method: 'POST', body: { email: 'a@b.c' } });
    const [, init] = spy.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>)['X-Tamtree-Client']).toBe('studio');

    const getSpy = mockFetch(200, {});
    await api('/api/auth/me');
    const [, getInit] = getSpy.mock.calls[0] as unknown as [string, RequestInit];
    expect((getInit.headers as Record<string, string>)['X-Tamtree-Client']).toBeUndefined();
  });

  it('parses the error envelope into a typed ApiError', async () => {
    mockFetch(401, { error: { code: 'unauthorized', message: 'Sign in required' } });
    const failure = await api('/api/auth/me').catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).status).toBe(401);
    expect((failure as ApiError).code).toBe('unauthorized');
    expect((failure as ApiError).message).toBe('Sign in required');
  });

  it('falls back to status text when the error body is not an envelope', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('boom', { status: 502, statusText: 'Bad Gateway' })),
    );
    const failure = await api('/api/flows').catch((error: unknown) => error);
    expect((failure as ApiError).code).toBe('internal');
    expect((failure as ApiError).status).toBe(502);
  });

  it('maps budget_exceeded to plain-language run-trigger copy', async () => {
    mockFetch(402, {
      error: {
        code: 'budget_exceeded',
        message: "the workspace's monthly budget is spent — new runs are rejected",
      },
    });
    const failure = await api('/api/flows/x/test-run', { method: 'POST' }).catch(
      (error: unknown) => error,
    );
    expect(runTriggerErrorMessage(failure)).toBe('Monthly budget reached');
  });
});
