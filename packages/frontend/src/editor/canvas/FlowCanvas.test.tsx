import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { StrictMode, useState } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { CanvasNode } from '../convert';
import { EditorChatDock } from './EditorChatDock';
import { EditorSidePanel } from './EditorSidePanel';
import { FlowCanvas, isEditableTarget } from './FlowCanvas';
import { INSPECTOR_DRAWER_CLASS, INSPECTOR_WIDTH_CLASS, RUN_PLAN_WIDTH_CLASS } from '../steppanel/inspector-layout';
import { applyRunEvent, newRunProgress, type RunProgress } from '../run/run';
import type { FlowDefinition } from '../types';
import { DEFAULT_NODE_SETTINGS, type NodeInstance, type NodeManifest } from '../types';

/* The crew chat bootstraps a conversation over fetch on mount and opens an
 * SSE stream; stub both so the panel mounts in jsdom. `extra` lets a test
 * layer on its own routes (e.g. the AgentConfigDrawer's `/api/agents/:id`)
 * without re-declaring the chat/model plumbing every time. */
function stubChatApi(extra?: (url: string, init?: RequestInit) => Promise<Response> | null) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const fromExtra = extra?.(url, init);
      if (fromExtra) return fromExtra;
      // One model profile, so the Composer renders composable rather than its
      // "add a model" empty state.
      if (url.endsWith('/api/models')) {
        return Promise.resolve(
          new Response(JSON.stringify({ items: [{ id: 'p1', name: 'Sonnet', is_default: true, modality: 'chat' }] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      if (url.endsWith('/api/conversations') && init?.method === 'POST') {
        return Promise.resolve(
          new Response(JSON.stringify({ id: 'conv-1', flow_id: 'flow-1' }), {
            status: 201,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }),
  );
  class FakeEventSource {
    addEventListener() {}
    close() {}
  }
  vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
}

const AGENT_MANIFEST: NodeManifest = {
  name: 'tamtree.agent',
  display_name: 'Agent',
  description: 'Lead agent for a crew.',
  category: 'AI',
  kind: 'ai_root',
  inputs: [{ name: 'main', type: 'main', required: false }],
  outputs: [{ name: 'main', type: 'main', required: false }],
  params: [{ name: 'agent_id', label: 'Agent', type: 'agent_reference' }],
};

function agentNode(): CanvasNode {
  const instance: NodeInstance = {
    id: 'agent_1',
    type: 'tamtree.agent',
    type_version: 1,
    params: {},
    position: [0, 0],
    settings: DEFAULT_NODE_SETTINGS,
    credentials: {},
  };
  return {
    id: 'agent_1',
    type: 'tamtree',
    position: { x: 0, y: 0 },
    data: { instance, manifest: AGENT_MANIFEST, runStatus: 'idle' },
  };
}

function withProviders(children: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>{children}</ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function renderPanel(props: Partial<Parameters<typeof EditorSidePanel>[0]> = {}) {
  return withProviders(
    <EditorSidePanel
      showCrewChat={false}
      flowId="flow-1"
      selected={null}
      selectedId={null}
      upstreamNames={[]}
      upstreamSteps={[]}
      pinnedData={{}}
      onParamChange={vi.fn()}
      onCredentialChange={vi.fn()}
      {...props}
    />,
  );
}

function renderDock(props: Partial<Parameters<typeof EditorChatDock>[0]> = {}) {
  return withProviders(
    <EditorChatDock showCrewChat={false} flowId="flow-1" selectedId={null} {...props} />,
  );
}

/** Both edges at once, which is the only way to assert the thing the move
 *  exists for — selecting a step opens the inspector *without* closing the
 *  Composer you were typing into. */
function renderBoth(props: Partial<Parameters<typeof EditorSidePanel>[0]> = {}) {
  return withProviders(
    <>
      <EditorChatDock
        showCrewChat={props.showCrewChat ?? false}
        showComposer
        flowId="flow-1"
        selectedId={props.selectedId ?? null}
      />
      <EditorSidePanel
        showCrewChat={false}
        flowId="flow-1"
        selected={null}
        selectedId={null}
        upstreamNames={[]}
        upstreamSteps={[]}
        pinnedData={{}}
        onParamChange={vi.fn()}
        onCredentialChange={vi.fn()}
        {...props}
      />
    </>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('EditorChatDock (the Composer on the left)', () => {
  it('crew with no selection shows the chat panel', () => {
    stubChatApi();
    renderDock({ showCrewChat: true });
    expect(screen.getByRole('complementary', { name: 'Try your crew' })).toBeInTheDocument();
  });

  it('stays open through a selection — the whole point of the move', () => {
    // Nothing on the right takes this cell any more, so nothing about a
    // selection can hide it. The prop that used to do the hiding is gone.
    stubChatApi();
    renderDock({ showComposer: true, selectedId: 'agent_1' });

    const dock = screen.getByTestId('editor-dock');
    expect(dock.className).not.toContain('hidden');
    expect(within(dock).getByText('Composer')).toBeInTheDocument();
  });

  it('renders nothing when it has no panel to hold', () => {
    // A caller with neither chat panel gets no track, not an empty one.
    renderDock({ showCrewChat: false, showComposer: false });
    expect(screen.queryByTestId('editor-dock')).not.toBeInTheDocument();
    expect(screen.queryByTestId('editor-dock-rail')).not.toBeInTheDocument();
  });

  // -- The collapsible dock ---------------------------------------------

  it('collapses the dock to a strip without unmounting what is inside it', () => {
    // The whole reason the collapse is CSS and not a conditional render: an
    // in-flight composer turn's EventSource and transcript must survive
    // someone asking for canvas room.
    stubChatApi();
    renderDock({ showCrewChat: true, dockOpen: false, onToggleDock: vi.fn() });

    const dock = screen.getByTestId('editor-dock');
    expect(dock).not.toHaveAttribute('data-open');
    expect(dock.className).toContain('hidden');
    // Still in the tree, just not shown.
    expect(screen.getByRole('complementary', { name: 'Try your crew' })).toBeInTheDocument();
  });

  it('offers a way back in from the collapsed strip', () => {
    stubChatApi();
    const onToggleDock = vi.fn();
    renderDock({ showCrewChat: true, dockOpen: false, onToggleDock });

    // Exactly one handle: the open panel's is hidden with the panel, so the
    // only reachable one is the strip's.
    const handles = screen
      .getAllByTestId('dock-handle')
      .filter((handle) => handle.closest('.hidden') === null);
    expect(handles).toHaveLength(1);
    expect(handles[0]).toHaveAttribute('aria-expanded', 'false');
    // Same top edge as the floating run pill (`FLOAT_TOP_CLASS`) — the padding
    // is on the control itself, because collapsed the control *is* the rail.
    expect(handles[0].className).toContain('pt-3');
    expect(handles[0].className).toContain('flex-1');
    expect(handles[0].parentElement).toBe(screen.getByTestId('editor-dock-rail'));
    fireEvent.click(handles[0]);
    expect(onToggleDock).toHaveBeenCalledTimes(1);
  });

  it('takes a click anywhere on the collapsed rail, not just on the badge', () => {
    // 52px of column with one 34px target on it: the rail is the closed door,
    // so the whole of it opens the panel — the label at its middle included.
    stubChatApi();
    const onToggleDock = vi.fn();
    renderDock({ showComposer: true, dockOpen: false, onToggleDock });

    const rail = screen.getByTestId('editor-dock-rail');
    const label = within(rail).getByText('Composer');
    expect(label.closest('[data-testid="dock-handle"]')).not.toBeNull();
    fireEvent.click(label);
    expect(onToggleDock).toHaveBeenCalledTimes(1);
    // One control on the rail, not a button inside a button.
    expect(rail.querySelectorAll('button')).toHaveLength(1);
  });

  it('shows the Composer badge on the collapsed strip for a pipeline', () => {
    stubChatApi();
    renderDock({ showComposer: true, dockOpen: false, onToggleDock: vi.fn() });

    const handle = screen
      .getAllByTestId('dock-handle')
      .find((el) => el.closest('.hidden') === null);
    expect(handle).toHaveAttribute('data-brand', 'composer');
    expect(screen.getByText('Show the Composer')).toBeInTheDocument();
  });

  it('names the collapsed rail, and says nothing about a turn that is not running', () => {
    // At 40px the badge was anonymous chrome. The dot is `invisible`
    // rather than absent so the label does not shift down when a turn starts.
    stubChatApi();
    renderDock({ showComposer: true, dockOpen: false, onToggleDock: vi.fn() });

    expect(screen.getByTestId('editor-dock-rail')).toHaveTextContent('Composer');
    expect(screen.getByTestId('rail-turn-dot').className).toContain('invisible');
  });

  it('pulses on the collapsed rail while a turn is in flight', () => {
    // The state this exists for: you start a turn, collapse the dock for room,
    // and the only thing left that can tell you it is still working is 52px
    // wide.
    stubChatApi();
    renderDock({
      showComposer: true,
      dockOpen: false,
      onToggleDock: vi.fn(),
      composerBusy: true,
    });

    expect(screen.getByTestId('editor-dock-rail')).toHaveTextContent('Working…');
    const dot = screen.getByTestId('rail-turn-dot');
    expect(dot.className).toContain('animate-pulse');
    expect(dot.className).not.toContain('invisible');
  });

  it('hangs the collapse handle off the dock’s right edge, over the canvas', () => {
    // Flipped the side. On the left dock a handle still translated *left*
    // would sit outside the window.
    stubChatApi();
    renderDock({ showCrewChat: true, dockOpen: true, onToggleDock: vi.fn() });

    const dock = screen.getByTestId('editor-dock');
    expect(dock).toHaveAttribute('data-open', 'true');
    expect(dock.className).not.toContain('hidden');
    const handle = screen.getByTestId('dock-handle');
    expect(handle).toHaveAttribute('aria-expanded', 'true');
    expect(handle.className).toContain('top-16');
    expect(handle.className).toContain('translate-x-full');
    expect(handle.className).not.toContain('-translate-x-full');
  });

  it('grows no collapse control for a caller that has no collapse to offer', () => {
    // Tests and non-canvas callers pass neither prop; a handle that toggles
    // nothing is worse than no handle.
    stubChatApi();
    renderDock({ showCrewChat: true });
    expect(screen.queryByTestId('dock-handle')).not.toBeInTheDocument();
  });

  it('crew shows a Build | Test tab strip, Build first', () => {
    stubChatApi();
    renderDock({ showCrewChat: true, showComposer: true });

    expect(screen.getByRole('button', { name: 'Configure' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Try it' })).toHaveAttribute('aria-pressed', 'false');
    // Composing is the default, but the crew chat is mounted behind it.
    expect(screen.getByText('Composer').closest('div.hidden')).toBeNull();
    expect(screen.getByRole('complementary', { name: 'Try your crew' }).closest('div.hidden')).not.toBeNull();
  });

  it('a tab switch hides a panel, never unmounts it', async () => {
    stubChatApi();
    renderDock({ showCrewChat: true, showComposer: true });

    // A half-typed message on each side stands in for everything a remount
    // would cost: the transcript, the draft, an in-flight turn's EventSource.
    const composerInput = await screen.findByPlaceholderText('Describe a change…');
    fireEvent.change(composerInput, { target: { value: 'add a researcher' } });
    const crewInput = screen.getByPlaceholderText('Send a message…');
    fireEvent.change(crewInput, { target: { value: 'hello crew' } });

    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    expect(screen.getByRole('button', { name: 'Try it' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('complementary', { name: 'Try your crew' }).closest('div.hidden')).toBeNull();
    expect(screen.getByText('Composer').closest('div.hidden')).not.toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Configure' }));
    // The same DOM nodes, still holding their values — neither panel was torn
    // down and rebuilt.
    expect(screen.getByPlaceholderText('Describe a change…')).toBe(composerInput);
    expect(composerInput).toHaveValue('add a researcher');
    expect(screen.getByPlaceholderText('Send a message…')).toBe(crewInput);
    expect(crewInput).toHaveValue('hello crew');
  });

  it('the header "Try your crew" control reaches the Test tab, not a hidden input', () => {
    stubChatApi();
    const { rerender } = renderDock({
      showCrewChat: true,
      showComposer: true,
      chatFocusSignal: 0,
    });
    expect(screen.getByRole('button', { name: 'Configure' })).toHaveAttribute('aria-pressed', 'true');

    // The page bumps the counter to focus the crew chat input; focusing one
    // inside a hidden tab would look like a dead button, so the strip follows.
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorChatDock
              showCrewChat
              showComposer
              flowId="flow-1"
              chatFocusSignal={1}
              selectedId={null}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByRole('button', { name: 'Try it' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('"Try your crew" opens a collapsed dock on the Test tab, and a second press collapses it', () => {
    stubChatApi();
    const shown = vi.fn();
    // The dock's open state is the canvas's; hold it here the same way.
    function Harness({ focus, hide }: { focus: number; hide: number }) {
      const [open, setOpen] = useState(false);
      return (
        <EditorChatDock
          showCrewChat
          showComposer
          flowId="flow-1"
          selectedId={null}
          chatFocusSignal={focus}
          chatHideSignal={hide}
          onTestChatShownChange={shown}
          dockOpen={open}
          onToggleDock={() => setOpen((value) => !value)}
        />
      );
    }
    const { rerender } = withProviders(<Harness focus={0} hide={0} />);
    expect(screen.getByTestId('editor-dock')).not.toHaveAttribute('data-open');
    expect(shown).toHaveBeenLastCalledWith(false);

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <Harness focus={1} hide={0} />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('editor-dock')).toHaveAttribute('data-open');
    expect(screen.getByRole('button', { name: 'Try it' })).toHaveAttribute('aria-pressed', 'true');
    expect(shown).toHaveBeenLastCalledWith(true);

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <Harness focus={1} hide={1} />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('editor-dock')).not.toHaveAttribute('data-open');
    expect(shown).toHaveBeenLastCalledWith(false);
  });

  it('pipeline has no tab strip — the Composer owns the dock alone', () => {
    stubChatApi();
    renderDock({ showCrewChat: false, showComposer: true });
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(screen.queryByRole('complementary', { name: 'Try your crew' })).not.toBeInTheDocument();
  });
});

describe('EditorSidePanel', () => {
  it('crew with no selection shows nothing in the right cell', () => {
    // The cell is not reserved any more, so with nothing selected the
    // canvas runs to the right edge of the editor. The chat that used to fill
    // it is `EditorChatDock`, on the other side.
    stubChatApi();
    renderPanel({ showCrewChat: true, selected: null, selectedId: null });

    expect(screen.queryByRole('combobox', { name: 'Agent' })).not.toBeInTheDocument();
    expect(screen.queryByText(/select a step to configure/i)).not.toBeInTheDocument();
    expect(screen.queryByTestId('inspector-panel')).not.toBeInTheDocument();
  });

  it('crew with an Agent node selected shows the inspector', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: true,
      selected: agentNode(),
      selectedId: 'agent_1',
    });

    // The agent_reference picker (label "Agent") is reachable now.
    expect(screen.getByRole('combobox', { name: 'Based on agent' })).toBeInTheDocument();
  });

  it('opens the inspector without closing the Composer', () => {
    // The defect the move exists for. On the shared right cell, selecting the
    // step you wanted to describe was what closed the panel you were
    // describing it in — so "aim a context chip at this step, then read its
    // fields while you type" was unreachable.
    stubChatApi();
    renderBoth({ selected: agentNode(), selectedId: 'agent_1' });

    expect(screen.getByRole('combobox', { name: 'Based on agent' })).toBeInTheDocument();
    const dock = screen.getByTestId('editor-dock');
    expect(dock.className).not.toContain('hidden');
    expect(within(dock).getByText('Composer')).toBeInTheDocument();
  });

  it('shows no inspector placeholder at all', () => {
    // There is no "select a step to configure" any more. It existed to keep a
    // reserved cell from sitting visibly empty; the cell is not reserved.
    renderPanel({ showCrewChat: false, selected: null, selectedId: null });
    expect(screen.queryByText(/select a step to configure/i)).not.toBeInTheDocument();
  });

  /* The step panel floats over the canvas at its own width — the canvas runs
     full width underneath, and closing it is a look at the workflow rather than
     a deselection. Nothing is hidden by it: the canvas frames the selected step
     against the width left beside the card (covered live, not here — jsdom
     computes no layout). */
  /* The run panel floats at the narrow inspector width
     so the canvas stays in view, and the step drawer shuts under it. */
  it('floats the run panel at the inspector width and shuts the step drawer', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
      runPlan: <div data-testid="the-plan">plan</div>,
    });
    const dock = screen.getByTestId('run-plan-dock');
    expect(within(dock).getByTestId('the-plan')).toBeInTheDocument();
    expect(dock.innerHTML).toContain(RUN_PLAN_WIDTH_CLASS);
    expect(screen.getByTestId('inspector-panel')).not.toHaveAttribute('data-open');
    // No "Configure step" pill under the plan.
    expect(screen.queryByRole('button', { name: /Configure step/ })).toBeNull();
  });

  /* A drawer opened over the plan (Configure, a double-click) and then its
     Continue from here: the panel is already open, so only the signal says
     it was asked for again — and the drawer must give way to it. */
  it('shuts a step drawer opened over the run panel when the panel is opened again', () => {
    stubChatApi();
    const node = agentNode();
    const panel = (reopenSignal: number, runPlanSignal: number) => (
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={false}
              flowId="flow-1"
              selected={node}
              selectedId="agent_1"
              reopenSignal={reopenSignal}
              runPlan={<div data-testid="the-plan">plan</div>}
              runPlanSignal={runPlanSignal}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );
    const { rerender } = render(panel(0, 1));
    expect(screen.getByTestId('inspector-panel')).not.toHaveAttribute('data-open');
    rerender(panel(1, 1));
    expect(screen.getByTestId('inspector-panel')).toHaveAttribute('data-open', 'true');
    rerender(panel(1, 2));
    expect(screen.getByTestId('inspector-panel')).not.toHaveAttribute('data-open');
  });

  it('opens the step in the workbench drawer, over the canvas', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
    });

    const panel = screen.getByTestId('inspector-panel');
    expect(panel).toHaveAttribute('data-open', 'true');
    // The whole canvas column (clear of the Composer), all of it below
    // 1100 px — not the 360-560 px form it used to be.
    expect(panel.className).toContain('min-[1100px]:w-[calc(100%-var(--editor-left,0px))]');
    expect(panel.className).not.toContain(INSPECTOR_WIDTH_CLASS);
    // Input · Settings · Output, with the step's params in Settings. Nothing is
    // wired into this step, so Input rests as a spine.
    expect(screen.getByTestId('step-workbench')).toBeInTheDocument();
    expect(screen.getByTestId('workbench-spine-input')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Settings' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Output' })).toBeInTheDocument();
    expect(panel.className).toContain('absolute');
    // No scrim over the editor: the Composer beside it stays live.
    expect(document.querySelector('.bg-black\\/35')).toBeNull();
    // An opaque tray over the canvas column, not panes floating on it: no
    // tile, edge or canvas control shows through or around the drawer.
    expect(panel.className).toContain('bg-surface-2');
    expect(panel.className).toContain('pointer-events-auto');
  });

  it('runs from the top of the editor to its floor', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
    });

    const panel = screen.getByTestId('inspector-panel');
    // It used to stop where the run drawer started, via a `--run-drawer-h` the
    // grid published for it. The drawer yields the *width* now
    // (`drawerRightInset`), which is the surface that had width to spare — so
    // this is a plain top-to-floor column and the property is gone.
    expect(panel.className).toContain('inset-y-0');
    expect(panel.style.bottom).toBe('');
  });

  it('slides as a drawer on every open and close', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
    });

    const panel = screen.getByTestId('inspector-panel');
    // The arrival keyframe opens to `--inspector-w`, the compact panel's
    // width; the workbench is not that wide thing, so it only transitions.
    expect(panel.className).not.toContain(INSPECTOR_DRAWER_CLASS);
    expect(panel.className).toContain('transition-[width] duration-short');
  });

  /* The canvas slides by the width the drawer takes, and only this component
     knows when that happens — a close is a look at the workflow, not a
     deselection, so it cannot be derived from the selection. */
  it('tells the canvas whenever the panel opens or closes', () => {
    stubChatApi();
    const onPanelOpenChange = vi.fn();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
      onPanelOpenChange,
    });
    expect(onPanelOpenChange).toHaveBeenLastCalledWith(true);

    fireEvent.click(screen.getByRole('button', { name: 'Close the step panel' }));
    expect(onPanelOpenChange).toHaveBeenLastCalledWith(false);

    fireEvent.click(screen.getByRole('button', { name: /configure step/i }));
    expect(onPanelOpenChange).toHaveBeenLastCalledWith(true);
  });

  it('reports the placeholder as closed — there is no drawer to move for', () => {
    const onPanelOpenChange = vi.fn();
    renderPanel({ showCrewChat: false, selected: null, selectedId: null, onPanelOpenChange });
    expect(onPanelOpenChange).toHaveBeenLastCalledWith(false);
  });

  it('closing the panel keeps the step selected and the panel mounted', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
    });

    fireEvent.click(screen.getByRole('button', { name: 'Close the step panel' }));

    const panel = screen.getByTestId('inspector-panel');
    expect(panel).not.toHaveAttribute('data-open');
    // Collapsed to nothing, so the canvas takes the width back — but still
    // mounted, so a half-typed field and the scroll position survive the trip.
    expect(panel.className).toContain('w-0');
    expect(panel.className).not.toContain(INSPECTOR_WIDTH_CLASS);
    expect(panel).toHaveAttribute('inert');
    expect(screen.getByRole('combobox', { name: 'Based on agent' })).toBeInTheDocument();
  });

  it('offers a way back in once the panel is closed', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
    });
    expect(screen.queryByRole('button', { name: /configure step/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Close the step panel' }));
    fireEvent.click(screen.getByRole('button', { name: /configure step/i }));

    expect(screen.getByTestId('inspector-panel')).toHaveAttribute('data-open', 'true');
  });

  /* The grip. What it produces is a *number reported upward*: the editor
     grid re-declares `--inspector-w` from it and the panel measures itself off
     that property, so there is nothing here for jsdom to measure and the width
     itself is a browser check. What these pin is the contract in between. */
  describe('resizing the step panel', () => {
    // The width is remembered per user, so a test that does not start from a
    // clean slate is testing the previous test's drag.
    beforeEach(() => localStorage.clear());

    function renderResizable(onInspectorWidthChange = vi.fn()) {
      stubChatApi();
      renderPanel({
        showCrewChat: false,
        selected: agentNode(),
        selectedId: 'agent_1',
        onInspectorWidthChange,
      });
      return onInspectorWidthChange;
    }

    it('starts at "never dragged", so the viewport clamp stays in charge', () => {
      const onChange = renderResizable();
      // `null`, not a number: a width reported on mount would pin the panel at
      // whatever the clamp said on the monitor it first opened on.
      expect(onChange).toHaveBeenLastCalledWith(null);
      expect(localStorage.getItem('tamtree.editor.inspector-w')).toBeNull();
    });

    /* The workbench is sized by the editor, not dragged; what the author
       adjusts is which panes are open (⌘1/⌘2/⌘3). */
    it('has no width grip on the workbench', () => {
      renderResizable();
      expect(screen.queryByTestId('inspector-grip')).not.toBeInTheDocument();
    });

    it('re-opens at the width it was left at', () => {
      localStorage.setItem('tamtree.editor.inspector-w', '520');
      expect(renderResizable()).toHaveBeenLastCalledWith(520);
    });

    /* A width remembered on a 27" has to still open a workflow on a laptop,
       and the panel is laid *on* a canvas — past this there is no canvas left
       under it. jsdom's viewport is 1024, so the ceiling here is 544. */
    it('clamps a width remembered on a wider screen to what this one allows', () => {
      localStorage.setItem('tamtree.editor.inspector-w', '724');
      expect(renderResizable()).toHaveBeenLastCalledWith(1024 - 480);
    });

    it('has no grip while the panel is closed — there is nothing to resize', () => {
      renderResizable();
      fireEvent.click(screen.getByRole('button', { name: 'Close the step panel' }));
      expect(screen.queryByTestId('inspector-grip')).not.toBeInTheDocument();
    });
  });

  it('asking for the panel again on the step already selected reopens it', () => {
    stubChatApi();
    const node = agentNode();
    const { rerender } = renderPanel({
      showCrewChat: false,
      selected: node,
      selectedId: 'agent_1',
      reopenSignal: 0,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Close the step panel' }));
    expect(screen.getByTestId('inspector-panel')).not.toHaveAttribute('data-open');

    // Double-clicking (or the pencil, or ⌘K) on the step already selected
    // changes no other prop — the canvas bumps this counter, and without it
    // those controls would be dead on the step you are already on.
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={false}
              flowId="flow-1"
              selected={node}
              selectedId="agent_1"
              reopenSignal={1}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('inspector-panel')).toHaveAttribute('data-open', 'true');
  });

  it('a new selection on its own leaves a closed panel closed', () => {
    /* The defect this fixes: the panel opened on *any* selection change, so a
       single click anywhere on the canvas — picking a step out to read it,
       ⌘-clicking a second tile, starting a marquee — threw the drawer back over
       the workflow the user had just closed it to see. Only `reopenSignal`
       opens the panel now, and a selection does not bump it. */
    stubChatApi();
    const node = agentNode();
    const { rerender } = renderPanel({
      showCrewChat: false,
      selected: node,
      selectedId: 'agent_1',
      reopenSignal: 0,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Close the step panel' }));
    expect(screen.getByTestId('inspector-panel')).not.toHaveAttribute('data-open');

    const other: CanvasNode = { ...node, id: 'agent_2', data: { ...node.data } };
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={false}
              flowId="flow-1"
              selected={other}
              selectedId="agent_2"
              reopenSignal={0}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('inspector-panel')).not.toHaveAttribute('data-open');
  });

  it('holds param edits while a composer turn is in flight', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
      composerBusy: true,
    });
    expect(screen.getByText(/your changes are paused/i)).toBeInTheDocument();
    // Read-only, not `inert`: the settings stay readable (groups open, views
    // switch) while `useReadOnlyGuard` refuses the edits (steppanel/read-only).
    const agent = screen.getByRole('combobox', { name: 'Based on agent' });
    expect(agent.closest('[data-read-only]')).not.toBeNull();
    expect(agent.closest('[inert]')).toBeNull();
  });

  it('holds param edits on a viewed run, and says it is a past run rather than the Composer', () => {
    stubChatApi();
    const { container } = renderPanel({
      showCrewChat: false,
      selected: agentNode(),
      selectedId: 'agent_1',
      // What the canvas hands the panel while a run is viewed.
      composerBusy: true,
      readOnlyNote: 'A past run, shown as it ran.',
    });
    expect(screen.getByText('A past run, shown as it ran.')).toBeInTheDocument();
    expect(screen.getByTestId('read-only-band')).toHaveTextContent('Read-only view');
    expect(screen.queryByText(/your changes are paused/i)).toBeNull();
    expect(container.querySelector('[data-read-only]')).not.toBeNull();
  });

  it('holds crew member edits while a Build turn is in flight', () => {
    stubChatApi();
    const member = {
      id: 'member:agent_1:0',
      type: 'member' as const,
      position: { x: 0, y: 0 },
      data: {
        member: {
          id: 'member:agent_1:0',
          agentNodeId: 'agent_1',
          index: 0,
          position: { x: 0, y: 0 },
          name: 'Researcher',
          description: 'finds sources',
          toolCount: 0,
          skillCount: 0,
          member: { name: 'Researcher', description: 'finds sources' },
        },
      },
    };
    const { rerender } = renderPanel({
      showCrewChat: true,
      selected: null,
      selectedId: 'member:agent_1:0',
      reopenSignal: 0,
      selectedMember: member,
      composerBusy: true,
    });
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={true}
              flowId="flow-1"
              selected={null}
              selectedId="member:agent_1:0"
              reopenSignal={1}
              selectedMember={member}
              composerBusy={true}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // The member inspector edits the lead's `params.members`, so it freezes on
    // the same terms as the node inspector.
    expect(screen.getByText(/your changes are paused/i)).toBeInTheDocument();
    expect(screen.getByLabelText('Member name').closest('[inert]')).not.toBeNull();
  });

  it('crew selection offers no "run from here" affordance', () => {
    stubChatApi();
    renderPanel({
      showCrewChat: true,
      selected: agentNode(),
      selectedId: 'agent_1',
      onRunFrom: vi.fn(),
    });
    expect(screen.queryByText(/run from here/i)).not.toBeInTheDocument();
  });

  it('opens the member inspector only when asked, not on selection alone', () => {
    stubChatApi();
    const onMemberInput = vi.fn();
    const member = {
      id: 'member:agent_1:0',
      type: 'member' as const,
      position: { x: 0, y: 0 },
      data: {
        member: {
          id: 'member:agent_1:0',
          agentNodeId: 'agent_1',
          index: 0,
          position: { x: 0, y: 0 },
          name: 'Researcher',
          description: 'finds sources',
          toolCount: 2,
          skillCount: 0,
          member: { name: 'Researcher', description: 'finds sources' },
        },
      },
    };
    const { rerender } = renderPanel({
      showCrewChat: true,
      selected: null,
      selectedId: 'member:agent_1:0',
      selectedMember: member,
      onMemberInput,
    });

    expect(screen.queryByLabelText('Member name')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /configure member/i })).toBeInTheDocument();

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={true}
              flowId="flow-1"
              selected={null}
              selectedId="member:agent_1:0"
              selectedMember={member}
              reopenSignal={1}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
              onMemberInput={onMemberInput}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // It opens the way its lead does: a workbench drawer over the canvas, the
    // bar naming where you are, the settings beside a Test this member pane.
    const drawer = within(screen.getByTestId('member-drawer'));
    expect(drawer.getByTestId('step-breadcrumb')).toHaveTextContent('Researcher');
    expect(drawer.getByTestId('member-test-pane')).toBeInTheDocument();
    // What the panel *is* moved from a heading at the top of the scroll
    // into the identity band, which names the member and cannot scroll away.
    expect(
      within(drawer.getByRole('region', { name: 'Settings' })).getAllByText(
        'Member · Researcher',
      )[0],
    ).toBeInTheDocument();
    expect(
      screen.getByText('Crew member · a delegate the lead can hand work to'),
    ).toBeInTheDocument();
    const nameField = screen.getByLabelText('Member name') as HTMLInputElement;
    expect(nameField.value).toBe('Researcher');
    fireEvent.change(nameField, { target: { value: 'Analyst' } });
    expect(onMemberInput).toHaveBeenCalledWith({ name: 'Analyst' });

    // The node inspector is pre-empted by the member inspector.
    expect(screen.queryByTestId('inspector-panel')).not.toBeInTheDocument();
  });

  it('offers a way back into the member inspector once it is closed', () => {
    stubChatApi();
    const member = {
      id: 'member:agent_1:0',
      type: 'member' as const,
      position: { x: 0, y: 0 },
      data: {
        member: {
          id: 'member:agent_1:0',
          agentNodeId: 'agent_1',
          index: 0,
          position: { x: 0, y: 0 },
          name: 'Researcher',
          description: 'finds sources',
          toolCount: 0,
          skillCount: 0,
          member: { name: 'Researcher', description: 'finds sources' },
        },
      },
    };
    const { rerender } = renderPanel({
      showCrewChat: true,
      selected: null,
      selectedId: 'member:agent_1:0',
      selectedMember: member,
      reopenSignal: 0,
    });

    // A single click selects only — the pill is the way in, same as a step.
    expect(screen.queryByLabelText('Member name')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /configure member/i })).toBeInTheDocument();

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={true}
              flowId="flow-1"
              selected={null}
              selectedId="member:agent_1:0"
              selectedMember={member}
              reopenSignal={1}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByLabelText('Member name')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /configure member/i })).not.toBeInTheDocument();

    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ToastProvider>
            <EditorSidePanel
              showCrewChat={true}
              flowId="flow-1"
              selected={null}
              selectedId="member:agent_1:0"
              selectedMember={member}
              reopenSignal={1}
              closeSignal={1}
              upstreamNames={[]}
              upstreamSteps={[]}
              pinnedData={{}}
              onParamChange={vi.fn()}
              onCredentialChange={vi.fn()}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.queryByLabelText('Member name')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /configure member/i }));
    expect(screen.getByLabelText('Member name')).toBeInTheDocument();
  });
});

describe('isEditableTarget (undo/redo key scoping)', () => {
  it('claims form fields and rich-text surfaces, not the bare canvas', () => {
    const input = document.createElement('input');
    const textarea = document.createElement('textarea');
    const select = document.createElement('select');
    const editable = document.createElement('div');
    editable.setAttribute('contenteditable', 'true');
    const cmChild = document.createElement('span');
    const cm = document.createElement('div');
    cm.className = 'cm-editor';
    cm.appendChild(cmChild);
    const pane = document.createElement('div');

    expect(isEditableTarget(input)).toBe(true);
    expect(isEditableTarget(textarea)).toBe(true);
    expect(isEditableTarget(select)).toBe(true);
    expect(isEditableTarget(editable)).toBe(true);
    expect(isEditableTarget(cmChild)).toBe(true); // inside a CodeMirror
    expect(isEditableTarget(pane)).toBe(false);
    expect(isEditableTarget(null)).toBe(false);
  });

  /* A checkbox holds no text, so it has no undo stack of its own to protect.
     Claiming it made ⌘Z a no-op immediately after a member tools/skills toggle —
     precisely when the user wants it (CW-MC 1.3, caught in a real browser). */
  it('does not claim inputs that hold no text', () => {
    for (const type of ['checkbox', 'radio', 'button', 'range', 'file']) {
      const input = document.createElement('input');
      input.type = type;
      expect(isEditableTarget(input), `input[type=${type}]`).toBe(false);
    }
  });

  it('still claims text-bearing inputs', () => {
    for (const type of ['text', 'search', 'email', 'password', 'number', 'url']) {
      const input = document.createElement('input');
      input.type = type;
      expect(isEditableTarget(input), `input[type=${type}]`).toBe(true);
    }
  });
});

const TRIGGER_MANIFEST: NodeManifest = {
  name: 'tamtree.manual_trigger',
  display_name: 'Manual trigger',
  description: 'Starts the flow.',
  category: 'Core',
  kind: 'trigger',
  inputs: [],
  outputs: [{ name: 'main', type: 'main', required: false }],
  params: [],
};

const SET_MANIFEST: NodeManifest = {
  name: 'tamtree.set',
  display_name: 'Set fields',
  description: 'Sets fields on the data.',
  category: 'Core',
  kind: 'action',
  inputs: [{ name: 'main', type: 'main', required: false }],
  outputs: [{ name: 'main', type: 'main', required: false }],
  params: [],
};

const CANVAS_MANIFESTS = new Map<string, NodeManifest>([
  [TRIGGER_MANIFEST.name, TRIGGER_MANIFEST],
  [SET_MANIFEST.name, SET_MANIFEST],
]);

/**
 * Adds a step the way an author does since: the node library rail is
 * deleted, so there is no tile to click on the canvas — every add opens
 * `AddStepDialog` and picks from it. The card is disambiguated from the
 * category row of the same name by ruling out the dialog's `nav`.
 */
function addStep(displayName: string) {
  fireEvent.click(screen.getByRole('button', { name: 'Add step' }));
  const dialog = screen.getByRole('dialog', { name: 'Add a step' });
  // A card's accessible name is its display name *and* its description, so the
  // match is a prefix rather than the whole string.
  const card = within(dialog)
    .getAllByRole('button', { name: new RegExp(`^${displayName}`) })
    .find((button) => button.closest('nav') === null);
  fireEvent.click(card!);
}

function triggerOnlyDefinition(): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes: [
      {
        id: 'trigger_1',
        type: 'tamtree.manual_trigger',
        type_version: 1,
        params: {},
        position: [0, 0],
        settings: DEFAULT_NODE_SETTINGS,
        credentials: {},
      },
    ],
    connections: [],
    nodes_in_order: ['trigger_1'],
  } as unknown as FlowDefinition;
}

function stubResizeObserver() {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
}

describe('FlowCanvas undo/redo', () => {
  it('adds a node, then Cmd-Z removes it and Cmd-Shift-Z restores it', async () => {
    stubResizeObserver();
    const drafts: FlowDefinition[] = [];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={triggerOnlyDefinition()}
              manifests={CANVAS_MANIFESTS}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const undoButton = screen.getByRole('button', { name: 'Undo' });
    const redoButton = screen.getByRole('button', { name: 'Redo' });
    expect(undoButton).toBeDisabled();
    expect(redoButton).toBeDisabled();

    // Add a node from the palette → one undo entry.
    addStep('Set fields');
    await waitFor(() => expect(undoButton).toBeEnabled());
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));

    // Cmd-Z on the canvas restores the pre-add draft.
    const wrapper = container.querySelector('div.relative.min-w-0') as HTMLElement;
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true });
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(1));
    expect(undoButton).toBeDisabled();
    expect(redoButton).toBeEnabled();

    // Cmd-Shift-Z redoes it.
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true, shiftKey: true });
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
    expect(redoButton).toBeDisabled();
  });

  /* React double-invokes state updater functions under StrictMode.
     `appendAfter` used to mint its node id inside `setNodes` and call
     `setEdges` from within that updater — the second (kept) pass minted a
     different id than the first (discarded) pass's edge pointed at, leaving
     a connection to a node that no longer existed. Save then failed
     server-side. This reproduces the double-invoke under StrictMode and
     asserts every connection resolves to a node that is actually on the
     canvas. */
  it('click-add after a selection leaves no dangling edge under StrictMode', async () => {
    stubResizeObserver();
    const drafts: FlowDefinition[] = [];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <StrictMode>
        <QueryClientProvider client={client}>
          <MemoryRouter>
            <ToastProvider>
              <FlowCanvas
                flowId="flow-1"
                definition={triggerOnlyDefinition()}
                manifests={CANVAS_MANIFESTS}
                focusNodeId="trigger_1"
                onDefinitionChange={(definition) => drafts.push(definition)}
              />
            </ToastProvider>
          </MemoryRouter>
        </QueryClientProvider>
      </StrictMode>,
    );

    await waitFor(() => expect(screen.getAllByText('trigger_1').length).toBeGreaterThan(0));

    // The trigger is selected (via focusNodeId), so this click-add goes
    // through appendAfter, not the unattached-drop addNode path.
    addStep('Set fields');
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));

    const draft = drafts.at(-1)!;
    const nodeIds = new Set(draft.nodes.map((node) => node.id));
    expect(draft.connections).toHaveLength(1);
    for (const connection of draft.connections) {
      expect(nodeIds.has(connection.from_node)).toBe(true);
      expect(nodeIds.has(connection.to_node)).toBe(true);
    }
  });

  it('ignores Cmd-Z that originates inside a text field', async () => {
    stubResizeObserver();
    const drafts: FlowDefinition[] = [];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={triggerOnlyDefinition()}
              manifests={CANVAS_MANIFESTS}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    addStep('Set fields');
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));

    // A Cmd-Z whose target is a text input inside the canvas must not undo —
    // the field owns its own text history.
    const wrapper = container.querySelector('div.relative.min-w-0') as HTMLElement;
    const input = document.createElement('input');
    wrapper.appendChild(input);
    fireEvent.keyDown(input, { key: 'z', metaKey: true });

    // Still two nodes — canvas undo did not fire.
    expect(drafts.at(-1)!.nodes).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Undo' })).toBeEnabled();
  });
});

describe('the Composer on the canvas', () => {
  const TURN_ID = 'turn-1';

  class ComposerEventSource {
    static instances: ComposerEventSource[] = [];
    url: string;
    listeners = new Map<string, (event: MessageEvent<string>) => void>();

    constructor(url: string) {
      this.url = url;
      ComposerEventSource.instances.push(this);
    }

    addEventListener(type: string, handler: (event: MessageEvent<string>) => void) {
      this.listeners.set(type, handler);
    }

    close() {}

    emit(type: string, data: unknown) {
      this.listeners.get(type)?.({ data: JSON.stringify(data) } as MessageEvent<string>);
    }
  }

  function stubComposerApi() {
    ComposerEventSource.instances = [];
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes('/composer/message') && init?.method === 'POST') {
          return Promise.resolve(
            new Response(JSON.stringify({ turn_id: TURN_ID }), {
              status: 202,
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        }
        if (url.endsWith('/api/models')) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ items: [{ id: 'p1', name: 'Sonnet', is_default: true, modality: 'chat' }] }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          );
        }
        // The Add member dialog's New agent card creates one.
        if (url.endsWith('/api/agents') && init?.method === 'POST') {
          return Promise.resolve(
            new Response(JSON.stringify({ id: 'ag-new', name: 'Helper' }), {
              status: 201,
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        }
        // Empty listings for everything else — a crew canvas also pulls the
        // tool/skill/persona catalogs for its member lint.
        return Promise.resolve(
          new Response(JSON.stringify({ items: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }),
    );
    vi.stubGlobal('EventSource', ComposerEventSource as unknown as typeof EventSource);
  }

  /** What the worker hands back: the trigger plus a Set step it composed. */
  function composedDefinition(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [
        {
          id: 'trigger_1',
          type: 'tamtree.manual_trigger',
          type_version: 1,
          params: {},
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
        {
          id: 'set_1',
          type: 'tamtree.set',
          type_version: 1,
          params: {},
          position: [260, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [
        { from_node: 'trigger_1', from_port: 'main', to_node: 'set_1', to_port: 'main' },
      ],
      nodes_in_order: ['trigger_1', 'set_1'],
    } as unknown as FlowDefinition;
  }

  function mountCanvas(drafts: FlowDefinition[]) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={triggerOnlyDefinition()}
              manifests={CANVAS_MANIFESTS}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  async function startTurn(prompt = 'add a Set step') {
    const input = await screen.findByPlaceholderText('Describe a change…');
    fireEvent.change(input, { target: { value: prompt } });
    // Scoped to the Composer's own panel: on a crew canvas the Test tab's chat
    // is mounted alongside it and has a Send button of its own.
    fireEvent.click(within(input.closest('aside')!).getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(ComposerEventSource.instances.length).toBeGreaterThan(0));
    return ComposerEventSource.instances[0];
  }

  /* A turn no longer applies itself. Every test below that used to assert
     "the canvas has two nodes now" is asserting the same thing one click
     later — which is the whole behaviour change, so pressing the button is
     part of what these tests are for. */
  async function applyProposal() {
    fireEvent.click(await screen.findByRole('button', { name: 'Apply to canvas' }));
  }

  it('proposes rather than applies — the canvas is untouched until Apply', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCanvas(drafts);

    const stream = await startTurn();
    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedDefinition(),
      open_items: [],
      revision: 2,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });

    // The bar on the canvas and the card in the panel, both saying two.
    await screen.findByTestId('propose-bar');
    expect(screen.getByTestId('propose-bar')).toHaveTextContent('2 changes proposed');
    expect(screen.getByTestId('composer-proposal')).toHaveAttribute('data-status', 'pending');
    // …and nothing whatsoever on the document.
    expect(drafts.at(-1)!.nodes).toHaveLength(1);

    await applyProposal();
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
    expect(screen.queryByTestId('propose-bar')).toBeNull();
    expect(screen.getByTestId('composer-proposal')).toHaveAttribute('data-status', 'applied');
  });

  it('Discard drops the proposal without touching the document', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCanvas(drafts);

    const stream = await startTurn();
    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedDefinition(),
      open_items: [],
      revision: 2,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await screen.findByTestId('propose-bar');

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    await waitFor(() => expect(screen.queryByTestId('propose-bar')).toBeNull());
    expect(drafts.at(-1)!.nodes).toHaveLength(1);

    // Discarding is a decision, not a delete: the card stays, and offers a
    // way back for as long as it is the latest proposal.
    expect(screen.getByTestId('composer-proposal')).toHaveAttribute('data-status', 'discarded');
    fireEvent.click(screen.getByRole('button', { name: 'Apply after all' }));
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
  });

  it('applies a turn as ONE undo step — ⌘Z restores the pre-turn canvas', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    const { container } = mountCanvas(drafts);

    const undoButton = screen.getByRole('button', { name: 'Undo' });
    expect(undoButton).toBeDisabled();

    const stream = await startTurn();
    // Two edits stream in as chips; neither touches the canvas.
    stream.emit('flow_edit', {
      event: 'flow_edit',
      op: 'add_node',
      node_id: 'set_1',
      summary: 'Added "Set fields" as set_1',
      detail: {},
      revision: 1,
    });
    stream.emit('flow_edit', {
      event: 'flow_edit',
      op: 'add_connection',
      node_id: null,
      summary: 'Connected trigger_1 → set_1',
      detail: {},
      revision: 2,
    });
    expect(drafts.every((definition) => definition.nodes.length === 1)).toBe(true);

    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedDefinition(),
      open_items: [],
      revision: 2,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });

    await applyProposal();
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
    await waitFor(() => expect(undoButton).toBeEnabled());

    // One ⌘Z — not two, even though the agent made two edits.
    const wrapper = container.querySelector('div.relative.min-w-0') as HTMLElement;
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true });
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(1));
    expect(undoButton).toBeDisabled();
  });

  it('freezes canvas editing while a turn is in flight, and thaws after it', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCanvas(drafts);

    const stream = await startTurn();
    await screen.findByText('Composer is editing');

    // Adding is refused at the affordance rather than swallowed after the
    // click — the Add step button is disabled, so the dialog never opens and
    // there is nothing to pick from. `/` is held off for the same reason.
    const before = drafts.length;
    expect(screen.getByRole('button', { name: 'Add step' })).toBeDisabled();
    fireEvent.keyDown(document, { key: '/' });
    expect(screen.queryByRole('dialog', { name: 'Add a step' })).toBeNull();
    expect(drafts.length).toBe(before);
    expect(drafts.at(-1)!.nodes).toHaveLength(1);

    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'no_changes',
      definition: null,
      open_items: [],
      revision: 0,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await waitFor(() => expect(screen.queryByText('Composer is editing')).toBeNull());

    // Thawed: the same add now lands.
    addStep('Set fields');
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
  });

  it('freezes undo too — a ⌘Z mid-turn would be overwritten by the apply', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    const { container } = mountCanvas(drafts);

    // Give the user something to undo: one palette add is one history entry.
    addStep('Set fields');
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
    const undoButton = screen.getByRole('button', { name: 'Undo' });
    await waitFor(() => expect(undoButton).toBeEnabled());

    const stream = await startTurn();
    await screen.findByText('Composer is editing');
    expect(undoButton).toBeDisabled();

    const wrapper = container.querySelector('div.relative.min-w-0') as HTMLElement;
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true });
    await waitFor(() => expect(screen.getByText('Composer is editing')).toBeInTheDocument());
    expect(drafts.at(-1)!.nodes).toHaveLength(2);

    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'no_changes',
      definition: null,
      open_items: [],
      revision: 0,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await waitFor(() => expect(screen.queryByText('Composer is editing')).toBeNull());

    // Thawed: the same ⌘Z now lands.
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true });
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(1));
  });

  it('the canvas overlay Stop ends the turn and applies nothing', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCanvas(drafts);

    const stream = await startTurn();
    await screen.findByText('Composer is editing');

    // The overlay's Stop — the one the user reaches for while watching the graph.
    const stops = screen.getAllByRole('button', { name: /Stop/ });
    fireEvent.click(stops[0]);

    await waitFor(() => expect(screen.queryByText('Composer is editing')).toBeNull());
    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedDefinition(),
      open_items: [],
      revision: 2,
    });
    // Nothing applied, and the canvas is editable again.
    expect(drafts.at(-1)!.nodes).toHaveLength(1);
    addStep('Set fields');
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
  });

  it('an open item naming a step selects it, landing the user on its params', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCanvas(drafts);

    const stream = await startTurn();
    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedDefinition(),
      open_items: ['set_1 needs a value for fields'],
      revision: 1,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await applyProposal();
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));

    fireEvent.click(await screen.findByRole('button', { name: /set_1 needs a value/ }));

    // The open item lands the user on that step's params *beside* the
    // Composer that raised it. It used to close the Composer to make room —
    // which meant the panel that told you what to fix was gone by the time you
    // could fix it.
    await waitFor(() => expect(screen.getByTestId('inspector-panel')).toBeInTheDocument());
    const dock = screen.getByTestId('editor-dock');
    expect(dock.className).not.toContain('hidden');
    // `getAllBy`: "Composer" is both the panel's name in its header and the
    // speaker label above every turn it has taken.
    expect(within(dock).getAllByText('Composer').length).toBeGreaterThan(0);
  });

  /* The same panel, reached through the crew editor's Build tab. The
     crew's own edit surfaces — members — must freeze like the pipeline's. */
  const CREW_MANIFESTS = new Map<string, NodeManifest>([
    [AGENT_MANIFEST.name, AGENT_MANIFEST],
    [
      'tamtree.llm',
      {
        name: 'tamtree.llm',
        display_name: 'Model',
        description: 'A model the lead can call.',
        category: 'AI',
        kind: 'ai_sub',
        inputs: [],
        outputs: [{ name: 'ai_model', type: 'ai_model', required: false }],
        params: [],
      },
    ],
  ]);

  function crewLeadOnly(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'crew',
      nodes: [
        {
          id: 'agent_1',
          type: 'tamtree.agent',
          type_version: 1,
          params: { agent_id: 'ag_1', members: [] },
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [],
      nodes_in_order: ['agent_1'],
    } as unknown as FlowDefinition;
  }

  /** What a Build turn hands back: the lead, plus the model it wired under it. */
  function composedCrew(): FlowDefinition {
    const base = crewLeadOnly();
    return {
      ...base,
      nodes: [
        ...base.nodes,
        {
          id: 'llm_1',
          type: 'tamtree.llm',
          type_version: 1,
          params: {},
          position: [0, 160],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [
        { from_node: 'llm_1', from_port: 'ai_model', to_node: 'agent_1', to_port: 'ai_model' },
      ],
      nodes_in_order: ['agent_1', 'llm_1'],
    } as unknown as FlowDefinition;
  }

  function mountCrewCanvas(drafts: FlowDefinition[]) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={crewLeadOnly()}
              manifests={CREW_MANIFESTS}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('a Build turn on a crew applies in one step, and one ⌘Z restores it', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    const { container } = mountCrewCanvas(drafts);

    // Build is the default tab, so the input is reachable without a click.
    expect(screen.getByRole('button', { name: 'Configure' })).toHaveAttribute('aria-pressed', 'true');
    const undoButton = screen.getByRole('button', { name: 'Undo' });
    expect(undoButton).toBeDisabled();

    const stream = await startTurn('give the crew a model');
    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedCrew(),
      open_items: [],
      revision: 2,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });

    await applyProposal();
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
    await waitFor(() => expect(undoButton).toBeEnabled());

    const wrapper = container.querySelector('div.relative.min-w-0') as HTMLElement;
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true });
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(1));
    expect(undoButton).toBeDisabled();
  });

  it('freezes the crew-only edit surfaces too — "Add member" mid-turn', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCrewCanvas(drafts);

    const stream = await startTurn('give the crew a model');
    // The crew's standing pill, disabled by the soft freeze exactly as
    // the pipeline's Add step is. Clicked anyway — a disabled control that
    // still fires is the failure this is watching for.
    const pill = screen.getByRole('button', { name: /Add member/i });
    expect(pill).toBeDisabled();
    fireEvent.click(pill);

    // A member is an edit to the lead's `params.members` — it would be
    // overwritten by the turn's apply, and its commit would cost the
    // single-⌘Z guarantee.
    expect(
      drafts.every((definition) => (definition.nodes[0].params.members as unknown[]).length === 0),
    ).toBe(true);

    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedCrew(),
      open_items: [],
      revision: 1,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await applyProposal();
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));

    // Thawed: the same gesture now lands — the pill opens the catalogue and a
    // card in it creates the member (New agent, named in its dialog).
    fireEvent.click(screen.getByRole('button', { name: /Add member/i }));
    /* `findAll`, not `find`: once a crew pick is remembered the catalogue
       leads "All" with a recents row, so the same card is on screen twice. */
    fireEvent.click((await screen.findAllByRole('button', { name: /^New agent/ }))[0]);
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Helper' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create and add' }));
    await waitFor(() =>
      expect(drafts.at(-1)!.nodes[0].params.members as unknown[]).toHaveLength(1),
    );
  });

  it('a tab switch mid-turn keeps the stream — the result still applies', async () => {
    stubResizeObserver();
    stubComposerApi();
    const drafts: FlowDefinition[] = [];
    mountCrewCanvas(drafts);

    const stream = await startTurn('give the crew a model');
    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    expect(screen.getByText('Composer').closest('div.hidden')).not.toBeNull();

    // The turn is still live behind the hidden tab: its result reaches the
    // canvas as a proposal whether or not the user is watching the Build
    // panel, and the Build tab it lands on is where the decision is taken.
    stream.emit('composer_done', {
      event: 'composer_done',
      status: 'applied',
      definition: composedCrew(),
      open_items: [],
      revision: 1,
    });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await screen.findByTestId('propose-bar');
    fireEvent.click(screen.getByRole('button', { name: 'Configure' }));
    await applyProposal();
    await waitFor(() => expect(drafts.at(-1)!.nodes).toHaveLength(2));
  });

  /* A viewed run is shown as it ran. The crew chat talks to the draft, so
     it has no place beside a past run — the dock goes with the Composer. */
  it('offers no crew chat while a past run is viewed', () => {
    stubResizeObserver();
    stubComposerApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows/flow-1/edit?run=run-old']}>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={crewLeadOnly()}
              manifests={CREW_MANIFESTS}
              readOnly
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.queryByRole('button', { name: 'Try it' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Chat as a customer')).not.toBeInTheDocument();
    expect(screen.queryByText('Talk to your draft crew')).not.toBeInTheDocument();
  });

  /* A crew run viewed while it runs: its trace was fetched once, froze at the
     delegations, and once the run finished every member read as one that never
     came back — "Failed" on a run that succeeded. The trace follows the run to
     its end. */
  it('fetches a pinned crew run’s trace again once the run finishes', async () => {
    stubResizeObserver();
    let status = 'running';
    const eventCalls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input);
        const json = (body: unknown) =>
          Promise.resolve(
            new Response(JSON.stringify(body), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        if (url.includes('/api/runs/run-live/events')) {
          eventCalls.push(status);
          return json({ items: [] });
        }
        if (/\/api\/runs\/run-live(\?|$)/.test(url)) {
          return json({ id: 'run-live', flow_id: 'flow-1', status });
        }
        return json({ items: [] });
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/flows/flow-1/edit?run=run-live']}>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={crewLeadOnly()}
              manifests={CREW_MANIFESTS}
              readOnly
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(eventCalls).toContain('running'));
    status = 'succeeded';
    await waitFor(() => expect(eventCalls).toContain('succeeded'), { timeout: 4000 });
  });
});

describe('crew members on the canvas', () => {
  function crewWithLead(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'crew',
      nodes: [
        {
          id: 'agent_1',
          type: 'tamtree.agent',
          type_version: 1,
          params: { agent_id: 'ag_1', members: [] },
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [],
      nodes_in_order: ['agent_1'],
    } as unknown as FlowDefinition;
  }

  it('"New agent" creates an agent and appends a member based on it', async () => {
    stubResizeObserver();
    stubChatApi((url, init) =>
      url.endsWith('/api/agents') && init?.method === 'POST'
        ? Promise.resolve(
            new Response(JSON.stringify({ id: 'ag-new', name: 'Researcher' }), {
              status: 201,
              headers: { 'Content-Type': 'application/json' },
            }),
          )
        : null,
    );
    const drafts: FlowDefinition[] = [];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={crewWithLead()}
              manifests={new Map([[AGENT_MANIFEST.name, AGENT_MANIFEST]])}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // The standing pill opens the crew catalogue; the member is created
    // by picking a card in it. The palette column that used to do this in one
    // click is gone.
    fireEvent.click(screen.getByRole('button', { name: /Add member/i }));
    /* `findAll`, not `find`: once a crew pick is remembered the catalogue
       leads "All" with a recents row, so the same card is on screen twice. */
    fireEvent.click((await screen.findAllByRole('button', { name: /^New agent/ }))[0]);
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Researcher' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create and add' }));

    await waitFor(() => {
      const members = drafts.at(-1)!.nodes[0].params.members as Record<string, unknown>[];
      expect(members).toEqual([{ name: 'Researcher', description: '', agent_id: 'ag-new' }]);
    });
    // The synthetic member node never leaks into the serialized graph.
    expect(drafts.at(-1)!.nodes).toHaveLength(1);
  });
});

describe('trigger health on the canvas', () => {
  /* React Flow leaves a node `visibility: hidden` until it is measured, and
     jsdom never measures — so canvas nodes are outside the accessibility tree
     here and `getByRole`/`getByLabelText` cannot see them (an accessible name
     computes to "" for a hidden element). The dot is queried off the container
     instead; a real browser renders it normally.
     Every idle tile now also carries its own `role="status"` "Ready"
     corner dot (a different signal — run status, not trigger health), so
     the query is scoped to the `Trigger:`-prefixed `aria-label` this
     describe block actually cares about. */
  const dot = (container: HTMLElement) => container.querySelector('[role="status"][aria-label^="Trigger:"]');

  function stubHealth(items: unknown[]) {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input);
        const body = url.includes('/triggers') ? { items } : { items: [] };
        return Promise.resolve(
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }),
    );
  }

  function health(overrides: Record<string, unknown> = {}) {
    return {
      trigger_id: 't1',
      kind: 'schedule',
      node_id: 'trigger_1',
      enabled: true,
      last_fire_at: new Date().toISOString(),
      last_status: 'ok',
      last_error: null,
      fired_count: 1,
      filtered_count: 0,
      next_fire_at: null,
      last_sample: null,
      ...overrides,
    };
  }

  function renderCanvas() {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={triggerOnlyDefinition()}
              manifests={CANVAS_MANIFESTS}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('shows no dot when the flow has no registered triggers', async () => {
    stubHealth([]);
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(dot(container)).toBeNull();
  });

  it('matches health onto the node it was registered from', async () => {
    stubHealth([health({ last_status: 'error', last_error: 'the endpoint could not be reached' })]);
    const { container } = renderCanvas();

    await waitFor(() => expect(dot(container)).not.toBeNull());
    expect(dot(container)!.getAttribute('aria-label')).toBe('Trigger: Not working');
    expect(dot(container)!.getAttribute('title')).toContain('the endpoint could not be reached');
  });

  it('leaves a node alone when the health belongs to a different node', async () => {
    stubHealth([health({ node_id: 'some_other_node' })]);
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(dot(container)).toBeNull();
  });
});

/* A failed run's banner links here with the node its failure names.
   Landing on the graph in general would leave the reader to find the step
   themselves — which is the work the link exists to save. */
describe('FlowCanvas focusNodeId', () => {
  function twoNodeDefinition(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [
        {
          id: 'trigger_1',
          type: 'tamtree.manual_trigger',
          type_version: 1,
          params: {},
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
        {
          id: 'greet',
          type: 'tamtree.set',
          type_version: 1,
          params: {},
          position: [200, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [],
      nodes_in_order: ['trigger_1', 'greet'],
    } as unknown as FlowDefinition;
  }

  function renderWithFocus(focusNodeId: string | null) {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={twoNodeDefinition()}
              manifests={CANVAS_MANIFESTS}
              focusNodeId={focusNodeId}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('opens the named step on arrival', async () => {
    const { container } = renderWithFocus('greet');
    // The *inspector* for that node — the canvas shows the node either way,
    // so only the open panel proves the link landed somewhere useful. (The
    // palette is an `aside` too; the inspector is the last one.)
    await waitFor(() => {
      const inspector = [...container.querySelectorAll('aside')].at(-1) as HTMLElement;
      // The type line reads "<display name> · <what it does>", so match the
      // name within it rather than as the whole string.
      expect(within(inspector).getByText(/Set fields/)).toBeInTheDocument();
      expect(within(inspector).getByText('greet')).toBeInTheDocument();
    });
  });

  it('opens nothing when the step named is no longer on the canvas', async () => {
    // The workflow gets edited after a run fails; a link into a node someone
    // has since deleted must land quietly, not select the wrong step.
    const { container } = renderWithFocus('deleted_node');
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    // No inspector took the panel cell — it still holds what it holds when
    // nothing is selected, rather than the params of some other step.
    const panel = [...container.querySelectorAll('aside')].at(-1) as HTMLElement;
    expect(within(panel).queryByText(/Set fields/)).toBeNull();
  });
});

/* "Move into a loop" — the rule and the graph rewrite are unit tested in
   extract-loop.test.ts; what is tested here is the wiring only a mounted canvas
   can show: that the button reports its refusal, that a real click creates AND
   publishes a body flow before touching the canvas, and that the whole rewrite
   lands as ONE undo entry. */
describe('FlowCanvas "Move into a loop"', () => {
  const LOOP_MANIFEST: NodeManifest = {
    name: 'tamtree.loop',
    display_name: 'Loop',
    description: 'Runs another flow repeatedly.',
    category: 'Flow',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [
      { name: 'main', type: 'main', required: false },
      { name: 'failed', type: 'main', required: false },
    ],
    params: [
      { name: 'flow_id', label: 'Loop body', type: 'loop_body_reference' },
      { name: 'mode', label: 'Repeat', type: 'options', default: 'for_each' },
      { name: 'batch_size', label: 'Items per pass', type: 'number', default: 1 },
      { name: 'on_item_error', label: 'When a pass fails', type: 'options', default: 'stop' },
    ],
  };
  const BODY_TRIGGER_MANIFEST: NodeManifest = {
    name: 'tamtree.subworkflow_trigger',
    display_name: 'Sub-workflow Trigger',
    description: 'Starts the flow when another flow runs it as a step.',
    category: 'Triggers',
    kind: 'trigger',
    inputs: [],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [{ name: 'input_schema', label: 'Expected input', type: 'json' }],
  };
  const MANIFESTS = new Map<string, NodeManifest>([
    ...CANVAS_MANIFESTS,
    [LOOP_MANIFEST.name, LOOP_MANIFEST],
    [BODY_TRIGGER_MANIFEST.name, BODY_TRIGGER_MANIFEST],
  ]);

  /* Manual Trigger → Set Fields, wired. One step is a legal chain, and it is
     the only selection a jsdom canvas can make on its own (via `focusNodeId`,
     which selects exactly the node it names). */
  function connectedPair(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [
        {
          id: 'trigger_1',
          type: 'tamtree.manual_trigger',
          type_version: 1,
          params: {},
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
        {
          id: 'greet',
          type: 'tamtree.set',
          type_version: 1,
          params: { fields: { hello: 'world' } },
          position: [200, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [{ from_node: 'trigger_1', from_port: 'main', to_node: 'greet', to_port: 'main' }],
      nodes_in_order: ['trigger_1', 'greet'],
    } as unknown as FlowDefinition;
  }

  /** Records every request so the test can assert the *order* of create then
   *  publish — a body that is referenced before it is published cannot run. */
  function stubFlowApi(publishStatus = 200) {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        calls.push(`${method} ${url.replace(/^https?:\/\/[^/]+/, '')}`);
        if (url.endsWith('/api/flows') && method === 'POST') {
          return Promise.resolve(
            new Response(JSON.stringify({ id: 'body-1', name: 'Scenes — loop body' }), {
              status: 201,
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        }
        if (url.endsWith('/publish')) {
          return Promise.resolve(
            new Response(
              JSON.stringify(
                publishStatus === 200
                  ? { id: 'body-1', published_version: 1 }
                  : { code: 'gate_blocked', message: 'its eval gate did not pass.' },
              ),
              { status: publishStatus, headers: { 'Content-Type': 'application/json' } },
            ),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify({ items: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }),
    );
    return calls;
  }

  function renderCanvas(drafts: FlowDefinition[], focusNodeId: string | null) {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              flowName="Scenes"
              definition={connectedPair()}
              manifests={MANIFESTS}
              focusNodeId={focusNodeId}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  const button = () => screen.getByRole('button', { name: /Move into a loop/ });

  afterEach(() => vi.unstubAllGlobals());

  it('is offered but refused — with the reason — when nothing is selected', async () => {
    stubFlowApi();
    renderCanvas([], null);
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(button()).toBeDisabled();
    expect(button()).toHaveAttribute(
      'title',
      'Select the steps that should run once per item.',
    );
  });

  it('refuses a trigger with a reason an author can act on', async () => {
    stubFlowApi();
    renderCanvas([], 'trigger_1');
    await waitFor(() => expect(button()).toBeDisabled());
    expect(button().getAttribute('title')).toContain('starts the flow');
  });

  it('creates the body, publishes it, then swaps the step for a Loop in one undo entry', async () => {
    const drafts: FlowDefinition[] = [];
    const calls = stubFlowApi();
    const { container } = renderCanvas(drafts, 'greet');

    await waitFor(() => expect(button()).toBeEnabled());
    const before = drafts.length;
    fireEvent.click(button());

    await waitFor(() => expect(drafts.length).toBeGreaterThan(before));
    // Create, then publish — in that order. (The step panel's inline Test
    // step plan reads `/run-plan`, which writes nothing.)
    expect(calls.filter((call) => call.startsWith('POST') && !call.endsWith('/run-plan'))).toEqual([
      'POST /api/flows',
      'POST /api/flows/body-1/publish',
    ]);
    // The body carries the moved step behind a Sub-workflow Trigger.
    const created = JSON.parse(
      (vi.mocked(fetch).mock.calls.find(
        ([input, init]) =>
          (init as RequestInit | undefined)?.method === 'POST' && String(input).endsWith('/api/flows'),
      )![1] as RequestInit).body as string,
    );
    expect(created.name).toBe('Scenes — loop body');
    expect(created.definition.nodes.map((node: { type: string }) => node.type)).toEqual([
      'tamtree.subworkflow_trigger',
      'tamtree.set',
    ]);
    expect(created.definition.nodes[1].params).toEqual({ fields: { hello: 'world' } });

    // The parent now runs the body once per item, still fed by the trigger.
    const draft = drafts.at(-1)!;
    const loop = draft.nodes.find((node) => node.type === 'tamtree.loop')!;
    expect(draft.nodes.map((node) => node.type)).toEqual([
      'tamtree.manual_trigger',
      'tamtree.loop',
    ]);
    expect(loop.params).toMatchObject({
      flow_id: 'body-1',
      mode: 'for_each',
      batch_size: 1,
      on_item_error: 'skip',
    });
    expect(draft.connections).toEqual([
      { from_node: 'trigger_1', from_port: 'main', to_node: loop.id, to_port: 'main' },
    ]);

    // One undo entry for the whole move: ⌘Z puts the step back, in one go.
    const wrapper = container.querySelector('div.relative.min-w-0') as HTMLElement;
    fireEvent.keyDown(wrapper, { key: 'z', metaKey: true });
    await waitFor(() =>
      expect(drafts.at(-1)!.nodes.map((node) => node.type)).toEqual([
        'tamtree.manual_trigger',
        'tamtree.set',
      ]),
    );
  });

  it('still rewires the canvas when the body cannot be published, and says so', async () => {
    const drafts: FlowDefinition[] = [];
    stubFlowApi(422);
    renderCanvas(drafts, 'greet');

    await waitFor(() => expect(button()).toBeEnabled());
    fireEvent.click(button());

    // The body flow exists and is referenced either way — leaving the canvas
    // half-moved would be worse than a loop whose body needs publishing.
    await waitFor(() =>
      expect(drafts.at(-1)!.nodes.some((node) => node.type === 'tamtree.loop')).toBe(true),
    );
    expect(await screen.findByText(/isn’t published/)).toBeInTheDocument();
    expect(screen.getByText(/Publish it before this loop can run/)).toBeInTheDocument();
  });
});

/* PR 1 — canvas furniture and pan/zoom conventions. These pin the *decisions*,
   not React Flow's implementation of them, because the decisions are the part a
   future refactor would quietly reverse.

   One of those decisions has since been reversed on purpose: "the pointer is
   the resting tool" is now "the *hand* is the resting mode, and the pointer is
   one keypress away" (`canvas-tool.ts`). What that reversal risked is the
   deselect the old rule was written to protect, so that is asserted below in
   hand mode specifically. */
describe('canvas furniture and pan conventions', () => {
  function renderCanvas() {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={triggerOnlyDefinition()}
              manifests={CANVAS_MANIFESTS}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('replaces the stock controls with the zoom readout, Fit and Focus', async () => {
    renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(screen.getByTitle('Reset zoom to 100%')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fit' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Focus' })).toBeInTheDocument();
    // React Flow's own control bar is gone, not merely restyled.
    expect(document.querySelector('.react-flow__controls')).toBeNull();
  });

  it('shows the minimap on every graph, however small', async () => {
    // No auto-hide threshold: furniture that appears and disappears on a node
    // count reads as instability, and the rule is never discovered anyway.
    renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(screen.getByLabelText('Workflow minimap')).toBeInTheDocument();
  });

  it('arms panning while space is held and disarms on release', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    const wrapper = container.querySelector('[data-pan-armed]');
    expect(wrapper).toBeNull(); // pointer is the resting tool

    fireEvent.keyDown(document, { code: 'Space' });
    expect(container.querySelector('[data-pan-armed]')).not.toBeNull();

    fireEvent.keyUp(document, { code: 'Space' });
    expect(container.querySelector('[data-pan-armed]')).toBeNull();
  });

  it('does not arm panning on a space typed into a field', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    const field = document.createElement('input');
    document.body.appendChild(field);
    fireEvent.keyDown(field, { code: 'Space' });
    expect(container.querySelector('[data-pan-armed]')).toBeNull();
    field.remove();
  });

  it('disarms when the window loses focus mid-hold', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { code: 'Space' });
    expect(container.querySelector('[data-pan-armed]')).not.toBeNull();
    // Otherwise a ⌘-Tab away while panning leaves the hand cursor stuck on,
    // because the keyup lands in another window.
    fireEvent.blur(window);
    expect(container.querySelector('[data-pan-armed]')).toBeNull();
  });

  /* The pane's `draggable` class is React Flow's own read of `panOnDrag`
     (`panOnDrag === true || panOnDrag.includes(0)`), so asserting it is
     asserting the prop actually reached the canvas rather than that we passed
     it. `selection` appears while a marquee is in flight, which a jsdom pointer
     sequence cannot produce, so the marquee itself is the e2e's job. */
  function pane(container: HTMLElement): HTMLElement {
    return container.querySelector('.react-flow__pane') as HTMLElement;
  }

  it('rests in hand mode, with the left button bound to panning', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(container.querySelector('[data-tool="hand"]')).not.toBeNull();
    expect(pane(container).classList.contains('draggable')).toBe(true);
    expect(screen.getByTestId('canvas-tool-hand')).toHaveAttribute('aria-pressed', 'true');
  });

  it('switches modes on V/H, and swaps the left button between pan and marquee', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());

    fireEvent.keyDown(document, { code: 'KeyV' });
    await waitFor(() => expect(container.querySelector('[data-tool="select"]')).not.toBeNull());
    // Select buys the marquee with the pan — there is only one left button.
    expect(pane(container).classList.contains('draggable')).toBe(false);
    expect(screen.getByTestId('canvas-tool-select')).toHaveAttribute('aria-pressed', 'true');

    fireEvent.keyDown(document, { code: 'KeyH' });
    await waitFor(() => expect(container.querySelector('[data-tool="hand"]')).not.toBeNull());
    expect(pane(container).classList.contains('draggable')).toBe(true);
  });

  it('leaves E alone — edit mode is gone and its key with it', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { code: 'KeyE' });
    expect(container.querySelector('[data-tool="hand"]')).not.toBeNull();
  });

  it('does not switch modes on a letter typed into a field', async () => {
    // These are unmodified letters, so the editable-target guard is the *whole*
    // safety mechanism: an `H` typed into a step's name must stay an `H`.
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    const field = document.createElement('input');
    document.body.appendChild(field);
    fireEvent.keyDown(field, { code: 'KeyV' });
    expect(container.querySelector('[data-tool="hand"]')).not.toBeNull();
    field.remove();
  });

  it('leaves ⌘/Ctrl shortcuts alone', async () => {
    // ⌘E and friends belong to the browser and to the app's own chords.
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { code: 'KeyE', metaKey: true });
    expect(container.querySelector('[data-tool="hand"]')).not.toBeNull();
  });

  it('switches modes from the toolbar buttons too', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('canvas-tool-select'));
    await waitFor(() => expect(container.querySelector('[data-tool="select"]')).not.toBeNull());
  });

  it('still deselects on a plain click on blank canvas — in hand mode', async () => {
    /* The one thing the reversal risked. React Flow fires `onPaneClick` on a
       zero-distance drag, so a click still clears the selection even though a
       drag now pans; Focus is the observable that depends on it, exactly as the
       inspector's empty state does. */
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    const focus = screen.getByRole('button', { name: 'Focus' });
    expect(focus).toBeDisabled();

    fireEvent.click(container.querySelector('.react-flow__node') as HTMLElement);
    await waitFor(() => expect(focus).toBeEnabled());

    expect(container.querySelector('[data-tool="hand"]')).not.toBeNull();
    fireEvent.click(pane(container));
    await waitFor(() => expect(focus).toBeDisabled());
  });
});

/* PR 3's gate: a synthetic SSE sequence has to drive the whole live-run
   surface — the tiles, the edges and the progress bar — from one `RunProgress`.
   Fed through `applyRunEvent` rather than hand-built state, so the test breaks
   if the wire shapes and the UI ever stop agreeing. */
describe('the live run layer', () => {
  function twoStepDefinition(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [
        {
          id: 'trigger_1',
          type: 'tamtree.manual_trigger',
          type_version: 1,
          params: {},
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
        {
          id: 'greet',
          type: 'tamtree.set',
          type_version: 1,
          params: {},
          position: [200, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [
        { from_node: 'trigger_1', from_port: 'main', to_node: 'greet', to_port: 'main' },
      ],
      nodes_in_order: ['trigger_1', 'greet'],
    } as unknown as FlowDefinition;
  }

  function play(events: unknown[]) {
    return events.reduce<RunProgress>(applyRunEvent, newRunProgress('run-1', 2, 1_000));
  }

  /* The canvas paints the run named in `?run=` and no other, so a live run
     handed in without one is *build mode* — see the last test in this block.
     Pressing Run writes the param, which is why every case below that is
     about a run in flight pins it. */
  function renderWithRun(run: RunProgress | null, { pinned = true } = {}) {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const url = pinned && run ? `/flows/flow-1/edit?run=${run.runId}` : '/flows/flow-1/edit';
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[url]}>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={twoStepDefinition()}
              manifests={CANVAS_MANIFESTS}
              run={run}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('shows no progress bar until a run starts', async () => {
    renderWithRun(null);
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(screen.queryByRole('progressbar')).toBeNull();
  });

  /* The run drawer's opening mode: folded on a plain visit, since a run is
     not what the reader came to look at; already open when `?run=` says
     otherwise, since a deep link or "reveal the failed step" landed here to
     show that run, not to hide it behind a header bar. */
  it('opens the run drawer collapsed on a plain visit, with nothing pinned', async () => {
    renderWithRun(null, { pinned: false });
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(await screen.findByRole('button', { name: 'Show run drawer' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Collapse run drawer' })).toBeNull();
  });

  it('opens the run drawer already docked when the URL pins a run', async () => {
    const run = play([{ event: 'step_start', step_id: 'trigger_1' }]);
    renderWithRun(run, { pinned: true });
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(await screen.findByRole('button', { name: 'Collapse run drawer' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show run drawer' })).toBeNull();
  });

  it('advances the bar by completed steps, never by elapsed time', async () => {
    const run = play([
      { event: 'step_start', step_id: 'trigger_1' },
      {
        event: 'step_complete',
        step_id: 'trigger_1',
        status: 'succeeded',
        duration_ms: 5,
        output_ref: null,
      },
      { event: 'step_start', step_id: 'greet' },
    ]);
    renderWithRun(run);
    await waitFor(() => expect(screen.getByRole('progressbar')).toBeInTheDocument());
    const bar = screen.getByRole('progressbar');
    expect(bar.getAttribute('aria-valuenow')).toBe('1');
    expect(bar.getAttribute('aria-valuemax')).toBe('2');
    expect(bar.getAttribute('aria-valuetext')).toMatch(/1 of 2 steps$/);
    expect(bar.getAttribute('aria-valuetext')).not.toMatch(/%/);
    expect((bar.firstElementChild as HTMLElement).style.width).toBe('50%');
  });

  it('stops the bar where the run stopped and turns it critical', async () => {
    const run = play([
      {
        event: 'step_complete',
        step_id: 'trigger_1',
        status: 'succeeded',
        duration_ms: 5,
        output_ref: null,
      },
      { event: 'run_failed', error_code: 'node_error', message: 'boom', node_id: 'greet' },
    ]);
    renderWithRun(run);
    await waitFor(() => expect(screen.getByRole('progressbar')).toBeInTheDocument());
    const fill = screen.getByRole('progressbar').firstElementChild as HTMLElement;
    // Two of two reported (one succeeded, one blamed) — but the bar's colour
    // is what says the run did not finish well.
    expect(fill.className).toContain('bg-danger');
    expect(screen.getByRole('progressbar').getAttribute('aria-valuetext')).toMatch(/^Run failed/);
  });

  it('drives the tile state layer from the same events', async () => {
    const run = play([{ event: 'step_start', step_id: 'greet' }]);
    const { container } = renderWithRun(run);
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());
    const states = [...container.querySelectorAll('[data-state]')].map(
      (el) => (el as HTMLElement).dataset.state,
    );
    expect(states).toContain('running');
    expect(screen.getByLabelText('Running')).toBeInTheDocument();
  });

  /* Build mode paints nothing. Paint is a claim about one particular
     execution; a canvas that colours itself from a run nothing on screen names
     is the doubt this whole change exists to remove. So an unpinned run does
     not reach the tiles, the bar or the drawer — however live it is. */
  it('paints nothing at all with no run pinned', async () => {
    const run = play([{ event: 'step_start', step_id: 'greet' }]);
    const { container } = renderWithRun(run, { pinned: false });
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());
    const states = [...container.querySelectorAll('[data-state]')].map(
      (el) => (el as HTMLElement).dataset.state,
    );
    expect(states).not.toContain('running');
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.queryByLabelText('Running')).toBeNull();
  });
});

/* Per-step last-run telemetry: "ran 2m ago · 180 ms · $0.002" in the
   tile's label stack. Read-only and draft-safe, so what matters here is the
   *wiring*: one fetch for the latest run, one for its steps, none of either
   when the flow has never run, and a refetch when this session's own run
   finishes (the formatting laws themselves are `last-run.test.ts`'s job). */
describe('last-run telemetry on the canvas', () => {
  function twoStepDefinition(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [
        {
          id: 'trigger_1',
          type: 'tamtree.manual_trigger',
          type_version: 1,
          params: {},
          position: [0, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
        {
          id: 'greet',
          type: 'tamtree.set',
          type_version: 1,
          params: {},
          position: [200, 0],
          settings: DEFAULT_NODE_SETTINGS,
          credentials: {},
        },
      ],
      connections: [
        { from_node: 'trigger_1', from_port: 'main', to_node: 'greet', to_port: 'main' },
      ],
      nodes_in_order: ['trigger_1', 'greet'],
    } as unknown as FlowDefinition;
  }

  function runsResponse(items: unknown[]) {
    return { items, next_cursor: null };
  }

  function stepOut(overrides: Record<string, unknown> = {}) {
    return {
      step_index: 0,
      node_id: 'greet',
      node_type: 'tamtree.set',
      status: 'succeeded',
      output_ref: null,
      duration_ms: 180,
      error: null,
      tokens_in: 0,
      tokens_out: 0,
      cost_usd: 0.002,
      model: null,
      provider: null,
      started_at: null,
      finished_at: new Date(Date.now() - 120_000).toISOString(),
      ...overrides,
    };
  }

  /** Records every request URL so a test can assert *which* endpoints were
   *  hit (and how many times), not just what they returned. */
  function stubRuns(routes: { runs?: unknown; steps?: Record<string, unknown> }) {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input);
        calls.push(url.replace(/^https?:\/\/[^/]+/, ''));
        if (url.includes('/api/runs/') && url.endsWith('/steps')) {
          const runId = url.match(/\/api\/runs\/([^/]+)\/steps/)?.[1] ?? '';
          return Promise.resolve(
            new Response(JSON.stringify(routes.steps?.[runId] ?? { items: [] }), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        }
        if (url.includes('/api/runs?')) {
          return Promise.resolve(
            new Response(JSON.stringify(routes.runs ?? runsResponse([])), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        }
        /* A run record for a run the test gave steps for. The catch-all's
           `{ items: [] }` is not a run: the editor read it as a run that does
           not exist and dropped a `?run=` pin, so the canvas went back to the
           latest run's steps, a request later in the test, and on time. */
        const single = url.match(/\/api\/runs\/([^/?]+)$/)?.[1];
        if (single && routes.steps?.[single]) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ id: single, flow_id: 'flow-1', status: 'succeeded' }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify({ items: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }),
    );
    return calls;
  }

  function renderWithRuns(
    routes: { runs?: unknown; steps?: Record<string, unknown> },
    run: RunProgress | null = null,
    entry = '/flows/flow-1/edit',
  ) {
    const calls = stubRuns(routes);
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const result = render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[entry]}>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={twoStepDefinition()}
              manifests={CANVAS_MANIFESTS}
              run={run}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return { ...result, calls, client };
  }

  it('fetches the latest run and shows the pill on the node it matches', async () => {
    const { calls } = renderWithRuns({
      runs: runsResponse([{ id: 'run-9', flow_id: 'flow-1', status: 'succeeded' }]),
      steps: { 'run-9': { items: [stepOut()] } },
    });
    expect(await screen.findByText('ran 2m ago · 180 ms · $0.002')).toBeInTheDocument();
    expect(calls.some((url) => url.includes('/api/runs/run-9/steps'))).toBe(true);
  });

  it('never asks for steps when the flow has no runs', async () => {
    const { calls } = renderWithRuns({ runs: runsResponse([]) });
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());
    expect(calls.some((url) => url.includes('/steps'))).toBe(false);
  });

  it('says nothing for a node the run never reached', async () => {
    renderWithRuns({
      runs: runsResponse([{ id: 'run-9', flow_id: 'flow-1', status: 'succeeded' }]),
      steps: { 'run-9': { items: [stepOut({ node_id: 'trigger_1' })] } },
    });
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());
    expect(screen.queryByText(/ago/)).toBeNull();
  });

  /* The pill follows whichever run the editor is *showing*.

     It used to follow the flow's latest run unconditionally, while the tile's
     border followed the drawer's run. During a live run that difference is
     deliberate (last-run telemetry is history-only), but once an arbitrary run can be pinned
     the same tile could carry run A's border over run B's "ran 2m ago · 180 ms"
     — two runs on one tile, which is the whole confusion at tile scale. */
  it('reads the pinned run’s steps, not the flow’s latest', async () => {
    const { calls } = renderWithRuns(
      {
        runs: runsResponse([{ id: 'run-9', flow_id: 'flow-1', status: 'succeeded' }]),
        steps: {
          'run-9': { items: [stepOut({ duration_ms: 999 })] },
          'run-old': { items: [stepOut()] },
        },
      },
      null,
      '/flows/flow-1/edit?run=run-old',
    );
    expect(await screen.findByText('ran 2m ago · 180 ms · $0.002')).toBeInTheDocument();
    // And it costs nothing extra: this is the very key the run tree fetched.
    expect(calls.filter((url) => url.includes('/api/runs/run-old/steps')).length).toBe(1);
    expect(calls.some((url) => url.includes('/api/runs/run-9/steps'))).toBe(false);
  });

  it('falls back to the flow’s latest run in build mode', async () => {
    // Nothing pinned, nothing claiming to be what you are looking at — but an
    // idle tile can still answer "what did this do last time", which is the
    // one thing last-run telemetry was always for.
    const { calls } = renderWithRuns({
      runs: runsResponse([{ id: 'run-9', flow_id: 'flow-1', status: 'succeeded' }]),
      steps: { 'run-9': { items: [stepOut()] } },
    });
    expect(await screen.findByText('ran 2m ago · 180 ms · $0.002')).toBeInTheDocument();
    expect(calls.some((url) => url.includes('/api/runs/run-9/steps'))).toBe(true);
  });

  it('refetches the latest run once this session’s own run finishes', async () => {
    const running = newRunProgress('run-live', 2, 1_000);
    const { calls, rerender, client } = renderWithRuns(
      { runs: runsResponse([{ id: 'run-9', flow_id: 'flow-1', status: 'succeeded' }]) },
      running,
    );
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());
    const before = calls.filter((url) => url.includes('/api/runs?')).length;

    // Same query client, same fetch stub — only `run`'s status moves from
    // running to terminal, the one edge that should trigger the refetch.
    const finished = applyRunEvent(running, { event: 'run_complete', status: 'succeeded', seq: 1 });
    rerender(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={twoStepDefinition()}
              manifests={CANVAS_MANIFESTS}
              run={finished}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() =>
      expect(calls.filter((url) => url.includes('/api/runs?')).length).toBeGreaterThan(before),
    );
  });
});

/* PR 8 — the empty canvas and ⌘K. Both are ordinary DOM, so unlike the edge
   affordance they are testable here; the e2e spec covers the parts that need a
   real viewport (the jump-to pan, the overlay stacking). */
describe('canvas empty state and command palette', () => {
  function emptyDefinition(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [],
      connections: [],
      nodes_in_order: [],
    } as unknown as FlowDefinition;
  }

  function renderCanvas(definition: FlowDefinition, props: Record<string, unknown> = {}) {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={definition}
              manifests={CANVAS_MANIFESTS}
              {...props}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('prompts on a canvas with nothing on it, and not otherwise', async () => {
    renderCanvas(emptyDefinition());
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: /What are you trying to build/ })).toBeInTheDocument(),
    );
  });

  it('stays out of the way as soon as there is a step', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(screen.queryByRole('heading', { name: /What are you trying to build/ })).toBeNull();
  });

  it('routes the empty state through the same picker as everything else', async () => {
    renderCanvas(emptyDefinition());
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Add the first step/ })).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByRole('button', { name: /Add the first step/ }));
    expect(screen.getByRole('dialog', { name: 'Add a step' })).toBeInTheDocument();
  });

  it('opens on ⌘K and closes on it again', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());

    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).toBeNull();
  });

  /* Two searches at once is nobody's idea of a shortcut. */
  it('stands aside while the step picker is open', async () => {
    renderCanvas(emptyDefinition());
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Add the first step/ })).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByRole('button', { name: /Add the first step/ }));
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).toBeNull();
  });

  it('lists every step in the workflow, by the id its tile shows', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    const palette = screen.getByRole('dialog', { name: 'Command palette' });
    expect(within(palette).getByRole('button', { name: /trigger_1/ })).toBeInTheDocument();
    expect(within(palette).getByRole('heading', { name: 'Steps in this workflow' })).toBeInTheDocument();
  });

  /* A crew has no test run at all — the backend 409s — so the command is
     absent rather than disabled: it is not a thing a crew can do. */
  it('offers Run only when the page supplies one', async () => {
    const { unmount } = renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    expect(
      within(screen.getByRole('dialog', { name: 'Command palette' })).queryByRole('button', {
        name: /^Plan run$/,
      }),
    ).toBeNull();
    unmount();

    renderCanvas(triggerOnlyDefinition(), { onTestRun: vi.fn() });
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    expect(
      within(screen.getByRole('dialog', { name: 'Command palette' })).getByRole('button', {
        name: /^Plan run$/,
      }),
    ).toBeInTheDocument();
  });

  it('fires the run and closes', async () => {
    const onTestRun = vi.fn();
    renderCanvas(triggerOnlyDefinition(), { onTestRun });
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    fireEvent.click(
      within(screen.getByRole('dialog', { name: 'Command palette' })).getByRole('button', {
        name: /^Plan run$/,
      }),
    );
    expect(onTestRun).toHaveBeenCalled();
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).toBeNull();
  });

  /* The node library rail is gone — ~170px of header row, wrapping tab
     row and tile strip between the toolbar and the canvas, open whether or not
     you were adding anything. Nothing takes its vertical space now, and the
     command that used to toggle it has nothing left to toggle. */
  it('reserves nothing above the canvas for a library', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    expect(screen.queryAllByRole('tab')).toHaveLength(0);

    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    const palette = screen.getByRole('dialog', { name: 'Command palette' });
    expect(within(palette).queryByRole('button', { name: /node library/i })).toBeNull();
  });

  it('opens the add-step dialog from the canvas button', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Add step' }));
    expect(screen.getByRole('dialog', { name: 'Add a step' })).toBeInTheDocument();
  });

  it('opens it on "/" too, and leaves a slash typed into a field alone', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());

    // Unmodified, so unlike ⌘K it must stand aside for text input — a slash
    // typed into a param field is a slash.
    const field = document.createElement('input');
    document.body.appendChild(field);
    fireEvent.keyDown(field, { key: '/' });
    expect(screen.queryByRole('dialog', { name: 'Add a step' })).toBeNull();
    field.remove();

    fireEvent.keyDown(document, { key: '/' });
    expect(screen.getByRole('dialog', { name: 'Add a step' })).toBeInTheDocument();
  });

  it('toggles the minimap', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByLabelText('Workflow minimap')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    fireEvent.click(screen.getByRole('button', { name: 'Hide the minimap' }));
    expect(screen.queryByLabelText('Workflow minimap')).toBeNull();
  });

  /* Typing a step name and pressing Enter should never mean nothing: the
     query goes to the one surface that can act on it, already typed in. */
  it('hands an unmatched query to the step picker, prefilled', async () => {
    renderCanvas(triggerOnlyDefinition());
    await waitFor(() => expect(screen.getByText('trigger_1')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    const palette = screen.getByRole('dialog', { name: 'Command palette' });
    fireEvent.change(within(palette).getByLabelText('Search commands'), {
      target: { value: 'set fields' },
    });
    fireEvent.keyDown(palette, { key: 'Enter' });

    const picker = await screen.findByRole('dialog', { name: 'Add a step' });
    expect(within(picker).getByLabelText('Search all steps')).toHaveValue('set fields');
    expect(within(picker).getByRole('button', { name: /Set fields/i })).toBeInTheDocument();
  });
});

/* Double-click opens the step's panel, on every node type. It
   used to expand a child-flow step and do *nothing at all* on anything else,
   which made the most obvious gesture on a canvas dead on nine tiles out of
   ten. Expansion keeps the pill, the frame header's chevron and the context
   menu; the argument that makes giving up the gesture safe is the one made
   for the pill in the first place. */
describe('double-click opens the panel', () => {
  const LOOP: NodeManifest = {
    name: 'tamtree.loop',
    display_name: 'Loop',
    description: 'Runs another flow repeatedly.',
    category: 'Flow',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [{ name: 'flow_id', label: 'Loop body', type: 'loop_body_reference' }],
  };
  const SUBFLOW: NodeManifest = {
    name: 'tamtree.subworkflow',
    display_name: 'Run Sub-workflow',
    description: 'Runs another flow as one step.',
    category: 'Flow',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    // The Loop node's picker verbatim, as the real manifest has it: both params
    // name a published pipeline carrying a Sub-workflow Trigger.
    params: [{ name: 'flow_id', label: 'Sub-workflow', type: 'loop_body_reference' }],
  };
  const MANIFESTS = new Map<string, NodeManifest>([
    ...CANVAS_MANIFESTS,
    [LOOP.name, LOOP],
    [SUBFLOW.name, SUBFLOW],
  ]);

  function step(id: string, type: string, params: Record<string, unknown>, x: number) {
    return {
      id,
      type,
      type_version: 1,
      params,
      position: [x, 0],
      settings: DEFAULT_NODE_SETTINGS,
      credentials: {},
    };
  }

  /* A plain step, a loop and a sub-workflow on one canvas — the three cases
     names, and the last two are the ones that used to answer double-click with
     something else entirely. */
  function threeKinds(): FlowDefinition {
    return {
      api_version: 'tamtree.dev/v1',
      flow_type: 'pipeline',
      nodes: [
        step('trigger_1', 'tamtree.manual_trigger', {}, 0),
        step('greet', 'tamtree.set', { fields: { hi: 'there' } }, 200),
        step('each_ticket', 'tamtree.loop', { flow_id: 'child-1' }, 400),
        step('run_child', 'tamtree.subworkflow', { flow_id: 'child-1' }, 600),
      ],
      connections: [],
      nodes_in_order: ['trigger_1', 'greet', 'each_ticket', 'run_child'],
    } as unknown as FlowDefinition;
  }

  function renderCanvas() {
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    /* The child the two flow steps point at. Twice, because the tile and the
       frame read it from different places: the subtitle and the pill come off
       the flows *listing*, and the projection fetches the child's own record. */
    const child = {
      id: 'child-1',
      name: 'Enrich',
      definition: {
        api_version: 'tamtree.dev/v1',
        flow_type: 'pipeline',
        nodes: [step('fetch', 'tamtree.set', {}, 0), step('shape', 'tamtree.set', {}, 200)],
        connections: [],
        nodes_in_order: ['fetch', 'shape'],
      },
    };
    client.setQueryData(['flows'], { items: [child] });
    client.setQueryData(['flow', 'child-1'], child);
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas flowId="flow-1" definition={threeKinds()} manifests={MANIFESTS} />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  /** The tile for a step, by the name printed under it. */
  function tileFor(container: HTMLElement, name: string): HTMLElement {
    return [...container.querySelectorAll<HTMLElement>('.react-flow__node')].find((node) =>
      node.textContent?.includes(name),
    )!;
  }

  /** What the step panel is showing, if anything. */
  function panel(container: HTMLElement): HTMLElement {
    return [...container.querySelectorAll('aside')].at(-1) as HTMLElement;
  }

  it.each(['greet', 'each_ticket', 'run_child'])(
    'opens %s’s own panel on a double-click',
    async (name) => {
      const { container } = renderCanvas();
      await waitFor(() => expect(screen.getByText(name)).toBeInTheDocument());

      fireEvent.doubleClick(tileFor(container, name));
      // Its *own* panel — the loop and the sub-workflow are the cases called
      // out, because for them the old gesture meant "expand" instead.
      await waitFor(() => expect(within(panel(container)).getByText(name)).toBeInTheDocument());
    },
  );

  it('no longer expands a child-flow step, and the pill still does', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('each_ticket')).toBeInTheDocument());
    const loop = tileFor(container, 'each_ticket');

    fireEvent.doubleClick(loop);
    await waitFor(() => expect(within(panel(container)).getByText('each_ticket')).toBeInTheDocument());
    expect(container.querySelector('[data-testid="subflow-group"]')).toBeNull();

    // The visible route is untouched — nothing is being hidden by the change.
    fireEvent.click(within(loop).getByTestId('subflow-expand'));
    await waitFor(() =>
      expect(container.querySelector('[data-testid="subflow-group"]')).not.toBeNull(),
    );
  });

  it('opens the panel from the tile’s pencil, by the same route', async () => {
    const { container } = renderCanvas();
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());
    fireEvent.click(within(tileFor(container, 'greet')).getByTestId('node-edit'));
    await waitFor(() => expect(within(panel(container)).getByText('greet')).toBeInTheDocument());
  });

  it('renames a step from the panel header, refactoring the whole definition', async () => {
    /* The tile's inline rename went with edit mode (2026-08-22); the panel
       header's is the one rename path now. It is still worth asserting from the
       canvas rather than only against `StepPanelHeader`, because what matters
       is that the commit reaches the definition as a *refactor* — a step's id
       is its name, so every reference has to move with it. */
    const drafts: FlowDefinition[] = [];
    stubResizeObserver();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={threeKinds()}
              manifests={MANIFESTS}
              onDefinitionChange={(definition) => drafts.push(definition)}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByText('greet')).toBeInTheDocument());

    // Double-click opens the panel — a single click only selects.
    fireEvent.doubleClick(within(tileFor(container, 'greet')).getByText('greet'));
    fireEvent.click(await screen.findByRole('button', { name: /Rename this step/ }));
    const field = await screen.findByLabelText('Step name');
    fireEvent.change(field, { target: { value: 'say_hello' } });
    fireEvent.keyDown(field, { key: 'Enter' });

    await waitFor(() =>
      expect(drafts.at(-1)!.nodes.map((node) => node.id)).toContain('say_hello'),
    );
    expect(drafts.at(-1)!.nodes.map((node) => node.id)).not.toContain('greet');
  });
});

describe('FlowCanvas pins', () => {
  it("moves step pins into the Default case as one undo entry, and keeps the trigger's", async () => {
    stubResizeObserver();
    const drafts: FlowDefinition[] = [];
    const onMigratePins = vi.fn().mockResolvedValue(undefined);
    const base = triggerOnlyDefinition();
    const definition = {
      ...base,
      nodes: [
        ...base.nodes,
        { ...base.nodes[0], id: 'set_1', type: 'tamtree.set', position: [200, 0] },
      ],
      connections: [{ from_node: 'trigger_1', from_port: 'main', to_node: 'set_1', to_port: 'main' }],
      nodes_in_order: ['trigger_1', 'set_1'],
      pinned_data: {
        trigger_1: [{ json: { topic: 'typed values' } }],
        set_1: [{ json: { greeting: 'moved' } }],
      },
    } as unknown as FlowDefinition;
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <ToastProvider>
            <FlowCanvas
              flowId="flow-1"
              definition={definition}
              manifests={CANVAS_MANIFESTS}
              onDefinitionChange={(next) => drafts.push(next)}
              onMigratePins={onMigratePins}
            />
          </ToastProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(onMigratePins).toHaveBeenCalledWith({
        pins: { set_1: [{ json: { greeting: 'moved' } }] },
        ports: { set_1: 'main' },
        triggers: [],
      }),
    );
    await waitFor(() => {
      expect(drafts.length).toBeGreaterThan(0);
      expect(drafts.at(-1)?.pinned_data ?? {}).toEqual({
        trigger_1: [{ json: { topic: 'typed values' } }],
      });
    });
    expect(onMigratePins).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Undo' })).toBeEnabled();
  });
});
