import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { RunDetail, type RunDetailProps } from './RunDetail';
import type { RunNode } from './run-tree';

vi.mock('../../../lib/api/flows', async () => {
  const actual = await vi.importActual<typeof import('../../../lib/api/flows')>('../../../lib/api/flows');
  return { ...actual, getNodeOutput: vi.fn() };
});

const { getNodeOutput } = await import('../../../lib/api/flows');

function node(overrides: Partial<RunNode> = {}): RunNode {
  return {
    id: 'format',
    kind: 'step',
    label: 'format',
    path: 'format',
    stepId: 'format',
    status: 'succeeded',
    ...overrides,
  };
}

function mount(overrides: Partial<RunDetailProps> = {}) {
  const props: RunDetailProps = {
    runId: 'run-1',
    node: node(),
    context: { runFinished: true, runStatus: 'succeeded' },
    view: 'output',
    onViewChange: vi.fn(),
    connections: [{ from_node: 'parity', from_port: 'true', to_node: 'format', to_port: 'main' }],
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    ...render(
      <QueryClientProvider client={client}>
        <RunDetail {...props} />
      </QueryClientProvider>,
    ),
    props,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getNodeOutput).mockResolvedValue({
    node_id: 'format',
    output_ref: 'ref',
    ports: { main: [{ json: { n: 1 } }, { json: { n: 2, label: 'even' } }] },
  });
});

describe('RunDetail', () => {
  /* The gap this closed is that the *drawer* never showed any of it.
     The pane is the shared one, so asserting it here asserts it for both
     surfaces at once, which is the point of putting it here rather than in
     either surface's own file. */
  it('says what the row spent, and says nothing when it spent nothing', () => {
    const { unmount } = mount({
      node: node({ tokensIn: 900, tokensOut: 120, costUsd: 0.0042, model: 'claude-opus-5' }),
    });
    const usage = screen.getByTestId('step-usage');
    expect(within(usage).getByText('claude-opus-5')).toBeInTheDocument();
    expect(within(usage).getByText(/1.0k tokens/)).toBeInTheDocument();
    expect(within(usage).getByText('$0.0042')).toBeInTheDocument();
    unmount();

    // A `set_fields` row calls no model, and a `$0.00 · 0 tokens` under every
    // such row is a column of noise to look past.
    mount({ node: node({ tokensIn: 0, tokensOut: 0, costUsd: 0 }) });
    expect(screen.queryByTestId('step-usage')).toBeNull();
  });

  /* The largest gap, and the reason the tab is a
     tab: what the agent did is a *step* fact, like everything else in this
     pane. That was settled against making it expanded-mode-only, which would
     have left an agent step opened in a docked drawer with four tabs that say a
     little and no route to the one that says what happened. */
  describe('the agent trace view', () => {
    it('offers the tab on an agent row and shows the trace when picked', () => {
      const agent = node({ nodeType: 'tamtree.agent', path: 'draft' });
      mount({
        node: agent,
        view: 'trace',
        traceEvents: [
          {
            seq: 1,
            event: 'think',
            step_id: 'draft',
            member: null,
            iteration: null,
            created_at: '2026-08-21T09:00:00Z',
            payload: { summary: 'Deciding which tool to reach for' },
          },
        ],
      });
      expect(screen.getByRole('tab', { name: 'Agent' })).toBeInTheDocument();
      expect(screen.getByTestId('agent-trace')).toBeInTheDocument();
      expect(screen.getByText(/Deciding which tool/)).toBeInTheDocument();
    });

    it('offers no tab on a row with no internals to show', () => {
      // A `set_fields` step with a "What the agent did" tab is a question the
      // surface invented and then has to answer with "nothing".
      mount({ node: node({ nodeType: 'tamtree.set_fields' }), traceEvents: [] });
      expect(screen.queryByRole('tab', { name: 'Agent' })).toBeNull();
    });

    it('offers no tab on a surface that never fetched the events', () => {
      mount({ node: node({ nodeType: 'tamtree.agent' }) });
      expect(screen.queryByRole('tab', { name: 'Agent' })).toBeNull();
    });

    it('falls back to Output when the view does not exist on this row', () => {
      /* The view is the surface's state and outlives the row. Walking from an
         agent step to a `set_fields` one with the trace open would otherwise
         leave the pane showing nothing, with no tab to leave by. */
      mount({ node: node({ nodeType: 'tamtree.set_fields' }), view: 'trace', traceEvents: [] });
      expect(screen.queryByTestId('agent-trace')).toBeNull();
      expect(screen.getByRole('tab', { name: 'Output' })).toHaveAttribute('aria-selected', 'true');
    });
  });

  it('opens with the sentence, then the items', async () => {
    mount({ node: node({ itemsOut: 2, durationMs: 7 }) });
    expect(screen.getByText('format produced 2 items in 7 ms')).toBeInTheDocument();
    // One record per item, fields down the left — not a row of a grid.
    const first = await screen.findByRole('region', { name: 'Item 1' });
    expect(screen.getByRole('region', { name: 'Item 2' })).toBeInTheDocument();
    // Fields are the union of the items' keys, so `label` — which only item 2
    // carries — appears on both, and reads `—` on the one that lacks it. That
    // is exactly the case worth seeing.
    expect(within(first).getByText('label')).toBeInTheDocument();
    expect(within(first).getByText('—')).toBeInTheDocument();
  });

  it('asks the wire for the row’s qualified path, not its bare name', async () => {
    // A step inside a sub-flow shares its name with an unrelated node of this
    // flow; the path is the identity that cannot collide.
    mount({ node: node({ id: 'enrich.format', path: 'enrich.format', stepId: undefined }) });
    await waitFor(() => expect(getNodeOutput).toHaveBeenCalledWith('run-1', 'enrich.format'));
  });

  it('shows a failure’s trace instead of an empty table', () => {
    mount({
      node: node({
        status: 'failed',
        durationMs: 3,
        error: {
          message: 'cannot read property toUpperCase of undefined',
          expression: '$json.label.toUpperCase()',
          input_items: '2',
        },
      }),
    });
    expect(screen.getByText('format failed after 3 ms')).toBeInTheDocument();
    const trace = screen.getByText(/cannot read property/);
    expect(trace).toHaveTextContent('at step "format"');
    expect(trace).toHaveTextContent('while handling 2 items');
  });

  it('says which line of a Code step’s code broke', () => {
    mount({
      node: node({
        status: 'failed',
        durationMs: 3,
        error: { message: "Code node failed: KeyError: 'k'", line: '12', code_hash: '0a1b2c3d' },
      }),
    });
    const trace = screen.getByText(/KeyError/);
    expect(trace).toHaveTextContent('at step "format"');
    expect(trace).toHaveTextContent('on line 12 of its code');
    // The fingerprint is for the editor's staleness check, not for reading.
    expect(trace).not.toHaveTextContent('0a1b2c3d');
  });

  it('says why a skipped step has nothing, rather than drawing an empty table', () => {
    mount({ node: node({ status: 'skipped' }) });
    expect(
      screen.getByText('format was skipped — nothing came down this branch'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('table')).toBeNull();
    // And it never asks the wire about a step that produced nothing.
    expect(getNodeOutput).not.toHaveBeenCalled();
  });

  it('names where the input came from, branch included', async () => {
    mount({ node: node({ itemsIn: 2 }), view: 'input' });
    expect(screen.getByText('format received 2 items from parity · true.')).toBeInTheDocument();
    await waitFor(() => expect(getNodeOutput).toHaveBeenCalledWith('run-1', 'parity'));
  });

  it('transcribes the step in the Logs view, never emptily', () => {
    mount({ node: node({ status: 'idle' }), view: 'logs' });
    expect(screen.getByText(/--:--:--\s+never ran/)).toBeInTheDocument();
  });

  it('shows what the step printed, above the transcript', () => {
    // (F). This tab was a derived timeline for as long as the engine sent
    // no stdout; it sends it now, and the thing a reader opens Logs for goes
    // first.
    mount({ node: node({ logs: ['fetched 3 rows', 'done'] }), view: 'logs' });
    const printed = screen.getByLabelText('what format printed');
    expect(printed).toHaveTextContent('fetched 3 rows');
    expect(printed).toHaveTextContent('done');
    expect(screen.getByText('What happened, and when')).toBeInTheDocument();
  });

  it('says a step ran and printed nothing, which is not the same as recording nothing', () => {
    mount({ node: node({ logs: [] }), view: 'logs' });
    expect(screen.getByText('This step ran and printed nothing.')).toBeInTheDocument();
  });

  it('explains an absent record rather than calling it empty', () => {
    // A Set node has no stdout to have had. Telling its reader "printed
    // nothing" would answer a question they did not ask and imply something
    // false about the Code node two rows down.
    mount({ node: node(), view: 'logs' });
    expect(screen.getByText(/didn’t record any output/)).toBeInTheDocument();
  });

  it('says so when only the tail was kept', () => {
    mount({
      node: node({ logs: ['\u2026earlier output truncated', '498', '499'] }),
      view: 'logs',
    });
    expect(screen.getByText(/Only the end is kept/)).toBeInTheDocument();
    // And the marker is not inside the log it labels. `textContent`, not
    // `toHaveTextContent`, which collapses the newlines a log is made of.
    expect(screen.getByLabelText('what format printed').textContent).toBe('498\n499');
  });

  it('shows a failed step what it printed before it broke', () => {
    mount({ node: node({ status: 'failed', logs: ['got here'] }), view: 'logs' });
    expect(screen.getByLabelText('what format printed')).toHaveTextContent('got here');
  });

  /* The four lines from the run that prompted function-error-reporting. */
  const FINDING_LOGS = [
    '{"check":"length","level":"info","message":"35.0 s long"}',
    '{"check":"faces-safe","level":"error","frame":940,"message":"june\'s face leaves the safe area"}',
    '{"check":"overlay-collision","level":"warning","frame":940,"message":"slam covers june\'s face"}',
    'rendered 0 frames',
  ];

  it('shows JSON findings as rows, errors first, and keeps prose as prose', () => {
    mount({ node: node({ status: 'failed', logs: FINDING_LOGS }), view: 'logs' });
    const rows = within(screen.getByRole('list', { name: 'Findings' })).getAllByRole('listitem');
    expect(rows.map((row) => row.textContent)).toEqual([
      "june's face leaves the safe areacheck: faces-safeframe: 940",
      "slam covers june's facecheck: overlay-collisionframe: 940",
      '35.0 s longcheck: length',
    ]);
    expect(within(rows[0]).getByLabelText('Error')).toBeInTheDocument();
    expect(screen.getByLabelText('what format printed').textContent).toBe('rendered 0 frames');
  });

  it('puts the first logged error under a failed step’s error', () => {
    mount({
      node: node({
        status: 'failed',
        durationMs: 3,
        error: { message: 'Cloud Function: the function reported an error: self-check found 1 error(s)' },
        logs: FINDING_LOGS,
      }),
    });
    const list = screen.getByRole('list', { name: 'Findings' });
    expect(list).toHaveTextContent("june's face leaves the safe area");
    expect(list).not.toHaveTextContent('slam');
    expect(screen.getByText('2 more findings in Logs.')).toBeInTheDocument();
  });

  it('adds nothing under a failure that logged no error finding', () => {
    mount({ node: node({ status: 'failed', error: { message: 'boom' }, logs: ['got here'] }) });
    expect(screen.queryByRole('list', { name: 'Findings' })).not.toBeInTheDocument();
  });

  it('prefers the step’s stored findings to parsing its logs', () => {
    mount({
      node: node({
        status: 'failed',
        error: { message: 'rejected', retryable: 'false', reported_code: 'check-failed' },
        logs: ['rendering'],
        findings: [
          {
            level: 'error',
            message: 'june’s face leaves the safe area',
            check: 'faces-safe',
            path: 'items[0].json.skit.beats[10]',
            at: { frame: 940 },
          },
        ],
      }),
    });
    const list = screen.getByRole('list', { name: 'Findings' });
    expect(list).toHaveTextContent('june’s face leaves the safe area');
    expect(list).toHaveTextContent('check: faces-safe');
    expect(list).toHaveTextContent('path: items[0].json.skit.beats[10]');
    expect(list).toHaveTextContent('frame: 940');
    expect(screen.getByText(/said a retry won’t help/)).toBeInTheDocument();
  });

  it('follows a finding’s path to the value in the step’s input', async () => {
    const findingNode = node({
      status: 'failed',
      error: { message: 'rejected' },
      findings: [
        { level: 'error', message: 'face leaves the safe area', path: 'items[0].json.n' },
      ],
    });
    const { props, rerender } = mount({ node: findingNode });
    fireEvent.click(screen.getByRole('button', { name: /Show items\[0\]\.json\.n/ }));
    expect(props.onViewChange).toHaveBeenCalledWith('input');
    // The surface owns the view; play its part and switch.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={client}>
        <RunDetail
          {...props}
          view="input"
          connections={[{ from_node: 'parity', from_port: 'main', to_node: 'format', to_port: 'main' }]}
        />
      </QueryClientProvider>,
    );
    const card = await screen.findByLabelText('The value the finding points at');
    expect(card).toHaveTextContent('items[0].json.n');
    expect(card).toHaveTextContent('came from step');
    expect(card).toHaveTextContent('1');
  });

  it('does not claim a retry won’t help when the function did not say so', () => {
    mount({ node: node({ status: 'failed', error: { message: 'boom' } }) });
    expect(screen.queryByText(/retry won’t help/)).not.toBeInTheDocument();
  });

  it('tells a nested row where it ran, and offers the way there', () => {
    const onOpenSubflow = vi.fn();
    mount({
      node: node({ id: 'enrich.format', path: 'enrich.format', stepId: undefined }),
      onOpenSubflow,
    });
    expect(screen.getByText(/Ran inside sub-flow/)).toHaveTextContent('enrich');
    screen.getByRole('button', { name: 'Open sub-flow' }).click();
    expect(onOpenSubflow).toHaveBeenCalledWith('enrich', 'format');
  });

  it('offers a nested row the step that ran it, where there is no sub-flow to open', () => {
    // the page's half: `/runs/:id` cannot resolve a step's child flow
    // without the executed definition, but the step that ran it is a node of
    // *this* workflow and one the page can already navigate to. Without this
    // the strip named where the row ran and offered nothing.
    const onReveal = vi.fn();
    mount({
      node: node({ id: 'enrich.format', path: 'enrich.format', stepId: undefined }),
      onReveal,
    });
    expect(screen.queryByRole('button', { name: 'Open sub-flow' })).toBeNull();
    screen.getByRole('button', { name: 'See the step that ran it' }).click();
    expect(onReveal).toHaveBeenCalledWith('enrich');
  });

  it('offers it for a row inside a loop pass too, which has no canvas node either', () => {
    const onReveal = vi.fn();
    mount({
      node: node({ id: 'revisions:0.revise', path: 'revisions:0.revise', stepId: undefined }),
      onReveal,
    });
    expect(screen.getByText(/Ran inside the loop/)).toHaveTextContent('revisions');
    screen.getByRole('button', { name: 'See the step that ran it' }).click();
    expect(onReveal).toHaveBeenCalledWith('revisions');
  });

  it('prefers the editor’s sub-flow projection where the surface can do it', () => {
    // Both props reach this pane only in principle — the drawer passes one and
    // the page the other — but the rule is worth pinning: opening the sub-flow
    // is a better answer than pointing back at the step that ran it.
    const onOpenSubflow = vi.fn();
    const onReveal = vi.fn();
    mount({
      node: node({ id: 'enrich.format', path: 'enrich.format', stepId: undefined }),
      onOpenSubflow,
      onReveal,
    });
    expect(screen.queryByRole('button', { name: 'See the step that ran it' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Open sub-flow' })).toBeInTheDocument();
  });

  it('keeps the pin on the surface that replaced the one it lived on', async () => {
    const onPin = vi.fn();
    mount({ node: node({ itemsOut: 2 }), isPinned: () => false, onPin });
    const pin = await screen.findByRole('button', { name: 'Pin output' });
    pin.click();
    expect(onPin).toHaveBeenCalledWith('format', [
      { json: { n: 1 } },
      { json: { n: 2, label: 'even' } },
    ]);
  });

  it('reads the stored items as JSON on the Raw tab', async () => {
    // Raw replaced the Readable | JSON switch (run-view consistency): the
    // `json` payloads, what an expression reads as `$json`, per port.
    mount({ node: node({ itemsOut: 2 }), view: 'raw' });
    expect(await screen.findByText(/"label": "even"/)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Item 1' })).toBeNull();
  });

  it('offers no Readable | JSON switch any more', () => {
    mount({ node: node({ itemsOut: 2 }) });
    expect(screen.queryByRole('group', { name: 'Item view' })).toBeNull();
  });

  it('shows a failure\u2019s stored error on the Raw tab', () => {
    mount({ node: node({ status: 'failed', error: { message: 'boom' } }), view: 'raw' });
    expect(screen.getByText(/"message": "boom"/)).toBeInTheDocument();
  });

  it('lists the step\u2019s facts on the Metadata tab', () => {
    mount({ node: node({ itemsIn: 2, itemsOut: 3, durationMs: 7 }), view: 'metadata' });
    expect(screen.getByText('2 in \u2192 3 out')).toBeInTheDocument();
    expect(screen.getByText('format', { selector: 'span.font-mono' })).toBeInTheDocument();
  });

  it('keeps the technical id beside a sentence that no longer contains it', () => {
    mount({
      node: node({ displayName: 'Format the reply', description: 'Shapes the answer' }),
    });
    // The sentence speaks the workflow's words…
    expect(screen.getByText(/^Format the reply finished/)).toBeInTheDocument();
    // …and `format` survives in the title's breadcrumb, because it is what an
    // expression, a log line and the API all call this step.
    expect(screen.getByText('Run › format')).toBeInTheDocument();
  });

  it('points the run root at the tree rather than inventing a table for it', () => {
    mount({
      node: { id: '', kind: 'run', label: 'Run', path: '', status: 'succeeded', itemsOut: 5 },
      context: { runFinished: true, runStatus: 'succeeded', runDurationMs: 900 },
    });
    expect(screen.getByText('This run finished in 0.9 s')).toBeInTheDocument();
    expect(screen.getByText(/Pick any row in the tree/)).toBeInTheDocument();
    // No Output/Input/Logs for a row that is not a step.
    expect(screen.queryByRole('tablist')).toBeNull();
  });
});

describe('RunDetail — the inspector header', () => {
  /* fetch → format → enrich, with a two-pass loop inside format. Enough shape
     for the walk to have somewhere to walk. */
  const pass = (index: number): RunNode => ({
    id: `format:${index}`,
    kind: 'iteration',
    label: `Pass ${index + 1}`,
    path: `format:${index}`,
    iterationIndex: index,
    status: 'succeeded',
  });
  const format: RunNode = {
    ...node({ displayName: 'Format the reply', description: 'Shapes the answer', kind: 'loop' }),
    nodeType: 'tamtree.set_fields',
    children: [pass(0), pass(1)],
  };
  const root: RunNode = {
    id: '',
    kind: 'run',
    label: 'run_1a2b3c4d',
    path: '',
    status: 'succeeded',
    children: [
      node({ id: 'fetch', label: 'fetch', path: 'fetch', displayName: 'Fetch orders' }),
      format,
      node({ id: 'enrich', label: 'enrich', path: 'enrich', displayName: 'Enrich with AI' }),
    ],
  };

  it('names the row, describes it, keeps its id and states where it sits', () => {
    mount({ node: format, root });
    expect(screen.getByText('Format the reply')).toBeInTheDocument();
    expect(screen.getByText(/Shapes the answer/)).toBeInTheDocument();
    expect(screen.getByText('format', { selector: 'span.font-mono' })).toBeInTheDocument();
    expect(screen.getByText('Step 2 of 3')).toBeInTheDocument();
    // The header names the neighbours rather than saying "next".
    expect(screen.getByRole('button', { name: 'Previous step: Fetch orders' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next step: Enrich with AI' })).toBeInTheDocument();
  });

  it('walks to the neighbour it names', () => {
    const onSelect = vi.fn();
    mount({ node: format, root, onSelect });
    fireEvent.click(screen.getByRole('button', { name: 'Next step: Enrich with AI' }));
    expect(onSelect).toHaveBeenCalledWith(root.children?.[2]);
  });

  it('walks a loop pass inside its loop, not through the run', () => {
    mount({ node: pass(0), root });
    expect(screen.getByText('1 of 2 inside \u201cFormat the reply\u201d')).toBeInTheDocument();
    // The end of the loop is the end of the walk — Pass 2 is next, not the
    // step the loop eventually hands on to.
    expect(screen.getByRole('button', { name: 'Next step: Pass 2' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
  });

  it('gives the run root the whole run rather than a position in it', () => {
    mount({
      node: root,
      root,
      context: { runFinished: true, runStatus: 'cancelled', runDurationMs: 900 },
    });
    expect(screen.getByText('This run')).toBeInTheDocument();
    expect(screen.getByText(/The whole run \u00b7 3 steps/)).toBeInTheDocument();
    // The run's own outcome, not the tree's rollup of its rows: no row is ever
    // `cancelled`, and the rows of a stopped run kept whatever they were.
    expect(screen.getByText('Stopped')).toBeInTheDocument();
  });

  it('draws no header at all without a tree — the drawer\u2019s 270px dock', () => {
    mount({ node: format });
    expect(screen.queryByText('Step 2 of 3')).toBeNull();
    // …and the shared shell's title and breadcrumb name the step instead.
    expect(screen.getByText('Run › format')).toBeInTheDocument();
  });

  it('spells out the consequence, and offers nothing that starts new work', async () => {
    const onReveal = vi.fn();
    mount({ node: format, root, onReveal });
    expect(
      await screen.findByText('Its output went on to \u201cEnrich with AI\u201d.'),
    ).toBeInTheDocument();
    // \u00a75: no re-run, anywhere, in any state.
    expect(screen.queryByRole('button', { name: /run (it )?again/i })).toBeNull();
    /* The **canvas node id**, from the row's path — not `stepId`, which only a
       surface with a canvas ever sets. The page has none, so gating on it drew
       the button nowhere at all: the browser's finding, and the test that would
       have caught it. */
    fireEvent.click(screen.getByRole('button', { name: /See this step in the workflow/ }));
    expect(onReveal).toHaveBeenCalledWith('format');
  });

  it('offers no workflow link for a row that is not on this workflow', () => {
    // A step inside a sub-flow has no node here; the strip at the top of the
    // pane is how that row goes home.
    const inner = node({ id: 'sub.inner', label: 'inner', path: 'sub.inner', stepId: undefined });
    mount({ node: inner, root: { ...root, children: [inner] }, onReveal: vi.fn() });
    expect(screen.queryByRole('button', { name: /See this step in the workflow/ })).toBeNull();
  });

  it('offers a download only for output it already holds', async () => {
    // The items are in memory because the pane fetched them to draw them; a
    // download that re-requests them can fail at the click.
    mount({ node: format, root });
    expect(
      await screen.findByRole('button', { name: /Download this step\u2019s output/ }),
    ).toBeInTheDocument();
  });

  it('leaves a step with no output nothing to save', async () => {
    vi.mocked(getNodeOutput).mockResolvedValue({
      node_id: 'format',
      output_ref: 'ref',
      ports: { main: [] },
    });
    mount({ node: format, root });
    await screen.findByText('This step produced no items.');
    expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
  });

  it('gives a failed step its error to copy, and says what it cost the run', () => {
    const failed = { ...format, status: 'failed' as const, error: { message: 'boom' } };
    const tree = { ...root, children: [root.children![0], failed, root.children![2]] };
    mount({ node: failed, root: tree });
    expect(screen.getByRole('button', { name: /Copy the error/ })).toBeInTheDocument();
    expect(
      screen.getByText('Because this step failed, the 1 step after it never ran.'),
    ).toBeInTheDocument();
  });

  it('gives the run root its id to copy and nothing to download', () => {
    mount({
      node: root,
      root,
      context: { runFinished: true, runStatus: 'succeeded', runDurationMs: 900 },
    });
    expect(screen.getByRole('button', { name: /Copy run ID/ })).toBeInTheDocument();
    // The hero's primary is the run's own download (\u00a75); a second copy of
    // it down here would be two buttons doing one thing on one page.
    expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
  });
});

describe('RunDetail — the way back, on a narrow pane', () => {
  const ROOT: RunNode = {
    id: '',
    kind: 'run',
    label: 'Run #a1',
    path: '',
    status: 'succeeded',
    children: [node()],
  };

  it('draws no back arrow for a caller whose list never left', () => {
    // The drawer shows both panes at once and passes no `onBack`.
    mount({ root: ROOT });
    expect(screen.queryByRole('button', { name: 'Back to all steps' })).toBeNull();
  });

  it('returns to the list, and wears the caller’s hide-me class', () => {
    const onBack = vi.fn();
    mount({ root: ROOT, onBack, backClassName: 'hide-above-640' });
    const back = screen.getByRole('button', { name: 'Back to all steps' });
    expect(back).toHaveClass('hide-above-640');
    fireEvent.click(back);
    expect(onBack).toHaveBeenCalled();
  });
})

describe('the Values view', () => {
  it('orders the tabs as the crew inspector does, and opens on Output', () => {
    mount();
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'Input',
      'Output',
      'Logs',
      'Values',
      'Raw',
      'Metadata',
    ]);
    expect(screen.getByRole('tab', { name: 'Output' })).toHaveAttribute('aria-selected', 'true');
  });

  it('shows the snapshot and marks what this step changed', () => {
    mount({
      view: 'values',
      node: node({
        displayName: 'Format',
        variables: { retries: 3, cursor: 'abc' },
        variablesBefore: { retries: 2, cursor: 'abc' },
      }),
    });
    expect(screen.getByText('Format changed 1 of 2.')).toBeInTheDocument();
    const list = screen.getByRole('region', { name: 'variables after Format' });
    expect(within(list).getByText('retries')).toBeInTheDocument();
    expect(within(list).getByText('3')).toBeInTheDocument();
    // One marker, on the one variable this step wrote — that marker is the
    // whole point of the view.
    expect(within(list).getAllByText('changed')).toHaveLength(1);
  });

  it('says out loud when a step changed nothing', () => {
    mount({
      view: 'values',
      node: node({ variables: { retries: 3 }, variablesBefore: { retries: 3 } }),
    });
    expect(screen.getByText('format changed none of them.')).toBeInTheDocument();
    expect(screen.queryByText('changed')).not.toBeInTheDocument();
  });

  it('draws unset and too-big as the different facts they are', () => {
    mount({
      view: 'values',
      node: node({ variables: { unset: null, huge: '\u2026truncated' } }),
    });
    expect(screen.getByText('—')).toBeInTheDocument();
    expect(screen.getByText('too big to keep — the value isn’t stored')).toBeInTheDocument();
  });

  it('tells a run that recorded nothing apart from a flow with no variables', () => {
    const { unmount } = mount({ view: 'values', node: node() });
    expect(screen.getByText(/No variables were recorded for this step/)).toBeInTheDocument();
    unmount();
    mount({ view: 'values', node: node({ variables: {} }) });
    expect(screen.getByText(/doesn’t use any variables/)).toBeInTheDocument();
  });

  it('does not offer Readable | JSON over a snapshot', () => {
    // The pair is a choice about how to read a list of items, and this is not
    // one — widening it here is how one control comes to mean two things.
    mount({ view: 'values', node: node({ variables: { retries: 1 } }) });
    expect(screen.queryByRole('group', { name: 'Item view' })).not.toBeInTheDocument();
  });

  it('fetches nothing for a view with nothing to fetch', () => {
    mount({ view: 'values', node: node({ variables: { retries: 1 } }) });
    expect(getNodeOutput).not.toHaveBeenCalled();
  });

  it('renders a hostile value as text, never as markup', () => {
    mount({
      view: 'values',
      node: node({ variables: { note: '<img src=x onerror=alert(1)>' } }),
    });
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
    expect(document.querySelector('img')).toBeNull();
  });

  it('puts the run’s final values on the run’s own row', () => {
    const root: RunNode = {
      id: '',
      kind: 'run',
      label: 'run-1',
      path: '',
      status: 'succeeded',
      variables: { retries: 4 },
    };
    mount({ node: root });
    expect(screen.getByText('Where its variables ended up')).toBeInTheDocument();
    const list = screen.getByRole('region', { name: 'the run’s variables' });
    expect(within(list).getByText('retries')).toBeInTheDocument();
    expect(within(list).getByText('4')).toBeInTheDocument();
    // No markers: a final state has no step after it to have differed from.
    expect(within(list).queryByText('changed')).not.toBeInTheDocument();
  });

  it('leaves the root pane alone when the run recorded no variables', () => {
    const root: RunNode = { id: '', kind: 'run', label: 'run-1', path: '', status: 'succeeded' };
    mount({ node: root });
    expect(screen.queryByText(/variables/)).not.toBeInTheDocument();
    expect(screen.getByText(/Pick any row in the tree/)).toBeInTheDocument();
  });
});

