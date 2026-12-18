import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import { AskDrawerContext } from '../layouts/AppShell';
import {
  computeSummaryFreshness,
  newEntriesSince,
  type GuardrailRule,
  type GuardrailStats,
  type GuardrailSummary,
  type GuardrailSummaryFingerprint,
} from '../lib/api/guardrails';
import type { Policy } from '../lib/api/policies';
import { AiSummary, buildMechanicalSummary, parseSummaryBlocks } from './AiSummary';

const STATS: GuardrailStats = {
  days: 7,
  actions_taken: 23,
  by_action: { redact: 14, flag: 6, escalate_to_human: 3, allow: 5 },
  by_detector: { pii: 14, moderation: 3 },
  detector_errors: 4,
  by_detector_errors: {},
  by_bucket: [],
};

const NO_SUMMARY: GuardrailSummary = {
  summary: null,
  fingerprint: null,
  model_profile: null,
  days: null,
  created_at: null,
};

const rule = (overrides: Partial<GuardrailRule> & { detector: string }): GuardrailRule => ({
  tier: 'inline',
  passes: [],
  enabled: true,
  action: null,
  fail_closed: false,
  tier_override: null,
  config: {},
  overridden: false,
  ...overrides,
});

const policy = (overrides: Partial<Policy> & { id: string }): Policy => ({
  name: 'A policy',
  content_md: '',
  enforcement: 'advisory',
  enabled: true,
  version: 1,
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
  ...overrides,
});

const FINGERPRINT: GuardrailSummaryFingerprint = {
  prompt_version: 'v1',
  days: 7,
  actions_taken: 23,
  detector_errors: 4,
  by_detector: { pii: 14, moderation: 3 },
  newest_event_id: 'evt-1',
  newest_audit_id: 'aud-1',
  guardrails: [
    {
      detector: 'pii',
      enabled: true,
      action: null,
      fail_closed: false,
      tier_override: null,
      config: {},
    },
  ],
  policies: [{ id: 'p1', name: 'A policy', enforcement: 'advisory', updated_at: '2026-07-01T00:00:00Z' }],
};

const GENERATED: GuardrailSummary = {
  summary: 'Two things need your attention.',
  fingerprint: FINGERPRINT,
  model_profile: 'guard-judge',
  days: 7,
  created_at: '2026-07-25T10:00:00Z',
};

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
}

function stubApi({
  judge = 'guard-judge' as string | null,
  stats = STATS,
  guardrails = [rule({ detector: 'pii' })],
  policies = [policy({ id: 'p1' })],
  summary = NO_SUMMARY,
  generateResponse,
}: {
  judge?: string | null;
  stats?: GuardrailStats;
  guardrails?: GuardrailRule[];
  policies?: Policy[];
  summary?: GuardrailSummary;
  generateResponse?: { body: unknown; status: number };
} = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: judge });
    if (url.startsWith('/api/guardrails/stats')) return json(stats);
    if (url.startsWith('/api/guardrails/summary') && method === 'POST') {
      const { body, status } = generateResponse ?? { body: GENERATED, status: 200 };
      return status >= 400
        ? json({ error: { code: 'error', message: (body as { message: string }).message } }, status)
        : json(body, status);
    }
    if (url.startsWith('/api/guardrails/summary')) return json(summary);
    if (url.startsWith('/api/guardrails')) return json({ items: guardrails });
    if (url.startsWith('/api/policies')) return json({ items: policies });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <AiSummary days={7} windowLabel="7 days" />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('buildMechanicalSummary', () => {
  const base = {
    windowLabel: '7 days',
    stats: { actions_taken: 23, by_action: { redact: 14, flag: 6, escalate_to_human: 3, allow: 5 }, detector_errors: 4 },
    hasJudge: true,
    offCount: 1,
    checkCount: 8,
    onCount: 7,
    policyCount: 3,
  };

  it('states only real numbers, never a fabricated "of N replies" total', () => {
    const summary = buildMechanicalSummary(base);
    expect(summary).toContain('In the last 7 days, checks stepped in 23 times');
    expect(summary).toContain('14 redacted');
    expect(summary).not.toMatch(/of [\d,]+ replies/);
  });

  it('mentions errored checks only when a judge is set', () => {
    expect(buildMechanicalSummary(base)).toContain('4 checks couldn’t run.');
    expect(buildMechanicalSummary({ ...base, hasJudge: false })).not.toContain('couldn’t run');
  });

  it('omits the errored-checks clause when the count is zero', () => {
    expect(buildMechanicalSummary({ ...base, stats: { ...base.stats, detector_errors: 0 } })).not.toContain(
      'couldn’t run',
    );
  });

  it('omits the switched-off clause when nothing is off, and singularises one', () => {
    expect(buildMechanicalSummary({ ...base, offCount: 0 })).not.toContain('switched off');
    expect(buildMechanicalSummary({ ...base, offCount: 1 })).toContain('One check is switched off.');
    expect(buildMechanicalSummary({ ...base, offCount: 2 })).toContain('2 checks are switched off.');
  });

  it('describes an idle window without claiming a check stepped in', () => {
    const summary = buildMechanicalSummary({
      ...base,
      stats: { actions_taken: 0, by_action: {}, detector_errors: 0 },
    });
    expect(summary).toContain('nothing needed a check to step in');
  });

  it('always states the written-rules and automatic-checks totals', () => {
    expect(buildMechanicalSummary(base)).toContain(
      'You have 3 written rules and 8 automatic checks, 7 of them on.',
    );
    expect(buildMechanicalSummary({ ...base, policyCount: 1, checkCount: 1, onCount: 1 })).toContain(
      'You have 1 written rule and 1 automatic check, 1 of them on.',
    );
  });
});

describe('parseSummaryBlocks', () => {
  it('keeps a plain paragraph as a single paragraph block', () => {
    expect(parseSummaryBlocks('Two things need your attention.')).toEqual([
      { type: 'paragraph', text: 'Two things need your attention.' },
    ]);
  });

  it('splits an executive summary from a blank-line-separated bullet list', () => {
    const text = [
      'Two things need your attention.',
      '',
      '- Hide personal data — off since Thursday.',
      '- 4 checks failed to run.',
    ].join('\n');
    expect(parseSummaryBlocks(text)).toEqual([
      { type: 'paragraph', text: 'Two things need your attention.' },
      { type: 'list', items: ['Hide personal data — off since Thursday.', '4 checks failed to run.'] },
    ]);
  });

  it('only treats a block as a list when every line in it is bulleted', () => {
    const text = '- First bullet\nNot a bullet, still one block';
    expect(parseSummaryBlocks(text)).toEqual([
      { type: 'paragraph', text: '- First bullet Not a bullet, still one block' },
    ]);
  });
});

describe('computeSummaryFreshness', () => {
  const base = {
    fingerprint: FINGERPRINT,
    storedModelProfile: 'guard-judge',
    currentDays: 7,
    currentModelProfile: 'guard-judge',
    stats: { actions_taken: 23, detector_errors: 4, by_detector: { pii: 14, moderation: 3 } },
    guardrails: [rule({ detector: 'pii' })],
    policies: [policy({ id: 'p1' })],
  };

  it('is "match" when nothing the fingerprint tracked has moved', () => {
    expect(computeSummaryFreshness(base)).toBe('match');
  });

  it('is "log_moved" when only the counted activity changed', () => {
    expect(
      computeSummaryFreshness({ ...base, stats: { ...base.stats, actions_taken: 34 } }),
    ).toBe('log_moved');
  });

  it('is "material" when a check was toggled', () => {
    expect(
      computeSummaryFreshness({
        ...base,
        guardrails: [rule({ detector: 'pii', enabled: false })],
      }),
    ).toBe('material');
  });

  it('is "material" when a policy changed', () => {
    expect(
      computeSummaryFreshness({
        ...base,
        policies: [policy({ id: 'p1', updated_at: '2026-07-26T00:00:00Z' })],
      }),
    ).toBe('material');
  });

  it('is "material" when the reviewer changed', () => {
    expect(computeSummaryFreshness({ ...base, currentModelProfile: 'other-judge' })).toBe('material');
  });

  it('is "material" when the window changed, even with identical counts', () => {
    expect(computeSummaryFreshness({ ...base, currentDays: 30 })).toBe('material');
  });

  it('prefers "material" over "log_moved" when both are true', () => {
    expect(
      computeSummaryFreshness({
        ...base,
        currentDays: 30,
        stats: { ...base.stats, actions_taken: 99 },
      }),
    ).toBe('material');
  });
});

describe('newEntriesSince', () => {
  it('is the difference between the current and fingerprinted counts', () => {
    expect(newEntriesSince(FINGERPRINT, 34)).toBe(11);
  });

  it('never goes negative when the window rolled entries out instead of in', () => {
    expect(newEntriesSince(FINGERPRINT, 10)).toBe(0);
  });
});

describe('AiSummary', () => {
  it('renders the mechanical summary from the same numbers the page tiles use', async () => {
    stubApi();
    mount();

    expect(await screen.findByText(/checks stepped in 23 times/)).toBeTruthy();
    expect(screen.getByText(/14 redacted/)).toBeTruthy();
    expect(screen.getByText('Counted from your data · always current')).toBeTruthy();
  });

  it('counts switched-off checks from the real rule list, not a canned number', async () => {
    stubApi({
      guardrails: [
        rule({ detector: 'pii', enabled: true }),
        rule({ detector: 'injection', enabled: false }),
      ],
    });
    mount();

    expect(await screen.findByText(/One check is switched off\./)).toBeTruthy();
    expect(screen.getByText(/2 automatic checks, 1 of them on\./)).toBeTruthy();
  });

  it('never claims a check errored while no judge is set', async () => {
    stubApi({ judge: null });
    mount();

    await screen.findByText(/checks stepped in 23 times/);
    expect(screen.queryByText(/couldn.t run/)).toBeNull();
  });

  it('hides the Summarise button when no judge is configured', async () => {
    stubApi({ judge: null });
    mount();

    await screen.findByText(/checks stepped in 23 times/);
    expect(screen.queryByRole('button', { name: /Summarise with AI/ })).toBeNull();
  });

  it('renders the cached AI summary instead of the mechanical one when it is up to date', async () => {
    stubApi({ summary: GENERATED });
    mount();

    expect(await screen.findByText('Two things need your attention.')).toBeTruthy();
    expect(screen.queryByText(/checks stepped in 23 times/)).toBeNull();
    expect(screen.getByText(/Up to date · written/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Rewrite' })).toBeTruthy();
  });

  it('marks the summary "log_moved" (grey, not a warning) when only activity moved on', async () => {
    stubApi({ summary: GENERATED, stats: { ...STATS, actions_taken: 34 } });
    mount();

    expect(await screen.findByText(/11 new log entries since/)).toBeTruthy();
    expect(screen.queryByText('This summary is out of date')).toBeNull();
    expect(screen.getByRole('button', { name: 'Update summary' })).toBeTruthy();
  });

  it('shows the warning notice and offers the mechanical fallback when a check changed', async () => {
    stubApi({
      summary: GENERATED,
      guardrails: [rule({ detector: 'pii', enabled: false })],
    });
    mount();

    expect(await screen.findByText('This summary is out of date')).toBeTruthy();
    expect(screen.getByText(/a setting has changed since/)).toBeTruthy();

    fireEvent.click(screen.getByText('Show the counted summary instead'));
    expect(await screen.findByText(/checks stepped in/)).toBeTruthy();
    expect(screen.queryByText('Two things need your attention.')).toBeNull();
  });

  it('renders a bulleted AI summary as a list, not one flattened paragraph', async () => {
    const bulletedSummary = [
      'Two things need your attention.',
      '',
      '- Hide personal data — off since Thursday.',
      '- 4 checks failed to run.',
    ].join('\n');
    stubApi({ summary: { ...GENERATED, summary: bulletedSummary } });
    mount();

    expect(await screen.findByText('Two things need your attention.')).toBeTruthy();
    const items = screen.getAllByRole('listitem');
    expect(items.map((item) => item.textContent)).toEqual([
      'Hide personal data — off since Thursday.',
      '4 checks failed to run.',
    ]);
  });

  it('writing a new summary replaces the mechanical prose', async () => {
    stubApi();
    mount();

    await screen.findByText(/checks stepped in 23 times/);
    fireEvent.click(screen.getByRole('button', { name: 'Summarise with AI' }));

    expect(await screen.findByText('Two things need your attention.')).toBeTruthy();
    expect(screen.queryByText(/checks stepped in 23 times/)).toBeNull();
    // The just-written summary's own fingerprint matches current state exactly.
    expect(screen.queryByText('This summary is out of date')).toBeNull();
  });

  it('toasts the server message and keeps the mechanical summary when generation fails', async () => {
    stubApi({
      generateResponse: {
        body: { message: 'Set up a judge model to write an AI summary.' },
        status: 409,
      },
    });
    mount();

    await screen.findByText(/checks stepped in 23 times/);
    fireEvent.click(screen.getByRole('button', { name: 'Summarise with AI' }));

    expect(await screen.findByText('Set up a judge model to write an AI summary.')).toBeTruthy();
    expect(screen.getByText(/checks stepped in 23 times/)).toBeTruthy();
  });

  it('never calls the model on load — only the explicit button does', async () => {
    const fetchMock = stubApi({ summary: GENERATED });
    mount();
    await screen.findByText('Two things need your attention.');

    const posts = fetchMock.mock.calls.filter(
      ([, init]) => (init as RequestInit | undefined)?.method === 'POST',
    );
    expect(posts).toHaveLength(0);
  });
});

// The chips just open the drawer; nothing here sends a question or
// calls a model (that's the Ask sidebar's job).
describe('AiSummary ask chips', () => {
  it('every chip opens the drawer and none of them call a model', async () => {
    stubApi();
    const openAsk = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <AskDrawerContext.Provider value={openAsk}>
            <AiSummary days={7} windowLabel="7 days" />
          </AskDrawerContext.Provider>
        </ToastProvider>
      </QueryClientProvider>,
    );

    await screen.findByText(/checks stepped in 23 times/);

    fireEvent.click(screen.getByRole('button', { name: /Ask about this/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Go through my policies' }));
    fireEvent.click(screen.getByRole('button', { name: 'Which 4 went out unchecked?' }));
    fireEvent.click(screen.getByRole('button', { name: 'Why was personal data hiding switched off?' }));

    expect(openAsk).toHaveBeenCalledTimes(4);
    // Each chip hands Ask its own words and what they are about.
    const context = 'Trust summary, last 7 days';
    expect(openAsk.mock.calls.map((call) => call[0])).toEqual([
      { context },
      { question: 'Go through my policies', context },
      { question: 'Which 4 went out unchecked?', context },
      { question: 'Why was personal data hiding switched off?', context },
    ]);
  });

  // The chip used to be a hardcoded "Which 4 went out unchecked?"
  // pasted from the mockup, which could disagree with the page's own live
  // `detector_errors` figure. It's bound to that stat now.
  it('tracks the live detector_errors count, not a hardcoded 4', async () => {
    stubApi({ stats: { ...STATS, detector_errors: 47 } });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <AskDrawerContext.Provider value={vi.fn()}>
            <AiSummary days={7} windowLabel="7 days" />
          </AskDrawerContext.Provider>
        </ToastProvider>
      </QueryClientProvider>,
    );

    expect(await screen.findByRole('button', { name: 'Which 47 went out unchecked?' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Which 4 went out unchecked?' })).not.toBeInTheDocument();
  });

  it('drops the chip entirely rather than claim a count of zero', async () => {
    stubApi({ stats: { ...STATS, detector_errors: 0 } });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <AskDrawerContext.Provider value={vi.fn()}>
            <AiSummary days={7} windowLabel="7 days" />
          </AskDrawerContext.Provider>
        </ToastProvider>
      </QueryClientProvider>,
    );

    await screen.findByRole('button', { name: 'Go through my policies' });
    expect(screen.queryByText(/went out unchecked/)).not.toBeInTheDocument();
  });
});
