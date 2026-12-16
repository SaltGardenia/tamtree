import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { FlowCase } from '../../lib/api/evals';

const updateEvalCase = vi.fn();

vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  updateEvalCase: (...args: unknown[]) => updateEvalCase(...args),
}));

const { CasePinNote } = await import('./CasePinEdit');

const FIXTURE = {
  v: 1 as const,
  scope: { kind: 'flow' as const },
  trigger: { items: [] },
  mocks: {
    code_1: { port: 'main', items: [{ json: { sum: 20 } }], recorded: { params: { code: '1 + 19' } } },
    draft_reminder: { port: 'main', items: [{ json: { text: 'x' } }], recorded: { params: {} } },
    already: { port: 'main', items: [], replay: false },
  },
  overrides: { code_1: { code: '1 + 19' }, draft_reminder: { text: 'x' }, other: { a: 1 } },
};
const CASE = { id: 'c1', suite_id: 's1', name: 'hhhhhhh', fixture: FIXTURE } as unknown as FlowCase;

function renderNote(props: Partial<Parameters<typeof CasePinNote>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CasePinNote
        flowId="f1"
        testCase={CASE}
        step="code_1"
        record={{ code: '1 + 19' }}
        manifest={null}
        draftParams={{ code: '1 + 20' }}
        readers={['draft_reminder', 'already', 'not_pinned']}
        note="Its output is pinned."
        onRestore={vi.fn()}
        {...props}
      />
    </QueryClientProvider>,
  );
}

/* Edit on a pinned step is one explicit confirm. */
describe('CasePinNote', () => {
  beforeEach(() => updateEvalCase.mockReset().mockResolvedValue({}));

  it('lists what differs and the pinned steps unpinned with it', () => {
    renderNote();
    fireEvent.click(screen.getByTestId('case-pin-edit'));
    const dialog = screen.getByTestId('case-pin-edit-dialog');
    expect(within(dialog).getByTestId('case-pin-drift').textContent).toContain('code: "1 + 19" → "1 + 20"');
    // Only readers the case still replays: `already` is unpinned, `not_pinned` runs anyway.
    expect(within(dialog).getByTestId('case-pin-following').textContent).toMatch(/^draft_reminder: it uses/);
    expect(screen.getByText(/Edits change the workflow, not this test case/)).toBeTruthy();
  });

  it('says nothing differs, and offers no restore then', () => {
    renderNote({ draftParams: { code: '1 + 19' }, readers: [] });
    fireEvent.click(screen.getByTestId('case-pin-edit'));
    expect(screen.getByText(/Nothing differs/)).toBeTruthy();
    expect(screen.getByText(/No pinned step after it uses its output/)).toBeTruthy();
    expect(screen.queryByTestId('case-pin-restore')).toBeNull();
  });

  it('Use my draft settings unpins the step and its pinned readers, keeping the recordings', async () => {
    renderNote();
    fireEvent.click(screen.getByTestId('case-pin-edit'));
    fireEvent.click(screen.getByTestId('case-pin-unpin'));
    await waitFor(() => expect(updateEvalCase).toHaveBeenCalledTimes(1));
    const [suite, id, body] = updateEvalCase.mock.calls[0];
    expect([suite, id]).toEqual(['s1', 'c1']);
    expect(body.fixture.mocks.code_1).toEqual({ ...FIXTURE.mocks.code_1, replay: false });
    expect(body.fixture.mocks.draft_reminder.replay).toBe(false);
    expect(body.fixture.mocks.draft_reminder.items).toEqual([{ json: { text: 'x' } }]);
    // Their kept settings go too, so the draft's apply; another step's stay.
    expect(body.fixture.overrides).toEqual({ other: { a: 1 } });
    await waitFor(() => expect(screen.queryByTestId('case-pin-edit-dialog')).toBeNull());
  });

  it('Put these settings back restores the record to the draft and leaves the case alone', () => {
    const onRestore = vi.fn();
    renderNote({ onRestore, draftParams: { code: '1 + 20', extra: 1 } });
    fireEvent.click(screen.getByTestId('case-pin-edit'));
    fireEvent.click(screen.getByTestId('case-pin-restore'));
    expect(onRestore).toHaveBeenCalledWith({ code: '1 + 19' });
    expect(updateEvalCase).not.toHaveBeenCalled();
  });
});
