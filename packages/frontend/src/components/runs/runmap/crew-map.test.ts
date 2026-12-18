import { describe, expect, it } from 'vitest';

import type { NodeInstance } from '../../../editor/types';
import type { RunEventOut } from '../../../lib/api/flows';
import { crewMapOverlay } from './crew-map';

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'crew',
  created_at: '2026-11-14T10:00:00Z',
  payload: {},
  ...overrides,
});

const lead = (members: unknown[]): NodeInstance => ({
  id: 'agent_1',
  type: 'tamtree.agent',
  type_version: 1,
  params: { members },
  position: [100, 200],
  settings: { retry_on_fail: false, max_retries: 0, on_error: 'stop', timeout_s: null },
  credentials: {},
});

const crew = (members: unknown[]) => ({ flow_type: 'crew' as const, nodes: [lead(members)] });

/** One delegation to `member`, asked at `from` and answered at `to`. */
const asked = (member: string, seq: number, from: string, to: string): RunEventOut[] => [
  event({
    event: 'act',
    seq,
    created_at: from,
    payload: { act_type: 'delegate', target: member, call_id: `task-${seq}` },
  }),
  event({
    event: 'observe',
    seq: seq + 1,
    member,
    created_at: to,
    payload: { summary: 'done', call_id: `task-${seq}` },
  }),
];

describe('crewMapOverlay', () => {
  it('is null for anything that is not a crew with members', () => {
    expect(crewMapOverlay({ flow_type: 'pipeline', nodes: [lead([{ name: 'A' }])] }, [], {})).toBeNull();
    expect(crewMapOverlay(crew([]), [], {})).toBeNull();
    expect(crewMapOverlay(null, [], {})).toBeNull();
  });

  it('counts how often each member was asked and sums its time', () => {
    const events = [
      ...asked('Researcher', 1, '2026-11-14T10:00:00Z', '2026-11-14T10:00:02Z'),
      ...asked('Researcher', 3, '2026-11-14T10:00:03Z', '2026-11-14T10:00:04.500Z'),
    ];
    const overlay = crewMapOverlay(crew([{ name: 'Researcher' }, { name: 'Writer' }]), events, {});
    expect(overlay?.leadId).toBe('agent_1');
    expect(overlay?.members).toEqual([
      expect.objectContaining({ id: 'member:agent_1:0', name: 'Researcher', asked: 2, durationMs: 3500 }),
      expect.objectContaining({ id: 'member:agent_1:1', name: 'Writer', asked: 0 }),
    ]);
    expect(overlay?.members[1]).not.toHaveProperty('durationMs');
  });

  it('names a blank member by its place', () => {
    const overlay = crewMapOverlay(crew([{ name: '' }]), [], {});
    expect(overlay?.members[0].name).toBe('Member 1');
  });

  it('draws a dragged member where it was dropped, relative to the lead', () => {
    const plain = crewMapOverlay(crew([{ name: 'A' }]), [], {});
    const moved = crewMapOverlay(crew([{ name: 'A' }]), [], { 'member:agent_1:0': { dx: 50, dy: -40 } });
    expect(plain?.members[0].position).toEqual({ x: 320, y: 200 });
    expect(moved?.members[0].position).toEqual({ x: 150, y: 160 });
  });
});
