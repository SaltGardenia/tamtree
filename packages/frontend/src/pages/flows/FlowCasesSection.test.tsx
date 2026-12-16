/**
 * /evals/:id for a flow's own suite: the cases
 * the step workbench saved, shown as payload · pins · checks, and managed here.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { EvalSuiteDetailPage } from '../EvalSuiteDetailPage';
import { basisLine, configLine, payloadLine, staleLine } from './FlowCasesSection';

const SUITE = {
  id: 's1',
  name: 'Tests · Invoice reminders',
  description: '',
  judge_profile_name: null,
  case_count: 2,
  kind: 'flow_tests',
  flow_id: 'flow-1',
};

const CASES = [
  {
    id: 'c1',
    suite_id: 's1',
    name: 'Overdue invoice',
    input: {},
    assertions: [{ type: 'step_status', step: 'seed', status: 'succeeded' }],
    weight: 1,
    source: 'run',
    source_run_id: null,
    fixture: {
      v: 1,
      scope: { kind: 'flow' },
      overrides: { draft_reminder: { model: 'anthropic/claude-haiku' } },
      variables: { tier: 'gold' },
      trigger: { items: [{ json: { email: 'ada@example.com' } }] },
      mocks: { draft_reminder: { port: 'main', items: [{ json: { text: 'Hi' } }] } },
    },
    stale: [],
    last: { eval_run_id: 'er1', passed: true, detail: null, first_failure: null, flow_version: 1 },
  },
  {
    id: 'c2',
    suite_id: 's1',
    name: 'Customer has no email',
    input: {},
    assertions: [],
    weight: 1,
    source: 'manual',
    source_run_id: null,
    fixture: { v: 1, scope: { kind: 'flow' }, trigger: { items: [{ json: {} }] } },
    stale: ['old_step'],
    last: null,
  },
];

const FLOWS = {
  items: [
    {
      id: 'flow-1',
      name: 'Invoice reminders',
      flow_type: 'pipeline',
      definition: null,
      published_version: 0,
      is_active: false,
      publish_status: 'idle',
      created_at: '2026-10-01T00:00:00',
      updated_at: '2026-10-01T00:00:00',
    },
  ],
};

const DEFINITION = {
  api_version: 'tamtree.dev/v1',
  flow_type: 'pipeline',
  nodes: [
    { id: 'start', type: 'tamtree.manual_trigger', params: {}, position: [0, 0] },
    { id: 'draft_reminder', type: 'tamtree.llm', params: { model: 'anthropic/claude-sonnet', prompt: 'Write' }, position: [1, 0] },
  ],
  connections: [{ from_node: 'start', to_node: 'draft_reminder' }],
  nodes_in_order: ['start', 'draft_reminder'],
  variables: [{ name: 'tier', type: 'string', default: 'silver' }],
};

const LAST_RUN = {
  id: 'er1',
  suite_id: 's1',
  flow_id: 'flow-1',
  flow_version: 0,
  status: 'succeeded',
  score: 0,
  error: null,
  created_at: '2026-10-23T09:00:00',
  completed_at: '2026-10-23T09:00:05',
  results: [
    {
      case_id: 'c1',
      run_id: 'r1',
      name: 'Overdue invoice',
      passed: false,
      weight: 1,
      detail: null,
      results: [{ type: 'step_status', passed: false, detail: "expected 'succeeded', got 'failed'" }],
    },
  ],
};

function stubApi() {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async (input, init) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
      const method = init?.method ?? 'GET';
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (method === 'DELETE') return new Response(null, { status: 204 });
      if (method === 'PATCH') return json(CASES[0]);
      if (method === 'POST' && path === '/api/flows/flow-1/test-cases') return json(CASES[1], 201);
      if (method === 'POST' && path === '/api/eval-suites/s1/run') {
        return json({ id: 'er2', suite_id: 's1', flow_id: 'flow-1', flow_version: 0, status: 'queued', score: null, error: null, created_at: '2026-10-23T09:00:00', completed_at: null }, 202);
      }
      if (path === '/api/eval-suites') return json({ items: [SUITE] });
      if (path === '/api/flows/flow-1/eval-suites') {
        return json({ own: { suite: SUITE, cases: CASES, run_only: false, threshold: null }, gates: [] });
      }
      if (path === '/api/eval-suites/s1/runs') return json({ items: [] });
      if (path === '/api/flows') return json(FLOWS);
      if (path === '/api/flows/flow-1') return json({ ...FLOWS.items[0], definition: DEFINITION });
      if (path === '/api/eval-suites/s1/runs/er1') return json(LAST_RUN);
      if (path === '/api/eval-suites/s1/runs/er2') {
        return json({ ...LAST_RUN, id: 'er2', results: [{ ...LAST_RUN.results[0], case_id: 'c2' }] });
      }
      if (path === '/api/flows/flow-1/gates') return json({ items: [] });
      if (path === '/api/models') return json({ items: [] });
      return json({ error: { code: 'not_found', message: `no stub for ${path}` } }, 404);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(url = '/evals/s1') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[url]}>
          <Routes>
            <Route path="/evals" element={<p>Evaluations listing</p>} />
            <Route path="/evals/:id" element={<EvalSuiteDetailPage />} />
            <Route path="/flows/:id/edit" element={<p>editor</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const callsTo = (fetchMock: ReturnType<typeof stubApi>, method: string, path: string) =>
  fetchMock.mock.calls.filter(
    ([input, init]) => (init?.method ?? 'GET') === method && String(input).includes(path),
  );

afterEach(() => vi.unstubAllGlobals());

describe('payloadLine and configLine', () => {
  it('shows the first item and how many more', () => {
    expect(payloadLine({ v: 1, scope: { kind: 'flow' }, trigger: { items: [{ json: { a: 1 } }, { json: {} }] } })).toBe(
      '{"a":1} + 1 more',
    );
    expect(payloadLine(null)).toBe('No input');
  });

  it('names each variable and step setting a case changes', () => {
    expect(
      configLine({ v: 1, scope: { kind: 'flow' }, variables: { tier: 'gold' }, overrides: { draft: { temperature: 0 } } }),
    ).toEqual(['$vars.tier = gold', 'draft.temperature = 0']);
  });

  it('counts the settings of a step that keeps many', () => {
    expect(
      configLine({ v: 1, scope: { kind: 'flow' }, overrides: { post: { a: 1, b: 2, c: 3, d: 4 } } }),
    ).toEqual(['post: 4 settings kept']);
  });
});

describe('EvalSuiteDetailPage for a flow suite', () => {
  it('is titled after its workflow and links back to it', async () => {
    stubApi();
    mount();
    const heading = await screen.findByRole('heading', { level: 1, name: /Tests for Invoice reminders/ });
    expect(heading).toBeTruthy();
    expect(screen.getByRole('link', { name: /Open workflow/ })).toHaveAttribute('href', '/flows/flow-1/edit');
    expect(screen.queryByText(/Test conversations/)).not.toBeInTheDocument();
    expect(screen.getByText('2 test cases')).toBeTruthy();
  });

  it('shows each case as input, configuration, stubs, checks and last result', async () => {
    stubApi();
    mount();
    const rows = await screen.findAllByTestId('flow-case-row');
    expect(rows).toHaveLength(2);
    const first = within(rows[0]);
    expect(first.getByText('{"email":"ada@example.com"}')).toBeTruthy();
    expect(first.getByText('$vars.tier = gold · draft_reminder.model = anthropic/claude-haiku')).toBeTruthy();
    expect(first.getByText('draft_reminder')).toBeTruthy();
    // The verdict names what it ran on.
    expect(first.getByText('Passed on v1')).toBeTruthy();
    expect(first.getByText('saved from a run')).toBeTruthy();
    const second = within(rows[1]);
    expect(second.getByText('Not run')).toBeTruthy();
    expect(second.getByText('Stale')).toBeTruthy();
    expect(second.getByText(/nothing yet — add a check/)).toBeTruthy();
    expect(first.getByRole('link', { name: 'Open Overdue invoice in the editor' })).toHaveAttribute(
      'href',
      '/flows/flow-1/edit?case=c1',
    );
  });

  it('opens a case to show each check of its last run, expected against actual', async () => {
    stubApi();
    mount();
    const rows = await screen.findAllByTestId('flow-case-row');
    fireEvent.click(within(rows[0]).getByRole('button', { name: 'Overdue invoice' }));
    const detail = await within(rows[0]).findByTestId('case-last-run');
    expect(within(detail).getByText("expected 'succeeded', got 'failed'")).toBeTruthy();
    expect(within(detail).getByLabelText('failed')).toBeTruthy();
  });

  /* Evals-only test data: the editor's "Edit in Evals" lands on the case. */
  it('opens the case named by ?case= in its editor', async () => {
    stubApi();
    mount('/evals/s1?case=c1');
    const editor = await screen.findByTestId('flow-case-editor');
    expect(within(editor).getByLabelText('Input (JSON)')).toHaveValue('{\n  "email": "ada@example.com"\n}');
  });

  it('opens a new case for ?case=new (the editor’s Tests menu)', async () => {
    stubApi();
    mount('/evals/s1?case=new');
    expect(await screen.findByRole('dialog', { name: 'New test case' })).toBeInTheDocument();
  });

  it('edits a case: input, a step setting, and a check on the final output', async () => {
    const fetchMock = stubApi();
    mount();
    const rows = await screen.findAllByTestId('flow-case-row');
    fireEvent.click(within(rows[0]).getByRole('button', { name: 'Edit' }));
    const editor = await screen.findByTestId('flow-case-editor');
    const input = within(editor).getByLabelText('Input (JSON)');
    expect(input).toHaveValue('{\n  "email": "ada@example.com"\n}');
    fireEvent.change(input, { target: { value: '{"email": null}' } });
    // The case already keeps draft_reminder.model; change its value on the step's card.
    await within(editor).findByTestId('case-step-draft_reminder');
    fireEvent.change(within(editor).getByLabelText('Value of draft_reminder.model'), {
      target: { value: 'anthropic/claude-opus' },
    });
    fireEvent.click(within(editor).getByRole('button', { name: 'Check' }));
    const paths = within(editor).getAllByLabelText('Path');
    fireEvent.change(paths[paths.length - 1], { target: { value: 'queue' } });
    const values = within(editor).getAllByLabelText('Expected value');
    fireEvent.change(values[values.length - 1], { target: { value: 'fix-contact-details' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save test case' }));
    await waitFor(() => expect(callsTo(fetchMock, 'PATCH', '/api/eval-suites/s1/cases/c1')).toHaveLength(1));
    const [, init] = callsTo(fetchMock, 'PATCH', '/api/eval-suites/s1/cases/c1')[0];
    const body = JSON.parse(String(init?.body));
    expect(body.fixture.trigger.items).toEqual([{ json: { email: null } }]);
    expect(body.fixture.overrides).toEqual({ draft_reminder: { model: 'anthropic/claude-opus' } });
    expect(body.fixture.variables).toEqual({ tier: 'gold' });
    expect(body.assertions).toContainEqual({ type: 'equals', path: 'queue', value: 'fix-contact-details' });
  });

  it('says what is wrong with the form instead of saving', async () => {
    const fetchMock = stubApi();
    mount();
    const rows = await screen.findAllByTestId('flow-case-row');
    fireEvent.click(within(rows[0]).getByRole('button', { name: 'Edit' }));
    const editor = await screen.findByTestId('flow-case-editor');
    fireEvent.change(within(editor).getByLabelText('Input (JSON)'), { target: { value: 'not json' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save test case' }));
    expect(await screen.findByText('The input is not valid JSON.')).toBeTruthy();
    expect(callsTo(fetchMock, 'PATCH', '/cases/')).toHaveLength(0);
  });

  it('deletes a case after a confirm', async () => {
    const fetchMock = stubApi();
    mount();
    const rows = await screen.findAllByTestId('flow-case-row');
    fireEvent.click(within(rows[1]).getByRole('button', { name: 'Delete Customer has no email' }));
    expect(callsTo(fetchMock, 'DELETE', '/cases/c2')).toHaveLength(0);
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(callsTo(fetchMock, 'DELETE', '/api/eval-suites/s1/cases/c2')).toHaveLength(1));
  });

  it('writes a new whole-flow case', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findAllByTestId('flow-case-row');
    fireEvent.click(screen.getByRole('button', { name: /New test case/ }));
    const editor = await screen.findByTestId('flow-case-editor');
    fireEvent.change(within(editor).getByLabelText('Name'), { target: { value: 'Big invoice' } });
    fireEvent.change(within(editor).getByLabelText('Input (JSON)'), { target: { value: '{"amount": 5000}' } });
    fireEvent.click(within(editor).getByRole('button', { name: 'Variable' }));
    await within(editor).findByRole('option', { name: 'tier' });
    fireEvent.change(within(editor).getByLabelText('Variable'), { target: { value: 'tier' } });
    fireEvent.change(within(editor).getByLabelText('Value of tier'), { target: { value: 'gold' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save test case' }));
    await waitFor(() => expect(callsTo(fetchMock, 'POST', '/api/flows/flow-1/test-cases')).toHaveLength(1));
    const [, init] = callsTo(fetchMock, 'POST', '/api/flows/flow-1/test-cases')[0];
    expect(JSON.parse(String(init?.body))).toEqual({
      name: 'Big invoice',
      source: 'manual',
      fixture: {
        v: 1,
        scope: { kind: 'flow' },
        trigger: { items: [{ json: { amount: 5000 } }] },
        mocks: {},
        variables: { tier: 'gold' },
        overrides: {},
        live: [],
      },
      assertions: [],
    });
  });

  it('runs one case against the draft and opens its result', async () => {
    const fetchMock = stubApi();
    mount();
    const rows = await screen.findAllByTestId('flow-case-row');
    fireEvent.click(within(rows[1]).getByRole('button', { name: 'Run' }));
    await waitFor(() => expect(callsTo(fetchMock, 'POST', '/api/eval-suites/s1/run')).toHaveLength(1));
    const [, init] = callsTo(fetchMock, 'POST', '/api/eval-suites/s1/run')[0];
    expect(JSON.parse(String(init?.body))).toEqual({ flow_id: 'flow-1', draft: true, case_ids: ['c2'] });
    await waitFor(() => expect(callsTo(fetchMock, 'GET', '/api/eval-suites/s1/runs/er2').length).toBeGreaterThan(0));
  });

  it('runs all tests against the draft, with no workflow picker', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findAllByTestId('flow-case-row');
    expect(screen.queryByLabelText('Workflow to test')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Run all tests/ }));
    await waitFor(() => expect(callsTo(fetchMock, 'POST', '/api/eval-suites/s1/run')).toHaveLength(1));
    const [, init] = callsTo(fetchMock, 'POST', '/api/eval-suites/s1/run')[0];
    expect(JSON.parse(String(init?.body))).toEqual({ flow_id: 'flow-1', draft: true });
  });
});

describe('a case read against the draft', () => {
  it('names the steps and variables a stale case refers to', () => {
    const testCase = { ...CASES[1], stale: ['old_step'], stale_variables: ['tier'] };
    expect(staleLine(testCase as never)).toBe('The workflow no longer has: old_step, $vars.tier');
    expect(staleLine({ ...CASES[0], stale: [] } as never)).toBeNull();
  });

  it('says which version the case was written against', () => {
    const basis = (flow_version: number | null) => ({ ...CASES[0].fixture, basis: { flow_version, definition_hash: 'x' } });
    expect(basisLine(basis(7) as never)).toMatch(/^Written against version 7;/);
    expect(basisLine(basis(null) as never)).toMatch(/^Written against an earlier draft;/);
  });
});
