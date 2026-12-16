import { describe, expect, it } from 'vitest';

import { dropEdge, dropEligibility, portDrop } from './drop-connect';
import { TILE_SIZE } from './tiles';
import type { NodeManifest } from '../types';

function manifest(over: Partial<NodeManifest> = {}): NodeManifest {
  return {
    name: 'tamtree.if',
    display_name: 'If',
    description: '',
    category: 'Flow',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [
      { name: 'true', type: 'main', required: false },
      { name: 'false', type: 'main', required: false },
      { name: 'error', type: 'error', required: false },
      { name: 'ai_model', type: 'ai_model', required: false },
    ],
    params: [],
    ...over,
  };
}

const POINT = { x: 400, y: 200 };

describe('portDrop (canvas-replace-step item 4)', () => {
  it('reads an output port dragged onto blank canvas', () => {
    const drop = portDrop(
      { isValid: false, fromHandle: { nodeId: 'if_1', id: 'out-false', type: 'source' }, toHandle: null },
      POINT,
      manifest(),
    );
    expect(drop).toEqual({
      source: 'if_1',
      sourcePort: 'false',
      position: { x: 400, y: 200 - TILE_SIZE / 2 },
    });
  });

  it('takes an error port too: a failure branch is a chain like any other', () => {
    const drop = portDrop(
      { fromHandle: { nodeId: 'if_1', id: 'out-error', type: 'source' } },
      POINT,
      manifest(),
    );
    expect(drop?.sourcePort).toBe('error');
  });

  it('is not a drop for a made connection, a handle, an input, or an ai_* port', () => {
    const from = { nodeId: 'if_1', id: 'out-true', type: 'source' };
    expect(portDrop({ isValid: true, fromHandle: from }, POINT, manifest())).toBeNull();
    expect(portDrop({ fromHandle: from, toHandle: { nodeId: 'b' } }, POINT, manifest())).toBeNull();
    expect(
      portDrop({ fromHandle: { nodeId: 'if_1', id: 'in-main', type: 'target' } }, POINT, manifest()),
    ).toBeNull();
    expect(
      portDrop({ fromHandle: { nodeId: 'if_1', id: 'out-ai_model', type: 'source' } }, POINT, manifest()),
    ).toBeNull();
    expect(portDrop({ fromHandle: from }, POINT, undefined)).toBeNull();
  });
});

describe('dropEligibility and dropEdge', () => {
  it('needs a main input to connect into', () => {
    expect(dropEligibility(manifest())).toBeNull();
    expect(dropEligibility(manifest({ kind: 'trigger', inputs: [] }))).toMatch(/trigger/);
    expect(dropEligibility(manifest({ inputs: [] }))).toMatch(/No main input/);
  });

  it('wires the dropped port to the new step’s main input', () => {
    expect(dropEdge({ source: 'if_1', sourcePort: 'false', position: POINT }, 'set_2')).toEqual({
      source: 'if_1',
      sourceHandle: 'out-false',
      target: 'set_2',
      targetHandle: 'in-main',
    });
  });
});
