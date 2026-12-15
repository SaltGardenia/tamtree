import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { RunEventOut, RunEventPayload } from '../../lib/api/flows';
import { findRanges, firstNewMessage, StepInspector, stepLink, tabsFor } from './StepInspector';
import { turnTree } from './step-tree';

const RUN_ID = '01980000-0000-7000-8000-00000000000b';

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'crew',
  created_at: '2026-11-14T10:00:00Z',
  payload: {},
  ...overrides,
});

const body = (
  seq: number,
  messages: RunEventPayload['messages'],
  completion: Record<string, unknown>,
): RunEventPayload => ({ seq, model: 'm', provider: 'p', truncated: false, messages, completion });

const SYSTEM = { role: 'system', content: 'You lead the crew.' };
const FIRST = body(2, [SYSTEM, { role: 'user', content: 'Which novel?' }], {
  role: 'assistant',
  content: '',
  tool_calls: [{ id: 't1', function: { name: 'task', arguments: '{"member": "Fact Checker"}' } }],
});
const SECOND = body(
  4,
  [
    SYSTEM,
    { role: 'user', content: 'Which novel?' },
    FIRST.completion,
    { role: 'tool', tool_call_id: 't1', content: 'Moby-Dick.' },
  ],
  { role: 'assistant', content: 'It is Moby-Dick.' },
);

const EVENTS = [
  event({ event: 'llm_call', seq: 2, payload: { payload_ref: 'llm/0-0.json', tokens_in: 900, tokens_out: 12 } }),
  event({ event: 'llm_call', seq: 4, payload: { payload_ref: 'llm/0-1.json', duration_ms: 700 } }),
];

function openTab(name: string) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

function mount(
  events: RunEventOut[],
  pick: string,
  onSelect?: (stepId: string) => void,
  runStatus = 'succeeded',
) {
  const tree = turnTree(events);
  const node = tree.nodes.find((each) => each.id === pick)!;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StepInspector
          runId={RUN_ID}
          runStatus={runStatus}
          node={node}
          tree={tree}
          answer={null}
          onSelect={onSelect}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function stubBodies() {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const seq = Number(/events\/(\d+)\/payload/.exec(String(input))?.[1]);
      const found = [FIRST, SECOND].find((each) => each.seq === seq);
      return Promise.resolve(
        new Response(JSON.stringify(found ?? {}), {
          status: found ? 200 : 404,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }),
  );
}

describe('firstNewMessage', () => {
  it('is everything for a first call, and what follows the previous call’s reply after', () => {
    expect(firstNewMessage(SECOND, null)).toBe(0);
    expect(firstNewMessage(SECOND, FIRST)).toBe(3);
    // Not loaded yet, or shortened: nothing marked.
    expect(firstNewMessage(SECOND, undefined)).toBeNull();
    expect(firstNewMessage({ ...SECOND, truncated: true }, FIRST)).toBeNull();
  });
});

describe('tabsFor', () => {
  it('gives each step only the tabs it can fill', () => {
    const { nodes } = turnTree(EVENTS);
    expect(tabsFor(nodes[0])).toEqual(['input', 'output', 'metadata']);
    expect(tabsFor(nodes[1])).toEqual(['input', 'output', 'prompt', 'raw', 'metadata']);
  });
});

describe('the tab a turn opens on', () => {
  const asked = [event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which novel?' } })];

  it('opens a finished turn on its answer, not on the question again', () => {
    mount(asked, 'turn');
    expect(screen.getByRole('tab', { name: 'Output' })).toHaveAttribute('aria-selected', 'true');
  });

  it('opens a turn still in flight on what was asked', () => {
    mount(asked, 'turn', undefined, 'running');
    expect(screen.getByRole('tab', { name: 'Input' })).toHaveAttribute('aria-selected', 'true');
  });
});

describe('StepInspector on a model call', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('marks what is new since the previous call, and folds the system prompt', async () => {
    stubBodies();
    mount(EVENTS, '4');
    const inspector = screen.getByTestId('step-inspector');
    expect(within(inspector).getByText('Model call · lead')).toBeTruthy();
    // The tool result answering `task` is the new message; the question is old.
    expect(await within(inspector).findByText('Moby-Dick.')).toBeTruthy();
    expect(within(inspector).getByText(/Earlier messages are dimmed/)).toBeTruthy();
    expect(within(inspector).queryByText('You lead the crew.')).toBeNull();

    openTab('Prompt');
    expect(within(inspector).getByText('System prompt')).toBeTruthy();
    expect(await within(inspector).findByText(/same as the previous call/)).toBeTruthy();
    // Folded: a closed <details>, its text kept for find-in-page.
    expect(within(inspector).getByText('You lead the crew.').closest('details')).not.toHaveAttribute('open');

    openTab('Output');
    expect(within(inspector).getByText('It is Moby-Dick.')).toBeTruthy();
  });

  it('says capture was off rather than showing an empty call', () => {
    mount([event({ event: 'llm_call', seq: 2, payload: { model: 'Open router New' } })], '2');
    expect(within(screen.getByTestId('step-inspector')).getByText(/Prompt capture is off/)).toBeTruthy();
    openTab('Metadata');
    expect(screen.getByText('Open router New')).toBeTruthy();
  });
});

describe('the inspector’s tools', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('links to the step through the turn’s run, keeping the rest of the URL', () => {
    const link = new URL(
      stepLink('https://app.test/flows/f1/edit?run=old&node=lead&mode=view', RUN_ID, '7'),
    );
    expect(link.pathname).toBe('/flows/f1/edit');
    expect(link.searchParams.get('run')).toBe(RUN_ID);
    expect(link.searchParams.get('step')).toBe('7');
    expect(link.searchParams.get('mode')).toBe('view');
    expect(link.searchParams.has('node')).toBe(false);
  });

  it('finds every match in the step, ignoring case', () => {
    const root = document.createElement('div');
    root.innerHTML = '<p>Moby-Dick is a novel.</p><p>A <b>moby</b> whale, MOBY.</p>';
    expect(findRanges(root, 'moby').map((range) => range.toString())).toEqual(['Moby', 'moby', 'MOBY']);
    expect(findRanges(root, '')).toEqual([]);
  });

  it('counts matches in the open tab and copies its text', async () => {
    const writeText = vi.fn(() => Promise.resolve());
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    mount(
      [
        event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which novel? Which one?' } }),
      ],
      'turn',
    );
    openTab('Input');
    fireEvent.click(screen.getByRole('button', { name: 'Find' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Find in this step' }), {
      target: { value: 'which' },
    });
    expect(await screen.findByText('1 of 2')).toBeTruthy();
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'Find in this step' }), { key: 'Enter' });
    expect(await screen.findByText('2 of 2')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Copy' }));
    expect(writeText).toHaveBeenCalledWith('Which novel? Which one?');
  });

  it('draws the steps that took the time and counts the quick ones', () => {
    mount(
      [
        event({ event: 'human_message', seq: 1, step_id: null, created_at: '2026-11-14T10:00:00Z', payload: { content: 'Go' } }),
        event({ event: 'llm_call', seq: 2, created_at: '2026-11-14T10:01:40Z', payload: { duration_ms: 100_000 } }),
        event({ event: 'act', seq: 3, created_at: '2026-11-14T10:01:40Z', payload: { act_type: 'tool', target: 'ls', call_id: 'c1' } }),
        event({ event: 'observe', seq: 4, created_at: '2026-11-14T10:01:40.100Z', payload: { call_id: 'c1' } }),
      ],
      'turn',
    );
    openTab('Metadata');
    const timeline = screen.getByTestId('turn-timeline');
    expect(within(timeline).getAllByRole('listitem')).toHaveLength(1);
    expect(within(timeline).getByText('And 1 shorter step, each under 1% of the turn.')).toBeTruthy();
  });

  it('nests a member’s steps, picks a step from its bar and says what no step covers', () => {
    const onSelect = vi.fn();
    mount(
      [
        event({ event: 'human_message', seq: 1, step_id: null, created_at: '2026-11-14T10:00:00Z', payload: { content: 'Go' } }),
        event({ event: 'llm_call', seq: 2, created_at: '2026-11-14T10:00:12Z', payload: { duration_ms: 2000 } }),
        event({ event: 'act', seq: 3, created_at: '2026-11-14T10:00:12Z', payload: { act_type: 'delegate', target: 'Fact Checker', call_id: 'k' } }),
        event({ event: 'llm_call', seq: 4, member: 'Fact Checker', created_at: '2026-11-14T10:00:16Z', payload: { delegation_id: 'k', duration_ms: 3000 } }),
        event({ event: 'observe', seq: 5, member: 'Fact Checker', created_at: '2026-11-14T10:00:20Z', payload: { summary: 'Moby-Dick.', call_id: 'k' } }),
      ],
      'turn',
      onSelect,
    );
    openTab('Metadata');
    const timeline = screen.getByTestId('turn-timeline');
    const bars = within(timeline).getAllByTestId('turn-timeline-bar');
    expect(bars).toHaveLength(3);
    expect(bars[2].className).toContain('pl-4');
    fireEvent.click(within(timeline).getByRole('button', { name: /Model call · Fact Checker/ }));
    expect(onSelect).toHaveBeenCalledWith('4');
    // 10 of the turn's 20 seconds pass before the lead's first call starts.
    expect(within(timeline).getByTestId('turn-timeline-idle').textContent).toMatch(/\(50%\) of the turn/);
  });
});
