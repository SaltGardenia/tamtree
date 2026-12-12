import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { RunEventOut, StepOut } from '../../lib/flows';
import { AgentTracePanel, eventsForStep, hasAgentTrace, resolvedModel } from './AgentTracePanel';

const RUN_ID = '01980000-0000-7000-8000-00000000000a';

const step = (overrides: Partial<StepOut> = {}): StepOut => ({
  step_index: 0,
  node_id: 'lead',
  node_type: 'crew.iteration',
  status: 'succeeded',
  output_ref: null,
  duration_ms: 12,
  error: null,
  tokens_in: 0,
  tokens_out: 0,
  cost_usd: 0,
  cost_source: null,
  model: null,
  provider: null,
  started_at: null,
  finished_at: null,
  iteration: null,
  items_in: null,
  items_out: null,
  ports: null,
  variables: null,
  logs: null,
  ...overrides,
});

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'lead',
  created_at: '2026-07-06T10:00:01Z',
  payload: {},
  ...overrides,
});

function mount(
  events: RunEventOut[],
  props: Partial<{ stepId: string | null; loading: boolean; steps: StepOut[] }> = {},
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AgentTracePanel
          runId={RUN_ID}
          stepId={props.stepId === undefined ? step().node_id : props.stepId}
          events={events}
          loading={props.loading ?? false}
          steps={props.steps}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('hasAgentTrace', () => {
  it('claims crew and agent steps, and nothing else', () => {
    expect(hasAgentTrace('crew.iteration')).toBe(true);
    expect(hasAgentTrace('crew.delegate')).toBe(true);
    expect(hasAgentTrace('tamtree.agent')).toBe(true);
    expect(hasAgentTrace('tamtree.set')).toBe(false);
    // A row whose own `run_steps` row has not landed, or one that never ran,
    // has no type — and therefore makes no claim.
    expect(hasAgentTrace(undefined)).toBe(false);
  });
});

describe('eventsForStep', () => {
  it('takes the events stamped with this step’s node id', () => {
    const mine = event({ event: 'think', step_id: 'lead' });
    const theirs = event({ event: 'think', seq: 2, step_id: 'other' });
    expect(eventsForStep([mine, theirs], 'lead')).toEqual([mine]);
  });

  it('falls back to the crew segment’s events when no node id matches', () => {
    // A crew segment stamps `step_id: "crew"` — it is an agent loop, not a
    // graph node — so a crew step would otherwise show an empty panel.
    const crew = event({ event: 'think', step_id: 'crew' });
    expect(eventsForStep([crew], 'lead')).toEqual([crew]);
  });

  it('takes the whole run when there is no step to slice by', () => {
    // The case that matters: a crew run records *no steps at all*, so the
    // run-level panel is the only place its trace is reachable.
    const all = [
      event({ event: 'act', seq: 1, step_id: 'crew' }),
      event({ event: 'observe', seq: 2, step_id: null }),
    ];
    expect(eventsForStep(all, null)).toEqual(all);
  });
});

describe('AgentTracePanel', () => {
  it('renders the iteration story in plain language', () => {
    mount([
      event({ event: 'think', seq: 1, payload: { summary: 'I should look up the order.' } }),
      event({ event: 'act', seq: 2, payload: { act_type: 'tool', target: 'lookup_order' } }),
      event({ event: 'observe', seq: 3, payload: { summary: 'Order #4021, $120.' } }),
      event({ event: 'act', seq: 4, payload: { act_type: 'delegate', target: 'researcher' } }),
    ]);

    expect(screen.getByText('I should look up the order.')).toBeTruthy();
    expect(screen.getByText('lookup_order')).toBeTruthy();
    expect(screen.getByText('Order #4021, $120.')).toBeTruthy();
    // A delegation reads as asking a teammate, not as "calling a tool".
    expect(screen.getByText(/Asked/)).toBeTruthy();
    expect(screen.getByText('researcher')).toBeTruthy();
  });

  it('reads a knowledge search as what it asked and found (5.6)', () => {
    const retrieval = {
      query: 'refund time',
      kbs: [{ id: 'kb-1', name: 'Policies' }],
      used: { mode: 'hybrid', k: 5, alpha: null, distance_metric: 'cosine', embed_profile: '', vector_store: '', neighbor_radius: 0, reranked: true, degraded: 'rerank_unavailable', stages: [] },
      hits: [
        { n: 1, chunk_id: 'c1', document_id: 'd1', title: 'Refund policy', score: 0.91 },
        { n: 2, chunk_id: 'c2', document_id: 'd1', score: 0.4, is_context: true },
      ],
    };
    mount([
      event({ event: 'act', seq: 1, payload: { act_type: 'tool', target: 'knowledge_search', call_id: 'k1' } }),
      event({ event: 'observe', seq: 2, payload: { summary: '{"output": {"chunks"…', call_id: 'k1', retrieval } }),
    ]);

    expect(screen.getByText('Searched Policies for “refund time”')).toBeTruthy();
    expect(screen.getByText('1 found')).toBeTruthy();
    fireEvent.click(screen.getByText('Searched Policies for “refund time”'));
    expect(screen.getByText('Refund policy')).toBeTruthy();
    expect(screen.getByText('[1]')).toBeTruthy();
    expect(screen.getByText('context')).toBeTruthy();
    // What ran short is said, in the playground's words.
    expect(screen.getByText(/re-ranker was unavailable/)).toBeTruthy();
    // Not the raw JSON.
    expect(screen.queryByText(/"chunks"/)).toBeNull();
  });

  it('shows an Agent step search without its call as a card too (5.6)', () => {
    mount([
      event({
        event: 'observe',
        seq: 1,
        payload: {
          summary: '{}',
          retrieval: { query: 'leave', kbs: [{ id: 'kb-1', name: 'HR' }], used: { mode: 'dense', k: 3, alpha: null, distance_metric: 'cosine', embed_profile: '', vector_store: '', neighbor_radius: 0, reranked: false, degraded: 'kb_empty' }, hits: [] },
        },
      }),
    ]);
    expect(screen.getByText(/Searched HR for “leave”/)).toBeTruthy();
    expect(screen.getByText('Found nothing.')).toBeTruthy();
    expect(screen.getByText(/has no documents yet/)).toBeTruthy();
  });

  it('attributes an event to the crew member that produced it', () => {
    mount([
      event({ event: 'observe', seq: 1, member: 'researcher', payload: { summary: 'Found it.' } }),
    ]);
    // A member's result with no delegation of its own is its returned work.
    expect(screen.getByText('researcher returned')).toBeTruthy();
    expect(screen.getByText('Found it.')).toBeTruthy();
  });

  it('colours a blocking guardrail differently from an advisory one', () => {
    const { container } = mount([
      event({ event: 'guardrail', seq: 1, payload: { action: 'block', rule: 'No refunds' } }),
    ]);
    expect(screen.getByText('Guardrail: No refunds')).toBeTruthy();
    expect(screen.getByText('Blocked')).toBeTruthy();
    expect(container.querySelector('.bg-danger-soft')).toBeTruthy();
  });

  it('says what a guardrail did in plain words, and on which side of the call', () => {
    mount([
      event({
        event: 'guardrail',
        seq: 1,
        payload: {
          action: 'redact',
          rule: 'pii',
          detail: 'redacted 1 span(s): secret',
          direction: 'in',
        },
      }),
    ]);
    expect(screen.getByText('Personal data hidden')).toBeTruthy();
    expect(screen.getByText('Redacted')).toBeTruthy();
    expect(
      screen.getByText('Hid 1 value (key or token) · in what the agent was given'),
    ).toBeTruthy();
  });

  it('lifts every guardrail decision out of the story into one summary', () => {
    // Run 01a1a43a: twenty "Guardrail redact · pii" rows, none telling the
    // reader anything the first had not.
    const redact = (seq: number, detail: string) =>
      event({
        event: 'guardrail',
        seq,
        payload: { action: 'redact', rule: 'pii', detail, direction: 'in' },
      });
    mount([
      redact(1, 'redacted 1 span(s): secret'),
      redact(2, 'redacted 9 span(s): secret'),
      redact(3, 'redacted 2 span(s): email, secret'),
      event({ event: 'think', seq: 4, payload: { summary: 'Reading the results.' } }),
      redact(5, 'redacted 1 span(s): phone'),
    ]);
    // One block above the story, not cards between its steps: the four
    // decisions are one group, whether or not they were adjacent.
    const summary = screen.getByText('4 checks acted').closest('details')!;
    expect(screen.getByText('×4')).toBeTruthy();
    expect(summary).toContainElement(screen.getByText('×4'));
    // Expanding lists each decision.
    expect(screen.getByText('Hid 9 values (keys or tokens)')).toBeTruthy();
    expect(screen.getByText('Hid 1 value (phone number)')).toBeTruthy();
    // The story itself is only the work.
    expect(summary).not.toContainElement(screen.getByText('Reading the results.'));
  });

  it('says a check couldn’t run, never that it found something, and hides the exception', () => {
    // Run 01a1d2c8: no judge model configured, so moderation errored and let
    // the reply through; the summary read "1 check acted · Inappropriate
    // content found ×1" and the row printed the raw RuntimeError.
    mount([
      event({
        event: 'guardrail',
        seq: 1,
        payload: {
          action: 'allow',
          rule: 'moderation',
          detail:
            'detector error (RuntimeError): no guardrail judge model configured (guardrail_model_profile)',
        },
      }),
    ]);
    const summary = screen.getByText('1 check couldn’t run').closest('details')!;
    expect(summary).toHaveTextContent('Inappropriate content couldn’t run ×1');
    expect(summary).not.toHaveTextContent('found');
    expect(screen.getByText('The reply went out unchecked while this check is being fixed.')).toBeTruthy();
    expect(screen.getByText('Not checked')).toBeTruthy();
    expect(screen.queryByText(/RuntimeError/)).toBeNull();
  });

  it('lifts a member’s check into the summary, labelled with the member', () => {
    mount([
      event({
        event: 'act',
        seq: 1,
        payload: { act_type: 'delegate', target: 'researcher', call_id: 'call-task' },
      }),
      event({
        event: 'guardrail',
        seq: 2,
        member: 'researcher',
        payload: {
          action: 'redact',
          rule: 'pii',
          detail: 'redacted 1 span(s): email',
          delegation_id: 'call-task',
        },
      }),
      event({
        event: 'observe',
        seq: 3,
        member: 'researcher',
        payload: { summary: 'Done.', call_id: 'call-task' },
      }),
    ]);
    const summary = screen.getByText('1 check acted').closest('details')!;
    expect(summary).toHaveTextContent('researcher');
    expect(summary).toHaveTextContent('Personal data hidden');
  });

  it('offers the setting when prompt capture is off', () => {
    // Capture off ⇒ the call is still recorded, just without a body to show.
    mount([
      event({
        event: 'llm_call',
        seq: 1,
        payload: { model: 'gpt-4o', tokens_in: 100, tokens_out: 20, payload_ref: null },
      }),
    ]);

    expect(screen.getByText(/Prompt capture is off for this workspace/)).toBeTruthy();
    expect(screen.queryByText('View prompt & response')).toBeNull();
    // The call's measurements survive even with no transcript.
    expect(screen.getByText('gpt-4o')).toBeTruthy();
    expect(screen.getByText('120 tokens')).toBeTruthy();
  });

  it('opens the captured prompt and response on demand', async () => {
    const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
      async () =>
        new Response(
          JSON.stringify({
            seq: 1,
            model: 'gpt-4o',
            provider: 'openai',
            truncated: false,
            messages: [{ role: 'user', content: 'why was it refunded?' }],
            completion: { role: 'assistant', content: 'Policy 4b.' },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
    );
    vi.stubGlobal('fetch', fetchMock);
    mount([
      event({
        event: 'llm_call',
        seq: 1,
        payload: { model: 'gpt-4o', payload_ref: 'ws/w/runs/r/llm/0-0.json' },
      }),
    ]);

    // The transcript is not fetched until the user asks — bodies are not cheap.
    // (The panel does read the capture setting on mount; that is not a body.)
    const payloadCalls = () =>
      fetchMock.mock.calls.filter(([url]) => String(url).includes('/payload')).length;
    expect(payloadCalls()).toBe(0);
    fireEvent.click(screen.getByText('View prompt & response'));

    expect(await screen.findByText('why was it refunded?')).toBeTruthy();
    expect(screen.getByText('Policy 4b.')).toBeTruthy();
    expect(payloadCalls()).toBe(1);
    const fetched = fetchMock.mock.calls.find(([url]) => String(url).includes('/payload'));
    expect(String(fetched?.[0])).toContain(`/api/runs/${RUN_ID}/events/1/payload`);
  });

  it('draws the tool calls a turn made, not a blank reply (T6a)', async () => {
    const call = (id: string, name: string, args: string) => ({
      id,
      type: 'function',
      function: { name, arguments: args },
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              seq: 1,
              model: 'm',
              provider: 'p',
              truncated: false,
              messages: [
                { role: 'user', content: 'weather in Colombo?' },
                {
                  role: 'assistant',
                  content: '',
                  tool_calls: [call('c1', 'geocode', '{"city": "Colombo"}')],
                },
                { role: 'tool', tool_call_id: 'c1', content: '{"lat": 6.9}' },
              ],
              completion: {
                role: 'assistant',
                content: '',
                tool_calls: [call('c2', 'forecast', '{"lat": 6.9}')],
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
      ),
    );
    mount([event({ event: 'llm_call', seq: 1, payload: { payload_ref: 'k' } })]);
    fireEvent.click(screen.getByText('View prompt & response'));

    expect(await screen.findByText('geocode')).toBeTruthy();
    expect(screen.getByText('forecast')).toBeTruthy();
    expect(screen.getByText(/"city": "Colombo"/)).toBeTruthy();
    // The tool result names the call it answered.
    expect(screen.getByText(/· geocode/)).toBeTruthy();
  });

  it('says a transcript was shortened when it was', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              seq: 1,
              model: 'm',
              provider: 'p',
              truncated: true,
              messages: [{ role: 'user', content: 'long…' }],
              completion: { content: 'ok' },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
      ),
    );
    mount([event({ event: 'llm_call', seq: 1, payload: { payload_ref: 'k' } })]);
    fireEvent.click(screen.getByText('View prompt & response'));

    expect(await screen.findByText(/too long to store in full/)).toBeTruthy();
  });

  it('explains a trace with no model calls at all when capture is off', async () => {
    // The common capture-off shape: OB-T2 emits `llm_call` *only* when capture
    // is on, so the calls are absent rather than present-and-empty. Without
    // this note their absence reads as a missing feature.
    vi.stubGlobal(
      'fetch',
      vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
        async () =>
          new Response(JSON.stringify({ capture_prompts: false, retention_days: 30 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
      ),
    );
    mount([event({ event: 'act', seq: 1, payload: { act_type: 'tool', target: 'lookup' } })]);

    expect(await screen.findByText(/Prompt capture is off for this workspace/)).toBeTruthy();
    // The rest of the story is unaffected — capture is about prompts only.
    expect(screen.getByText('lookup')).toBeTruthy();
  });

  it('stays quiet about capture when the trace already has its model calls', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
        async () =>
          new Response(JSON.stringify({ capture_prompts: true, retention_days: 30 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
      ),
    );
    mount([
      event({ event: 'act', seq: 1, payload: { act_type: 'tool', target: 'lookup' } }),
      event({ event: 'llm_call', seq: 2, payload: { model: 'm', payload_ref: 'k' } }),
    ]);

    await screen.findByText('Model call');
    expect(screen.queryByText(/Prompt capture is off for this workspace/)).toBeNull();
  });

  describe('a crew member’s own steps (CE3)', () => {
    const delegate = event({
      event: 'act',
      seq: 1,
      payload: { act_type: 'delegate', target: 'researcher', call_id: 'call-task' },
    });
    const inner = [
      event({
        event: 'act',
        seq: 2,
        member: 'researcher',
        payload: {
          act_type: 'tool',
          target: 'web_fetch',
          delegation_id: 'call-task',
          call_id: 'call-fetch',
        },
      }),
      event({
        event: 'observe',
        seq: 3,
        member: 'researcher',
        payload: { summary: 'a page of results', delegation_id: 'call-task' },
      }),
    ];
    const result = event({
      event: 'observe',
      seq: 4,
      member: 'researcher',
      payload: { summary: 'Found it.', call_id: 'call-task' },
    });

    it('nests them under the delegation, collapsed', () => {
      mount([delegate, ...inner, result]);
      const group = screen.getByText('2 steps').closest('details');
      expect(group).not.toBeNull();
      expect(group).not.toHaveAttribute('open');
      expect(group).toContainElement(screen.getByText('web_fetch'));
      expect(group).toContainElement(screen.getByText('a page of results'));
      // The returned result is the lead's story, outside the group.
      expect(group).not.toContainElement(screen.getByText('Found it.'));
    });

    it('nests the member’s model calls with its tool calls (F-T6-2)', () => {
      const call = event({
        event: 'llm_call',
        seq: 2,
        member: 'researcher',
        payload: { model: 'member-model', delegation_id: 'call-task' },
      });
      mount([delegate, call, ...inner.map((e) => ({ ...e, seq: e.seq + 1 })), { ...result, seq: 5 }]);
      const group = screen.getByText('3 steps').closest('details');
      expect(group).toContainElement(screen.getByText('member-model'));
    });

    it('says the member is working while the delegation is open', () => {
      mount([delegate, ...inner]);
      expect(screen.getByText('Working…')).toBeInTheDocument();
    });

    it('keeps two parallel delegations apart', () => {
      const other = event({
        event: 'act',
        seq: 5,
        payload: { act_type: 'delegate', target: 'writer', call_id: 'call-other' },
      });
      const otherStep = event({
        event: 'think',
        seq: 6,
        member: 'writer',
        payload: { summary: 'drafting', delegation_id: 'call-other' },
      });
      mount([delegate, other, ...inner, otherStep]);
      const groups = screen
        .getAllByText('Asked')
        .map((asked) => asked.closest('details'))
        .filter((group): group is HTMLDetailsElement => group !== null);
      expect(groups).toHaveLength(2);
      expect(groups[0]).toContainElement(screen.getByText('web_fetch'));
      expect(groups[1]).toContainElement(screen.getByText('drafting'));
    });

    it('shows a delegation from before CE1 as the plain row it always was', () => {
      mount([event({ event: 'act', payload: { act_type: 'delegate', target: 'researcher' } })]);
      expect(document.querySelector('details')).toBeNull();
      expect(screen.getByText('researcher')).toBeInTheDocument();
    });
  });

  it('is an empty state, never an error, for a run with no trace', () => {
    // Every run from before OB-T1 shipped looks like this.
    mount([]);
    expect(screen.getByText('No agent trace was recorded for this run.')).toBeTruthy();
  });

  it('says it is loading rather than claiming there is nothing', () => {
    mount([], { loading: true });
    expect(screen.getByText('Loading…')).toBeTruthy();
    expect(screen.queryByText('No agent trace was recorded for this run.')).toBeNull();
  });
});

describe('AgentTracePanel tool calls (crew-trace-readable)', () => {
  const fetchAct = (seq: number, callId: string) =>
    event({
      event: 'act',
      seq,
      member: 'Fact Checker',
      payload: { act_type: 'tool', target: 'web_fetch', call_id: callId },
    });
  const fetchResult = (seq: number, callId: string, summary: string) =>
    event({ event: 'observe', seq, member: 'Fact Checker', payload: { summary, call_id: callId, delegation_id: 'd' } });

  it('shows a call and its result as one row: what was fetched and how it went', () => {
    mount([
      fetchAct(1, 'c1'),
      fetchAct(2, 'c2'),
      fetchResult(
        3,
        'c1',
        '{"output": {"url": "https://www.idc.com/getdoc.jsp?id=1", "status": 403, "title": "403 Forbidden"}}',
      ),
      fetchResult(
        4,
        'c2',
        '{"output": {"url": "https://artificialintelligenceact.eu/timeline/", "status": 200, "title": "Timeline", "text": "Line one\\nLine two \\u2019quoted\\u2019"}}',
      ),
    ]);
    const rows = screen.getAllByText('web_fetch').map((tool) => tool.closest('details')!);
    expect(rows).toHaveLength(2);
    // The address, not "Used web_fetch" twice and two orphan results.
    expect(rows[0]).toHaveTextContent('idc.com/getdoc.jsp?id=1');
    expect(rows[0]).toHaveTextContent('403 · Failed');
    expect(rows[1]).toHaveTextContent('artificialintelligenceact.eu/timeline');
    expect(rows[1]).not.toHaveTextContent('Failed');
    // Closed by default; the result inside is text, escapes undone.
    expect(rows[1]).not.toHaveAttribute('open');
    expect(rows[1].textContent).toContain('Line one\nLine two ’quoted’');
  });

  it('calls a bot-check page blocked, though it answered', () => {
    mount([
      fetchAct(1, 'c1'),
      fetchResult(
        2,
        'c1',
        '{"output": {"url": "https://duckduckgo.com/html/?q=x", "status": 202, "text": "Please confirm this search was made by a human."}}',
      ),
    ]);
    expect(screen.getByText('web_fetch').closest('details')).toHaveTextContent('202 · Blocked');
  });

  it('says a result was cut when it was recorded, rather than ending mid-word', () => {
    const long = `{"output": {"url": "https://example.com", "text": "${'x'.repeat(520)}`.slice(0, 499) + '…';
    mount([fetchAct(1, 'c1'), fetchResult(2, 'c1', long)]);
    expect(screen.getByText(/Cut at 500 characters when it was recorded/)).toBeInTheDocument();
  });

  it('shows what a tool was asked, when capture kept it (T6b)', () => {
    mount([
      event({
        event: 'act',
        seq: 1,
        member: 'Fact Checker',
        payload: { act_type: 'tool', target: 'web_fetch', call_id: 'c1', arguments: '{"url":"https://example.com"}' },
      }),
      fetchResult(2, 'c1', '{"output": {"status": 200}}'),
      // An act with no result yet still reads as a call, with what it was asked.
      event({ event: 'act', seq: 3, payload: { act_type: 'tool', target: 'lookup', arguments: '{"q":"x"}' } }),
    ]);
    const row = screen.getByText('web_fetch').closest('details')!;
    expect(row).toHaveTextContent('Asked with');
    expect(row.textContent).toContain('"url": "https://example.com"');
    expect(screen.getAllByText('Asked with')).toHaveLength(2);
  });

  it('shows a short nested argument object whole, with no Show more (F-T6-3)', () => {
    mount([
      event({
        event: 'act',
        seq: 1,
        payload: {
          act_type: 'tool',
          target: 'web_fetch',
          call_id: 'c1',
          arguments: '{"input": {"url": "https://example.com"}}',
        },
      }),
      fetchResult(2, 'c1', '{"status": 200}'),
    ]);
    const row = screen.getByText('web_fetch').closest('details')!;
    expect(row.textContent).toContain('"url": "https://example.com"');
    expect(row.querySelector('.line-clamp-4, .line-clamp-6')).toBeNull();
    expect(row.textContent).not.toContain('Show more');
  });

  it('ends on the lead’s reply, drawn as what it said rather than a thought (B1)', () => {
    mount([
      event({ event: 'think', seq: 1, payload: { iteration: 1, summary: 'It is Moby-Dick.', said: true } }),
      event({ event: 'think', seq: 2, payload: { iteration: 1, summary: 'weighing it' } }),
    ]);
    const said = screen.getByText('It is Moby-Dick.');
    expect(said.closest('div')).toHaveClass('text-ink');
    expect(screen.getByText('weighing it').closest('div')).toHaveClass('bg-surface-2');
  });

  it('reads as before when capture kept no arguments', () => {
    mount([fetchAct(1, 'c1'), fetchResult(2, 'c1', '{"output": {"status": 200}}')]);
    expect(screen.queryByText('Asked with')).toBeNull();
  });

  it('offers the whole of a cut result when the worker kept it (T6b)', async () => {
    const whole = 'x'.repeat(1200) + 'THE END';
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/payload')
          ? new Response(
              JSON.stringify({
                seq: 2,
                model: '',
                provider: '',
                truncated: false,
                messages: [{ role: 'tool', tool_call_id: 'c1', content: whole }],
                completion: {},
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            )
          : new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }),
      ),
    );
    mount([
      fetchAct(1, 'c1'),
      event({
        event: 'observe',
        seq: 2,
        member: 'Fact Checker',
        payload: { summary: 'x'.repeat(499) + '…', call_id: 'c1', delegation_id: 'd', result_ref: 'k' },
      }),
    ]);
    expect(screen.queryByText(/the rest wasn’t kept/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }));
    expect(await screen.findByText(/THE END/)).toBeInTheDocument();
  });

  it('clamps long reasoning with Show more instead of cutting it', () => {
    const thought = 'I will verify the most checkable claims first. '.repeat(10);
    mount([event({ event: 'think', seq: 1, payload: { summary: thought } })]);
    const more = screen.getByRole('button', { name: 'Show more' });
    expect(more).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(more);
    expect(screen.getByRole('button', { name: 'Show less' })).toBeInTheDocument();
    // The whole text is in the page either way.
    expect(screen.getByText(thought.trim(), { exact: false })).toBeInTheDocument();
  });
});

describe('resolvedModel (B7)', () => {
  const usage = (node_id: string, model: string) =>
    step({ node_id, node_type: 'crew.usage', model });

  it('takes the lead’s model from its own usage rows only', () => {
    const steps = [usage('crew-usage:0', 'minimax/minimax-m3'), usage('crew-usage:0:Fact Checker', 'gpt-4o')];
    expect(resolvedModel(steps, null)).toBe('minimax/minimax-m3');
  });

  it('takes a member’s model from either key shape', () => {
    expect(resolvedModel([usage('crew-usage:0:Fact Checker', 'gpt-4o')], 'Fact Checker')).toBe('gpt-4o');
    expect(
      resolvedModel([usage('crew-usage:m:1:2:3:Fact Checker', 'gpt-4o')], 'Fact Checker'),
    ).toBe('gpt-4o');
  });

  it('matches a member whose name has a colon in it', () => {
    expect(resolvedModel([usage('crew-usage:m:1:2:3:Ops: EU', 'gpt-4o')], 'Ops: EU')).toBe('gpt-4o');
  });

  it('gives nothing when no row matches, or the rows disagree', () => {
    expect(resolvedModel([usage('crew-usage:0', 'm1')], 'Fact Checker')).toBeNull();
    expect(resolvedModel([step({ node_id: 'crew-usage:0', model: 'm1' })], null)).toBeNull();
    expect(resolvedModel([usage('crew-usage:0', 'm1'), usage('crew-usage:1', 'm2')], null)).toBeNull();
  });
});

describe('a model call names the model that ran (B7)', () => {
  const call = event({
    event: 'llm_call',
    seq: 1,
    step_id: 'crew',
    payload: { model: 'Open router New', provider: 'tamtree-litellm', payload_ref: null },
  });

  it('shows the resolved model first and the profile after it', () => {
    mount([call], {
      stepId: null,
      steps: [step({ node_id: 'crew-usage:0', node_type: 'crew.usage', model: 'minimax/minimax-m3' })],
    });
    expect(screen.getByText('minimax/minimax-m3')).toBeTruthy();
    expect(screen.getByText(/· Open router New/)).toBeTruthy();
  });

  it('shows the profile alone when nothing resolves', () => {
    mount([call], { stepId: null });
    expect(screen.getByText('Open router New')).toBeTruthy();
    expect(screen.queryByText(/·/)).toBeNull();
  });
});
