import { describe, expect, it } from 'vitest';

import type { PortType } from '../types';
import { upstreamPorts, type UpstreamRef } from './upstream-ref';

const port = (name: string) => ({ name, type: 'main' as PortType, required: false });

const ordinary: UpstreamRef = {
  id: 'fetch_user',
  name: 'fetch_user',
  manifest: { category: 'Connectors', kind: 'action', display_name: 'HTTP', outputs: [port('main')] },
};

const branching: UpstreamRef = {
  id: 'if_1',
  name: 'if_1',
  manifest: {
    category: 'Flow',
    kind: 'action',
    display_name: 'If',
    outputs: [port('true'), port('false')],
  },
};

describe('upstreamPorts', () => {
  it('leaves an ordinary single-main step as the one portless row it always was', () => {
    expect(upstreamPorts([ordinary])).toEqual([{ ...ordinary, port: undefined }]);
  });

  it('splits a branching step into one row per declared port, sharing the id', () => {
    const rows = upstreamPorts([branching]);
    expect(rows.map((row) => [row.id, row.port])).toEqual([
      ['if_1', 'true'],
      ['if_1', 'false'],
    ]);
  });

  it('keeps a step whose manifest has not arrived, reading it as main', () => {
    // Warn-don't-hide: a step that vanishes because its manifest is in flight
    // is a worse answer than the one `$node("x")` has always meant.
    const unknown: UpstreamRef = { id: 'mystery', name: 'mystery' };
    expect(upstreamPorts([unknown])).toEqual([{ ...unknown, port: undefined }]);
  });

  it('normalizes a sole port named main away, so one output has one spelling', () => {
    expect(upstreamPorts([ordinary])[0].port).toBeUndefined();
  });

  it('keeps the ancestry order, expanding in place', () => {
    expect(upstreamPorts([branching, ordinary]).map((row) => `${row.id}:${row.port ?? ''}`)).toEqual([
      'if_1:true',
      'if_1:false',
      'fetch_user:',
    ]);
  });

  it('offers every branch, not only the one wired into the selected step', () => {
    // `$node("if_1", "false")` resolves fine from a step hanging off `true`,
    // and a picker narrower than the runtime is the bug `upstream-steps.ts`
    // was written to fix. Nothing here takes an edge.
    expect(upstreamPorts([branching])).toHaveLength(2);
  });
});
