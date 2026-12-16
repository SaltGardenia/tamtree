import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { GuardrailStats } from '../lib/api/guardrails';
import { RecentActivity } from './RecentActivity';

const STATS: GuardrailStats = {
  days: 7,
  actions_taken: 12,
  by_action: { redact: 8, escalate_to_human: 2, flag: 1, allow: 3 },
  by_detector: { pii: 8, injection: 2, moderation: 1 },
  detector_errors: 0,
  by_detector_errors: {},
  by_bucket: [
    { start: '2026-07-19T00:00:00Z', stepped_in: 2, redacted: 2, blocked: 0, to_human: 0, errored: 0 },
    { start: '2026-07-20T00:00:00Z', stepped_in: 5, redacted: 4, blocked: 1, to_human: 0, errored: 0 },
  ],
};

function json(body: unknown) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }),
  );
}

function stubApi({ judge = 'gpt-4o' as string | null, stats = STATS } = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: judge });
    if (url.startsWith('/api/guardrails/stats')) return json(stats);
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <RecentActivity />
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('RecentActivity', () => {
  it('maps the four hero tiles onto the stats response with zero invention', async () => {
    stubApi();
    mount();

    expect(await screen.findByText('12')).toBeTruthy(); // actions_taken
    expect(screen.getByText('8')).toBeTruthy(); // by_detector.pii
    expect(screen.getByText('3')).toBeTruthy(); // escalate_to_human + flag
    expect(screen.getByText('All checks healthy')).toBeTruthy();
  });

  it("explains itself instead of an alarming number when there's no judge", async () => {
    stubApi({ judge: null });
    mount();

    await screen.findByText('12');
    expect(screen.getByText('Set a judge model above to enable the deep checks.')).toBeTruthy();
  });

  it('defaults to 7 days and refetches when the range switch changes', async () => {
    const fetchMock = stubApi();
    mount();

    await screen.findByText('12');
    expect(
      fetchMock.mock.calls.some((call) => String(call[0]).includes('days=7') && String(call[0]).includes('bucket=day')),
    ).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: '24 hours' }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          (call) => String(call[0]).includes('days=1') && String(call[0]).includes('bucket=hour'),
        ),
      ).toBe(true),
    );
  });

  it('renders the timeline with an accessible bucket table', async () => {
    stubApi();
    mount();

    await screen.findByText('12');
    expect(screen.getByRole('img', { name: /Messages a check stepped in/ })).toBeTruthy();
    // The a11y table is visually hidden but present for screen readers.
    expect(screen.getByText('Period')).toBeTruthy();
  });

  // Ported from GuardrailsPage.test.tsx's StatsRow honesty assertions —
  // the hero tiles replace that row, so these must hold here now.
  it('shows real counts and never a fabricated checks-run total', async () => {
    stubApi({
      stats: {
        days: 7,
        actions_taken: 61,
        by_action: { redact: 57, block: 3, escalate_to_human: 1, allow: 12 },
        by_detector: { pii: 57, injection: 3, moderation: 1 },
        detector_errors: 2,
        by_detector_errors: {},
        by_bucket: [],
      },
    });
    mount();

    expect(await screen.findByText('61')).toBeTruthy();
    expect(screen.getByText(/57 redacted/)).toBeTruthy();
    // The runtime records no clean passes, so no such tile may exist.
    expect(screen.queryByText(/Checks run/)).toBeNull();
  });

  it('does not claim there was no activity when checks errored', async () => {
    stubApi({
      stats: {
        days: 7,
        actions_taken: 0,
        by_action: { allow: 45 },
        by_detector: {},
        detector_errors: 45,
        by_detector_errors: {},
        by_bucket: [],
      },
    });
    mount();

    // 45 fail-open errors is activity; nothing needed *acting on*. Saying "no
    // activity yet" beside 45 errored checks would contradict itself.
    expect(await screen.findByText('Nothing needed acting on in this window.')).toBeTruthy();
    expect(screen.queryByText(/No guardrail activity yet/)).toBeNull();
  });

  it('shows an honest empty state before anything has run', async () => {
    stubApi({
      stats: {
        days: 7,
        actions_taken: 0,
        by_action: {},
        by_detector: {},
        detector_errors: 0,
        by_detector_errors: {},
        by_bucket: [],
      },
    });
    mount();

    expect(
      await screen.findByText(/No guardrail activity yet — events appear here/),
    ).toBeTruthy();
    await waitFor(() => expect(screen.getByText('All checks healthy')).toBeTruthy());
  });
});
