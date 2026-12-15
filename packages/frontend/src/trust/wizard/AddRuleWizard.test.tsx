import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { GuardrailRule } from '../../lib/api/guardrails';
import type { ModelProfile } from '../../lib/api/models';
import { AddRuleWizard } from './AddRuleWizard';
import { withPermissions } from '../../test/permissions';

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

const profile = (overrides: Partial<ModelProfile> & { id: string; name: string }): ModelProfile => ({
  provider: 'openai',
  model: 'gpt-4o',
  params: {},
  is_default: false,
  has_credential: true,
  modality: 'chat',
  collection_ids: [],
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  ...overrides,
});

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
}

function errorJson(status: number, code: string, message: string) {
  return Promise.resolve(
    new Response(JSON.stringify({ error: { code, message } }), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
}

interface Stub {
  role?: string;
  rules?: GuardrailRule[];
  judge?: string | null;
  models?: ModelProfile[];
  preview?: 'violated' | 'advisory_note' | 'clean' | 'judge_not_configured';
}

function stubApi(stub: Stub = {}) {
  const { role = 'admin', rules = [], judge = null, models = [], preview = 'clean' } = stub;
  let currentJudge = judge;
  const posted: { url: string; body: unknown }[] = [];
  const puts: { url: string; body: unknown }[] = [];

  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? (JSON.parse(String(init.body)) as unknown) : undefined;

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
    if (method === 'POST' && url.startsWith('/api/policies/preview')) {
      // Judge-aware: once a judge gets set mid-test (the one-click default
      // flow), a re-run should actually succeed rather than 409 forever.
      if (preview === 'judge_not_configured' && !currentJudge) {
        return errorJson(409, 'judge_not_configured', 'Set up a judge model to test a rule.');
      }
      if (preview === 'violated') {
        return json({ violated: true, action: 'block', reason: 'Promises a refund amount.', confidence: 0.9 });
      }
      if (preview === 'advisory_note') {
        return json({ violated: false, action: 'allow', reason: 'Tone is a little terse.', confidence: 0.7 });
      }
      return json({ violated: false, action: 'allow', reason: null, confidence: 0.95 });
    }
    if (method === 'POST' && url.startsWith('/api/policies')) {
      posted.push({ url, body });
      return json({
        id: 'p1',
        name: (body as { name: string }).name,
        content_md: (body as { content_md: string }).content_md,
        enforcement: (body as { enforcement: string }).enforcement,
        version: 1,
        created_at: '2026-07-25T10:00:00Z',
        updated_at: '2026-07-25T10:00:00Z',
      });
    }
    if (method === 'PUT' && url.startsWith('/api/guardrails/judge-profile')) {
      currentJudge = (body as { profile_name: string | null }).profile_name;
      return json({ profile_name: currentJudge });
    }
    if (method === 'PUT' && url.startsWith('/api/guardrails/')) {
      puts.push({ url, body });
      const detector = url.split('/').pop() as string;
      return json(rule({ detector, enabled: true, overridden: true }));
    }
    if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: currentJudge });
    if (url.startsWith('/api/guardrails')) return json({ items: rules });
    if (url.startsWith('/api/models')) return json({ items: models });
    if (url.startsWith('/api/policies')) return json({ items: [] });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return { fetchMock, posted, puts };
}

/** The step-dots list — a more reliable read of "how many steps, which one
 * is active" than the visible label text, which shares wording with the
 * sr-only live region and would otherwise match twice. */
function progressSteps() {
  return within(screen.getByRole('list', { name: 'Progress' })).getAllByRole('listitem');
}

function currentStepIndex() {
  return progressSteps().findIndex((item) => item.getAttribute('aria-current') === 'step');
}

function mount(props: Partial<ComponentProps<typeof AddRuleWizard>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = props.onClose ?? vi.fn();
  const utils = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AddRuleWizard isOpen onClose={onClose} {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...utils, onClose };
}

afterEach(() => vi.unstubAllGlobals());

describe('AddRuleWizard', () => {
  it('renders nothing when closed', () => {
    stubApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <AddRuleWizard isOpen={false} onClose={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('starts at the kind step, with no step indicator until a kind is picked', () => {
    stubApi();
    mount();

    expect(screen.getByRole('radiogroup', { name: 'What kind of rule?' })).toBeTruthy();
    expect(screen.queryByRole('list', { name: 'Progress' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Next' })).toHaveProperty('disabled', true);
  });

  it('the write-a-rule path is honestly 4 steps, the turn-on-a-check path is 3', () => {
    stubApi({ rules: [rule({ detector: 'pii', enabled: false })] });
    mount();

    fireEvent.click(screen.getByRole('radio', { name: /Write a rule/ }));
    expect(progressSteps()).toHaveLength(4);
    expect(currentStepIndex()).toBe(0);
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(currentStepIndex()).toBe(1);
  });

  it('turn-on-a-check path shows 3 steps and only lists checks that are off', async () => {
    stubApi({
      rules: [
        rule({ detector: 'pii', enabled: true }),
        rule({ detector: 'injection', enabled: false }),
        rule({ detector: 'moderation', enabled: false, tier: 'async' }),
      ],
    });
    mount();

    fireEvent.click(screen.getByRole('radio', { name: /Turn on a check/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(progressSteps()).toHaveLength(3);
    expect(currentStepIndex()).toBe(1);
    expect(await screen.findByText('Block prompt tricks')).toBeTruthy();
    expect(screen.getByText('Inappropriate content')).toBeTruthy();
    expect(screen.queryByText('Hide personal data')).toBeNull();
  });

  it('shows an honest empty state when every built-in check is already on', async () => {
    stubApi({ rules: [rule({ detector: 'pii', enabled: true })] });
    mount();

    fireEvent.click(screen.getByRole('radio', { name: /Turn on a check/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(await screen.findByText('All your built-in checks are already on.')).toBeTruthy();
  });

  it('turns on the picked checks via PUT with enabled: true and closes', async () => {
    const { puts } = stubApi({ rules: [rule({ detector: 'injection', enabled: false })] });
    const onClose = vi.fn();
    mount({ onClose });

    fireEvent.click(screen.getByRole('radio', { name: /Turn on a check/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.click(await screen.findByText('Block prompt tricks'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(currentStepIndex()).toBe(2);
    expect(screen.getByText(/Turning this check on/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Turn on' }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(puts).toEqual([{ url: '/api/guardrails/injection', body: { enabled: true } }]);
  });

  it('the "+ Add a rule" entry point skips the kind step but Back still reaches it', () => {
    stubApi();
    mount({ initialKind: 'write_rule' });

    expect(progressSteps()).toHaveLength(4);
    expect(currentStepIndex()).toBe(1);
    expect(screen.getByText('Start from blank')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(currentStepIndex()).toBe(0);
    expect(screen.getByRole('radiogroup', { name: 'What kind of rule?' })).toBeTruthy();
  });

  it('picking a template prefills the write step, and it stays editable', () => {
    stubApi();
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Refund promises'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Refund promises');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Refund promises (edited)' } });
    expect(screen.getByLabelText('Name')).toHaveProperty('value', 'Refund promises (edited)');
  });

  it('starting from blank leaves the write step empty and blocks Next until filled in', () => {
    stubApi();
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(screen.getByLabelText('Name')).toHaveProperty('value', '');
    expect(screen.getByRole('button', { name: 'Next' })).toHaveProperty('disabled', true);
  });

  it('a non-admin picking a mandatory template lands on advisory, not a locked mandatory selection', () => {
    stubApi({ role: 'editor' });
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Refund promises'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(screen.getByRole('button', { name: /Advisory/ })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: /Mandatory/ })).toHaveAttribute('aria-pressed', 'false');
  });

  it('saves the rule from the test step without requiring a test to have run', async () => {
    const { posted } = stubApi();
    const onClose = vi.fn();
    mount({ onClose, initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'No emoji' } });
    fireEvent.change(screen.getByLabelText('Rule text'), {
      target: { value: 'Never use emoji in a reply.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(screen.getByLabelText('Sample reply to test against')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Save rule' }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(posted).toEqual([
      {
        url: '/api/policies',
        body: { name: 'No emoji', content_md: 'Never use emoji in a reply.', enforcement: 'advisory' },
      },
    ]);
  });

  it('running a test against a mandatory violation reports a block, not a nudge', async () => {
    stubApi({ preview: 'violated' });
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Refunds' } });
    fireEvent.change(screen.getByLabelText('Rule text'), { target: { value: 'Never promise a refund.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    fireEvent.change(screen.getByLabelText('Sample reply to test against'), {
      target: { value: "I'll refund you $50 today." },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Run test' }));

    expect(await screen.findByText('Blocked')).toBeTruthy();
    expect(screen.getByText('Promises a refund amount.')).toBeTruthy();
  });

  it('an advisory violation reads as a nudge, not a bug, since advisory never blocks', async () => {
    stubApi({ preview: 'advisory_note' });
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Tone' } });
    fireEvent.change(screen.getByLabelText('Rule text'), { target: { value: 'Be warm.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    fireEvent.change(screen.getByLabelText('Sample reply to test against'), {
      target: { value: 'No.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Run test' }));

    expect(await screen.findByText('Allowed')).toBeTruthy();
    expect(screen.getByText(/nudge, not a wall/)).toBeTruthy();
  });

  it('offers the one-click default judge on a 409 and re-runs the test once it is set', async () => {
    stubApi({
      preview: 'judge_not_configured',
      models: [profile({ id: 'm1', name: 'gpt-4o-default', is_default: true })],
    });
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Tone' } });
    fireEvent.change(screen.getByLabelText('Rule text'), { target: { value: 'Be warm.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    fireEvent.change(screen.getByLabelText('Sample reply to test against'), {
      target: { value: 'Hi there.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Run test' }));

    expect(await screen.findByText('Set up a judge model to test this rule.')).toBeTruthy();
    const useButton = await screen.findByRole('button', { name: /Use.*gpt-4o-default/ });
    fireEvent.click(useButton);

    expect(await screen.findByText('Allowed')).toBeTruthy();
    expect(screen.queryByText('Set up a judge model to test this rule.')).toBeNull();
  });

  it('never blocks the "Save rule" button on the test step, even after a failed test', async () => {
    stubApi({ preview: 'judge_not_configured' });
    mount({ initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Tone' } });
    fireEvent.change(screen.getByLabelText('Rule text'), { target: { value: 'Be warm.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    fireEvent.change(screen.getByLabelText('Sample reply to test against'), {
      target: { value: 'Hi there.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Run test' }));

    await screen.findByText('Set up a judge model to test this rule.');
    expect(screen.getByRole('button', { name: 'Save rule' })).toHaveProperty('disabled', false);
  });

  it('confirms before discarding a rule with typed content, but not an untouched wizard', () => {
    stubApi();

    // Untouched: the kind step alone isn't "work to lose" — closing needs no confirm.
    const noConfirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const onCloseUntouched = vi.fn();
    const untouched = mount({ onClose: onCloseUntouched });
    fireEvent.click(untouched.getByRole('button', { name: 'Close' }));
    expect(noConfirm).not.toHaveBeenCalled();
    expect(onCloseUntouched).toHaveBeenCalled();
    noConfirm.mockRestore();
    untouched.unmount();

    // Typed content: closing now has something to lose.
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const onClose = vi.fn();
    mount({ onClose, initialKind: 'write_rule' });

    fireEvent.click(screen.getByText('Start from blank'));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Draft rule' } });

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(confirmSpy).toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();

    confirmSpy.mockRestore();
  });

  it('groups template rules under their pack and shows enforcement copy, never the wire word', () => {
    stubApi();
    mount({ initialKind: 'write_rule' });

    expect(screen.getByText('E-commerce & refunds')).toBeTruthy();
    const refundRow = screen.getByText('Refund promises').closest('button') as HTMLElement;
    expect(within(refundRow).getByText('Always enforced')).toBeTruthy();
    expect(within(refundRow).queryByText('mandatory')).toBeNull();
  });
});
