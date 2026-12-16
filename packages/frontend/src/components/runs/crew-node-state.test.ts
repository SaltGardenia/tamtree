import { describe, expect, it } from 'vitest';

import type { RunEventOut } from '../../lib/api/flows';
import { crewDefinitionStates, crewNodeStates, crewTileId } from './crew-node-state';

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'crew',
  created_at: '2026-11-13T10:00:00Z',
  payload: {},
  ...overrides,
});

const delegate = (seq: number, target: string, callId: string) =>
  event({ event: 'act', seq, payload: { act_type: 'delegate', target, call_id: callId } });
const returned = (seq: number, callId: string) =>
  event({ event: 'observe', seq, payload: { summary: 'done', call_id: callId } });

const MEMBERS = [
  { id: 'member:lead:0', name: 'Researcher' },
  { id: 'member:lead:1', name: 'Fact Checker' },
];

const states = (events: RunEventOut[] | undefined, runStatus: string) =>
  crewNodeStates({ leadNodeId: 'lead', members: MEMBERS, events, runStatus });

describe('crewNodeStates', () => {
  it('gives the lead the run’s own status', () => {
    expect(states([], 'succeeded').get('lead')).toBe('succeeded');
    expect(states([], 'failed').get('lead')).toBe('failed');
    expect(states([], 'running').get('lead')).toBe('running');
    // A queued run has not reached the lead: nothing to say yet.
    expect(states([], 'queued').has('lead')).toBe(false);
  });

  it('marks a member whose delegation came back as succeeded', () => {
    const map = states([delegate(1, 'Researcher', 'c1'), returned(2, 'c1')], 'succeeded');
    expect(map.get('member:lead:0')).toBe('succeeded');
  });

  it('marks an open delegation running on a live run and failed on a failed one', () => {
    const events = [delegate(1, 'Fact Checker', 'c2')];
    expect(states(events, 'running').get('member:lead:1')).toBe('running');
    expect(states(events, 'failed').get('member:lead:1')).toBe('failed');
  });

  it('leaves a member nobody asked out, so it stays idle', () => {
    const map = states([delegate(1, 'Researcher', 'c1'), returned(2, 'c1')], 'succeeded');
    expect(map.has('member:lead:1')).toBe(false);
  });

  it('takes the worst of several delegations to one member', () => {
    const events = [
      delegate(1, 'Researcher', 'c1'),
      returned(2, 'c1'),
      delegate(3, 'Researcher', 'c3'),
    ];
    expect(states(events, 'failed').get('member:lead:0')).toBe('failed');
  });

  it('needs no llm_call event: they exist only with capture on', () => {
    const events = [delegate(1, 'Researcher', 'c1'), returned(2, 'c1')];
    expect(events.some((e) => e.event === 'llm_call')).toBe(false);
    expect(states(events, 'succeeded').get('member:lead:0')).toBe('succeeded');
  });

  it('gives only the lead while the trace has not loaded', () => {
    const map = states(undefined, 'succeeded');
    expect([...map.keys()]).toEqual(['lead']);
  });
});

describe('crewDefinitionStates', () => {
  const lead = {
    id: 'lead',
    type: 'tamtree.agent',
    position: [0, 0] as [number, number],
    params: { members: [{ name: 'Researcher' }, { name: 'Fact Checker' }] },
  };

  it('reads the lead and members off a crew definition', () => {
    const map = crewDefinitionStates(
      { flow_type: 'crew', nodes: [lead] } as never,
      [delegate(1, 'Fact Checker', 'c1'), returned(2, 'c1')],
      'succeeded',
    );
    expect(map.get('lead')).toBe('succeeded');
    expect(map.get('member:lead:1')).toBe('succeeded');
    expect(map.has('member:lead:0')).toBe(false);
  });

  it('finds the tile of the agent that did a step', () => {
    const crew = { flow_type: 'crew', nodes: [lead] } as never;
    expect(crewTileId(crew, null)).toBe('lead');
    expect(crewTileId(crew, 'Fact Checker')).toBe('member:lead:1');
    // Renamed or removed since the run: no tile to light.
    expect(crewTileId(crew, 'Summarizer')).toBeNull();
    expect(crewTileId({ flow_type: 'pipeline', nodes: [lead] } as never, null)).toBeNull();
  });

  it('is empty for a pipeline', () => {
    expect(crewDefinitionStates({ flow_type: 'pipeline', nodes: [lead] } as never, [], 'succeeded').size).toBe(0);
  });
});
