import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { EvalSuite } from '../lib/api/evals';
import type { GuardrailRule } from '../lib/api/guardrails';
import type { Policy, PolicyVersion } from '../lib/api/policies';
import { PolicyDetailPage } from './PolicyDetailPage';
import { withPermissions } from '../test/permissions';

const POLICY_ID = '01980000-0000-7000-8000-000000000001';

const policy = (overrides: Partial<Policy> = {}): Policy => ({
  id: POLICY_ID,
  name: 'Customer promises',
  content_md: 'Never invent discounts.',
  enforcement: 'advisory',
  enabled: true,
  version: 4,
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

const version = (v: number, isActive: boolean): PolicyVersion => ({
  id: `v-${v}`,
  version: v,
  created_at: '2026-07-07T10:00:00',
  is_active: isActive,
  content_md: null,
});

const complianceRule = (overrides: Partial<GuardrailRule> = {}): GuardrailRule => ({
  detector: 'policy_compliance',
  tier: 'async',
  passes: ['out'],
  enabled: true,
  action: null,
  fail_closed: false,
  tier_override: null,
  config: {},
  overridden: false,
  ...overrides,
});

const suite = (overrides: Partial<EvalSuite> = {}): EvalSuite => ({
  id: 's1',
  name: 'Policy checks',
  description: '',
  judge_profile_name: null,
  case_count: 3,
  kind: 'policy_compliance',
  ...overrides,
});

interface Stub {
  role?: string;
  policies?: Policy[];
  versions?: PolicyVersion[];
  restored?: string;
  guardrails?: GuardrailRule[];
  suites?: EvalSuite[];
  judge?: string | null;
}

function json(body: unknown) {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
}

function stubApi(stub: Stub = {}) {
  const {
    role = 'admin',
    policies = [policy()],
    versions = [version(4, true), version(3, false)],
    restored = 'the older wording',
    guardrails = [complianceRule()],
    suites = [suite()],
    judge = 'judge-model',
  } = stub;

  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'PATCH') return json(policy({ version: 5 }));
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
    if (/\/versions\/\d+$/.test(url)) return json({ ...version(3, false), content_md: restored });
    if (url.includes('/versions')) return json({ items: versions });
    if (url.startsWith('/api/policies')) return json({ items: policies });
    if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: judge });
    if (url.startsWith('/api/guardrails')) return json({ items: guardrails });
    if (url.startsWith('/api/eval-suites')) return json({ items: suites });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/policies/${POLICY_ID}`]}>
        <Routes>
          <Route path="/policies/:id" element={<PolicyDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('PolicyDetailPage', () => {
  it('saves an edit as the next version', async () => {
    const fetchMock = stubApi();
    mount();

    const editor = await screen.findByLabelText(/Policy text/);
    // Save lives in the sticky hero now, so it is on screen from the start and
    // an edit is what makes it pressable rather than what makes it exist.
    expect(screen.getByRole('button', { name: 'Save as v5' })).toBeDisabled();

    fireEvent.change(editor, { target: { value: 'Never invent discounts or dates.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save as v5' }));

    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(patch).toBeTruthy();
      expect(JSON.parse(String((patch![1] as RequestInit).body))).toEqual({
        content_md: 'Never invent discounts or dates.',
      });
    });
  });

  it('will not save until something actually changed', async () => {
    stubApi();
    mount();

    await screen.findByLabelText(/Policy text/);
    // Nothing changed yet, so the only way to save is present-and-disabled —
    // the guarantee is unchanged, it is the affordance that moved. The bar is
    // still absent: it is the unsaved-changes notice, and there are none.
    const save = screen.getByRole('button', { name: 'Save as v5' });
    expect(save).toBeDisabled();
    expect(screen.queryByText('You have unsaved changes.')).toBeNull();

    fireEvent.change(screen.getByLabelText(/Policy text/), { target: { value: 'changed' } });
    expect(save).toBeEnabled();
    expect(screen.getByText('You have unsaved changes.')).toBeTruthy();
    // …and no second Save down in the bar.
    expect(screen.getAllByRole('button', { name: /^Save/ })).toHaveLength(1);
  });

  it('lists the history and marks the live version', async () => {
    stubApi();
    mount();

    fireEvent.click(await screen.findByText('History'));

    expect(await screen.findByText('v4')).toBeTruthy();
    expect(screen.getByText('v3')).toBeTruthy();
    expect(screen.getByText('current')).toBeTruthy();
    // Restoring the version already live would be a no-op.
    expect(screen.getAllByText('Restore')).toHaveLength(1);
  });

  it('restores an old version as an unsaved edit, not a rewind', async () => {
    stubApi({ restored: 'the older wording' });
    mount();

    fireEvent.click(await screen.findByText('History'));
    fireEvent.click(await screen.findByText('Restore'));

    const editor = (await screen.findByLabelText(/Policy text/)) as HTMLTextAreaElement;
    await waitFor(() => expect(editor.value).toBe('the older wording'));
    // Nothing is written until the user saves — and saving moves history
    // forward rather than rewriting it.
    expect(screen.getByText('You have unsaved changes.')).toBeTruthy();
    expect(screen.getByText('Save as v5')).toBeTruthy();
  });

  it('tells an advisory policy it does not gate publishing', async () => {
    stubApi({ policies: [policy({ enforcement: 'advisory' })] });
    mount();

    expect(await screen.findByText(/Advisory policies don’t gate publishing/)).toBeTruthy();
    expect(screen.getByText(/Agents that opt in, from the agent editor/)).toBeTruthy();
  });

  it('reports a real publish gate for a mandatory policy with policy cases', async () => {
    stubApi({
      policies: [policy({ enforcement: 'mandatory' })],
      suites: [suite({ case_count: 3 })],
    });
    mount();

    expect(await screen.findByText(/must score 90% before any workflow publishes/)).toBeTruthy();
    // Both the publish gate and the production watch are genuinely on here.
    expect(screen.getAllByText('Active')).toHaveLength(2);
  });

  it('admits a mandatory policy gates nothing while its suite has no cases', async () => {
    stubApi({
      policies: [policy({ enforcement: 'mandatory' })],
      suites: [suite({ case_count: 0 })],
    });
    mount();

    // The gate skips empty suites, so claiming "Active" here would be a lie.
    expect(await screen.findByText(/a publish gate needs a policy test suite/)).toBeTruthy();
    expect(screen.getByText('Not gating')).toBeTruthy();
  });

  it('reflects the live production watch from the guardrail itself', async () => {
    stubApi({ guardrails: [complianceRule({ enabled: true, action: 'flag' })] });
    mount();

    expect(await screen.findByText(/Every reply is checked against your policies/)).toBeTruthy();
    expect(screen.getByText(/flagged when one is broken/)).toBeTruthy();
  });

  it('will not call the watch active when there is no judge model', async () => {
    stubApi({ guardrails: [complianceRule({ enabled: true })], judge: null });
    mount();

    // Verified against a live workspace: the policy check needs a judge model
    // and without one it errors and fails open. An enabled switch alone is not
    // protection, so the panel must not report "Active".
    expect(await screen.findByText('Needs a judge model')).toBeTruthy();
    expect(screen.getByText(/it needs a judge model to run/)).toBeTruthy();
  });

  it('says so when the production watch is switched off', async () => {
    stubApi({ guardrails: [complianceRule({ enabled: false, overridden: true })] });
    mount();

    expect(await screen.findByText(/The policy check is turned off/)).toBeTruthy();
    expect(screen.getByText('Off')).toBeTruthy();
  });

  it('locks a mandatory policy for a non-admin without hiding it', async () => {
    stubApi({ role: 'editor', policies: [policy({ enforcement: 'mandatory' })] });
    mount();

    const editor = (await screen.findByLabelText(/Policy text/)) as HTMLTextAreaElement;
    await waitFor(() => expect(editor.disabled).toBe(true));
    // Visible, and the reason is stated.
    expect(editor.value).toBe('Never invent discounts.');
    expect(
      screen.getByText(/Only owners and admins can edit a mandatory policy/),
    ).toBeTruthy();
  });

  it('lets an editor change an advisory policy', async () => {
    stubApi({ role: 'editor', policies: [policy({ enforcement: 'advisory' })] });
    mount();

    const editor = (await screen.findByLabelText(/Policy text/)) as HTMLTextAreaElement;
    await waitFor(() => expect(editor.disabled).toBe(false));
  });

  it('handles a policy id that does not exist', async () => {
    stubApi({ policies: [] });
    mount();

    expect(
      await screen.findByText('This policy doesn’t exist, or it was removed.'),
    ).toBeTruthy();
  });
});
