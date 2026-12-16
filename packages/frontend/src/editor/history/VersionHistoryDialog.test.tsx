import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../lib/api/api';
import { VersionHistoryDialog } from './VersionHistoryDialog';
import { DEFAULT_NODE_SETTINGS, type FlowDefinition, type NodeInstance } from '../types';
import * as flows from '../../lib/api/flows';
import * as evals from '../../lib/api/evals';
import { MemoryRouter } from 'react-router';

/** Radix opens a DropdownMenu on pointerdown, not click (`FlowsPage.test.tsx`). */
function openDeleteMenu() {
  fireEvent.pointerDown(screen.getByRole('button', { name: 'Delete versions' }), {
    button: 0,
    pointerType: 'mouse',
  });
}

vi.mock('../../lib/api/flows', () => ({
  deleteFlowVersions: vi.fn(),
  listFlowVersionPage: vi.fn(),
  getFlowVersion: vi.fn(),
  rollbackFlowVersion: vi.fn(),
}));
vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: vi.fn(),
  triggerEvalRunOn: vi.fn(),
  getEvalRun: vi.fn(),
}));

const node = (id: string, overrides: Partial<NodeInstance> = {}): NodeInstance => ({
  id,
  type: 'tamtree.noop',
  type_version: 1,
  params: {},
  position: [0, 0],
  settings: DEFAULT_NODE_SETTINGS,
  credentials: {},
  ...overrides,
});

const def = (nodes: NodeInstance[]): FlowDefinition => ({
  api_version: 'tamtree.dev/v1',
  flow_type: 'pipeline',
  nodes,
  connections: [],
  nodes_in_order: nodes.map((n) => n.id),
});

const V1_DEF = def([node('a')]);
const V2_DEF = def([node('a'), node('b', { params: { name: 'Send email' } })]);

const versions: flows.FlowVersion[] = [
  {
    version: 2,
    status: 'published',
    eval_score: 0.94,
    published_by: 'user-1',
    published_at: '2026-07-10T10:00:00Z',
    created_at: '2026-07-10T10:00:00Z',
    active: true,
  },
  {
    version: 1,
    status: 'published',
    eval_score: null,
    published_by: null,
    published_at: '2026-07-01T10:00:00Z',
    created_at: '2026-07-01T10:00:00Z',
    active: false,
    note: 'First cut: refunds under 50 approve themselves',
  },
];

/** One page the way the server builds it: the live and the newest
 *  version pinned, the rest in `items`. */
function page(all: flows.FlowVersion[], next_before: number | null = null): flows.FlowVersionPage {
  const newest = Math.max(...all.map((v) => v.version));
  const pinned = all.filter((v) => v.active || v.version === newest);
  return { pinned, items: all.filter((v) => !pinned.includes(v)), next_before };
}

const ownSuite = {
  own: { suite: { id: 'suite-1', name: 'Tests' }, cases: [{ id: 'c1' }, { id: 'c2' }] },
  shared: [],
} as unknown as evals.FlowSuites;

function setup(
  overrides: Partial<Parameters<typeof VersionHistoryDialog>[0]> = {},
  withCases = false,
) {
  vi.mocked(flows.listFlowVersionPage).mockResolvedValue(page(versions));
  vi.mocked(evals.getFlowSuites).mockResolvedValue(
    withCases ? ownSuite : ({ own: null, shared: [] } as unknown as evals.FlowSuites),
  );
  vi.mocked(flows.getFlowVersion).mockImplementation((_id, version) =>
    Promise.resolve({
      ...versions.find((v) => v.version === version)!,
      definition: version === 2 ? V2_DEF : V1_DEF,
    }),
  );
  const props = {
    flowId: 'flow-1',
    currentDraft: null,
    onClose: vi.fn(),
    onRolledBack: vi.fn(),
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <VersionHistoryDialog {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return props;
}

afterEach(() => vi.clearAllMocks());

describe('VersionHistoryDialog', () => {
  it('renders the version list with plain-language status chips', async () => {
    setup();
    expect(await screen.findByRole('button', { name: /^v2/ })).toBeInTheDocument();
    expect(within(screen.getByRole('button', { name: /^v2/ })).getByText('Live')).toBeInTheDocument();
    // A plain published version carries no chip — only the ones that say something.
    expect(
      within(screen.getByRole('button', { name: /^v1/ })).queryByText('Published'),
    ).toBeNull();
    // Gate score shown when present.
    expect(screen.getByText('94%')).toBeInTheDocument();
    // The publisher's note, when there is one.
    expect(screen.getByTestId('version-note')).toHaveTextContent(
      'First cut: refunds under 50 approve themselves',
    );
  });

  it('renders diff entries when a version is selected', async () => {
    setup();
    fireEvent.click(await screen.findByRole('button', { name: /^v1/ }));
    // v1 diffed against the live version (v2) drops the "Send email" step.
    expect(await screen.findByText(/Removed step “Send email”/)).toBeInTheDocument();
  });

  it('republishes and fires onRolledBack + onClose', async () => {
    vi.mocked(flows.rollbackFlowVersion).mockResolvedValue({} as flows.StudioFlow);
    const props = setup();
    // The live version (selected first) can't be republished — the button
    // keeps its place, disabled, so the row doesn't shift; an older one can.
    await screen.findByRole('button', { name: /^v2/ });
    expect(screen.getByRole('button', { name: 'Republish v2' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /^v1/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Republish v1' }));
    expect(screen.getByText('Republish v1 through its gate?')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Republish v1' }));
    await waitFor(() => expect(flows.rollbackFlowVersion).toHaveBeenCalledWith('flow-1', 1));
    await waitFor(() => expect(props.onRolledBack).toHaveBeenCalledTimes(1));
    expect(props.onClose).toHaveBeenCalledTimes(1);
  });

  it('shows a friendly message when rollback is rejected with a 409', async () => {
    vi.mocked(flows.rollbackFlowVersion).mockRejectedValue(
      new ApiError(409, { code: 'conflict', message: 'not published' }),
    );
    const props = setup();
    fireEvent.click(await screen.findByRole('button', { name: /^v1/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Republish v1' }));
    fireEvent.click(screen.getByRole('button', { name: 'Republish v1' }));
    expect(await screen.findByText(/never passed its gate/)).toBeInTheDocument();
    expect(props.onRolledBack).not.toHaveBeenCalled();
  });

  /* Restore to draft publishes nothing, and any version is
     a source — the live one, and a gate-failed one (to fix it). */
  it('offers Restore to draft on every version, gate-failed included', async () => {
    vi.mocked(flows.listFlowVersionPage).mockResolvedValue(
      page([{ ...versions[0], version: 3, status: 'blocked', active: false }, ...versions]),
    );
    const onRestoreVersion = vi.fn().mockResolvedValue(undefined);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.mocked(evals.getFlowSuites).mockResolvedValue({ own: null } as unknown as evals.FlowSuites);
    vi.mocked(flows.getFlowVersion).mockResolvedValue({ ...versions[1], definition: V1_DEF });
    render(
      <QueryClientProvider client={client}>
        <VersionHistoryDialog
          flowId="flow-1"
          currentDraft={null}
          onClose={vi.fn()}
          onRolledBack={vi.fn()}
          onRestoreVersion={onRestoreVersion}
        />
      </QueryClientProvider>,
    );
    // The actions sit once, for the selected version — pick each in turn.
    for (const n of [3, 2, 1]) {
      fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^v${n}`) }));
      expect(screen.getByRole('button', { name: 'Restore to draft' })).toBeInTheDocument();
      // Republish keeps the published-only rule: not v3 (blocked), not v2 (live)
      // — shown disabled, in the same place.
      expect(screen.getByRole('button', { name: `Republish v${n}` })).toHaveProperty('disabled', n !== 1);
    }
  });

  it('restores a version into the draft after a confirm that says what is kept', async () => {
    const onRestoreVersion = vi.fn().mockResolvedValue(undefined);
    const props = setup({ onRestoreVersion, draftHasChanges: true, hasChildren: true });
    fireEvent.click(await screen.findByRole('button', { name: /^v1/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Restore to draft' }));
    const ask = screen.getByText(
      'Replace the draft with v1? Nothing is published. Your current draft is kept in Draft history. Child workflows keep their own drafts.',
    );
    fireEvent.click(within(ask.parentElement!).getByRole('button', { name: 'Restore to draft' }));
    await waitFor(() => expect(onRestoreVersion).toHaveBeenCalledWith(1));
    await waitFor(() => expect(props.onClose).toHaveBeenCalledTimes(1));
    expect(flows.rollbackFlowVersion).not.toHaveBeenCalled();
  });

  it('runs the flow’s own test cases on a version and says how they did', async () => {
    vi.mocked(evals.triggerEvalRunOn).mockResolvedValue({ id: 'er-1' } as evals.EvalRun);
    vi.mocked(evals.getEvalRun).mockResolvedValue({
      id: 'er-1',
      status: 'succeeded',
      flow_version: 1,
      results: [{ passed: true }, { passed: false }],
    } as unknown as evals.EvalRunDetail);
    setup({}, true);
    fireEvent.click(await screen.findByRole('button', { name: /^v1/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Run tests on v1' }));
    await waitFor(() => expect(evals.triggerEvalRunOn).toHaveBeenCalledWith('suite-1', 'flow-1', 1));
    expect(await screen.findByTestId('version-test-result')).toHaveTextContent(
      '1 of 2 passed on v1. View results',
    );
    expect(screen.getByRole('link', { name: 'View results' })).toHaveAttribute('href', '/evals/suite-1');
  });

  it('offers no test run when the flow has no test cases', async () => {
    setup();
    await screen.findByRole('button', { name: /^v2/ });
    expect(screen.queryByRole('button', { name: /Run tests on/ })).toBeNull();
  });

  it('disables Restore to draft on a version the draft already matches', async () => {
    setup({ onRestoreVersion: vi.fn(), currentDraft: V2_DEF });
    fireEvent.click(await screen.findByRole('button', { name: /^v2/ }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Restore to draft' })).toHaveProperty('disabled', true),
    );
    expect(screen.getByRole('button', { name: 'Restore to draft' })).toHaveAttribute(
      'title',
      'The draft already matches v2.',
    );
    // A version that differs from the draft can still be restored.
    fireEvent.click(screen.getByRole('button', { name: /^v1/ }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Restore to draft' })).toHaveProperty('disabled', false),
    );
  });

  it('offers no Restore when the caller cannot write the draft', async () => {
    setup();
    await screen.findByRole('button', { name: /^v2/ });
    expect(screen.queryByRole('button', { name: 'Restore to draft' })).toBeNull();
  });
  /* Published by default, Live and Latest pinned whatever
     the filter, the rest paged with Load older. */
  it('filters, pins the live and newest versions, and loads older ones', async () => {
    const older = { ...versions[1], version: 0 } as flows.FlowVersion;
    vi.mocked(flows.listFlowVersionPage)
      .mockResolvedValueOnce(page(versions, 1))
      .mockResolvedValueOnce({ pinned: [], items: [older], next_before: null });
    setup();
    expect(await screen.findByRole('button', { name: /^v2/ })).toBeInTheDocument();
    expect(flows.listFlowVersionPage).toHaveBeenCalledWith('flow-1', {
      status: 'published',
      before: null,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Load older' }));
    expect(await screen.findByRole('button', { name: /^v0/ })).toBeInTheDocument();
    expect(flows.listFlowVersionPage).toHaveBeenCalledWith('flow-1', {
      status: 'published',
      before: 1,
    });

    vi.mocked(flows.listFlowVersionPage).mockResolvedValue({
      pinned: [versions[0]],
      items: [],
      next_before: null,
    });
    fireEvent.change(screen.getByLabelText('Show'), { target: { value: 'gate_failed' } });
    expect(await screen.findByText('No other versions failed their gate.')).toBeInTheDocument();
    // The live version stays on top under any filter.
    expect(screen.getByRole('button', { name: /^v2/ })).toBeInTheDocument();
  });

  it('names the publisher, not their id', async () => {
    vi.mocked(flows.listFlowVersionPage).mockResolvedValueOnce(
      page([{ ...versions[0], published_by_name: 'Alice' }, versions[1]]),
    );
    setup();
    expect(await screen.findByText(/by Alice/)).toBeInTheDocument();
    expect(screen.queryByText(/user-1/)).toBeNull();
  });

  /* View opens the version on the canvas, read-only. */
  it('offers View on the selected version and hands the number to the page', async () => {
    const onViewVersion = vi.fn();
    setup({ onViewVersion });
    fireEvent.click(await screen.findByRole('button', { name: /^v1/ }));
    expect(screen.getAllByRole('button', { name: 'View' })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'View' }));
    expect(onViewVersion).toHaveBeenCalledWith(1);
  });

  /* Delete versions with their runs — this one, or everything before vN,
     from the panel's trash menu — behind a confirm that shows the server's preview. */
  it('deletes a version after a confirm that names the runs', async () => {
    const three = [
      { ...versions[0], version: 3 },
      { ...versions[1], version: 2, note: null },
      versions[1],
    ] as flows.FlowVersion[];
    vi.mocked(flows.listFlowVersionPage).mockResolvedValueOnce(page(three));
    vi.mocked(flows.deleteFlowVersions).mockImplementation((_id, numbers, preview) =>
      Promise.resolve({
        deleted: numbers.filter((n) => n !== 3),
        refused: numbers.includes(3) ? [{ version: 3, reason: 'it is live' }] : [],
        runs: 12,
        first_run_at: '2026-10-03T10:00:00Z',
        last_run_at: '2026-10-20T10:00:00Z',
        eval_runs: 1,
        preview: Boolean(preview),
      }),
    );
    setup({ canDelete: true });
    // The live version (selected first) can't be deleted.
    await screen.findByRole('button', { name: /^v3/ });
    openDeleteMenu();
    expect(await screen.findByRole('menuitem', { name: 'Delete v3' })).toHaveAttribute('data-disabled');
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    fireEvent.click(screen.getAllByRole('button', { name: /^v2/ })[0]);
    openDeleteMenu();
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete v2' }));

    const summary = await screen.findByTestId('version-delete-summary');
    expect(summary).toHaveTextContent('12 runs');
    expect(summary).toHaveTextContent('1 test run');
    expect(screen.getByRole('link', { name: 'View runs' })).toHaveAttribute(
      'href',
      '/runs?flow=flow-1',
    );
    expect(flows.deleteFlowVersions).toHaveBeenCalledWith('flow-1', [2], true);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(flows.deleteFlowVersions).toHaveBeenCalledWith('flow-1', [2]));
    expect(await screen.findByText('Deleted v2 and 12 runs.')).toBeInTheDocument();
  });

  it('offers to delete every version before one, and lists what stays and why', async () => {
    vi.mocked(flows.deleteFlowVersions).mockResolvedValue({
      deleted: [],
      refused: [{ version: 1, reason: 'it is the newest published version' }],
      runs: 0,
      first_run_at: null,
      last_run_at: null,
      eval_runs: 0,
      preview: true,
    });
    setup({ canDelete: true });
    await screen.findByRole('button', { name: /^v2/ });
    openDeleteMenu();
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete versions before v2' }));
    expect(await screen.findByText('Nothing here can be deleted')).toBeInTheDocument();
    expect(screen.getByTestId('version-delete-summary')).toHaveTextContent(
      'v1, it is the newest published version',
    );
    expect(flows.deleteFlowVersions).toHaveBeenCalledWith('flow-1', [1], true);
  });

  it('offers no deleting to someone who cannot write', async () => {
    setup();
    await screen.findByRole('button', { name: /^v2/ });
    expect(screen.queryByRole('button', { name: 'Delete versions' })).toBeNull();
  });
});
