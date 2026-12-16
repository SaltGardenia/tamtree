import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const getFlowSuites = vi.fn();

vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));

const { TestsMenu, suiteState } = await import('./CaseStrip');

function SuitePage() {
  return <p>suite page{useLocation().search}</p>;
}

describe('TestsMenu (redesign)', () => {
  it('shows each case’s last result, and has no Run all (a picker only)', async () => {
    const last = (passed: boolean, first_failure: string | null) => ({ passed, first_failure, flow_version: 0 });
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests · Invoice reminders' },
        cases: [
          { id: 'c1', name: 'happy path', last: last(true, null), source: 'manual' },
          { id: 'c2', name: 'no email', last: last(false, "step 'send' did not run"), source: 'manual' },
          { id: 'c3', name: 'fresh', last: null, source: 'manual' },
        ],
      },
      gates: [],
    });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <TestsMenu flowId="f1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByTestId('tests-menu'));
    const chips = await screen.findAllByTestId('case-chip');
    expect(chips[0]).toHaveTextContent('Passed');
    // The failure is said in words, not only in a tooltip.
    expect(chips[1]).toHaveTextContent("Failed — step 'send' did not run");
    expect(chips[1]).toHaveAttribute('title', "step 'send' did not run — Ran on Draft");
    expect(chips[2]).toHaveTextContent('Not run yet');
    expect(screen.getByTestId('case-strip-summary')).toHaveTextContent('1 passed · 1 failed · 1 not run');
    expect(screen.getByTestId('case-strip-ran-on')).toHaveTextContent('on Draft');
    // Picking a case opens test case mode; the suite runs from Evals.
    expect(screen.queryByTestId('run-all')).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Run against' })).toBeNull();
    expect(screen.getByTestId('tests-menu')).toHaveAccessibleName('Tests: 3 cases, 1 failing');
  });

  /* Evals-only test data: the Tests menu is the one test control — it picks
     the case (or none), says what doesn't fit, and opens the suite in Evals. */
  describe('as the one test control', () => {
    function mount(url = '/flows/f1') {
      getFlowSuites.mockResolvedValue({
        own: {
          suite: { id: 's1', name: 'Tests · Invoice reminders' },
          cases: [
            { id: 'c1', suite_id: 's1', name: 'happy path', last: null, source: 'manual', issues: [] },
            {
              id: 'c2',
              suite_id: 's1',
              name: 'old case',
              last: null,
              source: 'manual',
              issues: [{ kind: 'step_removed', step: 'gone', message: 'The workflow has no step `gone` any more.' }],
            },
          ],
        },
        gates: [],
      });
      render(
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter initialEntries={[url]}>
            <Routes>
              <Route path="/flows/f1" element={<TestsMenu flowId="f1" />} />
              <Route path="/evals/:id" element={<SuitePage />} />
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>,
      );
    }

    it('names the picked case on the button', async () => {
      mount('/flows/f1?case=c1');
      await waitFor(() => expect(screen.getByTestId('tests-menu-picked')).toHaveTextContent('happy path'));
      expect(screen.getByTestId('tests-menu')).toHaveAccessibleName(/testing with happy path/);
    });

    /* A run is never called a test. */
    it('names a picked run as a run, not a test', async () => {
      mount('/flows/f1?run=run-e8f61d');
      await waitFor(() => expect(screen.getByTestId('tests-menu-picked')).toHaveTextContent('Run #e8f61d'));
      expect(screen.getByTestId('tests-menu')).toHaveAccessibleName(/data from Run #e8f61d/);
      expect(screen.getByTestId('tests-menu')).not.toHaveAccessibleName(/testing with/);
    });

    it('offers "No data" and picks a case from the list', async () => {
      mount('/flows/f1?case=c1');
      fireEvent.click(await screen.findByTestId('tests-menu'));
      expect(await screen.findByTestId('no-test-case')).toHaveAttribute('aria-pressed', 'false');
      fireEvent.click(screen.getByTestId('no-test-case'));
      await waitFor(() => expect(screen.queryByTestId('tests-menu-picked')).toBeNull());
      // A pick closes the menu.
      expect(screen.queryByTestId('case-strip')).toBeNull();
    });

    it('says a case does not fit when it is picked, and links to fix it in Evals', async () => {
      mount();
      fireEvent.click(await screen.findByTestId('tests-menu'));
      expect(await screen.findByText('doesn’t fit')).toBeInTheDocument();
      fireEvent.click(screen.getAllByTestId('case-chip')[1]);
      const dialog = await screen.findByRole('dialog', { name: /doesn’t fit the workflow/ });
      expect(dialog).toHaveTextContent('The workflow has no step gone any more.');
      fireEvent.click(screen.getByRole('button', { name: 'Fix in Evals' }));
      expect(await screen.findByText(/^suite page/)).toBeInTheDocument();
    });

    it('closes on a press outside it, even where the target swallows the mousedown (the canvas)', async () => {
      mount();
      fireEvent.click(await screen.findByTestId('tests-menu'));
      await screen.findByTestId('case-strip');
      fireEvent.pointerDown(document.body);
      await waitFor(() => expect(screen.queryByTestId('case-strip')).toBeNull());
    });

    it('opens a new case in Evals from New test case', async () => {
      mount();
      fireEvent.click(await screen.findByTestId('tests-menu'));
      fireEvent.click(await screen.findByTestId('new-test-case'));
      expect(await screen.findByText('suite page?case=new')).toBeInTheDocument();
    });

    it('opens the flow’s suite from Manage tests', async () => {
      mount();
      fireEvent.click(await screen.findByTestId('tests-menu'));
      fireEvent.click(await screen.findByTestId('manage-tests'));
      expect(await screen.findByText(/^suite page/)).toBeInTheDocument();
    });

    it('says there are no cases yet instead of vanishing', async () => {
      getFlowSuites.mockResolvedValue({ own: null, gates: [] });
      render(
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter>
            <TestsMenu flowId="f1" />
          </MemoryRouter>
        </QueryClientProvider>,
      );
      fireEvent.click(await screen.findByTestId('tests-menu'));
      expect(await screen.findByText(/No test cases yet/)).toBeInTheDocument();
      expect(screen.queryByTestId('manage-tests')).toBeNull();
    });
  });

  it('sums the suite up for the button’s dot', () => {
    expect(suiteState([true, false, undefined])).toBe('failed');
    expect(suiteState([true, true])).toBe('passed');
    expect(suiteState([true, undefined])).toBe('none');
    expect(suiteState([])).toBe('none');
  });
});
