import { describe, expect, it } from 'vitest';

import { cannotDryRun, sendingSteps } from './send-plan';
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
  ['t.send', manifest('t.send', { side_effecting: true, supports_dry_run: true })],
  [
    't.http',
    manifest('t.http', {
      side_effecting: true,
      supports_dry_run: true,
      safe_when: { method: ['GET', 'HEAD'] },
      params: [{ name: 'method', label: 'Method', type: 'options', default: 'GET' } as never],
    }),
  ],
]);

// trigger → topic → voice → s3 → upload; `get` is an HTTP GET (safe).
const NODES = [
  { id: 'trigger', type: 't.trigger' },
  { id: 'topic', type: 't.action' },
  { id: 'voice', type: 't.http', params: { method: 'POST' } },
  { id: 's3', type: 't.send' },
  { id: 'upload', type: 't.send' },
  { id: 'get', type: 't.http', params: { method: 'GET' } },
];

describe('sendingSteps', () => {
  it('lists side-effecting steps in order and leaves out a safe GET', () => {
    expect(sendingSteps(NODES, MANIFESTS)).toEqual(['voice', 's3', 'upload']);
  });

  it('names the sending steps that cannot dry-run', () => {
    const manifests = new Map(MANIFESTS);
    manifests.set('t.send', { ...manifests.get('t.send')!, supports_dry_run: false });
    expect(cannotDryRun(NODES, manifests)).toEqual(['s3', 'upload']);
  });
});
