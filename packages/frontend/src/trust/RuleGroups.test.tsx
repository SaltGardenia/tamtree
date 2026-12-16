import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { GuardrailRule, GuardrailStats } from '../lib/api/guardrails';
import type { Policy } from '../lib/api/policies';
import { RuleGroups, firedCopy, groupStatus, voiceGroupStatus } from './RuleGroups';
import { withPermissions } from '../test/permissions';

/** Matches the innermost element whose whole text (across the `<time>` it
 *  holds) matches `pattern`. */
function fullText(pattern: RegExp | string) {
  const test = (text: string) =>
    typeof pattern === 'string' ? text === pattern : pattern.test(text);
  return (_: string, element: Element | null) =>
    element !== null &&
    test(element.textContent ?? '') &&
    !Array.from(element.children).some((child) => test(child.textContent ?? ''));
}

const rule = (overrides: Partial<GuardrailRule> & { detector: string }): GuardrailRule => ({
  tier: 'inline',
  passes: ['in', 'out'],
  enabled: true,
  action: null,
  fail_closed: false,
  tier_override: null,
  config: {},
  overridden: false,
  ...overrides,
});

/** The effective view the server returns: all eight, defaults applied. */
const EIGHT: GuardrailRule[] = [
  rule({ detector: 'pii' }),
  rule({ detector: 'injection' }),
  rule({ detector: 'schema' }),
  rule({ detector: 'size_format' }),
  rule({ detector: 'injection_llm', tier: 'async' }),
  rule({ detector: 'moderation', tier: 'async' }),
  rule({ detector: 'groundedness', tier: 'async' }),
  rule({ detector: 'policy_compliance', tier: 'async' }),
];

const policy = (overrides: Partial<Policy> & { id: string; name: string }): Policy => ({
  content_md: 'Some rule text.',
  enforcement: 'advisory',
  enabled: true,
  version: 1,
  created_at: '2026-07-01T10:00:00Z',
  updated_at: '2026-07-01T10:00:00Z',
  ...overrides,
});

const EMPTY_STATS: GuardrailStats = {
  days: 14,
  actions_taken: 0,
  by_action: {},
  by_detector: {},
  detector_errors: 0,
  by_detector_errors: {},
  by_bucket: [],
};

interface Stub {
  role?: string;
  rules?: GuardrailRule[];
  stats?: GuardrailStats;
  policies?: Policy[];
  judge?: string | null;
  /** Modality is required of the real API and the reviewer picker is chat-only,
   *  so a fixture that omits it is a profile no picker will offer. */
  models?: { id: string; name: string; modality: string }[];
}

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
}

function stubApi(stub: Stub = {}) {
  const {
    role = 'admin',
    rules = EIGHT,
    stats = EMPTY_STATS,
    policies = [],
    judge = null,
    models = [],
  } = stub;

  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';

    if (method === 'PUT' && url.includes('judge-profile')) {
      return json({ profile_name: 'careful-model' });
    }
    if (method === 'DELETE') {
      return Promise.resolve(new Response(null, { status: 204 }));
    }
    if (method === 'PUT') {
      return json(rule({ detector: 'pii', overridden: true }));
    }
    if (url.startsWith('/api/auth/me')) {
      return json(withPermissions({
        id: 'u1',
        email: 'a@example.com',
        name: 'Admin',
        workspace_id: 'w1',
        workspace_name: 'Acme',
        role,
      }));
    }
    if (url.startsWith('/api/guardrails/stats')) return json(stats);
    if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: judge });
    if (url.startsWith('/api/guardrails')) return json({ items: rules });
    if (url.startsWith('/api/policies')) return json({ items: policies });
    if (url.startsWith('/api/models')) return json({ items: models });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(onAddRule: () => void = () => {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/trust']}>
        <RuleGroups onAddRule={onAddRule} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const bodyOf = (call: unknown[]) => JSON.parse(String((call[1] as RequestInit).body));

afterEach(() => vi.unstubAllGlobals());

/** Only the active tab's panel is mounted, so most row-level
 * assertions need to switch to the right group first. `RuleGroups` opens
 * on Voice & brand by default. */
async function switchTab(name: RegExp) {
  const tab = await screen.findByRole('tab', { name });
  // Radix Tabs switches on mousedown, not click — a bare fireEvent.click
  // (unlike userEvent.click) never dispatches mousedown.
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

describe('groupStatus (traffic light)', () => {
  const on = (detector: string) => rule({ detector, enabled: true });
  const off = (detector: string) => rule({ detector, enabled: false });

  it('is red when any rule in the group is switched off, even if another errored', () => {
    expect(groupStatus([on('pii'), off('injection')], { injection: 3 })).toEqual({
      status: 'red',
      message: '1 switched off',
    });
  });

  it('is amber when nothing is off but a check errored in the window', () => {
    expect(groupStatus([on('pii'), on('injection')], { pii: 4 })).toEqual({
      status: 'amber',
      message: "4 couldn't run",
    });
  });

  it('is green when everything is on and nothing errored', () => {
    expect(groupStatus([on('pii'), on('injection')], {})).toEqual({
      status: 'green',
      message: '2 checks · all fine',
    });
  });
});

describe('voiceGroupStatus (traffic light)', () => {
  it('is red when a mandatory policy exists but its check is unenforced', () => {
    expect(voiceGroupStatus(2, true, 0)).toEqual({
      status: 'red',
      message: 'A mandatory rule isn’t enforced',
    });
  });

  it('is red when a rule is switched off', () => {
    expect(voiceGroupStatus(2, false, 0, 1)).toEqual({ status: 'red', message: '1 switched off' });
    expect(voiceGroupStatus(3, false, 0, 2)).toEqual({ status: 'red', message: '2 switched off' });
  });

  it('outranks a switched-off rule with the whole check being unenforced', () => {
    expect(voiceGroupStatus(2, true, 0, 1)).toEqual({
      status: 'red',
      message: 'A mandatory rule isn’t enforced',
    });
  });

  it('is red, not amber, when a rule is off and the check also errored', () => {
    expect(voiceGroupStatus(2, false, 3, 1)).toEqual({ status: 'red', message: '1 switched off' });
  });

  it('is amber when the compliance check errored but nothing is unenforced', () => {
    expect(voiceGroupStatus(2, false, 3)).toEqual({
      status: 'amber',
      message: "3 couldn't be checked",
    });
  });

  it('is green when nothing is unenforced or erroring', () => {
    expect(voiceGroupStatus(3, false, 0)).toEqual({
      status: 'green',
      message: '3 rules · all fine',
    });
  });
});

describe('firedCopy', () => {
  it('reads a zero as an honest zero state, not a bare number', () => {
    expect(firedCopy(0)).toBe('Hasn’t fired yet');
  });

  it('pluralises small counts by word, then switches to a number', () => {
    expect(firedCopy(1)).toBe('Stepped in once');
    expect(firedCopy(2)).toBe('Stepped in twice');
    expect(firedCopy(3)).toBe('Stepped in 3 times');
    expect(firedCopy(40)).toBe('Stepped in 40 times');
  });
});

describe('RuleGroups', () => {
  it('sorts the eight built-in checks into Safety & privacy and Quality & accuracy', async () => {
    stubApi();
    mount();

    await switchTab(/Safety & privacy/);
    for (const name of [
      'Hide personal data',
      'Block prompt tricks',
      'Keep structured replies valid',
      'Oversized inputs',
    ]) {
      expect(await screen.findByText(name)).toBeTruthy();
    }
    expect(screen.queryByText('Follows your policies')).toBeNull();
    // The slugs are API vocabulary; they never reach the page.
    expect(screen.queryByText('injection')).toBeNull();

    await switchTab(/Quality & accuracy/);
    for (const name of [
      'Deep prompt-trick check',
      'Inappropriate content',
      'Answers must match your documents',
      'Follows your policies',
    ]) {
      expect(await screen.findByText(name)).toBeTruthy();
    }
    expect(screen.queryByText('Hide personal data')).toBeNull();
  });

  it('labels each check instant or after the reply', async () => {
    stubApi();
    mount();

    await switchTab(/Safety & privacy/);
    await screen.findByText('Hide personal data');
    expect(screen.getAllByText('instant')).toHaveLength(4);

    await switchTab(/Quality & accuracy/);
    await screen.findByText('Deep prompt-trick check');
    expect(screen.getAllByText('after the reply')).toHaveLength(4);
  });

  it('sends the whole rule when one field changes, so the rest survive', async () => {
    const fetchMock = stubApi({
      rules: [rule({ detector: 'pii', fail_closed: true, action: 'redact' })],
    });
    mount();
    await switchTab(/Safety & privacy/);

    fireEvent.click(await screen.findByLabelText('Hide personal data — turn off'));

    await waitFor(() => {
      const put = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'PUT');
      expect(put).toBeTruthy();
      expect(bodyOf(put!)).toEqual({
        enabled: false,
        action: 'redact',
        fail_closed: true,
        tier_override: null,
        config: {},
      });
    });
  });

  it('resets a customised check with a DELETE', async () => {
    const fetchMock = stubApi({ rules: [rule({ detector: 'pii', overridden: true })] });
    mount();
    await switchTab(/Safety & privacy/);

    expect(await screen.findByText('Customised')).toBeTruthy();
    fireEvent.click(screen.getByText('Reset to default'));

    await waitFor(() => {
      const del = fetchMock.mock.calls.find(
        ([url, init]) =>
          (init as RequestInit)?.method === 'DELETE' && String(url).endsWith('/pii'),
      );
      expect(del).toBeTruthy();
    });
  });

  it('shows an un-overridden check as Default, never as Allow', async () => {
    stubApi({ rules: [rule({ detector: 'pii', action: null })] });
    mount();
    await switchTab(/Safety & privacy/);

    await screen.findByText('Hide personal data');
    expect(screen.getByLabelText('Hide personal data — what happens').textContent).toContain(
      'Default',
    );
    expect(
      screen.getByLabelText('Hide personal data — what happens').textContent,
    ).not.toContain('Allow');
  });

  it('offers no reset for a check that was never customised', async () => {
    stubApi({ rules: [rule({ detector: 'pii' })] });
    mount();
    await switchTab(/Safety & privacy/);
    await screen.findByText('Hide personal data');
    expect(screen.queryByText('Reset to default')).toBeNull();
    expect(screen.queryByText('Customised')).toBeNull();
  });

  it('warns about latency only when a deep check is moved inline', async () => {
    const warning = /adds seconds of latency and model cost/;
    stubApi({ rules: [rule({ detector: 'groundedness', tier: 'inline', tier_override: 'inline' })] });
    const view = mount();
    await switchTab(/Quality & accuracy/);

    fireEvent.click(await screen.findByText('Advanced'));
    expect(screen.getByText(warning)).toBeTruthy();

    view.unmount();
    vi.unstubAllGlobals();
    stubApi({ rules: [rule({ detector: 'pii', tier_override: 'inline' })] });
    mount();
    await switchTab(/Safety & privacy/);
    fireEvent.click(await screen.findByText('Advanced'));
    expect(screen.queryByText(warning)).toBeNull();
  });

  it('lets a leftover override be removed when its plugin is gone', async () => {
    const fetchMock = stubApi({
      rules: [...EIGHT, rule({ detector: 'legacy_filter', passes: [], overridden: true })],
    });
    mount();

    expect(await screen.findByText('No longer installed')).toBeTruthy();
    expect(screen.getByText('legacy_filter')).toBeTruthy();
    fireEvent.click(screen.getByText('Remove'));

    await waitFor(() => {
      const del = fetchMock.mock.calls.find(
        ([url, init]) =>
          (init as RequestInit)?.method === 'DELETE' && String(url).endsWith('/legacy_filter'),
      );
      expect(del).toBeTruthy();
    });
  });

  it('locks policy compliance on while a mandatory policy exists, and jumps to Voice & brand in-page', async () => {
    stubApi({
      policies: [policy({ id: 'p1', name: 'Customer promises', enforcement: 'mandatory' })],
    });
    mount();
    await switchTab(/Quality & accuracy/);

    expect(await screen.findByText(/Always on while a mandatory policy exists/)).toBeTruthy();
    const toggle = screen.getByLabelText('Follows your policies — turn off');
    await waitFor(() => expect(toggle.hasAttribute('disabled')).toBe(true));

    // Rows render one tab at a time, so the note switches to the Voice
    // & brand tab instead of an anchor link into a hidden panel.
    fireEvent.click(screen.getByText('see your policies'));
    expect(await screen.findByText('Customer promises')).toBeTruthy();
  });

  it('shows a viewer the protections read-only', async () => {
    stubApi({ role: 'viewer' });
    mount();
    await switchTab(/Safety & privacy/);

    expect(await screen.findByText('Hide personal data')).toBeTruthy();
    const toggle = screen.getByLabelText('Hide personal data — turn off');
    await waitFor(() => expect(toggle.hasAttribute('disabled')).toBe(true));
  });

  describe('Voice & brand', () => {
    it('lists policies with enforcement copy, version and a link to the full editor', async () => {
      // Far enough in the past (in either direction of a mocked "now") that
      // `relativeTime` always falls to a plain date, never "just now".
      const longAgo = new Date(Date.now() - 40 * 86_400_000).toISOString();
      stubApi({
        policies: [
          policy({
            id: 'p1',
            name: 'Refund promises',
            enforcement: 'mandatory',
            version: 4,
            updated_at: longAgo,
          }),
          policy({ id: 'p2', name: 'Tone of voice', enforcement: 'advisory', version: 1 }),
        ],
      });
      mount();

      expect(await screen.findByText('Refund promises')).toBeTruthy();
      expect(screen.getByText('Always enforced')).toBeTruthy();
      expect(screen.getByText('Tone of voice')).toBeTruthy();
      expect(screen.getByText('Guidance')).toBeTruthy();
      expect(
        screen.getByText(fullText('v4 · ' + new Date(longAgo).toLocaleDateString())),
      ).toBeTruthy();

      const link = screen.getByText('Refund promises').closest('a');
      expect(link?.getAttribute('href')).toBe('/trust/policies/p1');
    });

    it('shows an honest empty state, now with a live "add your first rule" CTA (T16-18)', async () => {
      stubApi({ policies: [] });
      const onAddRule = vi.fn();
      mount(onAddRule);

      expect(await screen.findByText('No policies yet.')).toBeTruthy();
      expect(screen.getByText('Rules you write will appear here.')).toBeTruthy();

      fireEvent.click(screen.getByRole('button', { name: 'Add your first rule' }));
      expect(onAddRule).toHaveBeenCalled();
    });

    it('the "+ Add a rule" footer link under Voice & brand opens the wizard too', async () => {
      stubApi({ policies: [policy({ id: 'p1', name: 'Tone' })] });
      const onAddRule = vi.fn();
      mount(onAddRule);

      await screen.findByText('Tone');
      fireEvent.click(screen.getByRole('button', { name: '+ Add a rule' }));
      expect(onAddRule).toHaveBeenCalled();
    });

    it('shows the policy_compliance count as the group’s stepped-in number, not a per-policy count', async () => {
      stubApi({
        policies: [policy({ id: 'p1', name: 'Refund promises', enforcement: 'mandatory' })],
        stats: { ...EMPTY_STATS, by_detector: { policy_compliance: 5, pii: 12 } },
      });
      mount();

      expect(await screen.findByText('1 rule · 5 stepped in')).toBeTruthy();
    });

    it('removes an advisory policy with a DELETE', async () => {
      const fetchMock = stubApi({
        policies: [policy({ id: 'p1', name: 'Tone of voice', enforcement: 'advisory' })],
      });
      mount();

      expect(await screen.findByText('Tone of voice')).toBeTruthy();
      fireEvent.click(screen.getByText('Remove'));

      await waitFor(() => {
        const del = fetchMock.mock.calls.find(
          ([url, init]) =>
            (init as RequestInit)?.method === 'DELETE' && String(url).endsWith('/api/policies/p1'),
        );
        expect(del).toBeTruthy();
      });
    });

    it('switches a policy off with a PATCH rather than deleting it', async () => {
      const fetchMock = stubApi({
        policies: [policy({ id: 'p1', name: 'Tone of voice', enforcement: 'advisory' })],
      });
      mount();

      const toggle = await screen.findByLabelText('Tone of voice — turn off');
      fireEvent.click(toggle);

      await waitFor(() => {
        const patch = fetchMock.mock.calls.find(
          ([url, init]) =>
            (init as RequestInit)?.method === 'PATCH' && String(url).endsWith('/api/policies/p1'),
        );
        expect(patch).toBeTruthy();
        expect(bodyOf(patch!)).toEqual({ enabled: false });
      });
      // The document survives — off is not a disguised delete.
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
      ).toBe(false);
    });

    it('warns in red on a switched-off rule, and counts it in the group header', async () => {
      stubApi({
        policies: [
          policy({ id: 'p1', name: 'Tone of voice', enforcement: 'advisory', enabled: false }),
          policy({ id: 'p2', name: 'Refund promises', enforcement: 'advisory' }),
        ],
      });
      mount();

      expect(await screen.findByText('Off')).toBeTruthy();
      expect(screen.getByText(/replies aren’t checked against this rule/)).toBeTruthy();
      expect(screen.getByText('· 1 switched off')).toBeTruthy();
      expect(await screen.findByRole('tab', { name: /1 switched off/ })).toBeTruthy();
    });

    it('does not lock policy_compliance on for a mandatory policy that is switched off', async () => {
      stubApi({
        policies: [
          policy({ id: 'p1', name: 'Refund promises', enforcement: 'mandatory', enabled: false }),
        ],
      });
      mount();

      await switchTab(/Quality & accuracy/);
      expect(screen.queryByText(/Always on while a mandatory policy exists/)).toBeNull();
    });

    it('disables a mandatory policy’s switch for a non-admin', async () => {
      stubApi({
        role: 'member',
        policies: [policy({ id: 'p1', name: 'Refund promises', enforcement: 'mandatory' })],
      });
      mount();

      const toggle = await screen.findByLabelText('Refund promises — turn off');
      await waitFor(() => expect(toggle.hasAttribute('disabled')).toBe(true));
    });

    it('disables removing a mandatory policy for a non-admin', async () => {
      stubApi({
        role: 'member',
        policies: [policy({ id: 'p1', name: 'Refund promises', enforcement: 'mandatory' })],
      });
      mount();

      expect(await screen.findByText('Refund promises')).toBeTruthy();
      const removeButtons = screen.getAllByText('Remove');
      await waitFor(() => expect(removeButtons[0].closest('button')?.hasAttribute('disabled')).toBe(true));
    });
  });

  describe('group headers', () => {
    it('names the reviewer on Quality & accuracy when a judge is set, and says so honestly when it is not', async () => {
      stubApi({ judge: null });
      const view = mount();
      await switchTab(/Quality & accuracy/);
      await screen.findByLabelText('Quality & accuracy reviewer');
      await waitFor(() =>
        expect(screen.getByLabelText('Quality & accuracy reviewer').textContent).toContain(
          'no reviewer set',
        ),
      );

      view.unmount();
      vi.unstubAllGlobals();
      stubApi({ judge: 'careful-model', models: [{ id: 'm1', name: 'careful-model', modality: 'chat' }] });
      mount();
      await switchTab(/Quality & accuracy/);
      await waitFor(() =>
        expect(screen.getByLabelText('Quality & accuracy reviewer').textContent).toContain(
          'reviewer: careful-model',
        ),
      );
    });

    it('flags a reviewer that has been deleted out from under the setting', async () => {
      stubApi({ judge: 'deleted-model', models: [{ id: 'm1', name: 'careful-model', modality: 'chat' }] });
      mount();
      await switchTab(/Quality & accuracy/);

      await waitFor(() =>
        expect(screen.getByLabelText('Quality & accuracy reviewer').textContent).toContain(
          '“deleted-model” is no longer a model profile',
        ),
      );
    });

    it('lets an admin change the reviewer from the group header', async () => {
      Element.prototype.hasPointerCapture = () => false;
      Element.prototype.releasePointerCapture = () => {};
      Element.prototype.scrollIntoView = () => {};

      const fetchMock = stubApi({
        judge: 'judge-model',
        models: [
          { id: 'm1', name: 'judge-model', modality: 'chat' },
          { id: 'm2', name: 'careful-model', modality: 'chat' },
        ],
      });
      mount();
      await switchTab(/Quality & accuracy/);

      fireEvent.click(await screen.findByRole('button', { name: 'Change' }));

      const trigger = await screen.findByLabelText('Reviewer model');
      fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
      fireEvent.click(await screen.findByRole('option', { name: 'careful-model' }));

      await waitFor(() => {
        const put = fetchMock.mock.calls.find(
          ([url, init]) =>
            (init as RequestInit)?.method === 'PUT' && String(url).includes('judge-profile'),
        );
        expect(put).toBeTruthy();
        expect(bodyOf(put!)).toEqual({ profile_name: 'careful-model' });
      });
    });

    it('does not offer a reviewer-change control to a non-admin', async () => {
      stubApi({ role: 'viewer', judge: 'careful-model', models: [{ id: 'm1', name: 'careful-model', modality: 'chat' }] });
      mount();
      await switchTab(/Quality & accuracy/);

      await waitFor(() =>
        expect(screen.getByLabelText('Quality & accuracy reviewer').textContent).toContain(
          'reviewer: careful-model',
        ),
      );
      expect(screen.queryByRole('button', { name: 'Change' })).toBeNull();
    });

    it('sums stepped-in counts for Safety & privacy from stats.by_detector', async () => {
      stubApi({
        stats: {
          ...EMPTY_STATS,
          by_detector: { pii: 3, injection: 2, schema: 0, size_format: 1, moderation: 9 },
        },
      });
      mount();
      await switchTab(/Safety & privacy/);
      // pii(3) + injection(2) + size_format(1) = 6; moderation belongs to
      // Quality & accuracy and must not leak into this group's count.
      expect(await screen.findByText('instant · 6 stepped in')).toBeTruthy();
    });
  });

  describe('per-rule fired counts, zero states, footer, Edit affordance', () => {
    it('shows a real per-detector fired count on a Safety & privacy row', async () => {
      stubApi({ stats: { ...EMPTY_STATS, by_detector: { injection: 2 } } });
      mount();
      await switchTab(/Safety & privacy/);
      expect(await screen.findByText('Stepped in twice')).toBeTruthy();
    });

    it("says 'Hasn't fired yet' rather than a bare 0 for a detector with no hits", async () => {
      stubApi({ stats: { ...EMPTY_STATS, by_detector: { injection: 2 } } });
      mount();
      await switchTab(/Safety & privacy/);
      // pii, schema and size_format all have no entry in by_detector at all —
      // a missing key must read the same as a confirmed zero, not as "still
      // loading" (that's the plain '—' case, covered by the loading state
      // implicitly since these fixtures resolve stats immediately).
      expect(await screen.findAllByText('Hasn’t fired yet')).toHaveLength(3);
    });

    it('pluralises the fired count correctly (once / twice / N times)', async () => {
      stubApi({
        stats: {
          ...EMPTY_STATS,
          by_detector: { moderation: 1, groundedness: 2, policy_compliance: 5 },
        },
      });
      mount();
      await switchTab(/Quality & accuracy/);
      expect(await screen.findByText('Stepped in once')).toBeTruthy();
      expect(screen.getByText('Stepped in twice')).toBeTruthy();
      expect(screen.getByText('Stepped in 5 times')).toBeTruthy();
    });

    it('shows a built-in footer with a working "write your own rule" link on both check tabs', async () => {
      const onAddRule = vi.fn();
      stubApi();
      mount(onAddRule);

      await switchTab(/Safety & privacy/);
      expect(
        await screen.findByText(/These four are built in\. You can switch them on or off/),
      ).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: 'Write your own rule instead' }));
      expect(onAddRule).toHaveBeenCalledTimes(1);

      await switchTab(/Quality & accuracy/);
      expect(
        await screen.findByText(/These four are built in\. You can switch them on or off/),
      ).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: 'Write your own rule instead' }));
      expect(onAddRule).toHaveBeenCalledTimes(2);
    });

    it("names the mandatory-policy caveat on Quality & accuracy's footer instead of the generic line", async () => {
      stubApi({ policies: [policy({ id: 'p1', name: 'Refund promises', enforcement: 'mandatory' })] });
      mount();
      await switchTab(/Quality & accuracy/);
      expect(
        await screen.findByText(/“Follows your policies” stays on while you have a mandatory rule\./),
      ).toBeTruthy();
      expect(screen.queryByText(/they can’t be added or deleted/)).toBeNull();
    });

    it('gives every rule row — policies included — the same trailing Edit/Advanced affordance', async () => {
      stubApi({ policies: [policy({ id: 'p1', name: 'Refund promises' })] });
      mount();

      expect(await screen.findByText('Refund promises')).toBeTruthy();
      expect(screen.getByRole('link', { name: 'Edit' })).toBeTruthy();

      await switchTab(/Safety & privacy/);
      expect(await screen.findAllByRole('button', { name: 'Advanced' })).not.toHaveLength(0);
    });
  });
});
