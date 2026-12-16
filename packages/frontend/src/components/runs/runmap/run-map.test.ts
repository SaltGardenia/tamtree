import { describe, expect, it } from 'vitest';

import {
  cardStateWord,
  loopPasses,
  MAP_X_SCALE,
  runMapCards,
  runMapLinks,
  type RunMapInput,
} from './run-map';
import type { RunGraph } from '../../../editor/run/run-graph';
import type { NodeInstance } from '../../../editor/types';

const node = (id: string, x: number, y = 0): NodeInstance => ({
  id,
  type: 'tamtree.set',
  type_version: 1,
  params: {},
  position: [x, y],
  settings: { retry_on_fail: false, max_retries: 0, on_error: 'stop', timeout_s: null },
  credentials: {},
});

const link = (from: string, to: string, port = 'main') => ({
  from_node: from,
  from_port: port,
  to_node: to,
  to_port: 'main',
});

function input(graph: RunGraph, overrides: Partial<RunMapInput> = {}): RunMapInput {
  return {
    definition: {
      nodes: [node('start', 0), node('gate', 200), node('pay', 400, -80), node('decline', 400, 80)],
      connections: [link('start', 'gate'), link('gate', 'pay', 'true'), link('gate', 'decline', 'false')],
    },
    graph,
    nameOf: (id) => id[0].toUpperCase() + id.slice(1),
    ...overrides,
  };
}

const GRAPH: RunGraph = {
  nodes: { start: 'succeeded', gate: 'succeeded', pay: 'succeeded', decline: 'skipped' },
  edges: {
    'start.main->gate.main': { state: 'taken', count: 1 },
    'gate.true->pay.main': { state: 'taken', count: 1 },
    'gate.false->decline.main': { state: 'skipped', count: 0 },
  },
};

describe('runMapCards', () => {
  it('draws the position the author placed, not one it computed', () => {
    const cards = runMapCards(input(GRAPH));
    // `MAP_X_SCALE` stretches x and nothing else — see its note. Order,
    // alignment and columns all survive it; the arrangement is still the
    // author's, not one this module chose.
    expect(cards.map((card) => card.position)).toEqual([
      { x: 0, y: 0 },
      { x: 200 * MAP_X_SCALE, y: 0 },
      { x: 400 * MAP_X_SCALE, y: -80 },
      { x: 400 * MAP_X_SCALE, y: 80 },
    ]);
  });

  it('takes the run’s verdict per step from the graph, not from the definition', () => {
    const cards = runMapCards(input(GRAPH));
    expect(cards.find((card) => card.id === 'decline')?.state).toBe('skipped');
    // A step the graph says nothing about has not run, which is not the same
    // as one it says was skipped.
    const partial = runMapCards(input({ nodes: {}, edges: {} }));
    expect(partial.every((card) => card.state === 'idle')).toBe(true);
  });

  it('names every card the way the caller names a row', () => {
    expect(runMapCards(input(GRAPH)).map((card) => card.name)).toEqual([
      'Start',
      'Gate',
      'Pay',
      'Decline',
    ]);
  });
});

describe('runMapCards — the handles every edge lands on', () => {
  /* One handle per port a connection actually uses, which is what spreads a
     gate's two branches down its right edge instead of merging them into one
     trunk. Derived from the connections rather than the manifest so a map
     whose `/api/node-types` has not landed still draws its lines — React Flow
     drops an edge whose named handle does not exist. */
  it('gives a branching step one out-port per branch, and a plain step one', () => {
    const cards = runMapCards(input(GRAPH));
    const ports = (id: string) => {
      const found = cards.find((card) => card.id === id)!;
      return {
        in: found.inPorts.map((port) => port.name),
        out: found.outPorts.map((port) => port.name),
      };
    };
    expect(ports('gate')).toEqual({ in: ['main'], out: ['true', 'false'] });
    expect(ports('start')).toEqual({ in: [], out: ['main'] });
    // A leaf has somewhere for a line to land and nowhere for one to leave.
    expect(ports('decline')).toEqual({ in: ['main'], out: [] });
  });

  it('assumes a data port for a connection no manifest declares', () => {
    const cards = runMapCards(input(GRAPH));
    expect(cards.find((card) => card.id === 'gate')!.outPorts.map((port) => port.type)).toEqual([
      'main',
      'main',
    ]);
  });

  it('does not repeat a port two connections leave from', () => {
    const cards = runMapCards(
      input(GRAPH, {
        definition: {
          nodes: [node('start', 0), node('a', 200), node('b', 200)],
          connections: [link('start', 'a'), link('start', 'b')],
        },
      }),
    );
    expect(cards.find((card) => card.id === 'start')!.outPorts).toHaveLength(1);
  });
});

describe('runMapLinks', () => {
  /* The edge says which handle it runs between, always — `port` is what the
     reader sees on the chip and is absent for `main`; these are what React
     Flow anchors to and are never absent. */
  it('names the handles at both ends, the same way the canvas does', () => {
    const links = runMapLinks(input(GRAPH));
    expect(links.map((edge) => `${edge.sourcePort}→${edge.targetPort}`)).toEqual([
      'main→main',
      'true→main',
      'false→main',
    ]);
  });

  it('carries the port only where it was a choice', () => {
    const links = runMapLinks(input(GRAPH));
    expect(links.map((edge) => edge.port)).toEqual([undefined, 'true', 'false']);
  });

  /* The verdict and the count, **unformatted** — the map hands both to the
     canvas's own `DataEdge`, which is where a number becomes `1 item` and
     where a measured `0` becomes the most useful chip on a failed run's map.
     This module used to format it here, which is one of the two places the map
     and the canvas had drifted apart. */
  it('reads each connector’s verdict and count from the same graph the canvas paints from', () => {
    const links = runMapLinks(input(GRAPH));
    expect(links.map((edge) => `${edge.state}:${edge.count}`)).toEqual([
      'taken:1',
      'taken:1',
      'skipped:0',
    ]);
  });

  it('falls back to idle, with nothing to say about a connector the graph never judged', () => {
    const links = runMapLinks(input({ nodes: {}, edges: {} }));
    expect(links.every((edge) => edge.state === 'idle' && edge.count === undefined)).toBe(true);
  });
});

describe('a crew overlay', () => {
  const member = (index: number, name: string, y: number, asked: number, durationMs?: number) => ({
    id: `member:agent_1:${index}`,
    name,
    position: { x: 220, y },
    asked,
    durationMs,
  });
  const crewInput = (graph: RunGraph): RunMapInput => ({
    definition: { nodes: [node('agent_1', 0)], connections: [] },
    graph,
    nameOf: () => 'Lead',
    crew: {
      leadId: 'agent_1',
      members: [
        member(0, 'Researcher', -60, 2, 3200),
        member(1, 'Writer', 60, 0),
        member(2, 'Editor', 180, 1),
      ],
    },
  });
  const graph: RunGraph = {
    nodes: { agent_1: 'succeeded', 'member:agent_1:0': 'succeeded', 'member:agent_1:2': 'running' },
    edges: {},
  };

  it('draws a card per member after the definition’s, and gives the lead a way out', () => {
    const cards = runMapCards(crewInput(graph));
    expect(cards.map((card) => card.id)).toEqual([
      'agent_1',
      'member:agent_1:0',
      'member:agent_1:1',
      'member:agent_1:2',
    ]);
    expect(cards[0].outPorts.map((port) => port.name)).toEqual(['main']);
    expect(cards[1]).toEqual(
      expect.objectContaining({
        name: 'Researcher',
        state: 'succeeded',
        durationMs: 3200,
        member: { asked: 2 },
        position: { x: 220 * MAP_X_SCALE, y: -60 },
      }),
    );
    expect(cards[2].state).toBe('idle');
  });

  it('labels each line with how often the lead asked, in three states', () => {
    const links = runMapLinks(crewInput(graph));
    expect(links.map((link) => [link.id, link.target, link.port, link.state])).toEqual([
      ['delegate:agent_1:0', 'member:agent_1:0', 'asked 2×', 'done'],
      ['delegate:agent_1:1', 'member:agent_1:1', undefined, 'idle'],
      ['delegate:agent_1:2', 'member:agent_1:2', 'asked 1×', 'hot'],
    ]);
    expect(links.every((link) => link.sourcePort === 'main' && link.count === undefined)).toBe(true);
  });
});

describe('cardStateWord', () => {
  it('uses the run’s own words, so the map and the badge cannot drift', () => {
    expect(cardStateWord('succeeded', true)).toBe('Done');
    expect(cardStateWord('failed', true)).toBe('Failed');
    expect(cardStateWord('waiting', false)).toBe('Waiting for you');
    expect(cardStateWord('skipped', true)).toBe('Skipped');
  });

  it('reads an absence differently depending on whether the run is over', () => {
    // The same card: a promise while the run is going, a fact once it is not.
    expect(cardStateWord('idle', false)).toBe('Queued');
    expect(cardStateWord('idle', true)).toBe('Didn’t run');
    expect(cardStateWord('queued', false)).toBe('Queued');
  });
});

describe('loopPasses', () => {
  it('counts a loop’s passes from the tree that decided what a pass is', () => {
    const root = {
      children: [
        { kind: 'step', path: 'start' },
        { kind: 'loop', path: 'batch', children: [{}, {}, {}] },
      ],
    };
    expect(loopPasses(root)).toEqual(new Map([['batch', 3]]));
  });

  it('is empty for a run with no loop, and for no run at all', () => {
    expect(loopPasses({ children: [{ kind: 'step', path: 'start' }] }).size).toBe(0);
    expect(loopPasses(null).size).toBe(0);
  });
});
