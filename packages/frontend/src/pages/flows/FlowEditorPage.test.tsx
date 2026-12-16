import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { AUTOSAVE_DEBOUNCE_MS } from '../../editor/publish/SaveStatus';
import type { FlowDefinition, NodeManifest } from '../../editor/types';
import { DEFAULT_NODE_SETTINGS } from '../../editor/types';
import type { StudioFlow } from '../../lib/api/flows';
import { FlowEditorPage } from './FlowEditorPage';
import { withPermissions } from '../../test/permissions';

/** The band's own words, now that the read-only pill says "Read-only" too. */
const STRIP_TEXT = '[data-testid="canvas-mode-strip"] span';

const MANIFESTS: NodeManifest[] = [
  {
    name: 'tamtree.agent',
    display_name: 'Agent',
    description: 'Lead agent for a crew.',
    category: 'AI',
    kind: 'ai_root',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [{ name: 'agent_id', label: 'Agent', type: 'agent_reference' }],
  },
  {
    name: 'tamtree.manual_trigger',
    display_name: 'Manual trigger',
    description: 'Starts the flow.',
    category: 'Core',
    kind: 'trigger',
    inputs: [],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [],
  },
  {
    name: 'tamtree.set',
    display_name: 'Set fields',
    description: 'Sets fields.',
    category: 'Core',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [],
  },
];

function node(id: string, type: string): FlowDefinition['nodes'][number] {
  return {
    id,
    type,
    type_version: 1,
    params: {},
    position: [0, 0],
    settings: DEFAULT_NODE_SETTINGS,
    credentials: {},
  };
}

function flow(flowType: 'pipeline' | 'crew'): StudioFlow {
  const rootType = flowType === 'crew' ? 'tamtree.agent' : 'tamtree.manual_trigger';
  return {
    id: 'flow-1',
    name: flowType === 'crew' ? 'Support crew' : 'Nightly sync',
    flow_type: flowType,
    step_count: 0,
    definition: {
      api_version: 'tamtree.dev/v1',
      flow_type: flowType,
      nodes: [node('root_1', rootType)],
      connections: [],
      nodes_in_order: ['root_1'],
    } as unknown as FlowDefinition,
    published_version: 0,
    is_active: false,
    publish_status: 'idle',
    has_subworkflow_trigger: false,
    sub_workflow_ids: [],
    folder_id: null,
    description: null,
    tags: [],
    managed_by: null,
    created_at: '2026-07-18T00:00:00Z',
    updated_at: '2026-07-18T00:00:00Z',
  };
}

function codeManaged(flowType: 'pipeline' | 'crew' = 'pipeline'): StudioFlow {
  return { ...flow(flowType), managed_by: 'code' };
}

function crewMissingLead(): StudioFlow {
  return {
    ...flow('crew'),
    name: 'Crew without a lead',
    definition: {
      api_version: 'tamtree.dev/v1',
      flow_type: 'crew',
      nodes: [node('step_1', 'tamtree.set')],
      connections: [],
      nodes_in_order: ['step_1'],
    } as unknown as FlowDefinition,
  };
}

/* The editor loads the flow + node-types over fetch, and a crew mounts the chat
 * panel (bootstraps a conversation, opens SSE). Stub all three so the page
 * mounts in jsdom, plus ResizeObserver for React Flow. */
/** A run-plan row as `/run-plan` returns it. */
function planStep(
  nodeId: string,
  extra: Record<string, unknown> = {},
  available: string[] = ['run'],
): Record<string, unknown> {
  return {
    node_id: nodeId,
    node_type: 't',
    name: nodeId,
    how: 'run',
    from_run_id: null,
    side_effecting: available.includes('send'),
    mode: null,
    options: available.map((source) => ({ source, available: true, reason: null })),
    default: available[0],
    ...extra,
  };
}

/** The toolbar's Run… opens the run panel; its own button runs. */
async function runDraft() {
  fireEvent.click(await screen.findByRole('button', { name: /^Plan run$/ }));
  const go = await screen.findByTestId('run-plan-run');
  await waitFor(() => expect(go).toBeEnabled());
  fireEvent.click(go);
}

function stubApi(
  current: StudioFlow,
  /** Refuse the draft PUT with a real error body. */
  refusal?: { status: number; body: unknown },
  /** The workspace-level judge/models/policies state the Publish
   *  confirm gate reads. Defaults leave `mandatoryDependsOnUnusableJudge`
   *  false (no mandatory policy), so existing tests are unaffected. */
  guardrails?: { judgeProfile?: string | null; models?: unknown[]; policies?: unknown[] },
  /** Other flows the same session can navigate to (editor→editor keeps this
   *  page mounted, so a test can move between them). */
  others: StudioFlow[] = [],
  /** The runs the drawer's list view shows. */
  runs?: { runs?: unknown[] },
  /** Published versions' stored definitions, by version number. */
  versions: Record<number, FlowDefinition> = {},
) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const json = (body: unknown, status = 200) =>
        Promise.resolve(
          new Response(JSON.stringify(body), {
            status,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      if (url.endsWith('/api/node-types')) return json({ items: MANIFESTS });
      // An editor: the canvas takes the edit lock only for `draft:flows`.
      if (url.endsWith('/api/auth/me')) return json(withPermissions({ id: 'u1', role: 'editor' }));
      if (url.includes('/api/runs?'))
        return json({ items: runs?.runs ?? [], next_cursor: null });
      const other = others.find((candidate) => url.endsWith(`/api/flows/${candidate.id}`));
      if (other) return json(other);
      if (refusal && url.endsWith('/api/flows/flow-1') && init?.method === 'PUT')
        return json(refusal.body, refusal.status);
      if (url.endsWith('/api/flows/flow-1')) return json(current);
      const restored = /\/api\/flows\/flow-1\/versions\/(\d+)\/restore$/.exec(url);
      if (restored && init?.method === 'POST')
        return json({ ...current, definition: versions[Number(restored[1])] ?? current.definition });
      const version = /\/api\/flows\/flow-1\/versions\/(\d+)$/.exec(url);
      if (version && versions[Number(version[1])])
        return json({
          version: Number(version[1]),
          status: 'published',
          eval_score: null,
          published_by: null,
          published_at: '2026-07-18T00:00:00Z',
          created_at: '2026-07-18T00:00:00Z',
          active: true,
          definition: versions[Number(version[1])],
        });
      if (url.endsWith('/api/flows/flow-1/publish') && init?.method === 'POST')
        return json({ ...current, published_version: current.published_version + 1 });
      /* Every run but Test step plans in the run panel first.
         By default each step simply runs; a test that needs sources or a send
         stubs its own plan. */
      if (url.endsWith('/run-plan') && init?.method === 'POST')
        return json({ plan: (current.definition?.nodes ?? []).map((each) => planStep(each.id)) });
      // The run the click starts. `?run=` is written from this id, so the
      // fixture has to have one.
      if (url.endsWith('/test-run') && init?.method === 'POST')
        return json({ id: 'run-7', flow_id: current.id, status: 'running' }, 201);
      /* The pinned run's record, which the toolbar chip names it from —
         and which the guard checks belongs to this flow. `run-elsewhere` is
         the one that does not, so a test can walk that path. */
      /* Run view modes: a viewed run is drawn on the definition that ran.
         These fixtures' runs ran the flow as it stands; `run-missing` has no
         record of anything. */
      const ran = /\/api\/runs\/([\w-]+)\/definition$/.exec(url);
      if (ran) {
        if (ran[1] === 'run-missing' || ran[1] === 'run-unrecorded')
          return json({ error: { code: 'not_found', message: 'gone' } }, 404);
        /* `run-older` ran a definition the draft has since changed: one step's
           params differ, which is what puts to work. */
        if (ran[1] === 'run-older' && current.definition) {
          const drafted = current.definition;
          const nodes = drafted.nodes.map((node, index) =>
            index === drafted.nodes.length - 1
              ? { ...node, params: { ...node.params, changed_since: 'the run' } }
              : node,
          );
          return json({ source: 'snapshot', flow_version: 0, definition: { ...drafted, nodes } });
        }
        return json({ source: 'snapshot', flow_version: 0, definition: current.definition });
      }
      const pinned = /\/api\/runs\/([\w-]+)$/.exec(url);
      if (pinned) {
        if (pinned[1] === 'run-missing') return json({ error: { code: 'not_found', message: 'gone' } }, 404);
        return json({
          id: pinned[1],
          flow_id: pinned[1] === 'run-elsewhere' ? 'flow-99' : current.id,
          flow_version: 0,
          /* Bucket 1: a run this session did not start can be pinned in any
             state, and the editor's Stop has to reach the ones still going.
             `run-live-*` is one a schedule or a teammate started; `run-parked-*`
             is one sitting on an approval gate. */
          status: pinned[1].startsWith('run-live')
            ? 'running'
            : pinned[1].startsWith('run-parked')
              ? 'awaiting_human'
              : pinned[1].startsWith('run-failed')
                ? 'failed'
                : 'succeeded',
          trigger_type: 'manual',
          /* Bucket 4: a classified failure, as the worker records it. Only on
             `run-failed-*`, because the same column also holds a *cancel's*
             plain reason and the banner must never dress that up as a fault. */
          error: pinned[1].startsWith('run-failed')
            ? {
                code: 'workflow.step_failed',
                message: 'The API said 401.',
                node_id: 'step_1',
                attempt: 1,
              }
            : null,
          error_details: pinned[1].startsWith('run-failed-detailed')
            ? {
                ref: 'ERR-7f3a',
                context: {},
                exception_class: 'HTTPStatusError',
                message: '401 Unauthorized',
                traceback: 'Traceback (most recent call last):\n  ...',
                activity: 'run_step',
                attempt: 1,
                captured_at: '2026-07-18T00:00:05Z',
              }
            : null,
          created_at: '2026-07-18T00:00:00Z',
          started_at: '2026-07-18T00:00:00Z',
          completed_at: '2026-07-18T00:00:05Z',
          flow_name: current.name,
          step_count: 1,
          tokens_in: 0,
          tokens_out: 0,
          total_cost_usd: 0,
          trust_status: 'clean',
        });
      }
      if (url.endsWith('/api/conversations') && init?.method === 'POST')
        return json({ id: 'conv-1', flow_id: 'flow-1' }, 201);
      if (url.startsWith('/api/guardrails/judge-profile'))
        return json({ profile_name: guardrails?.judgeProfile ?? null });
      if (url.startsWith('/api/models')) return json({ items: guardrails?.models ?? [] });
      if (url.startsWith('/api/policies')) return json({ items: guardrails?.policies ?? [] });
      return json({ items: [] });
    }),
  );
  class FakeEventSource {
    addEventListener() {}
    close() {}
  }
  vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
}

/** ⌘S, once the editor is up — the save the bar no longer has a button for
 *  on a flow that autosaves. */
async function pressSave() {
  await screen.findByTestId('save-status');
  fireEvent.keyDown(document, { key: 's', metaKey: true });
}

function renderEditor() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/flows/flow-1/edit']}>
          <Routes>
            <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

// -- Focus mode ------------------------------------------------

describe('FlowEditorPage focus mode', () => {
  /** The toolbar as a docked 46px bar — the thing focus mode replaces with
   *  floating pills. Identified by the border it is the only thing to carry. */
  const dockedBar = () => document.querySelector('.border-b.border-line.bg-surface.px-3');

  it('lands in focus mode, with the toolbar floating instead of docked', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });
    expect(dockedBar()).toBeNull();
  });

  it('keeps every control that carries trust, rather than hiding it', async () => {
    // The objection to a canvas-only default: Publish, run state, the way
    // out and (once autosave lands) the save receipt lose their home. They are
    // floated, not hidden — that is the whole answer, so it is asserted.
    stubApi(flow('pipeline'));
    renderEditor();
    expect(await screen.findByRole('button', { name: 'Publish' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Plan run$/ })).toBeInTheDocument();
    expect(screen.getByTestId('save-status')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Workflows/ })).toBeInTheDocument();
  });

  it('restores the docked toolbar from the overflow menu, and remembers it', async () => {
    stubApi(flow('pipeline'));
    const { unmount } = renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });

    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: /Show the toolbar/ }));
    await waitFor(() => expect(dockedBar()).not.toBeNull());

    // Remembered per flow, so re-opening this one keeps the toolbar.
    unmount();
    stubApi(flow('pipeline'));
    renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });
    expect(dockedBar()).not.toBeNull();
  });

  it('remembers the choice per flow, not for the whole editor', async () => {
    stubApi(flow('pipeline'));
    const { unmount } = renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: /Show the toolbar/ }));
    await waitFor(() => expect(dockedBar()).not.toBeNull());
    unmount();

    // A different workflow has made no such choice, so it lands in focus mode.
    const second: StudioFlow = { ...flow('pipeline'), id: 'flow-2', name: 'Another' };
    stubApi(second, undefined, undefined, [second]);
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/flows/flow-2/edit']}>
            <Routes>
              <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole('button', { name: /^Plan run$/ });
    expect(dockedBar()).toBeNull();
  });
});

describe('FlowEditorPage run affordance (DoD-2)', () => {
  it('a pipeline offers Run', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    expect(await screen.findByRole('button', { name: /^Plan run$/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /try your crew/i })).not.toBeInTheDocument();
  });

  it('a crew offers Try your crew and never a Run', async () => {
    stubApi(flow('crew'));
    renderEditor();
    expect(await screen.findByRole('button', { name: /try your crew/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Plan run$/ })).not.toBeInTheDocument();
  });

  it('Try your crew focuses the crew chat input', async () => {
    stubApi(flow('crew'));
    renderEditor();
    const button = await screen.findByRole('button', { name: /try your crew/i });
    const input = await screen.findByPlaceholderText('Send a message…');
    expect(input).not.toHaveFocus();
    fireEvent.click(button);
    await waitFor(() => expect(input).toHaveFocus());
  });

  it('a crew with no Agent lead surfaces the fix in the header and blocks Publish (DoD-1)', async () => {
    stubApi(crewMissingLead());
    renderEditor();
    expect(await screen.findByText(/add an Agent to this crew/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Publish' })).toBeDisabled());
  });
});

/* as split them: the live-status
   chip says what is live, and Publish carries the count of changes waiting to
   go live — and is not offered when there are none. */
describe('FlowEditorPage version clarity', () => {
  function published(): StudioFlow {
    return { ...flow('pipeline'), published_version: 1 };
  }

  it('says the draft matches the live version when nothing has changed', async () => {
    const current = published();
    stubApi(current, undefined, undefined, [], undefined, { 1: current.definition as FlowDefinition });
    renderEditor();
    // Manual trigger only: the chip names no on/off state once the live version loads.
    expect(await screen.findByRole('button', { name: 'v1 live. Open live status' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Publish' })).toBeNull());
    expect(screen.queryByTestId('publish-change-count')).toBeNull();
  });

  it('counts how far the draft has moved from the live version', async () => {
    const current = published();
    const draft = current.definition as FlowDefinition;
    // v1 had one more step, wired to the trigger: one step and one connection.
    const v1 = {
      ...draft,
      nodes: [...draft.nodes, node('step_1', 'tamtree.set')],
      connections: [{ from_node: 'root_1', from_port: 'main', to_node: 'step_1', to_port: 'main' }],
      nodes_in_order: ['root_1', 'step_1'],
    } as FlowDefinition;
    stubApi(current, undefined, undefined, [], undefined, { 1: v1 });
    renderEditor();
    expect(await screen.findByTestId('publish-change-count')).toHaveTextContent('2');
  });

  it('discards the draft back to the live version, after a confirm, publishing nothing', async () => {
    const current = published();
    const draft = current.definition as FlowDefinition;
    const v1 = {
      ...draft,
      nodes: [...draft.nodes, node('step_1', 'tamtree.set')],
      nodes_in_order: ['root_1', 'step_1'],
    } as FlowDefinition;
    stubApi(current, undefined, undefined, [], undefined, { 1: v1 });
    renderEditor();
    expect(await screen.findByTestId('publish-change-count')).toHaveTextContent('1');
    fireEvent.pointerDown(screen.getByRole('button', { name: /v1 live.*Open live status/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(screen.getByRole('menuitem', { name: 'Discard draft (reset to v1)…' }));
    expect(screen.getByText(/Nothing is published\. Your current draft is kept in Draft history/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }));
    await waitFor(() =>
      expect(
        vi.mocked(fetch).mock.calls.some(
          ([input, init]) =>
            String(input).endsWith('/api/flows/flow-1/versions/1/restore') && init?.method === 'POST',
        ),
      ).toBe(true),
    );
    expect(
      vi.mocked(fetch).mock.calls.some(([input]) => String(input).endsWith('/publish')),
    ).toBe(false);
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Discard changes' })).not.toBeInTheDocument(),
    );
  });

  it('says an unpublished flow is not published', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    expect(await screen.findByTestId('live-status-chip')).toHaveTextContent('Not published yet');
    expect(screen.getByRole('button', { name: 'Publish' })).toHaveTextContent('Publish…');
  });
});

/* One editor at a time. While another tab holds the
   flow's edit lock the canvas is read-only and says who; a draft write the
   server refuses with 423 turns it read-only the same way. */
describe('FlowEditorPage edit lock', () => {
  const alice = (stale = false) => ({
    held: false,
    holder: { user_id: 'u2', name: 'Alice' },
    acquired_at: '2026-10-25T10:00:00Z',
    renewed_at: '2026-10-25T10:00:00Z',
    stale,
  });
  /** Answer the lock routes with `lock`, everything else as `stubApi` does. */
  function serveLock(lock: unknown) {
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL, init?: RequestInit) =>
      /\/edit-lock(\/take-over)?$/.test(String(input))
        ? Promise.resolve(
            new Response(JSON.stringify(lock), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
          )
        : base(input, init),
    );
  }

  it('is read-only while someone else is editing, and names them', async () => {
    stubApi(flow('pipeline'));
    serveLock(alice());
    renderEditor();
    const band = await screen.findByTestId('edit-lock-band');
    expect(band).toHaveTextContent('Alice is editing · read-only');
    // Not stale, and this viewer isn't an admin: nothing to take over yet.
    expect(screen.getByRole('button', { name: 'Take over editing' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeDisabled();
    expect(screen.getByRole('button', { name: /^Plan run$/ })).toBeDisabled();
    // Every draft write from this tab carries its session, so the server can tell.
    const acquire = vi
      .mocked(fetch)
      .mock.calls.find(([input]) => String(input).endsWith('/api/flows/flow-1/edit-lock'));
    expect((acquire?.[1]?.headers as Record<string, string>)['X-Tamtree-Edit-Session']).toBeTruthy();
  });

  it('offers Take over once the holder has stopped, and edits again after it', async () => {
    stubApi(flow('pipeline'));
    serveLock(alice(true));
    renderEditor();
    const takeOver = await screen.findByRole('button', { name: 'Take over editing' });
    expect(takeOver).toBeEnabled();
    serveLock({ ...alice(), held: true, holder: { user_id: 'u1', name: 'Me' } });
    fireEvent.click(takeOver);
    await waitFor(() => expect(screen.queryByTestId('edit-lock-band')).not.toBeInTheDocument());
    expect(
      vi.mocked(fetch).mock.calls.some(
        ([input, init]) => String(input).endsWith('/edit-lock/take-over') && init?.method === 'POST',
      ),
    ).toBe(true);
  });

  it('goes read-only when a save is refused because someone else took the lock', async () => {
    stubApi(flow('pipeline'), {
      status: 423,
      body: {
        error: {
          code: 'locked',
          message: 'Alice is editing this workflow',
          detail: { locked_by: { user_id: 'u2', name: 'Alice' }, renewed_at: '2026-10-25T10:00:00Z', stale: false },
        },
      },
    });
    renderEditor();
    await pressSave();
    expect(await screen.findByTestId('edit-lock-band')).toHaveTextContent('Alice is editing');
  });
});

/* The stale-save backstop. A save names the draft
   revision it started from; one refused 409 `stale_draft` (a push, an import,
   an API save landed since) asks the author before anything is overwritten. */
describe('FlowEditorPage stale draft', () => {
  const puts = () =>
    vi
      .mocked(fetch)
      .mock.calls.filter(
        ([input, init]) => String(input).endsWith('/api/flows/flow-1') && init?.method === 'PUT',
      )
      .map(([, init]) => JSON.parse(String(init?.body)) as Record<string, unknown>);

  it('names the revision the canvas started from on every save', async () => {
    stubApi({ ...flow('pipeline'), draft_revision_id: 'rev-1' });
    renderEditor();
    await pressSave();
    await waitFor(() => expect(puts().length).toBeGreaterThan(0));
    expect(puts()[0].base_revision_id).toBe('rev-1');
  });

  it('asks before overwriting a draft someone else changed, and overwrites on request', async () => {
    stubApi({ ...flow('pipeline'), draft_revision_id: 'rev-1' }, {
      status: 409,
      body: {
        error: {
          code: 'stale_draft',
          message: 'the draft changed since you opened it',
          detail: { revision_id: 'rev-9', source: 'push', changed_by: null, changed_at: '2026-10-25T10:00:00Z' },
        },
      },
    });
    renderEditor();
    await pressSave();
    const band = await screen.findByTestId('stale-draft-band');
    expect(band).toHaveTextContent('Pushed from code');
    expect(band).toHaveTextContent('your changes aren’t saved yet');

    fireEvent.click(screen.getByRole('button', { name: 'Overwrite' }));
    await waitFor(() => expect(puts().at(-1)?.base_revision_id).toBe('rev-9'));
  });
});

/* Which execution the editor is showing lives in `?run=`.

   It used to be `run?.runId ?? latestRunId`: a derived fallback nobody could
   see, set or link to. So a test run followed by a schedule firing left the
   reader looking at the wrong execution, and every "Open workflow" link from a
   run page landed them on some *other* run without saying so. What is asserted
   here is the rule that replaces it — the user writes the run id, nothing else
   ever does. */
describe('FlowEditorPage run identity', () => {
  /** The URL the page is actually on, as a testable node. */
  function LocationProbe() {
    return <span data-testid="search">{useLocation().search}</span>;
  }

  function renderAt(entry: string) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={[entry]}>
            <Routes>
              <Route
                path="/flows/:id/edit"
                element={
                  <>
                    <FlowEditorPage />
                    <LocationProbe />
                  </>
                }
              />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
  }

  const search = () => screen.getByTestId('search').textContent;

  it('opens in build mode, showing no run at all', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit');
    await screen.findByRole('button', { name: /^Plan run$/ });
    // No substitute run: the flow's most recent execution is not silently
    // adopted, so there is nothing here claiming to be what you are looking at.
    expect(search()).toBe('');
    expect(screen.queryByRole('region', { name: 'Run' })).toBeNull();
    // What build mode has instead is the list — somewhere to *choose* a
    // run, which is the honest replacement for one being chosen for you.
    expect(await screen.findByRole('region', { name: 'Runs' })).toBeInTheDocument();
  });

  function listedRun(id: string, created: string) {
    return {
      id,
      flow_id: 'flow-1',
      flow_version: 0,
      status: 'succeeded',
      error: null,
      created_at: created,
      started_at: created,
      completed_at: created,
      flow_name: 'Nightly sync',
      trigger_type: 'manual',
      step_count: 2,
      tokens_in: 0,
      tokens_out: 0,
      total_cost_usd: 0,
      trust_status: 'clean',
    };
  }

  /* Stepping between runs, over the page the list already loaded, and
     deliberately with no "Run 12 of 248": there is no honest denominator under
     a keyset list, and an invented one is worse than none. */
  it('steps to the newer and older run, and stops at the ends', async () => {
    stubApi(flow('pipeline'), undefined, undefined, [], {
      runs: [
        listedRun('01a00f00-0000-7000-8000-000000cccccc', '2026-08-17T11:00:00Z'),
        listedRun('01a00f00-0000-7000-8000-000000bbbbbb', '2026-08-17T10:00:00Z'),
        listedRun('01a00f00-0000-7000-8000-000000aaaaaa', '2026-08-17T09:00:00Z'),
      ],
    });
    renderAt('/flows/flow-1/edit?run=01a00f00-0000-7000-8000-000000bbbbbb');

    /* The accessible names are `RunSwitcher`'s, which this header now
       mounts instead of its own pair. "Newer run" rather than "Newer": the
       control is read out of context by a screen reader, where a bare
       comparative names nothing. */
    const newer = await screen.findByRole('button', { name: 'Newer run' });
    const older = screen.getByRole('button', { name: 'Older run' });
    expect(newer).toBeEnabled();
    expect(older).toBeEnabled();
    // No denominator anywhere: the list is keyset and has no total to count to.
    expect(screen.queryByText(/of \d+/)).toBeNull();

    fireEvent.click(newer);
    await waitFor(() => expect(search()).toBe('?run=01a00f00-0000-7000-8000-000000cccccc'));
    // The newest run has nothing newer, and the button says so rather than
    // disappearing — a control that comes and goes is harder to trust.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Newer run' })).toBeDisabled());
  });

  it('Escape with a run open goes back to the list', async () => {
    stubApi(flow('pipeline'), undefined, undefined, [], {
      runs: [listedRun('01a00f00-0000-7000-8000-000000aaaaaa', '2026-08-17T09:00:00Z')],
    });
    renderAt('/flows/flow-1/edit?run=01a00f00-0000-7000-8000-000000aaaaaa');
    await screen.findByRole('region', { name: 'Run' });

    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(search()).toBe(''));
  });

  /* The drawer's two views, and the one piece of state behind them. */
  it('walks list → run → list, and the URL says where you are the whole way', async () => {
    stubApi(flow('pipeline'), undefined, undefined, [], {
      runs: [
        {
          id: '01a00f00-0000-7000-8000-000000aaaaaa',
          flow_id: 'flow-1',
          flow_version: 0,
          status: 'succeeded',
          error: null,
          created_at: '2026-08-17T09:00:00Z',
          started_at: '2026-08-17T09:00:00Z',
          completed_at: '2026-08-17T09:00:02Z',
          flow_name: 'Nightly sync',
          trigger_type: 'manual',
          step_count: 2,
          tokens_in: 0,
          tokens_out: 0,
          total_cost_usd: 0,
          trust_status: 'clean',
        },
      ],
    });
    renderAt('/flows/flow-1/edit');

    // The drawer opens collapsed when the URL pins no run — a header bar, not
    // the list itself (see FlowCanvas's `useRunDrawer` call).
    fireEvent.click(await screen.findByRole('button', { name: 'Show run drawer' }));

    fireEvent.click((await screen.findByText('#aaaaaa')).closest('tr') as HTMLElement);
    await waitFor(() => expect(search()).toBe('?run=01a00f00-0000-7000-8000-000000aaaaaa'));
    expect(await screen.findByRole('region', { name: 'Run' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
    await waitFor(() => expect(search()).toBe(''));
    expect(await screen.findByRole('region', { name: 'Runs' })).toBeInTheDocument();
  });

  it('pressing Run names the run it started, and keeps the params already there', async () => {
    stubApi(flow('pipeline'));
    /* Not `?node=`: an open step's drawer carries its own run controls and
       the floating Run pill steps aside (Step Workbench). */
    renderAt('/flows/flow-1/edit?from=share');
    await runDraft();
    // In edit mode: the run is of the draft on screen (run view modes).
    await waitFor(() => expect(search()).toBe('?from=share&run=run-7&mode=edit'));
  });

  /* Never substitute. The failure mode this replaces is the whole bug in
     miniature: a `?run=` that could not be honoured used to fall through to
     "the flow's latest run", so a purged or mistyped link showed the reader
     *a* run and let them believe it was the one they asked for. */
  it('drops a run that no longer exists, and says so rather than showing another', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-missing');
    expect(await screen.findByText('That run is no longer available.')).toBeInTheDocument();
    await waitFor(() => expect(search()).toBe(''));
    expect(screen.queryByRole('region', { name: 'Run' })).toBeNull();
  });

  it('drops a run belonging to another workflow, and names that as the reason', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-elsewhere');
    expect(
      await screen.findByText('That run belongs to a different workflow.'),
    ).toBeInTheDocument();
    await waitFor(() => expect(search()).toBe(''));
  });

  it('honours a run handed in by a link, and never replaces it with another', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-from-a-link');
    // A run from a link is viewed as it ran — the canvas says so.
    expect(await screen.findByTestId('canvas-mode-strip')).toHaveAttribute('data-mode', 'run-view');
    // The flow's latest run is fetched (the tiles' telemetry still reads
    // it) but it does not get to decide what the editor is showing.
    await waitFor(() =>
      expect((globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls).toContainEqual(
        expect.arrayContaining([expect.stringContaining('/api/runs?flow_id=flow-1')]),
      ),
    );
    expect(search()).toBe('?run=run-from-a-link');
  });
});

/* (Bucket 1) — Stop reaches any pinned run, not only the one this session
   started. `cancelRun` is at the `_EDITOR` rung like everything else here, so
   there was never a permissions reason for the gap; the button was simply
   wired to `progress.runId`. */
/* Run view modes: a past run is viewed read-only on the definition that ran;
   editing the draft with its data is a mode of its own, said in the URL. */
describe('FlowEditorPage run view modes', () => {
  function LocationProbe() {
    return <span data-testid="search">{useLocation().search}</span>;
  }

  function renderAt(entry: string) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={[entry]}>
            <Routes>
              <Route
                path="/flows/:id/edit"
                element={
                  <>
                    <FlowEditorPage />
                    <LocationProbe />
                  </>
                }
              />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
  }

  const search = () => screen.getByTestId('search').textContent;

  it('views a linked run read-only: no Save, no Data from', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-1');
    expect(await screen.findByText('Read-only', { selector: STRIP_TEXT })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
    expect(screen.queryByTestId('save-status')).toBeNull();
    expect(screen.queryByText('Data from')).toBeNull();
    expect(screen.queryByTestId('editing-with-run')).toBeNull();
  });

  it('goes from viewing to the draft with the run’s data, and back', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-1');
    await screen.findByText('Read-only', { selector: STRIP_TEXT });

    // Run view is read-only — the mode chip, no live chip, no ⋯.
    expect(await screen.findByTestId('mode-chip')).toHaveTextContent(/Run #\w+ · .*read-only/);
    expect(screen.queryByTestId('live-status-chip')).toBeNull();
    expect(screen.queryByRole('button', { name: 'More actions' })).toBeNull();
    // Its primary is Edit with this data, beside the band's switch.
    fireEvent.click(await screen.findByTestId('toolbar-edit-with-data'));
    await waitFor(() => expect(search()).toBe('?run=run-1&mode=edit'));
    // Run-data: its own chip, and the run control plans a re-run.
    expect(await screen.findByTestId('mode-chip')).toHaveAttribute('data-mode', 'run-data');
    expect(await screen.findByRole('button', { name: /^Plan re-run$/ })).toBeInTheDocument();
    expect(await screen.findByTestId('save-status')).toBeInTheDocument();
    expect(screen.queryByText('Read-only')).toBeNull();
    // The run is named once, as the data — no separate "using data from" label.
    expect(screen.queryByText(/using data from run/)).toBeNull();

    fireEvent.click(await screen.findByRole('button', { name: 'As it ran' }));
    await waitFor(() => expect(search()).toBe('?run=run-1'));
    expect(await screen.findByText('Read-only', { selector: STRIP_TEXT })).toBeInTheDocument();
  });

  it('offers Save as test case in Save’s place while viewing a finished run', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-1');
    fireEvent.click(await screen.findByRole('button', { name: 'Save as test case' }));
    expect(
      await screen.findByRole('dialog', { name: 'Save this run as a test case' }),
    ).toBeInTheDocument();
  });

  it('offers no Save as test case for a run still going', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-live-1');
    await screen.findByText('Read-only', { selector: STRIP_TEXT });
    expect(screen.queryByRole('button', { name: 'Save as test case' })).toBeNull();
  });

  it('draws the draft with an older run’s data without looping (a step changed since)', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-older&mode=edit');
    // Before the fix this mount hit "Maximum update depth exceeded" and blanked.
    expect(await screen.findByTestId('save-status')).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(screen.getByTestId('save-status')).toBeInTheDocument();
  });

  it('shuts the run panel when the run is viewed as it ran, and leaves it shut', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-1&mode=edit');
    fireEvent.click(await screen.findByRole('button', { name: /^Plan re-run$/ }));
    expect(await screen.findByTestId('run-plan-panel')).toBeInTheDocument();

    fireEvent.click(await screen.findByRole('button', { name: 'As it ran' }));
    await waitFor(() => expect(search()).toBe('?run=run-1'));
    await waitFor(() => expect(screen.queryByTestId('run-plan-panel')).toBeNull());

    // The toolbar's primary in run view, beside the band's switch.
    fireEvent.click(await screen.findByTestId('toolbar-edit-with-data'));
    await waitFor(() => expect(search()).toBe('?run=run-1&mode=edit'));
    expect(screen.queryByTestId('run-plan-panel')).toBeNull();
  });

  /* With a past run as Data from, running the whole draft again would only
     repeat that run: Run… starts on the first step after the trigger, plans
     against the run, and Start at offers steps only. */
  it('starts Run… after the trigger when the data is a past run', async () => {
    const withStep = flow('pipeline');
    withStep.definition = {
      ...withStep.definition!,
      nodes: [...withStep.definition!.nodes, node('step_1', 'tamtree.set')],
      connections: [{ from_node: 'root_1', to_node: 'step_1' }],
      nodes_in_order: ['root_1', 'step_1'],
    } as unknown as FlowDefinition;
    stubApi(withStep);
    renderAt('/flows/flow-1/edit?run=run-1&mode=edit');
    fireEvent.click(await screen.findByRole('button', { name: /^Plan re-run$/ }));
    const panel = await screen.findByTestId('run-plan-panel');
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    await waitFor(() =>
      expect(
        fetchMock.mock.calls
          .filter(([input]) => String(input).endsWith('/run-plan'))
          .map(([, init]) => JSON.parse(String((init as RequestInit).body))),
      ).toContainEqual(expect.objectContaining({ start_node_id: 'step_1', scope: 'from', source_run_id: 'run-1' })),
    );
    expect(within(panel).getByRole('heading')).toHaveTextContent('Run from step_1');
    /* The open panel's run button is the only filled one. */
    const toolbarRun = screen.getByRole('button', { name: /^Plan re-run$/ });
    expect(toolbarRun).toHaveAttribute('aria-pressed', 'true');
    expect(toolbarRun).not.toHaveClass('bg-brand-solid');
    fireEvent.click(within(panel).getByRole('combobox', { name: 'Start at' }));
    expect(await screen.findByRole('option', { name: 'step_1' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /whole draft/ })).toBeNull();
  });

  /* Start at lists every step, and grays out one the run
     can't start on without running a step before it, saying which. */
  it('grays out a start that needs a step the run did not record', async () => {
    const twoSteps = flow('pipeline');
    twoSteps.definition = {
      ...twoSteps.definition!,
      nodes: [...twoSteps.definition!.nodes, node('step_1', 'tamtree.set'), node('step_2', 'tamtree.set')],
      connections: [
        { from_node: 'root_1', to_node: 'step_1' },
        { from_node: 'step_1', to_node: 'step_2' },
      ],
      nodes_in_order: ['root_1', 'step_1', 'step_2'],
    } as unknown as FlowDefinition;
    stubApi(twoSteps);
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const base = fetchMock.getMockImplementation() as (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith('/run-plan') && init?.method === 'POST'
        ? Promise.resolve(
            new Response(
              JSON.stringify({
                plan: [planStep('root_1', { how: 'recorded', default: 'reuse' }), planStep('step_1'), planStep('step_2')],
                blocked: null,
                starts: [{ node_id: 'step_2', reason: 'no_saved_output', step: 'step_1' }],
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        : base(input, init),
    );
    renderAt('/flows/flow-1/edit?run=run-1&mode=edit');
    fireEvent.click(await screen.findByRole('button', { name: /^Plan re-run$/ }));
    const panel = await screen.findByTestId('run-plan-panel');
    await waitFor(() => expect(within(panel).getByTestId('run-plan-run')).toBeEnabled());
    fireEvent.click(within(panel).getByRole('combobox', { name: 'Start at' }));
    expect(await screen.findByRole('option', { name: /step_1/ })).not.toHaveAttribute('aria-disabled');
    const blocked = screen.getByRole('option', { name: /step_2/ });
    expect(blocked).toHaveAttribute('aria-disabled', 'true');
    expect(blocked).toHaveTextContent('needs step_1');
  });

  it('opens straight into editing when the link says so', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-1&mode=edit');
    expect(await screen.findByTestId('save-status')).toBeInTheDocument();
    expect(screen.queryByText('Read-only')).toBeNull();
  });

  it('shows a run with no record of what ran without a canvas, and keeps it', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-unrecorded');
    expect(await screen.findByText('This run can’t be drawn')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open run details' })).toHaveAttribute(
      'href',
      '/runs/run-unrecorded',
    );
    // Never refused: the link still names the run.
    expect(search()).toBe('?run=run-unrecorded');
  });

  /* Crew run view: a crew run has one face. Its run button is always a
     new chat, so "Edit with this data" has nothing to re-run — the link is
     read as the view, and neither switch nor toolbar offers the other face. */
  it('reads a crew run’s edit link as the view, with no Edit with this data', async () => {
    stubApi(flow('crew'));
    renderAt('/flows/flow-1/edit?run=run-1&mode=edit');
    await waitFor(() => expect(search()).toBe('?run=run-1'));
    expect(await screen.findByText('Read-only', { selector: STRIP_TEXT })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit with this data' })).toBeNull();
    expect(screen.queryByTestId('toolbar-edit-with-data')).toBeNull();
    expect(screen.queryByRole('button', { name: 'As it ran' })).toBeNull();
  });

  /* What changed since this crew ran is said from the view. A draft run
     has no version to restore, so only the differences are offered. */
  it('says what changed since a crew run, from its one view', async () => {
    stubApi(flow('crew'));
    renderAt('/flows/flow-1/edit?run=run-older');
    expect(await screen.findByText('1 change since this run')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show differences' }));
    expect(await screen.findByRole('dialog', { name: 'Differences from the run' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Restore this crew' })).toBeNull();
  });
});

describe('FlowEditorPage stopping a pinned run', () => {
  function renderAt(entry: string) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={[entry]}>
            <Routes>
              <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
  }

  /** The cancel POST the page fired, if any. */
  const cancelled = () =>
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
      ([input, init]) =>
        (init as RequestInit | undefined)?.method === 'POST' &&
        String(input).includes('/cancel'),
    );

  it('offers Stop for a run someone else started, and confirms before firing', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-live-1');

    const stop = await screen.findByRole('button', { name: 'Stop' });
    fireEvent.click(stop);

    // A bare click is defensible for the run you started ten seconds ago
    // and is not for a schedule's.
    expect(await screen.findByText('Stop this run?')).toBeTruthy();
    expect(cancelled()).toBeUndefined();

    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(cancelled()).toBeTruthy());
    expect(String(cancelled()![0])).toContain('/api/runs/run-live-1/cancel');
  });

  it('offers Stop for a run parked on a gate', async () => {
    // `awaiting_human` is in flight, not terminal — the run has stopped and is
    // waiting, and stopping it for good is a thing a person may well want.
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-parked-1');
    expect(await screen.findByRole('button', { name: 'Stop' })).toBeTruthy();
  });

  it('offers no Stop for a run that has already finished', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-done-1');
    // Run view has no ⋯; its primary is Edit with this data.
    await screen.findByTestId('toolbar-edit-with-data');
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
  });
});

/**
 * Bucket 4 — the run-level verdict, in the editor's drawer.
 *
 * The drawer has always shown *where* a run failed: the tree opens itself on
 * the step that threw and the pane prints its trace. What it never showed is
 * whose fault it was, which is the question an operator debugging someone
 * else's workflow arrives with.
 */
describe('FlowEditorPage run failure banner', () => {
  /* The third copy of this helper in this file, matching the two above it —
     each describe stubs a different API shape and owns its own client. */
  function renderAt(entry: string) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={[entry]}>
            <Routes>
              <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
  }

  it('names the blame for a pinned failed run', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-failed-1');

    const banner = await screen.findByTestId('run-failure-banner');
    expect(banner.getAttribute('data-category')).toBe('workflow');
    // The worker's own sentence, which for a tenant fault is domain language.
    expect(within(banner).getByTestId('run-failure-message').textContent).toContain('401');
  });

  it('reveals the failed step in place rather than navigating away', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-failed-1');

    const banner = await screen.findByTestId('run-failure-banner');
    // The editor owns the canvas: an "Open the step" link here would reload the
    // page the reader is already on.
    expect(within(banner).queryByRole('link', { name: /open the step/i })).toBeNull();
    expect(within(banner).getByTestId('run-failure-focus-step')).toBeTruthy();
  });

  it('carries the operator capture, collapsed, where the deployment serves it', async () => {
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-failed-detailed-1');

    const details = await screen.findByTestId('run-failure-details');
    expect((details as HTMLDetailsElement).open).toBe(false);
  });

  it('says nothing about a run that finished, or one that was cancelled', async () => {
    // Both leave `error` shaped differently — succeeded leaves it null, and a
    // cancel's reason is not a classified fault. Neither earns a banner.
    stubApi(flow('pipeline'));
    renderAt('/flows/flow-1/edit?run=run-done-1');
    // Run view has no ⋯; its primary is Edit with this data.
    await screen.findByTestId('toolbar-edit-with-data');
    expect(screen.queryByTestId('run-failure-banner')).toBeNull();
  });
});

describe('FlowEditorPage test data', () => {
  /** A flow whose trigger carries a fixture — the one place a payload is
   *  stored now that the run control keeps no copy of its own. */
  function withFixture(json: Record<string, unknown>): StudioFlow {
    const base = flow('pipeline');
    return {
      ...base,
      definition: {
        ...base.definition,
        pinned_data: { root_1: [{ json }] },
      } as unknown as FlowDefinition,
    };
  }

  /** The flow's Default test case, holding the trigger's test data —
   *  where a draft trigger pin lands once the editor opens. */
  function withDefaultCase(json: Record<string, unknown>) {
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const base = fetchMock.getMockImplementation() as (
      input: RequestInfo | URL,
      init?: RequestInit,
    ) => Promise<Response>;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/api/flows/flow-1/eval-suites')) {
        const body = {
          own: {
            suite: { id: 's1', name: 'Tests', kind: 'flow_tests' },
            cases: [
              {
                id: 'case-default',
                suite_id: 's1',
                name: 'Default',
                input: {},
                assertions: [],
                weight: 1,
                source: 'manual',
                source_run_id: null,
                fixture: { v: 1, scope: { kind: 'flow' }, trigger: { node: 'root_1', items: [{ json }] } },
                last: null,
              },
            ],
            run_only: false,
            threshold: null,
          },
          gates: [],
        };
        return Promise.resolve(
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return base(input, init);
    });
  }

  /** The body of the POST …/test-run the page fired, if any. */
  function testRunBody(): unknown {
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const call = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith('/api/flows/flow-1/test-run') &&
        (init as RequestInit | undefined)?.method === 'POST',
    );
    const body = (call?.[1] as RequestInit | undefined)?.body;
    return typeof body === 'string' ? JSON.parse(body) : undefined;
  }

  /* A trigger's pin is the values typed on its
     panel. It stays in the draft (only step pins move into the Default case),
     and a run with no case picked sends it as the input. */
  it('keeps a trigger’s typed values and runs with them when no case is picked', async () => {
    stubApi(withFixture({ topic: 'the water cycle' }));
    renderEditor();

    await runDraft();

    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    await waitFor(() =>
      expect(fetchMock.mock.calls).toContainEqual(
        expect.arrayContaining([expect.stringContaining('/test-run')]),
      ),
    );
    expect((testRunBody() as { input?: unknown } | undefined)?.input).toEqual({
      topic: 'the water cycle',
    });
    expect(
      fetchMock.mock.calls.some(([input]) => String(input).endsWith('/default-from-pins')),
    ).toBe(false);
  });

  /* Evals-only test data: test data lives in test cases. With nothing picked,
     a run carries none — a case named "Default" is an ordinary case, used
     only when picked. */
  it('starts a run with no test data when no case is picked, Default case or not', async () => {
    stubApi(flow('pipeline'));
    withDefaultCase({ topic: 'the water cycle' });
    renderEditor();

    await runDraft();

    await waitFor(() =>
      expect((globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls).toContainEqual(
        expect.arrayContaining([expect.stringContaining('/test-run')]),
      ),
    );
    // Every editor run is guarded; all dry by default.
    expect(testRunBody()).toEqual({ dry_run: true });
  });

  it('starts the run from the case chosen in Test with', async () => {
    stubApi(flow('pipeline'));
    withDefaultCase({ topic: 'default' });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/flows/flow-1/edit?case=case-7']}>
            <Routes>
              <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );

    await runDraft();

    // The case brings its own live list (the server adds it); the session's is not sent.
    await waitFor(() => expect(testRunBody()).toEqual({ case_id: 'case-7', dry_run: true }));
  });

  /* Sending is a row's choice in the run panel, never a
     mode or a session setting. Nothing starts until the panel's own button. */
  function withPlan(plan: Record<string, unknown>[]) {
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const base = fetchMock.getMockImplementation() as (
      input: RequestInfo | URL,
      init?: RequestInit,
    ) => Promise<Response>;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith('/run-plan')
        ? Promise.resolve(
            new Response(JSON.stringify({ plan }), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
          )
        : base(input, init),
    );
  }

  it('plans the draft in the run panel and sends only the rows chosen to send', async () => {
    stubApi(flow('pipeline'));
    withPlan([planStep('voice', { name: 'HTTP Request', target: 'POST openrouter.ai' }, ['preview', 'send'])]);
    renderEditor();

    fireEvent.click(await screen.findByRole('button', { name: /^Plan run$/ }));
    const panel = await screen.findByTestId('run-plan-panel');
    expect(testRunBody()).toBeUndefined();
    expect(await within(panel).findByTestId('run-plan-totals')).toHaveTextContent('No live sends');

    fireEvent.pointerDown(within(panel).getByTestId('run-plan-source'), { button: 0, ctrlKey: false });
    fireEvent.click(within(await screen.findByRole('menu')).getByText('Send'));
    const go = within(panel).getByTestId('run-plan-run');
    await waitFor(() => expect(go).toHaveTextContent('Run draft · 1 send'));
    await waitFor(() => expect(go).toBeEnabled());
    fireEvent.click(go);
    await waitFor(() => expect(testRunBody()).toEqual({ dry_run: true, live: ['voice'] }));
  });

  it('offers no later start with no data: nothing could stand in before it', async () => {
    stubApi(flow('pipeline'));
    withPlan([planStep('voice', { name: 'HTTP Request', target: 'POST openrouter.ai' }, ['preview', 'send'])]);
    renderEditor();

    fireEvent.click(await screen.findByRole('button', { name: /^Plan run$/ }));
    const panel = await screen.findByTestId('run-plan-panel');
    expect(within(panel).getByTestId('run-plan-start')).toHaveTextContent('The trigger');
    expect(within(panel).queryByRole('combobox', { name: 'Start at' })).toBeNull();
  });

  it('toggles the run panel from the toolbar', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    const toggle = await screen.findByRole('button', { name: /^Plan run$/ });
    fireEvent.click(toggle);
    expect(await screen.findByTestId('run-plan-panel')).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.queryByTestId('run-plan-panel')).toBeNull());
  });

  it('sends no payload when the trigger has no test data', async () => {
    stubApi(flow('pipeline'));
    renderEditor();

    await runDraft();

    await waitFor(() =>
      expect((globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls).toContainEqual(
        expect.arrayContaining([expect.stringContaining('/test-run')]),
      ),
    );
    // Every editor run is guarded; all dry by default.
    expect(testRunBody()).toEqual({ dry_run: true });
  });

  /* Tests leave the draft toolbar for ⋯ → Tests…; with nothing picked
     nothing names a case, Default case or not. */
  it('has no test control in the draft toolbar, and offers Tests… in ⋯', async () => {
    stubApi(flow('pipeline'));
    withDefaultCase({ topic: 'erosion' });
    renderEditor();

    await screen.findByRole('button', { name: /^Plan run$/ });
    expect(screen.queryByTestId('test-with-trigger')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tests-menu')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tests-menu-picked')).not.toBeInTheDocument();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(screen.getByRole('menuitem', { name: 'Tests…' }));
    expect(await screen.findByTestId('case-strip')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Test data/ })).not.toBeInTheDocument();
  });

  /* In test case mode the bar's chip is the case, with the suite's
     results beside it and Run all tests as the secondary; Publish is in ⋯. */
  it('shows the case chip, its results and Run all tests in test case mode', async () => {
    stubApi(flow('pipeline'));
    withDefaultCase({ topic: 'default' });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/flows/flow-1/edit?case=case-default']}>
            <Routes>
              <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId('tests-menu-picked')).toHaveTextContent('Case: Default');
    expect(screen.getByTestId('tests-passed')).toHaveTextContent('0 / 1 passed');
    expect(screen.getByRole('button', { name: 'Run all tests' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Plan run$/ })).toBeInTheDocument();
    expect(screen.queryByTestId('live-status-chip')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Publish' })).toBeNull();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'More actions' }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(screen.getByRole('menuitem', { name: 'Publish…' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Manage tests' })).toBeInTheDocument();
  });

  it('says nothing on the run control when no fixture is set', async () => {
    stubApi(flow('pipeline'));
    renderEditor();

    await screen.findByRole('button', { name: /^Plan run$/ });
    expect(screen.queryByRole('button', { name: /Test data/ })).not.toBeInTheDocument();
  });

  /* Evals-only test data: the run control has no way to set test data — the
     Run options half, whose one item was "Test data…", is gone. */
  it('has no Run options or Test data entry on the run control', async () => {
    stubApi(flow('pipeline'));
    renderEditor();

    await screen.findByRole('button', { name: /^Plan run$/ });
    expect(screen.queryByRole('button', { name: 'Run options' })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Test data/ })).not.toBeInTheDocument();
  });
});

describe('FlowEditorPage publish confirm gate', () => {
  const MANDATORY_POLICY = [{ id: 'p1', enforcement: 'mandatory', enabled: true }];
  const FAKE_MODEL = [{ id: 'm1', name: 'FakeModel (dev)', provider: 'fake' }];

  it('publishes immediately when there is no mandatory policy at risk', async () => {
    stubApi(flow('pipeline'), undefined, {
      judgeProfile: 'FakeModel (dev)',
      models: FAKE_MODEL,
      policies: [],
    });
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Publish' }));
    expect(screen.queryByText(/Publish without a working AI reviewer/)).not.toBeInTheDocument();
    // The last step before a publish is the optional "What changed?".
    fireEvent.click(await screen.findByTestId('publish-confirm'));
    await waitFor(() => expect(screen.getByRole('button', { name: /v1 live.*Open live status/ })).toBeInTheDocument());
  });

  it('publishes immediately when the judge model is real', async () => {
    stubApi(flow('pipeline'), undefined, {
      judgeProfile: 'gpt-4o',
      models: [{ id: 'm1', name: 'gpt-4o', provider: 'openai' }],
      policies: MANDATORY_POLICY,
    });
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Publish' }));
    expect(screen.queryByText(/Publish without a working AI reviewer/)).not.toBeInTheDocument();
    // The last step before a publish is the optional "What changed?".
    fireEvent.click(await screen.findByTestId('publish-confirm'));
    await waitFor(() => expect(screen.getByRole('button', { name: /v1 live.*Open live status/ })).toBeInTheDocument());
  });

  it('confirms before publishing when a mandatory policy depends on an unusable judge', async () => {
    stubApi(flow('pipeline'), undefined, {
      judgeProfile: 'FakeModel (dev)',
      models: FAKE_MODEL,
      policies: MANDATORY_POLICY,
    });
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Publish' }));

    expect(await screen.findByText(/Publish without a working AI reviewer/)).toBeInTheDocument();
    expect(screen.queryByText('v1')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Publish anyway' }));
    fireEvent.click(await screen.findByTestId('publish-confirm'));
    await waitFor(() => expect(screen.getByRole('button', { name: /v1 live.*Open live status/ })).toBeInTheDocument());
  });

  it('asks what changed and keeps the answer on the version', async () => {
    stubApi(flow('pipeline'), undefined, { judgeProfile: 'gpt-4o', models: [], policies: [] });
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Publish' }));
    expect(await screen.findByRole('textbox', { name: 'What changed' })).toBeInTheDocument();
    // Nothing is published until the author says so.
    expect(
      vi.mocked(fetch).mock.calls.some(([input]) => String(input).endsWith('/publish')),
    ).toBe(false);
    fireEvent.change(screen.getByRole('textbox', { name: 'What changed' }), {
      target: { value: 'Retry the payment twice' },
    });
    fireEvent.click(screen.getByTestId('publish-confirm'));
    await waitFor(() => {
      const call = vi
        .mocked(fetch)
        .mock.calls.find(([input]) => String(input).endsWith('/api/flows/flow-1/publish'));
      expect(call).toBeDefined();
      expect(JSON.parse(String(call![1]?.body))).toEqual({ note: 'Retry the payment twice' });
    });
  });

  it('canceling the confirm dialog publishes nothing', async () => {
    stubApi(flow('pipeline'), undefined, {
      judgeProfile: null,
      models: [],
      policies: MANDATORY_POLICY,
    });
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Publish' }));
    expect(await screen.findByText(/Publish without a working AI reviewer/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() =>
      expect(screen.queryByText(/Publish without a working AI reviewer/)).not.toBeInTheDocument(),
    );
    expect(screen.getByTestId('live-status-chip')).toHaveTextContent('Not published yet');
  });
});

describe('FlowEditorPage title rename', () => {
  const putCalls = () =>
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(
      ([input, init]) =>
        String(input).endsWith('/api/flows/flow-1') && (init as RequestInit | undefined)?.method === 'PUT',
    );

  it('click to edit, Enter commits a real change to the server', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Rename workflow' }));
    const input = screen.getByRole('textbox', { name: 'Workflow name' });
    fireEvent.change(input, { target: { value: 'Nightly sync v2' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => {
      const [, init] = putCalls().at(-1)!;
      expect(JSON.parse(String((init as RequestInit).body))).toEqual({
        name: 'Nightly sync v2',
      });
    });
  });

  it('Escape reverts without calling the server', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Rename workflow' }));
    const input = screen.getByRole('textbox', { name: 'Workflow name' });
    fireEvent.change(input, { target: { value: 'Something else' } });
    fireEvent.keyDown(input, { key: 'Escape' });

    expect(await screen.findByRole('button', { name: 'Rename workflow' })).toHaveTextContent(
      'Nightly sync',
    );
    expect(putCalls()).toHaveLength(0);
  });

  it('blurring to the unchanged name does not call the server', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Rename workflow' }));
    fireEvent.blur(screen.getByRole('textbox', { name: 'Workflow name' }));
    expect(putCalls()).toHaveLength(0);
  });
});

describe('FlowEditorPage code-managed guard', () => {
  const putCalls = () =>
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(
      ([input, init]) =>
        String(input).endsWith('/api/flows/flow-1') && (init as RequestInit | undefined)?.method === 'PUT',
    );

  it('an autosaving flow has one save slot — the receipt, no Save button', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    expect(await screen.findByTestId('save-status')).toHaveTextContent('Saved');
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
  });

  it('a code-managed flow never autosaves, so its slot is the Save button alone', async () => {
    stubApi(codeManaged('pipeline'));
    renderEditor();
    expect(await screen.findByRole('button', { name: 'Save' })).toBeInTheDocument();
    expect(screen.queryByTestId('save-status')).toBeNull();
  });

  it('a studio-managed flow shows no banner', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    await screen.findByTestId('save-status');
    expect(screen.queryByText(/managed by code/i)).not.toBeInTheDocument();
  });

  it('a code-managed flow is chipped, and the chip carries the full warning', async () => {
    // This was a permanent full-width alert strip above the canvas. It is
    // not an event — the flow has been code-managed since it was compiled — and
    // a permanent alert is one the reader stops seeing. Now: a chip beside the
    // name, with the same sentence one click away.
    stubApi(codeManaged('pipeline'));
    renderEditor();
    const chip = await screen.findByRole('button', { name: /managed by code/i });
    fireEvent.click(chip);
    // The sentence and the command it names — the two halves of the retired
    // banner, both still reachable.
    expect(await screen.findByText(/repository is its source of truth/i)).toBeInTheDocument();
    expect(screen.getByText('tamtree push')).toBeInTheDocument();
  });

  it('Save on a code-managed flow confirms before persisting, then overrides', async () => {
    stubApi(codeManaged('pipeline'));
    renderEditor();
    const save = await screen.findByRole('button', { name: 'Save' });

    // clicking Save opens a confirm dialog — nothing is persisted yet
    fireEvent.click(save);
    expect(
      await screen.findByRole('dialog', { name: /override code-managed/i }),
    ).toBeInTheDocument();
    expect(putCalls()).toHaveLength(0);

    // confirming overrides the guard: a single PUT with override_managed: true
    fireEvent.click(screen.getByRole('button', { name: /override and save/i }));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    const body = JSON.parse(String((putCalls()[0][1] as RequestInit).body));
    expect(body.override_managed).toBe(true);
  });

  it('canceling the confirm dialog persists nothing', async () => {
    stubApi(codeManaged('pipeline'));
    renderEditor();
    fireEvent.click(await screen.findByRole('button', { name: 'Save' }));
    fireEvent.click(await screen.findByRole('button', { name: /cancel/i }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: /override code-managed/i })).not.toBeInTheDocument(),
    );
    expect(putCalls()).toHaveLength(0);
  });
});

describe('FlowEditorPage refused save/publish', () => {
  const REFUSED = {
    status: 409,
    body: {
      error: {
        code: 'conflict',
        message: "agent 'ghost' is not published in this workspace",
        detail: ["node 'root_1': agent 'ghost' is not published in this workspace"],
        issues: [
          {
            type: 'tamtree:error:resource.agent_unresolvable',
            title: 'resource.agent_unresolvable',
            detail: "agent 'ghost' is not published in this workspace",
            category: 'resource',
            node_id: 'root_1',
            field: 'agent_id',
          },
        ],
      },
    },
  };

  it('shows the server issues instead of failing silently', async () => {
    // The bug this closes: a refused save rendered *nothing*, so the author was
    // left looking at a button that had apparently done nothing at all.
    stubApi(flow('pipeline'), REFUSED);
    renderEditor();
    await pressSave();

    const banner = await screen.findByTestId('flow-issues-banner');
    expect(banner).toHaveTextContent(/not available/i);
    const issue = screen.getByTestId('flow-issue');
    expect(issue).toHaveAttribute('data-code', 'resource.agent_unresolvable');
    expect(issue).toHaveTextContent(/agent 'ghost' is not published/);
  });

  it('an issue row is the link to its node', async () => {
    stubApi(flow('pipeline'), REFUSED);
    renderEditor();
    await pressSave();
    await screen.findByTestId('flow-issues-banner');
    // The node the server named is clickable — the same gesture the run
    // banner's "Open the step that failed" makes, one implementation.
    expect(
      screen.getByRole('button', { name: /agent 'ghost' is not published/ }),
    ).toBeInTheDocument();
  });

  it('dismissing clears it', async () => {
    stubApi(flow('pipeline'), REFUSED);
    renderEditor();
    await pressSave();
    await screen.findByTestId('flow-issues-banner');
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    await waitFor(() =>
      expect(screen.queryByTestId('flow-issues-banner')).not.toBeInTheDocument(),
    );
  });

  it('a refusal with no issue list still reaches the author', async () => {
    // An older server, or a failure that is not about the definition. The
    // fallback message is the floor — silence is the one unacceptable outcome.
    stubApi(flow('pipeline'), {
      status: 403,
      body: { error: { code: 'forbidden', message: 'You cannot edit this workflow.' } },
    });
    renderEditor();
    await pressSave();
    const banner = await screen.findByTestId('flow-issues-banner');
    expect(banner).toHaveTextContent('You cannot edit this workflow.');
    expect(screen.queryByTestId('flow-issue')).not.toBeInTheDocument();
  });

  it('a refused save offers Retry in the save slot, and Retry saves again', async () => {
    stubApi(flow('pipeline'), REFUSED);
    renderEditor();
    await pressSave();
    const retry = await screen.findByRole('button', { name: 'Retry' });
    expect(screen.getByTestId('save-status')).toHaveTextContent('Not saved');
    const puts = () =>
      (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PUT',
      ).length;
    const before = puts();
    fireEvent.click(retry);
    await waitFor(() => expect(puts()).toBe(before + 1));
  });

  it('a successful save shows nothing', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    await pressSave();
    await waitFor(() =>
      expect(screen.queryByTestId('flow-issues-banner')).not.toBeInTheDocument(),
    );
  });
});

// -- item 6: autosave + leave-guard ------------------------------------------

describe('FlowEditorPage autosave & leave-guard (item 6)', () => {
  const putCalls = () =>
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(
      ([input, init]) =>
        String(input).endsWith('/api/flows/flow-1') && (init as RequestInit | undefined)?.method === 'PUT',
    );

  /** Same gesture `FlowCanvas.test.tsx`'s `addStep` uses — the node library
   *  rail is gone, so every add goes through `AddStepDialog`. Drives a real
   *  `onDefinitionChange` emission, which existing FlowEditorPage tests never
   *  do (they all click Save directly, which falls back to the loaded
   *  definition when `draft.current` is still null). */
  function addStep(displayName: string) {
    fireEvent.click(screen.getByRole('button', { name: 'Add step' }));
    const dialog = screen.getByRole('dialog', { name: 'Add a step' });
    const card = within(dialog)
      .getAllByRole('button', { name: new RegExp(`^${displayName}`) })
      .find((button) => button.closest('nav') === null);
    fireEvent.click(card!);
  }

  /** `renderEditor` has no `/flows` route to land on — most tests never
   *  navigate there. The leave-guard tests need somewhere to actually arrive. */
  function renderEditorWithFlowsRoute() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/flows/flow-1/edit']}>
            <Routes>
              <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
              <Route path="/flows" element={<div>Workflows list</div>} />
            </Routes>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
  }

  it('debounce-autosaves an edit, and the receipt says so', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });

    addStep('Set fields');
    expect(putCalls()).toHaveLength(0); // not yet — still inside the debounce

    await waitFor(() => expect(putCalls()).toHaveLength(1), {
      timeout: AUTOSAVE_DEBOUNCE_MS + 2000,
    });
    const body = JSON.parse(String((putCalls()[0][1] as RequestInit).body));
    expect(body.definition.nodes).toHaveLength(2);

    await waitFor(() => expect(screen.getByTestId('save-status')).toHaveTextContent(/Saved/));
  });

  it('edits inside the debounce window coalesce into one save', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });

    addStep('Set fields');
    addStep('Set fields');

    await waitFor(() => expect(putCalls().length).toBeGreaterThan(0), {
      timeout: AUTOSAVE_DEBOUNCE_MS + 2000,
    });
    // If the second edit had started its own timer instead of resetting the
    // first, a second PUT would land here too — give it the same window.
    await new Promise((resolve) => setTimeout(resolve, AUTOSAVE_DEBOUNCE_MS + 200));
    expect(putCalls()).toHaveLength(1);
    const body = JSON.parse(String((putCalls()[0][1] as RequestInit).body));
    expect(body.definition.nodes).toHaveLength(3);
  });

  it('a code-managed flow never autosaves — Save is the only path in', async () => {
    stubApi(codeManaged('pipeline'));
    renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });

    addStep('Set fields');
    await new Promise((resolve) => setTimeout(resolve, AUTOSAVE_DEBOUNCE_MS + 500));

    expect(putCalls()).toHaveLength(0);
    expect(
      screen.queryByRole('dialog', { name: /override code-managed/i }),
    ).not.toBeInTheDocument();
  });

  it('confirms before leaving with an unsaved edit', async () => {
    stubApi(flow('pipeline'));
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderEditorWithFlowsRoute();
    await screen.findByRole('button', { name: /^Plan run$/ });

    addStep('Set fields');
    const backLink = () => screen.getByRole('link', { name: /Workflows/ });

    fireEvent.click(backLink());
    expect(confirm).toHaveBeenCalled();
    expect(screen.queryByText('Workflows list')).not.toBeInTheDocument();

    confirm.mockReturnValue(true);
    fireEvent.click(backLink());
    await waitFor(() => expect(screen.getByText('Workflows list')).toBeTruthy());
    confirm.mockRestore();
  });

  it('leaves without a prompt when nothing has changed', async () => {
    stubApi(flow('pipeline'));
    const confirm = vi.spyOn(window, 'confirm');
    renderEditorWithFlowsRoute();
    await screen.findByRole('button', { name: /^Plan run$/ });

    fireEvent.click(screen.getByRole('link', { name: /Workflows/ }));
    await waitFor(() => expect(screen.getByText('Workflows list')).toBeTruthy());
    expect(confirm).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  it('warns on tab close only while there is unsaved work', async () => {
    stubApi(flow('pipeline'));
    renderEditor();
    await screen.findByRole('button', { name: /^Plan run$/ });
    const addSpy = vi.spyOn(window, 'addEventListener');
    const removeSpy = vi.spyOn(window, 'removeEventListener');

    addStep('Set fields');
    await waitFor(() =>
      expect(addSpy.mock.calls.some(([type]) => type === 'beforeunload')).toBe(true),
    );

    // The autosave that follows persists the edit, which should tear the
    // listener back down — a saved canvas has nothing left to warn about.
    await waitFor(
      () => expect(removeSpy.mock.calls.some(([type]) => type === 'beforeunload')).toBe(true),
      { timeout: AUTOSAVE_DEBOUNCE_MS + 2000 },
    );
    addSpy.mockRestore();
    removeSpy.mockRestore();
  });
});
