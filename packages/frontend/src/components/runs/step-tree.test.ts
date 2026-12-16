import { describe, expect, it } from 'vitest';

import type { RunEventOut } from '../../lib/api/flows';
import {
  openingStep,
  previousCall,
  stepDuration,
  stepPath,
  stepSpan,
  stepTitle,
  idleShare,
  turnReply,
  crewStepSegments,
  turnStrip,
  turnTimeline,
  turnTree,
} from './step-tree';

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'crew',
  created_at: '2026-11-14T10:00:00Z',
  payload: {},
  ...overrides,
});

/* The verified run, in shape: ask, lead call, delegation (member call, tool,
   member call), its return, lead call, reply. Plus a check. */
const EVENTS: RunEventOut[] = [
  event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which novel?' } }),
  event({ event: 'llm_call', seq: 2, payload: { duration_ms: 2200, tokens_in: 6900, tokens_out: 41 } }),
  event({
    event: 'act',
    seq: 3,
    created_at: '2026-11-14T10:00:02Z',
    payload: { act_type: 'delegate', target: 'Fact Checker', call_id: 'task-1' },
  }),
  event({
    event: 'llm_call',
    seq: 4,
    member: 'Fact Checker',
    payload: { delegation_id: 'task-1', duration_ms: 900 },
  }),
  event({
    event: 'act',
    seq: 5,
    member: 'Fact Checker',
    created_at: '2026-11-14T10:00:03Z',
    payload: { act_type: 'tool', target: 'web_fetch', call_id: 'c1', delegation_id: 'task-1' },
  }),
  event({
    event: 'observe',
    seq: 6,
    member: 'Fact Checker',
    created_at: '2026-11-14T10:00:04.400Z',
    payload: { summary: 'html', call_id: 'c1', delegation_id: 'task-1' },
  }),
  event({ event: 'llm_call', seq: 7, member: 'Fact Checker', payload: { delegation_id: 'task-1' } }),
  event({
    event: 'observe',
    seq: 8,
    member: 'Fact Checker',
    created_at: '2026-11-14T10:00:05Z',
    payload: { summary: 'Moby-Dick.', call_id: 'task-1' },
  }),
  event({ event: 'guardrail', seq: 9, payload: { rule: 'pii', action: 'flag' } }),
  event({ event: 'llm_call', seq: 10 }),
  event({ event: 'think', seq: 11, payload: { said: true, summary: 'It is Moby-Dick.' } }),
];

describe('turnTree', () => {
  it('is the turn, the lead’s steps, and each member’s steps under its delegation', () => {
    const { nodes, checks, asked } = turnTree(EVENTS);
    expect(nodes.map((node) => [node.kind, node.depth, node.member])).toEqual([
      ['turn', 0, null],
      ['call', 1, null],
      ['delegation', 1, 'Fact Checker'],
      ['call', 2, 'Fact Checker'],
      ['tool', 2, 'Fact Checker'],
      ['call', 2, 'Fact Checker'],
      ['call', 1, null],
      ['said', 1, null],
    ]);
    // What was asked is the turn's input, the check is the turn's, and the
    // member's return is the delegation's output: none of them is a step.
    expect(asked?.seq).toBe(1);
    expect(checks.map((check) => check.seq)).toEqual([9]);
    const delegation = nodes[2].delegation!;
    expect(delegation.result?.seq).toBe(8);
    expect(delegation.open).toBe(false);
    expect(delegation.stepCount).toBe(4);
    expect(nodes[4].call?.result?.seq).toBe(6);
  });

  it('keeps a tool call that was never paired, rather than dropping it', () => {
    const { nodes } = turnTree([
      event({ event: 'act', seq: 1, payload: { act_type: 'tool', target: 'web_search' } }),
    ]);
    expect(nodes[1]).toMatchObject({ kind: 'tool', call: { result: null } });
  });

  it('is just the turn when nothing was recorded', () => {
    expect(turnTree([]).nodes.map((node) => node.kind)).toEqual(['turn']);
  });
});

describe('step helpers', () => {
  const { nodes } = turnTree(EVENTS);

  it('finds the same agent’s previous model call', () => {
    expect(previousCall(nodes, nodes[1])).toBeNull();
    expect(previousCall(nodes, nodes[5])?.id).toBe('4');
    expect(previousCall(nodes, nodes[6])?.id).toBe('2');
    expect(previousCall(nodes, nodes[4])).toBeNull();
  });

  it('opens a failed turn on the delegation that never came back', () => {
    const open = turnTree(EVENTS.slice(0, 5)).nodes;
    expect(openingStep(open, 'failed')).toBe('3');
    expect(openingStep(open, 'succeeded')).toBe('turn');
    expect(openingStep(nodes, 'failed')).toBe('turn');
  });

  it('times by the event’s own ts, not by when its row was written', () => {
    const act = event({ event: 'act', seq: 1, payload: { act_type: 'tool', target: 'x', call_id: 'k', ts: '2026-11-14T10:00:01Z' } });
    const result = event({ event: 'observe', seq: 2, payload: { call_id: 'k', ts: '2026-11-14T10:00:03.500Z' } });
    expect(stepDuration(turnTree([act, result]).nodes[1])).toBe(2500);
  });

  it('times a call by its own duration, a tool and a delegation by their events', () => {
    expect(stepDuration(nodes[1])).toBe(2200);
    expect(stepDuration(nodes[4])).toBe(1400);
    expect(stepDuration(nodes[2])).toBe(3000);
    expect(stepDuration(nodes[7])).toBeNull();
  });

  it('names a step and where it sits', () => {
    expect(nodes.map(stepTitle)).toEqual([
      'This turn',
      'Model call · lead',
      'Asked Fact Checker',
      'Model call · Fact Checker',
      'web_fetch',
      'Model call · Fact Checker',
      'Model call · lead',
      'Reply',
    ]);
    expect(stepPath(nodes[4])).toBe('Turn › lead › Fact Checker');
    expect(stepPath(nodes[2])).toBe('Turn › lead › Fact Checker');
    expect(stepPath(nodes[6])).toBe('Turn › lead');
  });
});

describe('a turn’s strip and reply', () => {
  it('names who was asked, the tools once each, and what the checks did', () => {
    const errored = event({ event: 'guardrail', seq: 12, payload: { rule: 'policy', detector_error: true } });
    const strip = turnStrip(turnTree([...EVENTS, errored]));
    expect(strip).toEqual({
      members: ['Fact Checker'],
      tools: ['web_fetch'],
      checksActed: 1,
      checksErrored: 1,
    });
  });

  it('is the lead’s last said, or nothing on a run from before it was stored', () => {
    expect(turnReply(turnTree(EVENTS))).toBe('It is Moby-Dick.');
    expect(turnReply(turnTree(EVENTS.slice(0, 10)))).toBeNull();
  });
});

describe('where the time went', () => {
  // Asked at :00; the lead's call returns at :02 after 2 s; Fact Checker is
  // asked at :02 and returns at :06; the lead's last call returns at :08 after 2 s.
  const TIMED: RunEventOut[] = [
    event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which novel?' } }),
    event({ event: 'llm_call', seq: 2, created_at: '2026-11-14T10:00:02Z', payload: { duration_ms: 2000 } }),
    event({
      event: 'act',
      seq: 3,
      created_at: '2026-11-14T10:00:02Z',
      payload: { act_type: 'delegate', target: 'Fact Checker', call_id: 'task-1' },
    }),
    event({
      event: 'llm_call',
      seq: 4,
      member: 'Fact Checker',
      created_at: '2026-11-14T10:00:05Z',
      payload: { delegation_id: 'task-1', duration_ms: 3000 },
    }),
    event({
      event: 'observe',
      seq: 5,
      member: 'Fact Checker',
      created_at: '2026-11-14T10:00:06Z',
      payload: { summary: 'Moby-Dick.', call_id: 'task-1' },
    }),
    event({ event: 'llm_call', seq: 6, created_at: '2026-11-14T10:00:08Z', payload: { duration_ms: 2000 } }),
  ];

  it('starts a model call its duration before it was stamped', () => {
    const call = turnTree(TIMED).nodes[1];
    expect(stepSpan(call)).toEqual({
      start: Date.parse('2026-11-14T10:00:00Z'),
      end: Date.parse('2026-11-14T10:00:02Z'),
    });
  });

  it('lays the lead’s steps on the turn, and a member’s after the delegation it sits in', () => {
    const bars = turnTimeline(turnTree(TIMED));
    expect(bars.map((bar) => [bar.label, bar.depth, bar.offset, bar.width, bar.ms])).toEqual([
      ['Model call · lead', 1, 0, 0.25, 2000],
      ['Asked Fact Checker', 1, 0.25, 0.5, 4000],
      ['Model call · Fact Checker', 2, 0.25, 0.375, 3000],
      ['Model call · lead', 1, 0.75, 0.25, 2000],
    ]);
    expect(bars.every((bar) => !bar.open)).toBe(true);
    expect(bars.map((bar) => bar.kind)).toEqual(['call', 'delegation', 'call', 'call']);
  });

  it('runs a step nothing answered to the turn’s last event', () => {
    const bars = turnTimeline(
      turnTree([
        event({ event: 'human_message', seq: 1, step_id: null, created_at: '2026-11-14T10:00:00Z', payload: { content: 'Go' } }),
        event({ event: 'act', seq: 2, created_at: '2026-11-14T10:00:02Z', payload: { act_type: 'tool', target: 'web_fetch', call_id: 'c1' } }),
        event({ event: 'think', seq: 3, created_at: '2026-11-14T10:00:10Z', payload: { summary: 'Still waiting.' } }),
      ]),
    );
    expect(bars).toEqual([
      expect.objectContaining({ label: 'web_fetch', open: true, offset: 0.2, width: 0.8, ms: 8000 }),
    ]);
  });

  it('says how much of the turn no lead step covers', () => {
    // Lead: 0–0.25, 0.25–0.75, 0.75–1 → all of it. The member's bar doesn't count.
    expect(idleShare(turnTimeline(turnTree(TIMED)))).toBeCloseTo(0);
    const gaps = [
      { depth: 1, offset: 0.1, width: 0.2 },
      { depth: 1, offset: 0.2, width: 0.2 },
      { depth: 2, offset: 0.5, width: 0.4 },
      { depth: 1, offset: 0.6, width: 0.1 },
    ].map((bar, index) => ({ id: String(index), label: '', kind: 'call' as const, ms: 0, open: false, ...bar }));
    expect(idleShare(gaps as Parameters<typeof idleShare>[0])).toBeCloseTo(0.6);
  });

  it('is empty when no step says how long it took', () => {
    expect(turnTimeline(turnTree([event({ event: 'llm_call', seq: 2 })]))).toEqual([]);
  });
});

describe('crewStepSegments', () => {
  it('counts the tree’s work rows at every depth: calls, delegations and tools, not what was said', () => {
    const segments = crewStepSegments(turnTree(EVENTS), 'succeeded');
    expect(segments.map((segment) => segment.name)).toEqual([
      'Model call · lead',
      'Asked Fact Checker',
      'Model call · Fact Checker',
      'web_fetch',
      'Model call · Fact Checker',
      'Model call · lead',
    ]);
    expect(segments.every((segment) => segment.state === 'succeeded')).toBe(true);
  });

  it('a step still out is running while the run is, and failed once it is over', () => {
    const open = turnTree(EVENTS.slice(0, 7));
    const states = (status: string) => crewStepSegments(open, status).map((s) => s.state);
    // The delegation never came back; its member's last call did finish.
    expect(states('running')[1]).toBe('running');
    expect(states('failed')[1]).toBe('failed');
    expect(states('cancelled')[1]).toBe('cancelled');
  });
});
