import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getFlowSuites = vi.fn();
const createFlowCase = vi.fn();
const listRuns = vi.fn();
const updateEvalCase = vi.fn();

vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
  createFlowCase: (...args: unknown[]) => createFlowCase(...args),
  updateEvalCase: (...args: unknown[]) => updateEvalCase(...args),
}));
vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  listRuns: (...args: unknown[]) => listRuns(...args),
}));

const { TestWithMenu } = await import('./TestWithMenu');

function renderMenu(entry = '/flows/f1') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <TestWithMenu flowId="f1" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const openMenu = () =>
  fireEvent.pointerDown(screen.getByTestId('test-with-trigger'), { button: 0, ctrlKey: false });

describe('TestWithMenu (4.1)', () => {
  beforeEach(() => {
    getFlowSuites.mockReset();
    createFlowCase.mockReset();
    listRuns.mockReset();
  });

  it('opens a fresh flow on "No test cases yet"', async () => {
    getFlowSuites.mockResolvedValue({ own: null, gates: [] });
    listRuns.mockResolvedValue({ items: [], next_cursor: null });
    renderMenu();
    await waitFor(() => expect(screen.getByTestId('test-with-trigger')).toHaveTextContent('No test cases yet'));
  });

  it('picks no case when nothing is chosen, not even one named Default (evals-only test data)', async () => {
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests · f', kind: 'flow_tests' },
        cases: [
          { id: 'c0', name: 'Default', input: {}, source: 'manual' },
          { id: 'c1', name: 'happy path', input: {}, source: 'manual' },
        ],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
    renderMenu();
    const trigger = screen.getByTestId('test-with-trigger');
    await waitFor(() => expect(trigger).toHaveTextContent('No data'));
    expect(trigger).not.toHaveTextContent('Default');
    openMenu();
    // It is listed as an ordinary case, to pick like any other.
    expect(await screen.findByText('Default')).toBeInTheDocument();
  });

  /* A run is never called a test. */
  it('says "Data from" and names a run as a run, not a test case', async () => {
    getFlowSuites.mockResolvedValue({ own: null, gates: [] });
    renderMenu('/flows/f1?run=run-e8f61d');
    const trigger = screen.getByTestId('test-with-trigger');
    await waitFor(() => expect(trigger).toHaveTextContent('Run #e8f61d'));
    expect(trigger).toHaveTextContent('Data from');
    expect(trigger).not.toHaveTextContent('Test with');
  });

  it("lists the flow's cases with their last result, and no past runs", async () => {
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests · f', kind: 'flow_tests' },
        cases: [
          { id: 'c1', name: 'happy path', input: {}, last: { passed: true }, source: 'manual' },
          { id: 'c2', name: 'no email', input: {}, last: { passed: false }, source: 'manual' },
        ],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
    listRuns.mockResolvedValue({
      items: [{ id: 'aaaa-000418', status: 'succeeded', created_at: new Date().toISOString() }],
      next_cursor: null,
    });
    renderMenu();
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    openMenu();
    expect(await screen.findByText('happy path')).toBeInTheDocument();
    expect(screen.getByLabelText('passed')).toBeInTheDocument();
    expect(screen.getByLabelText('failed')).toBeInTheDocument();
    // Run view modes: a run's data reaches the draft through a test case or
    // "Edit the draft with this data", not from here.
    expect(screen.queryByText('#000418')).toBeNull();
    expect(screen.queryByText('Past runs')).toBeNull();
  });

  it("opens the flow's suite from Manage tests…", async () => {
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests · f', kind: 'flow_tests' },
        cases: [{ id: 'c1', name: 'happy path', input: {}, last: null, source: 'manual' }],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
    listRuns.mockResolvedValue({ items: [], next_cursor: null });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows/f1']}>
          <Routes>
            <Route path="/flows/f1" element={<TestWithMenu flowId="f1" />} />
            <Route path="/evals/:id" element={<p>suite page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    openMenu();
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Manage tests…' }));
    expect(await screen.findByText('suite page')).toBeInTheDocument();
  });

  it('has no Manage tests… before the flow has a suite', async () => {
    getFlowSuites.mockResolvedValue({ own: null, gates: [] });
    listRuns.mockResolvedValue({ items: [], next_cursor: null });
    renderMenu();
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    openMenu();
    await screen.findByText(/No test cases yet\. Add them on the Evals page/);
    expect(screen.queryByRole('menuitem', { name: 'Manage tests…' })).not.toBeInTheDocument();
  });

  /* Evals-only test data: the fixes are made on the Evals page. */
  it('says at once when a chosen case no longer fits, and sends you to Evals to fix it', async () => {
    const fixture = {
      v: 1,
      scope: { kind: 'flow' },
      trigger: { items: [] },
      mocks: { gone: { port: 'main', items: [] } },
      variables: { region: 'eu' },
    };
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests · f', kind: 'flow_tests' },
        cases: [
          {
            id: 'c1',
            suite_id: 's1',
            name: 'old case',
            input: {},
            last: null,
            source: 'manual',
            fixture,
            issues: [
              { kind: 'step_removed', step: 'gone', message: 'The workflow has no step `gone` any more.', fix: 'forget_step' },
              { kind: 'variable_undeclared', variable: 'region', message: 'No `$vars.region`.', fix: 'remove_variable' },
            ],
          },
        ],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows/f1']}>
          <Routes>
            <Route path="/flows/f1" element={<TestWithMenu flowId="f1" />} />
            <Route path="/evals/:id" element={<p>suite page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    openMenu();
    expect(await screen.findByText('doesn’t fit')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: /old case/ }));
    const dialog = await screen.findByRole('dialog', { name: /doesn’t fit the workflow/ });
    expect(dialog).toHaveTextContent('The workflow has no step gone any more.');
    expect(screen.queryByRole('button', { name: 'Apply all fixes' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Fix in Evals' }));
    expect(await screen.findByText('suite page')).toBeInTheDocument();
  });
});

/* Workbench redesign: the drawer's one test-case chip carries the step's
   case scope — read-only (evals-only test data): it says when the case keeps
   its own settings for the step, and links to edit them in Evals. */
describe('TestWithMenu as the case chip', () => {
  beforeEach(() => {
    getFlowSuites.mockReset();
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests · f', kind: 'flow_tests' },
        cases: [{ id: 'c1', suite_id: 's1', name: 'Ada', input: {}, last: null, source: 'manual' }],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
  });

  function renderChip(scope: Partial<import('./TestWithMenu').CaseScope> = {}) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows/f1?case=c1']}>
          <Routes>
            <Route
              path="/flows/f1"
              element={
                <TestWithMenu
                  flowId="f1"
                  variant="chip"
                  scope={{ kept: false, editHref: '/evals/s1?case=c1', ...scope }}
                />
              }
            />
            <Route path="/evals/:id" element={<p>suite page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('names the case without a "Test with" prefix', async () => {
    renderChip();
    await waitFor(() => expect(screen.getByTestId('test-with-trigger')).toHaveTextContent('Ada'));
    expect(screen.getByTestId('test-with-trigger')).not.toHaveTextContent('Test with');
  });

  it('offers no switch to keep settings in the case: they are edited in Evals', async () => {
    renderChip();
    await waitFor(() => expect(screen.getByTestId('test-with-trigger')).toHaveTextContent('Ada'));
    openMenu();
    await screen.findByText("This flow's tests");
    expect(screen.queryByTestId('case-keep-toggle')).toBeNull();
    expect(screen.queryByTestId('case-settings-in-evals')).toBeNull();
  });

  it('says on the chip when the case keeps its own settings, and links to them in Evals', async () => {
    renderChip({ kept: true });
    await waitFor(() =>
      expect(screen.getByTestId('test-with-trigger')).toHaveTextContent('separate settings'),
    );
    openMenu();
    fireEvent.click(await screen.findByTestId('case-settings-in-evals'));
    expect(await screen.findByText('suite page')).toBeInTheDocument();
  });
});
