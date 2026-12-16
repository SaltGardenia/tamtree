import type { Edge } from '@xyflow/react';
import { describe, expect, it, vi } from 'vitest';

import {
  computeNodesInOrder,
  crewMemberGraph,
  edgeId,
  flowToGraph,
  graphToConnections,
  graphToFlow,
  MEMBER_GHOST_NODE_TYPE,
  MEMBER_NODE_INITIAL_HEIGHT,
  MEMBER_NODE_INITIAL_WIDTH,
  MEMBER_NODE_TYPE,
  newNodeInstance,
  type CanvasNode,
  type MemberCanvasNode,
} from './convert';
import { DELEGATE_EDGE_LABEL, memberNodeId } from './members/members-projection';
import type { FlowDefinition, NodeManifest, PortSpec } from './types';
import { DEFAULT_NODE_SETTINGS } from './types';

function port(name: string, type: PortSpec['type']): PortSpec {
  return { name, type, required: false, max_connections: null };
}

function manifest(overrides: Partial<NodeManifest> & { name: string }): NodeManifest {
  return {
    display_name: overrides.name,
    description: '',
    category: 'Core',
    kind: 'action',
    inputs: [port('main', 'main')],
    outputs: [port('main', 'main')],
    params: [],
    ...overrides,
  };
}

const MANIFESTS = new Map<string, NodeManifest>(
  [
    manifest({ name: 'tamtree.manual_trigger', kind: 'trigger', inputs: [] }),
    manifest({ name: 'tamtree.noop' }),
    manifest({
      name: 'tamtree.agent',
      kind: 'ai_root',
      inputs: [port('main', 'main'), port('model', 'ai_model')],
    }),
    manifest({ name: 'tamtree.model', kind: 'ai_sub', inputs: [], outputs: [port('model', 'ai_model')] }),
  ].map((entry) => [entry.name, entry]),
);

function node(id: string, type: string, position: [number, number] = [0, 0]) {
  return {
    id,
    type,
    type_version: 1,
    params: {},
    position,
    settings: { ...DEFAULT_NODE_SETTINGS },
    credentials: {},
  };
}

function definition(overrides: Partial<FlowDefinition>): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes: [],
    connections: [],
    nodes_in_order: [],
    ...overrides,
  };
}

function dataEdge(from: string, to: string): Edge {
  return {
    id: `${from}.main->${to}.main`,
    source: from,
    sourceHandle: 'out-main',
    target: to,
    targetHandle: 'in-main',
  };
}

describe('flowToGraph / graphToFlow round-trip', () => {
  it('serializes back to the same definition', () => {
    const original = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger', [80, 160]), node('step_1', 'tamtree.noop', [320, 160])],
      connections: [
        { from_node: 'trigger_1', from_port: 'main', to_node: 'step_1', to_port: 'main' },
      ],
      nodes_in_order: ['trigger_1', 'step_1'],
    });

    const { nodes, edges } = flowToGraph(original, MANIFESTS);
    expect(graphToFlow(nodes, edges, original)).toEqual(original);
  });

  it('carries declared variables forward, so a node drag does not delete them', () => {
    // `graphToFlow` rebuilds the definition from the graph, so anything the
    // canvas does not own has to be named explicitly or it is gone on the next
    // edit — and the variables live in the settings dialog, not on the canvas.
    const original = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger')],
      connections: [],
      nodes_in_order: ['trigger_1'],
      variables: [{ name: 'draft_ready', type: 'string', default: 'NO' }],
    });
    const { nodes, edges } = flowToGraph(original, MANIFESTS);
    expect(graphToFlow(nodes, edges, original).variables).toEqual([
      { name: 'draft_ready', type: 'string', default: 'NO' },
    ]);
  });

  it('keeps moved node positions', () => {
    const original = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger')],
      nodes_in_order: ['trigger_1'],
    });
    const { nodes, edges } = flowToGraph(original, MANIFESTS);
    nodes[0] = { ...nodes[0], position: { x: 240, y: 96 } };
    expect(graphToFlow(nodes, edges, original).nodes[0].position).toEqual([240, 96]);
  });

  it('round-trips handle ids through connections', () => {
    const connection = { from_node: 'a', from_port: 'true', to_node: 'b', to_port: 'main' };
    const flow = definition({
      nodes: [node('a', 'tamtree.noop'), node('b', 'tamtree.noop')],
      connections: [connection],
      nodes_in_order: ['a', 'b'],
    });
    const { edges } = flowToGraph(flow, MANIFESTS);
    expect(edges[0].id).toBe(edgeId(connection));
    expect(graphToConnections(edges)).toEqual([connection]);
  });
});

describe('pinned data through graphToFlow', () => {
  const base = definition({
    nodes: [node('trigger_1', 'tamtree.manual_trigger'), node('step_1', 'tamtree.noop')],
    connections: [
      { from_node: 'trigger_1', from_port: 'main', to_node: 'step_1', to_port: 'main' },
    ],
    nodes_in_order: ['trigger_1', 'step_1'],
    pinned_data: { trigger_1: [{ json: { seed: 1 } }] },
  });

  it('round-trips pins and marks pinned nodes on the canvas', () => {
    const { nodes, edges } = flowToGraph(base, MANIFESTS);
    expect(nodes.find((n) => n.id === 'trigger_1')?.data.pinned).toBe(true);
    expect(nodes.find((n) => n.id === 'step_1')?.data.pinned).toBe(false);
    expect(graphToFlow(nodes, edges, base)).toEqual(base);
  });

  it('prefers explicit pin state and drops pins for deleted nodes', () => {
    const { nodes, edges } = flowToGraph(base, MANIFESTS);
    const updated = graphToFlow(nodes, edges, base, {
      trigger_1: [{ json: { seed: 2 } }],
      ghost: [{ json: {} }],
    });
    expect(updated.pinned_data).toEqual({ trigger_1: [{ json: { seed: 2 } }] });
  });

  it('omits pinned_data entirely when nothing is pinned', () => {
    const { nodes, edges } = flowToGraph(base, MANIFESTS);
    expect(graphToFlow(nodes, edges, base, {})).not.toHaveProperty('pinned_data');
  });
});

describe('settings through graphToFlow', () => {
  const base = definition({
    nodes: [node('trigger_1', 'tamtree.manual_trigger')],
    nodes_in_order: ['trigger_1'],
    settings: { error_flow_id: 'flow-err' },
  });

  it('carries flow-level settings from the previous definition', () => {
    const { nodes, edges } = flowToGraph(base, MANIFESTS);
    expect(graphToFlow(nodes, edges, base).settings).toEqual({ error_flow_id: 'flow-err' });
  });

  it('omits settings when the previous definition has none', () => {
    const bare = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger')],
      nodes_in_order: ['trigger_1'],
    });
    const { nodes, edges } = flowToGraph(bare, MANIFESTS);
    expect(graphToFlow(nodes, edges, bare)).not.toHaveProperty('settings');
  });
});

describe('computeNodesInOrder', () => {
  const canvasNodes = (ids: string[], type = 'tamtree.noop'): CanvasNode[] =>
    ids.map((id) => ({
      id,
      type: 'tamtree',
      position: { x: 0, y: 0 },
      data: { instance: node(id, type), manifest: MANIFESTS.get(type), runStatus: 'idle' },
    }));

  it('orders a chain topologically regardless of id order', () => {
    const nodes = canvasNodes(['a', 'm', 'z']);
    const edges = [dataEdge('z', 'm'), dataEdge('m', 'a')];
    expect(computeNodesInOrder(nodes, edges)).toEqual(['z', 'm', 'a']);
  });

  it('breaks ties by the previous stored order, then id', () => {
    const nodes = canvasNodes(['a', 'b', 'c']);
    expect(computeNodesInOrder(nodes, [], ['b', 'a'])).toEqual(['b', 'a', 'c']);
    expect(computeNodesInOrder(nodes, [])).toEqual(['a', 'b', 'c']);
  });

  /* Phase-1 decision 4: the Composer's ordering tie-break follows *this*
     function rather than the engine's, so a definition it composed re-serializes
     identically the moment the canvas saves it. `packages/ai` pins the same
     diamond from the Python side (`test_nodes_in_order_is_topological_on_a_diamond`);
     this is the other half of that claim — the two must not drift apart. */
  it('agrees with the Composer on the diamond fixture, and is stable on re-save', () => {
    const nodes = canvasNodes(['http_1', 'code_1', 'code_2', 'code_3']);
    const edges = [
      dataEdge('http_1', 'code_1'),
      dataEdge('http_1', 'code_2'),
      dataEdge('code_1', 'code_3'),
      dataEdge('code_2', 'code_3'),
    ];
    const composed = ['http_1', 'code_1', 'code_2', 'code_3'];

    expect(computeNodesInOrder(nodes, edges)).toEqual(composed);
    // Saving what the Composer handed back rewrites nothing.
    expect(computeNodesInOrder(nodes, edges, composed)).toEqual(composed);
  });

  it('throws on a cycle through data ports', () => {
    const nodes = canvasNodes(['a', 'b']);
    const edges = [dataEdge('a', 'b'), dataEdge('b', 'a')];
    expect(() => computeNodesInOrder(nodes, edges)).toThrow(/cycle/);
  });

  it('ignores ai cluster edges when ordering', () => {
    const agent: CanvasNode = {
      id: 'agent_1',
      type: 'tamtree',
      position: { x: 0, y: 0 },
      data: {
        instance: node('agent_1', 'tamtree.agent'),
        manifest: MANIFESTS.get('tamtree.agent'),
        runStatus: 'idle',
      },
    };
    const model: CanvasNode = {
      id: 'model_1',
      type: 'tamtree',
      position: { x: 0, y: 0 },
      data: {
        instance: node('model_1', 'tamtree.model'),
        manifest: MANIFESTS.get('tamtree.model'),
        runStatus: 'idle',
      },
    };
    const [trigger] = canvasNodes(['trigger_1'], 'tamtree.manual_trigger');
    const aiEdge: Edge = {
      id: 'model_1.model->agent_1.model',
      source: 'model_1',
      sourceHandle: 'out-model',
      target: 'agent_1',
      targetHandle: 'in-model',
    };
    const edges = [dataEdge('trigger_1', 'agent_1'), aiEdge];

    const order = computeNodesInOrder([trigger, agent, model], edges);
    expect(order).toHaveLength(3);
    expect(order.indexOf('trigger_1')).toBeLessThan(order.indexOf('agent_1'));
    // The ai edge adds no data dependency: model_1 sorts by id, not last.
    expect(order[0]).toBe('model_1');
  });
});

describe('crewMemberGraph (projection)', () => {
  const agentCanvas = (members: unknown, position: [number, number] = [100, 200]): CanvasNode => ({
    id: 'agent_1',
    type: 'tamtree',
    position: { x: position[0], y: position[1] },
    data: {
      instance: { ...node('agent_1', 'tamtree.agent', position), params: { members } },
      manifest: MANIFESTS.get('tamtree.agent'),
      runStatus: 'idle',
    },
  });

  /** Put a dashed ghost in the same array for a member-less crew, so the
   *  node union no longer implies `data.member`. Narrow on the type, which is
   *  the thing that is actually true. */
  const members = (graph: ReturnType<typeof crewMemberGraph>) =>
    graph.nodes.filter((node): node is MemberCanvasNode => node.type === MEMBER_NODE_TYPE);

  it('projects a crew lead with 2 members into 2 member nodes + 2 delegate edges', () => {
    const graph = crewMemberGraph('crew', [agentCanvas([{ name: 'A' }, { name: 'B' }])]);
    expect(graph.nodes).toHaveLength(2);
    expect(graph.edges).toHaveLength(2);
    expect(graph.nodes.map((n) => n.id)).toEqual([
      memberNodeId('agent_1', 0),
      memberNodeId('agent_1', 1),
    ]);
    expect(graph.nodes.every((n) => n.type === MEMBER_NODE_TYPE)).toBe(true);
    expect(members(graph)[0].data.member.name).toBe('A');
    for (const edge of graph.edges) {
      expect(edge.source).toBe('agent_1');
      // `DataEdge`'s own label chip, not a hand-rolled `label` — a crew
      // edge and a pipeline data edge are the same drawing.
      expect(edge.type).toBe('data');
      expect((edge.data as { portLabel?: string }).portLabel).toBe(DELEGATE_EDGE_LABEL);
      expect(edge.label).toBeUndefined();
      expect(edge.deletable).toBe(false);
      // The projection is derived; there is no connection here to re-aim.
      expect(edge.reconnectable).toBe(false);
    }
    expect(graph.edges.map((e) => e.target)).toEqual(graph.nodes.map((n) => n.id));
  });

  it('A pipeline flow produces zero synthetic nodes', () => {
    const step: CanvasNode = {
      id: 'step_1',
      type: 'tamtree',
      position: { x: 0, y: 0 },
      data: { instance: node('step_1', 'tamtree.noop'), manifest: MANIFESTS.get('tamtree.noop'), runStatus: 'idle' },
    };
    expect(crewMemberGraph('pipeline', [step, agentCanvas([{ name: 'A' }])])).toEqual({
      nodes: [],
      edges: [],
    });
  });

  it('is empty for a crew with no lead agent yet', () => {
    const step: CanvasNode = {
      id: 'step_1',
      type: 'tamtree',
      position: { x: 0, y: 0 },
      data: { instance: node('step_1', 'tamtree.noop'), manifest: MANIFESTS.get('tamtree.noop'), runStatus: 'idle' },
    };
    expect(crewMemberGraph('crew', [step]).nodes).toEqual([]);
  });

  /* A lead with nobody beside it is a canvas with one tile on it and no
     sign it is supposed to have people. */
  it('stands a dashed ghost at the first member’s slot while a crew has none', () => {
    const graph = crewMemberGraph('crew', [agentCanvas([])]);
    expect(graph.nodes).toHaveLength(1);
    expect(graph.nodes[0].type).toBe(MEMBER_GHOST_NODE_TYPE);
    expect(graph.nodes[0].selectable).toBe(false);
    // Exactly where the first member will appear — that is the whole point of
    // it standing there.
    const withOne = crewMemberGraph('crew', [agentCanvas([{ name: 'A' }])]);
    expect(graph.nodes[0].position).toEqual(withOne.nodes[0].position);
  });

  it('drops the ghost the moment there is a member', () => {
    const graph = crewMemberGraph('crew', [agentCanvas([{ name: 'A' }])]);
    expect(graph.nodes.some((node) => node.type === MEMBER_GHOST_NODE_TYPE)).toBe(false);
  });

  it('draws the ghost’s edge dashed and unlabelled — nothing delegates here yet', () => {
    const [edge] = crewMemberGraph('crew', [agentCanvas([])]).edges;
    expect(edge.type).toBe('data');
    expect(edge.data).toBeUndefined();
    expect(edge.style).toMatchObject({ strokeDasharray: '4 4' });
  });

  it('seeds first-paint dimensions so the node is not hidden before measurement', () => {
    // React Flow v12 hides a node until it has dimensions, and it can't retain
    // measured dims for our re-projected (fresh-reference) synthetic nodes — so
    // without these seeds the member nodes stay visibility:hidden forever.
    const graph = crewMemberGraph('crew', [agentCanvas([{ name: 'A' }])]);
    expect(graph.nodes[0].initialWidth).toBe(MEMBER_NODE_INITIAL_WIDTH);
    expect(graph.nodes[0].initialHeight).toBe(MEMBER_NODE_INITIAL_HEIGHT);
  });

  /* A member drags like anything else on the canvas. Its position is not
     in the document — `crew-layout.ts` says why it cannot be — so the projection
     takes it from the editor's own layout store. */
  it('places a dragged member at its stored offset from the lead, and draws the rest at their slots', () => {
    const canvas = [agentCanvas([{ name: 'A' }, { name: 'B' }])];
    const lead = canvas[0].data.instance.position;
    const plain = members(crewMemberGraph('crew', canvas));
    const placed = members(
      crewMemberGraph('crew', canvas, { [memberNodeId('agent_1', 1)]: { dx: 400, dy: 260 } }),
    );
    expect(placed[0].position).toEqual(plain[0].position); // untouched: still its slot
    expect(placed[1].position).toEqual({ x: lead[0] + 400, y: lead[1] + 260 });
  });

  it('makes members draggable, and the ghost not', () => {
    expect(members(crewMemberGraph('crew', [agentCanvas([{ name: 'A' }])]))[0].draggable).toBe(
      true,
    );
    // Nothing is there to move — the ghost is an absence standing in a slot.
    expect(crewMemberGraph('crew', [agentCanvas([])]).nodes[0].draggable).toBe(false);
  });

  it('carries the opaque member object by reference for the inspector', () => {
    const member = { name: 'ref', instructions: 'be nice', extra: 1 };
    const graph = crewMemberGraph('crew', [agentCanvas([member])]);
    expect(members(graph)[0].data.member.member).toBe(member);
    expect(members(graph)[0].data.member.agentNodeId).toBe('agent_1');
  });
});

describe('graphToFlow guard: synthetic nodes never serialize', () => {
  it('strips merged member nodes and delegate edges from the definition', () => {
    const base = definition({
      flow_type: 'crew',
      nodes: [node('agent_1', 'tamtree.agent')],
      nodes_in_order: ['agent_1'],
    });
    const { nodes, edges } = flowToGraph(base, MANIFESTS);
    // Simulate a caller that (wrongly) let the display merge leak into the
    // serializer: member nodes/edges are present in the arrays.
    const member = crewMemberGraph('crew', [
      { ...nodes[0], data: { ...nodes[0].data, instance: { ...nodes[0].data.instance, params: { members: [{ name: 'A' }] } } } },
    ]);
    const polluted = [...nodes, ...(member.nodes as unknown as CanvasNode[])];
    const pollutedEdges = [...edges, ...member.edges];

    const out = graphToFlow(polluted, pollutedEdges, base);
    expect(out.nodes.map((n) => n.id)).toEqual(['agent_1']);
    expect(out.connections).toEqual([]);
    expect(out.nodes_in_order).toEqual(['agent_1']);
  });
});

describe('graphToFlow dangling-connection sanitize', () => {
  it('drops a connection whose target is not a node on the canvas', () => {
    const base = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger'), node('set_4', 'tamtree.noop')],
      nodes_in_order: ['trigger_1', 'set_4'],
    });
    const { nodes } = flowToGraph(base, MANIFESTS);
    // `set_3` was minted by one pass of a double-invoked updater and then
    // discarded when the second pass's node replaced it — the edge that
    // still points at it is exactly what reached the server as "connection
    // references unknown node 'set_3'".
    const edges: Edge[] = [dataEdge('trigger_1', 'set_3')];

    const out = graphToFlow(nodes, edges, base);
    expect(out.connections).toEqual([]);
    expect(out.nodes_in_order).toEqual(['trigger_1', 'set_4']);
  });

  it('reports what it dropped instead of dropping silently', () => {
    const base = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger')],
      nodes_in_order: ['trigger_1'],
    });
    const { nodes } = flowToGraph(base, MANIFESTS);
    const edges: Edge[] = [dataEdge('trigger_1', 'set_3')];
    const onDroppedConnections = vi.fn();

    graphToFlow(nodes, edges, base, undefined, onDroppedConnections);

    expect(onDroppedConnections).toHaveBeenCalledWith([
      { from_node: 'trigger_1', from_port: 'main', to_node: 'set_3', to_port: 'main' },
    ]);
  });

  it('leaves a fully-wired graph untouched', () => {
    const base = definition({
      nodes: [node('trigger_1', 'tamtree.manual_trigger'), node('step_1', 'tamtree.noop')],
      connections: [
        { from_node: 'trigger_1', from_port: 'main', to_node: 'step_1', to_port: 'main' },
      ],
      nodes_in_order: ['trigger_1', 'step_1'],
    });
    const { nodes, edges } = flowToGraph(base, MANIFESTS);
    const onDroppedConnections = vi.fn();

    expect(graphToFlow(nodes, edges, base, undefined, onDroppedConnections)).toEqual(base);
    expect(onDroppedConnections).not.toHaveBeenCalled();
  });
});

describe('newNodeInstance', () => {
  it('seeds declared param defaults and skips the rest', () => {
    const withParams = manifest({
      name: 'tamtree.set',
      params: [
        { name: 'mode', label: 'Mode', type: 'options', default: 'merge' },
        { name: 'fields', label: 'Fields', type: 'json' },
      ],
    });
    const instance = newNodeInstance(withParams, { x: 10, y: 20 }, new Set());
    expect(instance.params).toEqual({ mode: 'merge' });
    expect(instance.position).toEqual([10, 20]);
    expect(instance.settings).toEqual(DEFAULT_NODE_SETTINGS);
  });

  it('pins the manifest version it was authored against', () => {
    // A declarative node is edited as data, so a flow that did not record which
    // version it drew its params from could not say what changed on a bump.
    const versioned = manifest({ name: 'custom.acme-tickets', version: 4 });
    expect(newNodeInstance(versioned, { x: 0, y: 0 }, new Set()).type_version).toBe(4);
  });

  it('falls back to version 1 for a manifest that declares none', () => {
    const noop = MANIFESTS.get('tamtree.noop');
    if (!noop) throw new Error('missing manifest');
    expect(newNodeInstance(noop, { x: 0, y: 0 }, new Set()).type_version).toBe(1);
  });

  it('never reuses an existing id', () => {
    const noop = MANIFESTS.get('tamtree.noop');
    if (!noop) throw new Error('missing manifest');
    const first = newNodeInstance(noop, { x: 0, y: 0 }, new Set());
    const second = newNodeInstance(noop, { x: 0, y: 0 }, new Set([first.id]));
    expect(second.id).not.toBe(first.id);
  });

  it('is idempotent: identical inputs return the identical id', () => {
    // The property that matters under React StrictMode's double-invoked
    // updaters — two calls with the same existingIds must not drift apart,
    // or an edge minted against the first call's id orphans itself when the
    // second call's node is the one that survives.
    const noop = MANIFESTS.get('tamtree.noop');
    if (!noop) throw new Error('missing manifest');
    const existing = new Set(['noop_1']);
    const first = newNodeInstance(noop, { x: 0, y: 0 }, existing);
    const second = newNodeInstance(noop, { x: 0, y: 0 }, existing);
    expect(second.id).toBe(first.id);
  });

  it('starts a webhook on an unguessable path', () => {
    const webhook = manifest({ name: 'tamtree.webhook_trigger' });
    const first = newNodeInstance(webhook, { x: 0, y: 0 }, new Set());
    const second = newNodeInstance(webhook, { x: 0, y: 0 }, new Set());
    expect(first.params.path).toMatch(/^hook-[a-z0-9]{16}$/);
    expect(second.params.path).not.toBe(first.params.path);
  });
});
