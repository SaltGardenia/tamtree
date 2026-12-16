import { describe, expect, it } from 'vitest';

import { diffDefinitions, isEmptyDiff } from './diff';
import { DEFAULT_NODE_SETTINGS, type Connection, type FlowDefinition, type NodeInstance } from '../types';

function node(id: string, overrides: Partial<NodeInstance> = {}): NodeInstance {
  return {
    id,
    type: 'tamtree.noop',
    type_version: 1,
    params: {},
    position: [0, 0],
    settings: DEFAULT_NODE_SETTINGS,
    credentials: {},
    ...overrides,
  };
}

function def(nodes: NodeInstance[], connections: Connection[] = []): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes,
    connections,
    nodes_in_order: nodes.map((n) => n.id),
  };
}

const conn = (from: string, to: string): Connection => ({
  from_node: from,
  from_port: 'main',
  to_node: to,
  to_port: 'main',
});

describe('diffDefinitions', () => {
  it('reports no change for identical definitions', () => {
    const a = def([node('a', { params: { name: 'Start', x: 1 } })], []);
    const b = def([node('a', { params: { name: 'Start', x: 1 } })], []);
    const diff = diffDefinitions(a, b);
    expect(isEmptyDiff(diff)).toBe(true);
  });

  it('ignores param key ordering', () => {
    const a = def([node('a', { params: { one: 1, two: 2 } })]);
    const b = def([node('a', { params: { two: 2, one: 1 } })]);
    expect(isEmptyDiff(diffDefinitions(a, b))).toBe(true);
  });

  it('detects an added node with its label', () => {
    const a = def([node('a', { params: { name: 'Start' } })]);
    const b = def([
      node('a', { params: { name: 'Start' } }),
      node('b', { type: 'tamtree.send_email', params: { name: 'Send email' } }),
    ]);
    const diff = diffDefinitions(a, b);
    expect(diff.nodesAdded).toEqual([
      { id: 'b', label: 'Send email', type: 'tamtree.send_email' },
    ]);
    expect(diff.nodesRemoved).toHaveLength(0);
  });

  it('detects a removed node', () => {
    const a = def([node('a'), node('b', { params: { name: 'Classify' } })]);
    const b = def([node('a')]);
    const diff = diffDefinitions(a, b);
    expect(diff.nodesRemoved).toEqual([{ id: 'b', label: 'Classify', type: 'tamtree.noop' }]);
  });

  it('lists the param keys that changed, sorted', () => {
    const a = def([node('a', { params: { model_tier: 'fast', instructions: 'be terse' } })]);
    const b = def([node('a', { params: { model_tier: 'smart', instructions: 'be kind' } })]);
    const diff = diffDefinitions(a, b);
    expect(diff.nodesChanged).toHaveLength(1);
    expect(diff.nodesChanged[0].changedParams).toEqual(['instructions', 'model_tier']);
    expect(diff.nodesChanged[0].typeChanged).toBeNull();
    expect(diff.nodesChanged[0].nameChanged).toBeNull();
  });

  it('surfaces a name change separately from other params', () => {
    const a = def([node('a', { params: { name: 'Classify', temp: 0.2 } })]);
    const b = def([node('a', { params: { name: 'Triage', temp: 0.2 } })]);
    const diff = diffDefinitions(a, b);
    expect(diff.nodesChanged[0].nameChanged).toEqual({ from: 'Classify', to: 'Triage' });
    expect(diff.nodesChanged[0].changedParams).toEqual([]);
  });

  it('surfaces a type change', () => {
    const a = def([node('a', { type: 'tamtree.http_request' })]);
    const b = def([node('a', { type: 'tamtree.webhook' })]);
    const diff = diffDefinitions(a, b);
    expect(diff.nodesChanged[0].typeChanged).toEqual({
      from: 'tamtree.http_request',
      to: 'tamtree.webhook',
    });
  });

  it('surfaces a note change as a real, saveable diff', () => {
    const a = def([node('a', { note: null })]);
    const b = def([node('a', { note: 'ask finance before changing the threshold' })]);
    const diff = diffDefinitions(a, b);
    expect(isEmptyDiff(diff)).toBe(false);
    expect(diff.nodesChanged[0].noteChanged).toBe(true);
    expect(diff.nodesChanged[0].typeChanged).toBeNull();
    expect(diff.nodesChanged[0].nameChanged).toBeNull();
    expect(diff.nodesChanged[0].changedParams).toEqual([]);
  });

  it('treats undefined and null notes as equal (no diff)', () => {
    const a = def([node('a')]);
    const b = def([node('a', { note: null })]);
    expect(isEmptyDiff(diffDefinitions(a, b))).toBe(true);
  });

  it('detects added and removed connections with endpoint labels', () => {
    const a = def(
      [node('a', { params: { name: 'A' } }), node('b', { params: { name: 'B' } })],
      [conn('a', 'b')],
    );
    const b = def(
      [
        node('a', { params: { name: 'A' } }),
        node('b', { params: { name: 'B' } }),
        node('c', { params: { name: 'C' } }),
      ],
      [conn('a', 'c')],
    );
    const diff = diffDefinitions(a, b);
    // Added the endpoint ids alongside the labels: the dialog renders the
    // labels, a change row has to be able to point at the tiles.
    expect(diff.connectionsAdded).toEqual([
      { fromLabel: 'A', toLabel: 'C', fromPort: 'main', toPort: 'main', fromNode: 'a', toNode: 'c' },
    ]);
    expect(diff.connectionsRemoved).toEqual([
      { fromLabel: 'A', toLabel: 'B', fromPort: 'main', toPort: 'main', fromNode: 'a', toNode: 'b' },
    ]);
  });

  it('is deterministic — sorts nodes and connections regardless of input order', () => {
    const a = def([node('a')]);
    const b = def([node('c'), node('b'), node('a')]);
    const diff = diffDefinitions(a, b);
    expect(diff.nodesAdded.map((n) => n.id)).toEqual(['b', 'c']);
  });
});

/* Publish pins agent versions into a version; a draft never has
   them, so a pin is a change only between two versions that both carry one. */
describe('agent version pins', () => {
  const lead = (params: Record<string, unknown>) =>
    def([node('lead', { type: 'tamtree.agent', params })]);

  it('does not count the live version’s pins against the draft', () => {
    const live = lead({
      agent_id: 'a',
      agent_version_id: 'v1',
      members: [{ name: 'R', agent_id: 'b', agent_version_id: 'v9' }],
    });
    const draft = lead({ agent_id: 'a', members: [{ name: 'R', agent_id: 'b' }] });
    expect(isEmptyDiff(diffDefinitions(live, draft))).toBe(true);
  });

  it('reports a pin that moved between two versions', () => {
    const before = lead({ agent_id: 'a', agent_version_id: 'v1' });
    const after = lead({ agent_id: 'a', agent_version_id: 'v2' });
    expect(diffDefinitions(before, after).nodesChanged[0]?.changedParams).toEqual([
      'agent_version_id',
    ]);
  });

  it('reports a member’s moved pin, apart from a real members edit', () => {
    const before = lead({ members: [{ name: 'R', agent_id: 'b', agent_version_id: 'v1' }] });
    const after = lead({ members: [{ name: 'R', agent_id: 'b', agent_version_id: 'v2' }] });
    expect(diffDefinitions(before, after).nodesChanged[0]?.changedParams).toEqual([
      'agent_version_id',
    ]);
    const renamed = lead({ members: [{ name: 'S', agent_id: 'b', agent_version_id: 'v1' }] });
    expect(diffDefinitions(before, renamed).nodesChanged[0]?.changedParams).toEqual(['members']);
  });
});
