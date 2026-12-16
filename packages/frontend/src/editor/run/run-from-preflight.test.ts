import { describe, expect, it } from 'vitest';

import { downstreamReaders, nodeRefs, stepsRunFirst, upstreamOf } from './run-from-preflight';
import type { NodeManifest, PortSpec } from '../types';

const port = (name: string, type: PortSpec['type'] = 'main'): PortSpec => ({
  name,
  type,
  required: false,
});

const manifest = (name: string, overrides: Partial<NodeManifest> = {}): NodeManifest => ({
  name,
  display_name: name,
  description: '',
  category: 'test',
  kind: 'action',
  inputs: [port('main')],
  outputs: [port('main')],
  params: [],
  ...overrides,
});

const MANIFESTS = new Map<string, NodeManifest>([
  ['t.trigger', manifest('t.trigger', { kind: 'trigger', inputs: [] })],
  ['t.action', manifest('t.action')],
  ['t.model', manifest('t.model', { kind: 'ai_sub', outputs: [port('ai_model', 'ai_model')] })],
]);

const edge = (source: string, target: string, sourcePort = 'main') => ({
  source,
  target,
  sourceHandle: `out-${sourcePort}`,
});

// trigger → fetch → call → after, with a model attached to `call`.
const TYPES = new Map([
  ['trigger', 't.trigger'],
  ['fetch', 't.action'],
  ['call', 't.action'],
  ['after', 't.action'],
  ['model', 't.model'],
]);
const EDGES = [
  edge('trigger', 'fetch'),
  edge('fetch', 'call'),
  edge('call', 'after'),
  edge('model', 'call', 'ai_model'),
];
const PIN = [{ json: { id: 1 } }];

describe('stepsRunFirst', () => {
  it('runs an unpinned trigger first', () => {
    expect(stepsRunFirst('fetch', TYPES, MANIFESTS, EDGES, {})).toEqual(['trigger']);
  });

  it('walks back through every unpinned step, and stops at a pin', () => {
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, {})).toEqual(['fetch', 'trigger']);
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, { fetch: PIN })).toEqual([]);
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, { trigger: PIN })).toEqual(['fetch']);
  });

  it('treats an empty pin as no pin, as the engine does', () => {
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, { fetch: [], trigger: PIN })).toEqual([
      'fetch',
    ]);
  });

  it('ignores attachment edges — a model is not data the run waits on', () => {
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, {})).not.toContain('model');
  });

  it('includes steps feeding any downstream step, not only the start', () => {
    const types = new Map([...TYPES, ['side', 't.action']]);
    const edges = [...EDGES, edge('side', 'after')];
    expect(stepsRunFirst('call', types, MANIFESTS, edges, { fetch: PIN })).toEqual(['side']);
  });

  it('follows a $node() reference past a pin, as the engine does', () => {
    const params = new Map([['call', { text: '{{ $node("trigger").json.id }}' }]]);
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, { fetch: PIN }, params)).toEqual([
      'trigger',
    ]);
    expect(
      stepsRunFirst('call', TYPES, MANIFESTS, EDGES, { fetch: PIN, trigger: PIN }, params),
    ).toEqual([]);
  });

  it('ignores a reference into the run itself or to a missing step', () => {
    const params = new Map([['call', { v: "{{ $node('after').json }} {{ $node('ghost') }}" }]]);
    expect(stepsRunFirst('call', TYPES, MANIFESTS, EDGES, { fetch: PIN }, params)).toEqual([]);
  });
});

describe('nodeRefs', () => {
  it('finds every named step in nested params', () => {
    const params = { a: "{{ $node('if_1', 'true').json }}", rows: [{ b: '$node("set")' }], n: 1 };
    expect([...nodeRefs(params)].sort()).toEqual(['if_1', 'set']);
  });
});


describe('upstreamOf', () => {
  it('walks every dependency back, pins included, and leaves out what comes after', () => {
    expect(upstreamOf('call', TYPES, MANIFESTS, EDGES)).toEqual(['fetch', 'trigger']);
    expect(upstreamOf('fetch', TYPES, MANIFESTS, EDGES)).toEqual(['trigger']);
    expect(upstreamOf('trigger', TYPES, MANIFESTS, EDGES)).toEqual([]);
  });

  it('does not count a model attachment as data the step waits on', () => {
    expect(upstreamOf('call', TYPES, MANIFESTS, EDGES)).not.toContain('model');
  });
});

describe('downstreamReaders', () => {
  it('walks every step that uses the output forward, references included', () => {
    expect(downstreamReaders('fetch', TYPES, MANIFESTS, EDGES)).toEqual(['after', 'call']);
    expect(downstreamReaders('after', TYPES, MANIFESTS, EDGES)).toEqual([]);
    const params = new Map<string, unknown>([['after', { body: '{{ $node("trigger").json.id }}' }]]);
    expect(downstreamReaders('trigger', TYPES, MANIFESTS, [], params)).toEqual(['after']);
  });

  it('does not follow a model attachment', () => {
    expect(downstreamReaders('model', TYPES, MANIFESTS, EDGES)).toEqual([]);
  });
});
