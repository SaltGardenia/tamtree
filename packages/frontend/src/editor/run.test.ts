import { describe, expect, it, afterEach } from 'vitest';

import {
  applyRunEvent,
  applyRunEventWith,
  continueRunProgress,
  idleChatProgress,
  newRunProgress,
  setRunClock,
  waitingLabel,
  type RunProgress,
} from './run';

const base = (): RunProgress => newRunProgress('run-1');

function play(events: unknown[]): RunProgress {
  return events.reduce<RunProgress>(applyRunEvent, base());
}

describe('applyRunEvent', () => {
  it('marks a node running on step_start', () => {
    const progress = play([{ event: 'step_start', step_id: 'greet' }]);
    expect(progress.nodes.greet).toMatchObject({ status: 'running', outputRef: null });
    expect(progress.status).toBe('running');
  });

  it('records status, ref and duration on step_complete', () => {
    const progress = play([
      { event: 'step_start', step_id: 'greet' },
      {
        event: 'step_complete',
        step_id: 'greet',
        status: 'succeeded',
        duration_ms: 12,
        output_ref: 'ws/w/runs/r/steps/greet/output.json',
      },
    ]);
    expect(progress.nodes.greet).toEqual({
      status: 'succeeded',
      outputRef: 'ws/w/runs/r/steps/greet/output.json',
      durationMs: 12,
      stepStatus: 'succeeded',
      // `step_complete` carries no reason on the wire, even when it failed —
      // only `run_failed` does. See the blame tests below.
      error: null,
      // Only a failed Code step says where its code broke.
      errorLine: null,
      errorCodeHash: null,
      // A step that ran for real (or a worker that predates the flag).
      dryRun: false,
      // The step is no longer running, so nothing needs its start time.
      startedAt: null,
    });
  });

  it('marks a step the guard ran as a dry run, and keeps it through run_failed', () => {
    const progress = play([
      { event: 'step_complete', step_id: 'voice', status: 'succeeded', duration_ms: 5, output_ref: 'ref', dry_run: true },
      { event: 'step_complete', step_id: 'upload', status: 'failed', duration_ms: 1, output_ref: null, dry_run: true },
      { event: 'run_failed', error_code: 'workflow.step_failed', message: 'no audio', node_id: 'upload' },
    ]);
    expect(progress.nodes.voice.dryRun).toBe(true);
    expect(progress.nodes.upload.dryRun).toBe(true);
    expect(progress.nodes.upload.error).toBe('no audio');
  });

  it('maps a failed step to the failed ring', () => {
    const progress = play([
      { event: 'step_complete', step_id: 'x', status: 'failed', duration_ms: 3, output_ref: null },
    ]);
    expect(progress.nodes.x.status).toBe('failed');
  });

  it('run_complete finishes the run', () => {
    const progress = play([{ event: 'run_complete', status: 'succeeded' }]);
    expect(progress.status).toBe('succeeded');
    expect(progress.chatStatus).toBe('succeeded');
    expect(progress.messages.at(-1)).toMatchObject({ type: 'banner', status: 'succeeded' });
  });

  it('run_failed carries the message', () => {
    const progress = play([
      { event: 'run_failed', error_code: 'node_failed', message: 'greet exploded' },
    ]);
    expect(progress.status).toBe('failed');
    expect(progress.error).toBe('greet exploded');
    expect(progress.chatStatus).toBe('failed');
  });

  it('ignores unknown or malformed events', () => {
    const start = base();
    expect(applyRunEvent(start, { event: 'mystery', delta: 'hi' })).toBe(start);
    expect(applyRunEvent(start, null)).toBe(start);
    expect(applyRunEvent(start, 'garbage')).toBe(start);
  });

  it('a full run transcript lands every node terminal', () => {
    const progress = play([
      { event: 'step_start', step_id: 'start' },
      { event: 'step_complete', step_id: 'start', status: 'succeeded', duration_ms: 1, output_ref: 'a' },
      { event: 'step_start', step_id: 'greet' },
      { event: 'step_complete', step_id: 'greet', status: 'succeeded', duration_ms: 2, output_ref: 'b' },
      { event: 'run_complete', status: 'succeeded' },
    ]);
    expect(progress.status).toBe('succeeded');
    expect(Object.values(progress.nodes).map((node) => node.status)).toEqual([
      'succeeded',
      'succeeded',
    ]);
  });

  it('streams token deltas into one assistant bubble', () => {
    const progress = play([
      { event: 'token', step_id: 'crew', delta: 'Hel' },
      { event: 'token', step_id: 'crew', delta: 'lo' },
    ]);
    const assistant = progress.messages.find((item) => item.type === 'assistant');
    expect(assistant).toMatchObject({ content: 'Hello', streaming: true });
  });

  it('attaches an answer\'s citations to that answer', () => {
    const progress = play([
      { event: 'token', step_id: 'crew', delta: 'Five days [1].' },
      { event: 'citations', citations: [{ n: 1, title: 'Refund policy' }, { title: 'no n' }] },
    ]);
    const assistant = progress.messages.find((item) => item.type === 'assistant');
    expect(assistant).toMatchObject({ citations: [{ n: 1, title: 'Refund policy' }] });
  });

  it('renders think/act/observe trace bubbles', () => {
    const progress = play([
      { event: 'think', iteration: 1, summary: 'plan' },
      { event: 'act', iteration: 1, act_type: 'tool', target: 'orders.lookup' },
      { event: 'observe', iteration: 1, summary: '2 charges' },
    ]);
    expect(progress.messages.map((item) => item.type)).toEqual(['think', 'act', 'observe']);
  });

  it('does not say the lead’s text twice: a said think is the trace’s copy', () => {
    const progress = play([
      { event: 'token', step_id: 'crew', delta: 'It is Moby-Dick.' },
      { event: 'think', iteration: 2, summary: 'It is Moby-Dick.', said: true },
    ]);
    expect(progress.messages.map((item) => item.type)).toEqual(['assistant']);
    expect(progress.messages[0]).toMatchObject({ content: 'It is Moby-Dick.' });
  });

  it('parks on awaiting_human with approval payload', () => {
    const progress = play([
      {
        event: 'awaiting_human',
        kind: 'approval',
        prompt: 'Refund $29?',
        payload: { name: 'refund', args: { amount: 29 } },
      },
    ]);
    expect(progress.chatStatus).toBe('awaiting_human');
    expect(progress.awaitingHuman).toEqual({
      kind: 'approval',
      prompt: 'Refund $29?',
      pendingTool: { name: 'refund', args: { amount: 29 } },
      // A crew's tool approval names no node — it is answered through the
      // conversation, not by pointing at a step of a graph.
      nodeId: null,
    });
    // The run itself has stopped and is waiting for a person. It used to
    // go on reporting `running`, so a parked run kept a spinning ticker until
    // someone reloaded the page.
    expect(progress.status).toBe('awaiting_human');
  });

  it('carries the choices an input question offers, and only real ones', () => {
    const asked = play([
      {
        event: 'awaiting_human',
        kind: 'input',
        prompt: 'Which best describes your business?',
        payload: { choices: ['B2B consulting', '', 7, 'SaaS product'] },
      },
    ]);
    expect(asked.awaitingHuman?.choices).toEqual(['B2B consulting', 'SaaS product']);

    const open = play([
      { event: 'awaiting_human', kind: 'input', prompt: 'Anything else?', payload: null },
    ]);
    expect(open.awaitingHuman).not.toHaveProperty('choices');
  });

  it('keeps each question in the transcript, answered by the reply that follows it', () => {
    const ask = (prompt: string, choices: string[]) => ({
      event: 'awaiting_human',
      kind: 'input',
      prompt,
      payload: { choices },
    });
    const progress = play([
      ask('What does the business do?', ['Consulting', 'SaaS']),
      // A re-delivered event for the open question adds nothing.
      ask('What does the business do?', ['Consulting', 'SaaS']),
      { event: 'human_message', content: 'Consulting' },
      ask('Who is the primary customer?', ['Enterprise', 'Mid-market']),
      { event: 'human_message', content: 'Mostly mid-market SaaS' },
      ask('Which region?', ['EU', 'US']),
    ]);
    const shape = progress.messages.map((item) =>
      item.type === 'question'
        ? { type: item.type, prompt: item.prompt, answer: item.answer }
        : { type: item.type },
    );
    expect(shape).toEqual([
      { type: 'question', prompt: 'What does the business do?', answer: 'Consulting' },
      { type: 'user' },
      { type: 'question', prompt: 'Who is the primary customer?', answer: 'Mostly mid-market SaaS' },
      { type: 'user' },
      { type: 'question', prompt: 'Which region?', answer: undefined },
    ]);
    expect(progress.awaitingHuman?.prompt).toBe('Which region?');
  });

  it('keeps no question for an approval gate', () => {
    const progress = play([
      { event: 'awaiting_human', kind: 'approval', prompt: 'Refund $29?', payload: null },
      { event: 'human_message', content: '{"decision": "approve"}' },
    ]);
    expect(progress.messages.map((item) => item.type)).toEqual(['user']);
  });

  it('keeps the pipeline gate’s node, and returns to running when answered', () => {
    const parked = play([
      {
        event: 'awaiting_human',
        kind: 'approval',
        prompt: 'Refund 240 to ada@example.com?',
        payload: { node_id: 'approve_refund', step_id: 'approve_refund', items_count: 3 },
      },
    ]);
    // The field a decision must name. It died at the type boundary before —
    // `AwaitingHumanPayload` was typed for the crew's shape alone.
    expect(parked.awaitingHuman?.nodeId).toBe('approve_refund');
    expect(parked.status).toBe('awaiting_human');

    const answered = play([
      {
        event: 'awaiting_human',
        kind: 'approval',
        prompt: 'Refund 240 to ada@example.com?',
        payload: { node_id: 'approve_refund' },
      },
      { event: 'human_message', content: 'approved' },
    ]);
    expect(answered.status).toBe('running');
    expect(answered.awaitingHuman).toBeNull();
  });

  it('records human_message and clears the wait', () => {
    const progress = play([
      {
        event: 'awaiting_human',
        kind: 'input',
        prompt: 'What is your order id?',
        payload: null,
      },
      { event: 'human_message', content: 'ORD-42' },
    ]);
    expect(progress.awaitingHuman).toBeNull();
    expect(progress.chatStatus).toBe('running');
    expect(progress.messages.at(-1)).toMatchObject({ type: 'user', content: 'ORD-42' });
  });

  // The chat panels append an `optimistic-…` user bubble locally
  // before the server echoes the same turn back over SSE as `human_message`.
  it('replaces a matching optimistic user bubble instead of appending a second one', () => {
    const withOptimistic: RunProgress = {
      ...base(),
      messages: [{ id: 'optimistic-1', seq: 1, type: 'user', content: 'ORD-42' }],
    };
    const progress = applyRunEvent(withOptimistic, { event: 'human_message', content: 'ORD-42' });
    expect(progress.messages).toHaveLength(1);
    expect(progress.messages[0]).toMatchObject({ type: 'user', content: 'ORD-42' });
    expect(progress.messages[0].id).not.toBe('optimistic-1'); // reconciled onto the real event id
  });

  it('appends rather than replaces when the optimistic content does not match', () => {
    const withOptimistic: RunProgress = {
      ...base(),
      messages: [{ id: 'optimistic-1', seq: 1, type: 'user', content: 'ORD-42' }],
    };
    const progress = applyRunEvent(withOptimistic, {
      event: 'human_message',
      content: 'ORD-43',
    });
    expect(progress.messages.map((item) => item.type === 'user' && item.content)).toEqual([
      'ORD-42',
      'ORD-43',
    ]);
  });

  it('appends normally when there is no preceding optimistic bubble', () => {
    const progress = play([{ event: 'human_message', content: 'ORD-42' }]);
    expect(progress.messages).toHaveLength(1);
    expect(progress.messages[0]).toMatchObject({ type: 'user', content: 'ORD-42' });
  });

  it('updates cumulative usage', () => {
    const progress = play([
      { event: 'usage', tokens_in: 120, tokens_out: 45, cost_usd: 0.014 },
    ]);
    expect(progress.usage).toEqual({ tokensIn: 120, tokensOut: 45, costUsd: 0.014 });
  });

  it('adds a later turn\'s usage to the chat\'s, not over it', () => {
    let turn1 = applyRunEvent(newRunProgress('run-1'), {
      event: 'usage',
      tokens_in: 100,
      tokens_out: 50,
      cost_usd: 0.01,
    });
    turn1 = applyRunEvent(turn1, { event: 'usage', tokens_in: 120, tokens_out: 45, cost_usd: 0.014 });
    // The next turn starts from the chat's total, then each of its own
    // (run-cumulative) readings is added to that, never put in its place.
    let turn2 = continueRunProgress('run-2', turn1);
    expect(turn2.usage).toEqual(turn1.usage);
    turn2 = applyRunEvent(turn2, { event: 'usage', tokens_in: 10, tokens_out: 5, cost_usd: 0.001 });
    turn2 = applyRunEvent(turn2, { event: 'usage', tokens_in: 30, tokens_out: 15, cost_usd: 0.003 });
    expect(turn2.usage?.tokensIn).toBe(150);
    expect(turn2.usage?.tokensOut).toBe(60);
    expect(turn2.usage?.costUsd).toBeCloseTo(0.017);
  });

  it('adds a guardrail badge', () => {
    const progress = play([
      {
        event: 'guardrail',
        rule: 'pii_redact',
        action: 'redacted',
        detail: 'card number',
        iteration: 2,
      },
    ]);
    expect(progress.messages[0]).toMatchObject({
      type: 'guardrail',
      rule: 'pii_redact',
      action: 'redacted',
    });
  });

  it('closes the answer caret when a guardrail badge lands after it', () => {
    // The badge comes after the answer and before run_complete, so the answer
    // is no longer the last item when the turn ends; it must still finalize.
    const progress = play([
      { event: 'token', step_id: 'crew', delta: 'Hello!' },
      { event: 'guardrail', rule: 'moderation', action: 'allow', detail: null, seq: 2 },
      { event: 'run_complete', status: 'succeeded', seq: 3 },
    ]);
    const answer = progress.messages.find((item) => item.type === 'assistant');
    expect(answer).toMatchObject({ content: 'Hello!', streaming: false });
  });
});

describe('applyRunEvent — transcript order survives out-of-order delivery (issues-manual #5)', () => {
  it('sorts by the wire seq, not arrival order, after an out-of-order frame', () => {
    // The `seq` is assigned by the worker as each event is produced; SSE
    // can still hand two frames to the reducer in the wrong order on a
    // reconnect/retry. `iteration` 2's `think` (seq 3) arrives here before
    // `iteration` 1's `human_message` (seq 2) — the true order was 1, 2, 3.
    const progress = play([
      { event: 'human_message', content: 'first', seq: 1 },
      { event: 'think', iteration: 2, summary: 'second', seq: 3 },
      { event: 'human_message', content: 'third', seq: 2 },
    ]);
    expect(
      progress.messages.map((item) =>
        item.type === 'user' ? item.content : item.type === 'think' ? item.summary : item.type,
      ),
    ).toEqual(['first', 'third', 'second']);
  });

  it('keeps a retraction pinned to the bubble it replaced, not sorted to wherever it was appended', () => {
    // The retraction event itself always arrives after the bubble it flags,
    // but it must not sort *after* messages that came later in true wire
    // order — it takes over the flagged bubble's own seq.
    const progress = play([
      { event: 'token', step_id: 'crew', delta: 'unsafe answer' },
      { event: 'think', iteration: 2, summary: 'next turn', seq: 5 },
      {
        event: 'guardrail',
        rule: 'safety',
        action: 'retract_and_regenerate',
        detail: null,
        iteration: 1,
        retracted_step_id: 'crew',
        seq: 6,
      },
    ]);
    expect(progress.messages.map((item) => item.type)).toEqual(['retracted', 'think', 'guardrail']);
  });

  it('does not let a token bubble (always seq 0) sort ahead of everything else', () => {
    const progress = play([
      { event: 'human_message', content: 'hi', seq: 1 },
      { event: 'think', iteration: 1, summary: 'thinking', seq: 2 },
      { event: 'token', step_id: 'crew', delta: 'Hello' },
    ]);
    expect(progress.messages.map((item) => item.type)).toEqual(['user', 'think', 'assistant']);
  });
});

describe('continueRunProgress — the next chat turn is its own run', () => {
  it('sorts the next turn after the last one, though its wire seq restarts at 1', () => {
    // One run per turn: turn 2's events carry seq 1, 2, 3 again. Sorted as-is
    // they landed among turn 1's, and both questions gathered at the top.
    const turn1 = play([
      { event: 'human_message', content: 'Hello', seq: 1 },
      { event: 'token', step_id: 'crew', delta: 'Hi there' },
      { event: 'guardrail', rule: 'moderation', action: 'allow', detail: null, seq: 2 },
      { event: 'run_complete', status: 'succeeded', seq: 3 },
    ]);
    const asked = {
      ...turn1,
      messages: [
        ...turn1.messages,
        { id: 'optimistic-2', seq: 5, type: 'user' as const, content: 'how things' },
      ],
    };
    const turn2 = [
      { event: 'human_message', content: 'how things', seq: 1 },
      { event: 'token', step_id: 'crew', delta: 'Fine' },
      { event: 'run_complete', status: 'succeeded', seq: 2 },
    ].reduce<RunProgress>(applyRunEvent, continueRunProgress('run-2', asked));
    expect(
      turn2.messages.map((item) =>
        item.type === 'user' || item.type === 'assistant' ? item.content : item.type,
      ),
    ).toEqual(['Hello', 'Hi there', 'guardrail', 'banner', 'how things', 'Fine', 'banner']);
  });
});

describe('applyRunEvent — composer turns', () => {
  const edit = (revision: number, summary: string, op = 'add_node') => ({
    event: 'flow_edit',
    op,
    node_id: `node_${revision}`,
    summary,
    detail: {},
    revision,
  });

  it('folds flow_edit into chip items, in arrival order', () => {
    const progress = play([
      edit(1, 'Added "Slack" as slack_1'),
      edit(2, 'Connected slack_1 → set_1', 'add_connection'),
    ]);
    expect(progress.messages).toMatchObject([
      { type: 'flow_edit', op: 'add_node', summary: 'Added "Slack" as slack_1', revision: 1 },
      { type: 'flow_edit', op: 'add_connection', revision: 2 },
    ]);
  });

  it('records composer_done without adding a message of its own', () => {
    const definition = { flow_type: 'pipeline', nodes: [], connections: [] };
    const progress = play([
      edit(1, 'Added "Slack" as slack_1'),
      {
        event: 'composer_done',
        status: 'applied',
        definition,
        open_items: ['pick a channel on slack_1'],
        revision: 1,
      },
    ]);
    expect(progress.composerResult).toEqual({
      status: 'applied',
      definition,
      openItems: ['pick a channel on slack_1'],
      revision: 1,
    });
    // Only the chip: the reducer is pure, so applying the definition and
    // writing the closing summary are both the panel's job.
    expect(progress.messages).toHaveLength(1);
  });

  it('records a failed turn with no definition to apply', () => {
    const progress = play([
      { event: 'composer_done', status: 'failed', definition: null, open_items: [], revision: 0 },
      { event: 'run_failed', error_code: 'composer_failed', message: 'Could not finish.' },
    ]);
    expect(progress.composerResult).toMatchObject({ status: 'failed', definition: null });
    expect(progress.status).toBe('failed');
  });

  it('still ignores unknown events', () => {
    const progress = play([{ event: 'not_a_thing', whatever: 1 }]);
    expect(progress.messages).toHaveLength(0);
    expect(progress.composerResult).toBeUndefined();
  });
});

/* Gives `run_failed` the node it blamed and the reason. Both used to stop
   at the chat banner, so the canvas could colour a tile red and say nothing
   about why — which is the least useful possible error state. */
describe('applyRunEvent — run_failed blames a node', () => {
  it('attaches the reason to the node the worker named', () => {
    const progress = play([
      { event: 'step_start', step_id: 'fetch' },
      {
        event: 'run_failed',
        error_code: 'node_error',
        message: 'Missing field: ticket.email',
        node_id: 'fetch',
      },
    ]);
    expect(progress.nodes.fetch.status).toBe('failed');
    expect(progress.nodes.fetch.error).toBe('Missing field: ticket.email');
    expect(progress.status).toBe('failed');
  });

  it('marks a node that never reached step_complete', () => {
    // A run can die before the step reports anything at all; the tile still
    // has to show which step it died on.
    const progress = play([
      {
        event: 'run_failed',
        error_code: 'node_error',
        message: 'credential expired',
        node_id: 'never_started',
      },
    ]);
    expect(progress.nodes.never_started).toEqual({
      status: 'failed',
      outputRef: null,
      durationMs: null,
      stepStatus: null,
      error: 'credential expired',
      errorLine: null,
      errorCodeHash: null,
      errorField: null,
      dryRun: false,
      startedAt: null,
    });
  });

  it('leaves the node map alone when no node is named', () => {
    // Runs from before carry no `node_id`; the run still fails, but
    // nothing gets blamed for it.
    const progress = play([
      { event: 'step_complete', step_id: 'a', status: 'succeeded', duration_ms: 1, output_ref: null },
      { event: 'run_failed', error_code: 'infra', message: 'worker lost' },
    ]);
    expect(progress.status).toBe('failed');
    expect(progress.error).toBe('worker lost');
    expect(progress.nodes.a.status).toBe('succeeded');
    expect(progress.nodes.a.error).toBeNull();
  });

  it('keeps what the step had already reported', () => {
    const progress = play([
      { event: 'step_complete', step_id: 'a', status: 'failed', duration_ms: 90, output_ref: 'ref' },
      { event: 'run_failed', error_code: 'node_error', message: 'boom', node_id: 'a' },
    ]);
    expect(progress.nodes.a).toEqual({
      status: 'failed',
      outputRef: 'ref',
      durationMs: 90,
      stepStatus: 'failed',
      error: 'boom',
      errorLine: null,
      errorCodeHash: null,
      errorField: null,
      dryRun: false,
      startedAt: null,
    });
  });

  it('keeps where a Code step broke when the run blames it', () => {
    // `step_complete` says where (the line, and the code it is a line of);
    // `run_failed` adds why. The second must not erase the first.
    const progress = play([
      {
        event: 'step_complete',
        step_id: 'code',
        status: 'failed',
        duration_ms: 4,
        output_ref: null,
        error_line: 12,
        code_hash: '0a1b2c3d',
      },
      { event: 'run_failed', error_code: 'workflow.step_failed', message: 'KeyError', node_id: 'code' },
    ]);
    expect(progress.nodes.code).toMatchObject({
      error: 'KeyError',
      errorLine: 12,
      errorCodeHash: '0a1b2c3d',
    });
  });

  it('records the parameter the run blames, for the banner to open', () => {
    const progress = play([
      {
        event: 'run_failed',
        error_code: 'workflow.invalid_expression',
        message: 'bad expression',
        node_id: 'fetch',
        field: 'url',
      },
    ]);
    expect(progress.nodes.fetch.errorField).toBe('url');
  });

  it('a new attempt forgets the last one’s line', () => {
    const progress = play([
      {
        event: 'step_complete',
        step_id: 'code',
        status: 'failed',
        duration_ms: 4,
        output_ref: null,
        error_line: 12,
        code_hash: '0a1b2c3d',
      },
      { event: 'step_start', step_id: 'code' },
      { event: 'step_complete', step_id: 'code', status: 'succeeded', duration_ms: 4, output_ref: null },
    ]);
    expect(progress.nodes.code.errorLine).toBeNull();
    expect(progress.nodes.code.errorCodeHash).toBeNull();
  });
});

/* The ticking-elapsed pill reads this while a step is running, then
   stops asking once it isn't — same reasoning as `RunProgress.startedAt`,
   scoped to one node instead of the whole run. */
describe('applyRunEvent — per-node startedAt', () => {
  afterEach(() => setRunClock(() => Date.now()));

  it('stamps the client clock on step_start', () => {
    setRunClock(() => 5_000);
    const progress = play([{ event: 'step_start', step_id: 'greet' }]);
    expect(progress.nodes.greet.startedAt).toBe(5_000);
  });

  it('clears it once the step reaches a terminal state', () => {
    setRunClock(() => 5_000);
    const progress = play([
      { event: 'step_start', step_id: 'greet' },
      { event: 'step_complete', step_id: 'greet', status: 'succeeded', duration_ms: 3, output_ref: null },
    ]);
    expect(progress.nodes.greet.startedAt).toBeNull();
  });

  it('is null for a node run_failed blames before it ever started', () => {
    const progress = play([
      { event: 'run_failed', error_code: 'x', message: 'boom', node_id: 'never_started' },
    ]);
    expect(progress.nodes.never_started.startedAt).toBeNull();
  });
});

/* The run readout has to freeze the moment the run does. `endedAt` is stamped
   from the terminal event's arrival, so elapsed stops climbing every time
   something unrelated re-renders the chip. */
describe('applyRunEvent — the terminal timestamp', () => {
  afterEach(() => setRunClock(() => Date.now()));

  it('is null while the run is in flight', () => {
    const progress = play([{ event: 'step_start', step_id: 'a' }]);
    expect(progress.endedAt).toBeNull();
  });

  it('is stamped on run_complete', () => {
    setRunClock(() => 4_242);
    const progress = play([{ event: 'run_complete', status: 'succeeded' }]);
    expect(progress.endedAt).toBe(4_242);
  });

  it('is stamped on run_failed', () => {
    setRunClock(() => 99);
    const progress = play([{ event: 'run_failed', error_code: 'x', message: 'boom' }]);
    expect(progress.endedAt).toBe(99);
  });
});

describe('newRunProgress', () => {
  /* The denominator is fixed at run start on purpose — the canvas stays
     editable mid-run, and letting it drive the count would turn "3 of 5" into
     "3 of 6" because someone dropped a node while watching. */
  it('records the step total and start time of the flow as submitted', () => {
    const progress = newRunProgress('r1', 7, 1_000);
    expect(progress.totalSteps).toBe(7);
    expect(progress.startedAt).toBe(1_000);
    expect(progress.endedAt).toBeNull();
  });
});

describe('step_waiting', () => {
  it('keeps the step running and records what it waits for', () => {
    const progress = play([
      { event: 'step_start', step_id: 'fn' },
      { event: 'step_waiting', step_id: 'fn', kind: 'callback', deadline: '2026-09-28T12:00:00Z' },
    ]);
    expect(progress.nodes.fn.status).toBe('running');
    expect(progress.nodes.fn.waiting).toEqual({ kind: 'callback', deadline: '2026-09-28T12:00:00Z' });
  });

  it('clears the wait when the step finishes', () => {
    const progress = play([
      { event: 'step_start', step_id: 'fn' },
      { event: 'step_waiting', step_id: 'fn', kind: 'poll', deadline: '2026-09-28T12:00:00Z' },
      { event: 'step_complete', step_id: 'fn', status: 'succeeded', duration_ms: 5, output_ref: null },
    ]);
    expect(progress.nodes.fn.status).toBe('succeeded');
    expect(progress.nodes.fn.waiting).toBeUndefined();
  });

  it('says how long is left in the unit a person wants', () => {
    const at = Date.parse('2026-09-28T10:00:00Z');
    const until = (iso: string, kind: 'callback' | 'poll' = 'callback') =>
      waitingLabel({ kind, deadline: iso }, at);
    expect(until('2026-09-28T10:58:00Z')).toBe('Waiting for callback · 58 min left');
    expect(until('2026-09-28T15:00:00Z', 'poll')).toBe('Checking on the job · 5 h left');
    expect(until('2026-10-01T10:00:00Z')).toBe('Waiting for callback · 3 d left');
    expect(until('2026-09-28T09:00:00Z')).toBe('Waiting for callback · time is up');
  });

  it('reads a fresh 60-minute wait as 60, and the last seconds as 1', () => {
    const at = Date.parse('2026-09-28T10:00:00Z');
    const until = (iso: string) => waitingLabel({ kind: 'callback', deadline: iso }, at);
    // The deadline is stamped a few seconds after the step suspended.
    expect(until('2026-09-28T11:00:04Z')).toBe('Waiting for callback · 60 min left');
    expect(until('2026-09-28T10:00:20Z')).toBe('Waiting for callback · 1 min left');
  });
});

describe('applyRunEventWith normalizeEcho', () => {
  const echo = (text: string) => text.replace(/\n*<ask-context>[\s\S]*<\/ask-context>$/, '');
  const sent = (content: string) => ({
    ...idleChatProgress(),
    messages: [{ id: 'optimistic-1', seq: 1, type: 'user' as const, content }],
  });

  it('merges the optimistic bubble with an echo carrying server context lines', () => {
    const next = applyRunEventWith(
      sent('test'),
      { event: 'human_message', seq: 3, content: 'test\n\n<ask-context>\nPage: /runs/1\n</ask-context>' },
      { normalizeEcho: echo },
    );
    expect(next.messages.filter((m) => m.type === 'user')).toHaveLength(1);
  });

  it('without the hook the two never match, so Ask must pass it', () => {
    const next = applyRunEvent(sent('test'), {
      event: 'human_message',
      seq: 3,
      content: 'test\n\n<ask-context>\nPage: /runs/1\n</ask-context>',
    });
    expect(next.messages.filter((m) => m.type === 'user')).toHaveLength(2);
  });
});
