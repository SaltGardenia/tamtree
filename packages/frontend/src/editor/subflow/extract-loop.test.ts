import type { Edge } from '@xyflow/react';
import { describe, expect, it } from 'vitest';

import type { CanvasNode } from '../convert';
import {
  extractionEligibility,
  loopBodyDefinition,
  loopStepInstance,
  nodeReferences,
  replaceChainWithLoop,
  LOOP_TYPE,
  RETURN_TYPE,
  SUBWORKFLOW_TRIGGER_TYPE,
} from './extract-loop';
import { DEFAULT_NODE_SETTINGS, type NodeManifest } from '../types';

/* ------------------------------------------------------------------ fixtures */

function manifest(overrides: Partial<NodeManifest> & { name: string }): NodeManifest {
  return {
    display_name: overrides.name,
    description: '',
    category: 'Flow',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [],
    ...overrides,
  };
}

const MANIFESTS = new Map<string, NodeManifest>(
  (
    [
      manifest({
        name: 'tamtree.manual_trigger',
        display_name: 'Manual Trigger',
        kind: 'trigger',
        inputs: [],
      }),
      manifest({ name: 'tamtree.http_request', display_name: 'HTTP Request' }),
      manifest({ name: 'tamtree.set', display_name: 'Set Fields' }),
      manifest({ name: 'tamtree.save_asset', display_name: 'Save Asset' }),
      manifest({ name: 'tamtree.split_out', display_name: 'Split Out' }),
      manifest({ name: 'tamtree.return', display_name: 'Return' }),
      manifest({
        name: 'tamtree.if',
        display_name: 'If',
        outputs: [
          { name: 'true', type: 'main', required: false },
          { name: 'false', type: 'main', required: false },
        ],
      }),
      manifest({
        name: 'tamtree.merge',
        display_name: 'Merge',
        inputs: [
          { name: 'main', type: 'main', required: false },
          { name: 'secondary', type: 'main', required: false },
        ],
      }),
      manifest({
        name: 'tamtree.agent',
        display_name: 'Agent',
        kind: 'ai_root',
        inputs: [
          { name: 'main', type: 'main', required: false },
          { name: 'model', type: 'ai_model', required: true },
        ],
      }),
      manifest({ name: 'tamtree.subworkflow', display_name: 'Run Sub-workflow' }),
      manifest({
        name: LOOP_TYPE,
        display_name: 'Loop',
        outputs: [
          { name: 'main', type: 'main', required: false },
          { name: 'failed', type: 'main', required: false },
        ],
        params: [
          { name: 'flow_id', label: 'Loop body', type: 'loop_body_reference' },
          { name: 'mode', label: 'Repeat', type: 'options', default: 'for_each' },
          { name: 'batch_size', label: 'Items per pass', type: 'number', default: 1 },
          { name: 'max_iterations', label: 'Maximum passes', type: 'number', default: 25 },
          { name: 'on_item_error', label: 'When a pass fails', type: 'options', default: 'stop' },
        ],
      }),
      manifest({
        name: SUBWORKFLOW_TRIGGER_TYPE,
        display_name: 'Sub-workflow Trigger',
        kind: 'trigger',
        inputs: [],
        params: [{ name: 'input_schema', label: 'Expected input', type: 'json' }],
      }),
    ] as NodeManifest[]
  ).map((entry) => [entry.name, entry]),
);

function node(
  id: string,
  type: string,
  params: Record<string, unknown> = {},
  position = { x: 0, y: 0 },
): CanvasNode {
  return {
    id,
    type: 'tamtree',
    position,
    data: {
      instance: {
        id,
        type,
        type_version: 1,
        params,
        position: [position.x, position.y],
        settings: { ...DEFAULT_NODE_SETTINGS },
        credentials: {},
      },
      manifest: MANIFESTS.get(type),
      runStatus: 'idle',
    },
  };
}

function edge(from: string, to: string, fromPort = 'main', toPort = 'main'): Edge {
  return {
    id: `${from}.${fromPort}->${to}.${toPort}`,
    source: from,
    sourceHandle: `out-${fromPort}`,
    target: to,
    targetHandle: `in-${toPort}`,
  };
}

/** The showcase shape: trigger → split → generate → fetch → save → media.
 *  Extracting generate…save is exactly flow 1 → flow 2 in
 *  `examples/packages/topic-to-video/`. */
function showcase() {
  const nodes = [
    node('start', 'tamtree.manual_trigger'),
    node('split_scenes', 'tamtree.split_out'),
    node('generate_image', 'tamtree.http_request', { url: "{{ $json['visual_prompt'] }}" }, {
      x: 400,
      y: 160,
    }),
    node('fetch_image', 'tamtree.http_request', {}, { x: 640, y: 160 }),
    node('save_image', 'tamtree.save_asset', {}, { x: 880, y: 160 }),
    node('make_video', 'tamtree.set'),
  ];
  const edges = [
    edge('start', 'split_scenes'),
    edge('split_scenes', 'generate_image'),
    edge('generate_image', 'fetch_image'),
    edge('fetch_image', 'save_image'),
    edge('save_image', 'make_video'),
  ];
  return { nodes, edges, chain: ['generate_image', 'fetch_image', 'save_image'] };
}

const reason = (result: ReturnType<typeof extractionEligibility>) =>
  result.ok ? '' : result.reason;

/* -------------------------------------------------------------- eligibility */

describe('extractionEligibility', () => {
  it('accepts a linear run of ordinary steps and returns it in execution order', () => {
    const { nodes, edges, chain } = showcase();
    // Selection order is whatever the user clicked — the chain comes back sorted
    // by the graph, because that is the order the body will run in.
    const result = extractionEligibility(nodes, edges, ['save_image', 'generate_image', 'fetch_image']);
    expect(result).toEqual({ ok: true, chain });
  });

  it('accepts a single step (one slow call per item is the commonest case)', () => {
    const { nodes, edges } = showcase();
    expect(extractionEligibility(nodes, edges, ['generate_image'])).toEqual({
      ok: true,
      chain: ['generate_image'],
    });
  });

  it('asks for a selection when there is none', () => {
    const { nodes, edges } = showcase();
    expect(reason(extractionEligibility(nodes, edges, []))).toBe(
      'Select the steps that should run once per item.',
    );
  });

  it('refuses a trigger — the body brings its own', () => {
    const { nodes, edges } = showcase();
    expect(reason(extractionEligibility(nodes, edges, ['start', 'split_scenes']))).toContain(
      'starts the flow',
    );
  });

  it('refuses a branch: it sends items down more than one path', () => {
    const nodes = [node('a', 'tamtree.set'), node('b', 'tamtree.if')];
    const edges = [edge('a', 'b')];
    expect(reason(extractionEligibility(nodes, edges, ['a', 'b']))).toContain(
      'sends items down more than one path',
    );
  });

  it('refuses a join: a loop body has one way in', () => {
    const nodes = [node('a', 'tamtree.set'), node('b', 'tamtree.merge')];
    const edges = [edge('a', 'b')];
    expect(reason(extractionEligibility(nodes, edges, ['a', 'b']))).toContain(
      'joins two paths together',
    );
  });

  it('refuses a step that already runs a flow of its own', () => {
    const nodes = [node('a', 'tamtree.set'), node('b', 'tamtree.subworkflow')];
    const edges = [edge('a', 'b')];
    expect(reason(extractionEligibility(nodes, edges, ['a', 'b']))).toContain(
      'already runs a flow of its own',
    );
  });

  it('refuses a step with cluster attachments (a model hangs off it)', () => {
    const nodes = [node('a', 'tamtree.agent')];
    expect(reason(extractionEligibility(nodes, [], ['a']))).toContain('has things attached to it');
  });

  it('refuses a non-contiguous selection', () => {
    const { nodes, edges } = showcase();
    expect(reason(extractionEligibility(nodes, edges, ['generate_image', 'save_image']))).toContain(
      "aren't connected in one line",
    );
  });

  it('refuses two separate pairs even though each pair is connected', () => {
    const nodes = [
      node('a', 'tamtree.set'),
      node('b', 'tamtree.set'),
      node('c', 'tamtree.set'),
      node('d', 'tamtree.set'),
    ];
    const edges = [edge('a', 'b'), edge('c', 'd')];
    expect(reason(extractionEligibility(nodes, edges, ['a', 'b', 'c', 'd']))).toContain(
      "aren't connected in one line",
    );
  });

  it('refuses a selected step that also feeds a step outside the selection', () => {
    const { nodes, edges, chain } = showcase();
    const forked = [...edges, edge('fetch_image', 'make_video')];
    expect(reason(extractionEligibility(nodes, forked, chain))).toContain(
      'also feeds a step outside the selection',
    );
  });

  it('refuses a mid-chain step fed from outside the selection', () => {
    const { nodes, edges, chain } = showcase();
    const merged = [...edges, edge('split_scenes', 'fetch_image')];
    expect(reason(extractionEligibility(nodes, merged, chain))).toContain(
      'is fed from outside the selection as well',
    );
  });

  it('refuses when a selected step reads a node that stays outside', () => {
    const { nodes, edges, chain } = showcase();
    const withRef = nodes.map((entry) =>
      entry.id === 'save_image'
        ? node('save_image', 'tamtree.save_asset', {
            name: "{{ $node('split_scenes').items[$item].json['title'] }}",
          })
        : entry,
    );
    const result = reason(extractionEligibility(withRef, edges, chain));
    expect(result).toContain('“Save Asset” reads “Split Out” (split_scenes)');
    expect(result).toContain('change it to read $json first');
  });

  it('refuses when a step outside reads one that is moving into the loop', () => {
    const { nodes, edges, chain } = showcase();
    const withRef = nodes.map((entry) =>
      entry.id === 'make_video'
        ? node('make_video', 'tamtree.set', {
            fields: { url: '{{ $node("save_image").json["url"] }}' },
          })
        : entry,
    );
    const result = reason(extractionEligibility(withRef, edges, chain));
    expect(result).toContain('“Set Fields” reads “Save Asset” (save_image)');
    expect(result).toContain('point it at $json first');
  });

  it('allows references between the selected steps — ids survive the move', () => {
    const { nodes, edges, chain } = showcase();
    const withRef = nodes.map((entry) =>
      entry.id === 'fetch_image'
        ? node('fetch_image', 'tamtree.http_request', {
            url: '{{ $node("generate_image").json["url"] }}',
          })
        : entry,
    );
    expect(extractionEligibility(withRef, edges, chain).ok).toBe(true);
  });

  it('finds references nested inside an object param, not just top-level strings', () => {
    expect(
      nodeReferences({ body: { prompt: "{{ $node('split_scenes').json['x'] }}" } }),
    ).toEqual([{ param: 'body', id: 'split_scenes' }]);
  });

  it('refuses a Loop inside a Loop, by the message about running a flow of its own', () => {
    // The port rules would catch it too (main + failed), but the reason an
    // author needs is "not supported yet", not "two outputs".
    const nodes = [node('a', 'tamtree.set'), node('b', LOOP_TYPE)];
    const edges = [edge('a', 'b')];
    expect(reason(extractionEligibility(nodes, edges, ['a', 'b']))).toContain(
      'already runs a flow of its own',
    );
  });
});

/* ------------------------------------------------------------------- rewrite */

describe('loopBodyDefinition', () => {
  it('builds a Sub-workflow Trigger + deep copies of the chain, ids preserved', () => {
    const { nodes, chain } = showcase();
    const body = loopBodyDefinition(nodes, chain, MANIFESTS)!;

    const ret = body.nodes[body.nodes.length - 1];
    expect(body.flow_type).toBe('pipeline');
    expect(body.nodes[0].type).toBe(SUBWORKFLOW_TRIGGER_TYPE);
    // Trigger, the chain with its ids intact, then a Return to close it.
    expect(ret.type).toBe(RETURN_TYPE);
    expect(body.nodes.slice(1, -1).map((entry) => entry.id)).toEqual(chain);
    expect(body.nodes_in_order).toEqual([body.nodes[0].id, ...chain, ret.id]);
    expect(body.connections).toEqual([
      { from_node: body.nodes[0].id, from_port: 'main', to_node: 'generate_image', to_port: 'main' },
      { from_node: 'generate_image', from_port: 'main', to_node: 'fetch_image', to_port: 'main' },
      { from_node: 'fetch_image', from_port: 'main', to_node: 'save_image', to_port: 'main' },
      { from_node: 'save_image', from_port: 'main', to_node: ret.id, to_port: 'main' },
    ]);
    // Params come across intact — that is the whole point of the move.
    expect(body.nodes[1].params).toEqual({ url: "{{ $json['visual_prompt'] }}" });
  });

  it('deep-copies params so editing the body never mutates the parent canvas', () => {
    const nodes = [node('a', 'tamtree.http_request', { body: { prompt: 'hi' } })];
    const body = loopBodyDefinition(nodes, ['a'], MANIFESTS)!;
    (body.nodes[1].params.body as Record<string, unknown>).prompt = 'changed';
    expect(nodes[0].data.instance.params).toEqual({ body: { prompt: 'hi' } });
  });

  it('lays the body out as a left-to-right row', () => {
    const { nodes, chain } = showcase();
    const body = loopBodyDefinition(nodes, chain, MANIFESTS)!;
    // Trigger, three copied steps, then the Return that closes the body.
    expect(body.nodes.map((entry) => entry.position)).toEqual([
      [40, 160],
      [280, 160],
      [520, 160],
      [760, 160],
      [1000, 160],
    ]);
  });

  it('returns null until the Sub-workflow Trigger manifest is loaded', () => {
    const { nodes, chain } = showcase();
    expect(loopBodyDefinition(nodes, chain, new Map())).toBeNull();
  });
});

describe('loopStepInstance', () => {
  it('configures for_each, one item per pass, and skip on a failed pass', () => {
    const loop = loopStepInstance(
      MANIFESTS.get(LOOP_TYPE)!,
      'flow-body-1',
      { x: 400, y: 160 },
      new Set(),
    );
    expect(loop.type).toBe(LOOP_TYPE);
    expect(loop.params).toMatchObject({
      flow_id: 'flow-body-1',
      mode: 'for_each',
      batch_size: 1,
      on_item_error: 'skip',
      // Manifest defaults for everything the action does not decide.
      max_iterations: 25,
    });
  });
});

describe('replaceChainWithLoop', () => {
  it('replaces the chain with one Loop step and rewires both crossings', () => {
    const { nodes, edges, chain } = showcase();
    const loop = loopStepInstance(MANIFESTS.get(LOOP_TYPE)!, 'flow-body-1', { x: 400, y: 160 }, new Set());
    const next = replaceChainWithLoop(nodes, edges, chain, loop, MANIFESTS.get(LOOP_TYPE)!);

    expect(next.nodes.map((entry) => entry.id)).toEqual([
      'start',
      'split_scenes',
      loop.id,
      'make_video',
    ]);
    expect(next.edges.map((entry) => [entry.source, entry.target])).toEqual([
      ['start', 'split_scenes'],
      ['split_scenes', loop.id],
      [loop.id, 'make_video'],
    ]);
    // The rewired edges land on the Loop's data ports, not a stale handle.
    const into = next.edges.find((entry) => entry.target === loop.id)!;
    const outOf = next.edges.find((entry) => entry.source === loop.id)!;
    expect(into.targetHandle).toBe('in-main');
    expect(outOf.sourceHandle).toBe('out-main');
    expect(into.id).toBe(`split_scenes.main->${loop.id}.main`);
  });

  it('selects the new Loop step and deselects everything else', () => {
    const { nodes, edges, chain } = showcase();
    const selected = nodes.map((entry) =>
      chain.includes(entry.id) ? { ...entry, selected: true } : entry,
    );
    const loop = loopStepInstance(MANIFESTS.get(LOOP_TYPE)!, 'flow-body-1', { x: 0, y: 0 }, new Set());
    const next = replaceChainWithLoop(selected, edges, chain, loop, MANIFESTS.get(LOOP_TYPE)!);
    expect(next.nodes.filter((entry) => entry.selected).map((entry) => entry.id)).toEqual([loop.id]);
  });

  it('handles a chain at the end of the flow (nothing downstream to rewire)', () => {
    const nodes = [node('t', 'tamtree.manual_trigger'), node('a', 'tamtree.set'), node('b', 'tamtree.set')];
    const edges = [edge('t', 'a'), edge('a', 'b')];
    const loop = loopStepInstance(MANIFESTS.get(LOOP_TYPE)!, 'body', { x: 0, y: 0 }, new Set());
    const next = replaceChainWithLoop(nodes, edges, ['a', 'b'], loop, MANIFESTS.get(LOOP_TYPE)!);
    expect(next.nodes.map((entry) => entry.id)).toEqual(['t', loop.id]);
    expect(next.edges.map((entry) => [entry.source, entry.target])).toEqual([['t', loop.id]]);
  });

  it('keeps a fan-in onto the chain head as separate edges into the Loop', () => {
    const nodes = [
      node('a', 'tamtree.set'),
      node('b', 'tamtree.set'),
      node('c', 'tamtree.set'),
    ];
    const edges = [edge('a', 'c'), edge('b', 'c')];
    const loop = loopStepInstance(MANIFESTS.get(LOOP_TYPE)!, 'body', { x: 0, y: 0 }, new Set());
    const next = replaceChainWithLoop(nodes, edges, ['c'], loop, MANIFESTS.get(LOOP_TYPE)!);
    expect(next.edges.map((entry) => entry.source)).toEqual(['a', 'b']);
    expect(next.edges.every((entry) => entry.target === loop.id)).toBe(true);
  });
});
