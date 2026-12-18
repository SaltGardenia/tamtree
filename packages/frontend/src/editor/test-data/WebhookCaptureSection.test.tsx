import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { WebhookCaptureSection } from './WebhookCaptureSection';
import type { WebhookCapture } from '../../lib/api/flows';

function capture(overrides: Partial<WebhookCapture> = {}): WebhookCapture {
  return {
    armed: false,
    url: null,
    expires_at: null,
    expired: false,
    captured_at: null,
    payload: null,
    ...overrides,
  };
}

function setup(initial: WebhookCapture, onUseFields = vi.fn()) {
  const posted: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      posted.push(`${init?.method ?? 'GET'} ${String(input)}`);
      const body =
        init?.method === 'POST'
          ? capture({
              armed: true,
              url: 'https://tamtree.test/webhook/test/tok-2',
              expires_at: '2026-08-14T12:00:00Z',
            })
          : initial;
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <WebhookCaptureSection flowId="flow-1" nodeId="hook" onUseFields={onUseFields} />
    </QueryClientProvider>,
  );
  return { posted, onUseFields };
}

afterEach(() => vi.unstubAllGlobals());

describe('WebhookCaptureSection', () => {
  it('offers to start listening when nothing is armed', async () => {
    setup(capture());
    expect(await screen.findByRole('button', { name: 'Start listening' })).toBeInTheDocument();
  });

  it('arms on request and shows the URL to paste into the sender', async () => {
    const { posted } = setup(capture());
    fireEvent.click(await screen.findByRole('button', { name: 'Start listening' }));
    expect(
      await screen.findByText('https://tamtree.test/webhook/test/tok-2'),
    ).toBeInTheDocument();
    expect(posted.some((call) => call.startsWith('POST'))).toBe(true);
    // The reassurance that matters: this URL is not the flow's live one.
    expect(screen.getByText(/never starts a run/i)).toBeInTheDocument();
  });

  it('shows the caught payload and turns it into fields on request', async () => {
    const { onUseFields } = setup(
      capture({
        armed: true,
        url: 'https://tamtree.test/webhook/test/tok-1',
        captured_at: '2026-08-14T11:00:00Z',
        payload: { order_id: 'A-1', customer: { email: 'ada@example.com' }, note: null },
      }),
    );
    expect(await screen.findByTestId('capture-payload')).toHaveTextContent('ada@example.com');

    fireEvent.click(screen.getByRole('button', { name: 'Use these fields' }));
    const schema = onUseFields.mock.lastCall![0] as {
      properties: Record<string, unknown>;
      required?: string[];
    };
    expect(Object.keys(schema.properties)).toEqual(['order_id', 'customer', 'note']);
    // The two rules hold for a caught payload exactly as for a pasted one:
    // a null is an untyped field rather than a dropped one, and one delivery
    // is not a promise that a field is always sent.
    expect(schema.properties.note).toEqual({});
    expect(schema.required).toBeUndefined();
  });

  it('says the window closed with nothing, which is not the same as never armed', async () => {
    setup(capture({ armed: true, url: 'https://tamtree.test/webhook/test/tok-1', expired: true }));
    expect(await screen.findByText(/window closed and nothing arrived/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Listen again' })).toBeInTheDocument();
  });

  it('stops listening and drops what was caught', async () => {
    const { posted } = setup(
      capture({
        armed: true,
        url: 'https://tamtree.test/webhook/test/tok-1',
        captured_at: '2026-08-14T11:00:00Z',
        payload: { a: 1 },
      }),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }));
    await waitFor(() =>
      expect(posted.some((call) => call.startsWith('DELETE'))).toBe(true),
    );
  });
});
