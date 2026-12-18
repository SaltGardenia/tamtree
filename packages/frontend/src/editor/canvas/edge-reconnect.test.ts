import { describe, expect, it } from 'vitest';
import type { Connection as RFConnection, Edge } from '@xyflow/react';

import { idForConnection, reconnectEdges } from './edge-reconnect';

const edge = (source: string, target: string, sourceHandle = 'out-main'): Edge => ({
  id: `${source}.${sourceHandle.slice(4)}->${target}.main`,
  source,
  target,
  sourceHandle,
  targetHandle: 'in-main',
  type: 'data',
});

const to = (source: string, target: string, sourceHandle = 'out-main'): RFConnection => ({
  source,
  target,
  sourceHandle,
  targetHandle: 'in-main',
});

describe('idForConnection', () => {
  it('is the pair of endpoints, which is why a moved edge cannot keep its id', () => {
    expect(idForConnection(to('fetch', 'send'))).toBe('fetch.main->send.main');
    expect(idForConnection(to('gate', 'pay', 'out-approved'))).toBe('gate.approved->pay.main');
  });

  it('reads a bare handle and a missing one as main', () => {
    expect(idForConnection({ source: 'a', target: 'b', sourceHandle: null, targetHandle: null })).toBe(
      'a.main->b.main',
    );
    expect(
      idForConnection({ source: 'a', target: 'b', sourceHandle: 'true', targetHandle: 'main' }),
    ).toBe('a.true->b.main');
  });
});

describe('reconnectEdges', () => {
  it('re-aims the head, and gives the edge the id its new endpoints imply', () => {
    const edges = [edge('fetch', 'send'), edge('send', 'log')];
    const next = reconnectEdges(edges, 'fetch.main->send.main', to('fetch', 'log'));

    expect(next.map((e) => e.id)).toEqual(['fetch.main->log.main', 'send.main->log.main']);
    // In place: an edge that moves keeps its position in the array.
    expect(next[0].target).toBe('log');
  });

  it('re-aims the tail onto another output port', () => {
    const edges = [edge('gate', 'pay', 'out-approved')];
    const next = reconnectEdges(edges, 'gate.approved->pay.main', to('gate', 'pay', 'out-rejected'));

    expect(next[0].id).toBe('gate.rejected->pay.main');
    expect(next[0].sourceHandle).toBe('out-rejected');
  });

  it('merges rather than duplicating when dropped on a connection that exists', () => {
    // Two edges with one id are one connection in the saved definition however
    // many are drawn, so the drawn graph has to agree with it immediately.
    const edges = [edge('fetch', 'send'), edge('fetch', 'log'), edge('send', 'log')];
    const next = reconnectEdges(edges, 'fetch.main->send.main', to('fetch', 'log'));

    expect(next.map((e) => e.id)).toEqual(['fetch.main->log.main', 'send.main->log.main']);
  });

  it('leaves an edge dropped back where it came from exactly as it was', () => {
    const edges = [edge('fetch', 'send')];
    const next = reconnectEdges(edges, 'fetch.main->send.main', to('fetch', 'send'));
    expect(next).toHaveLength(1);
    expect(next[0].id).toBe('fetch.main->send.main');
  });

  it('does nothing for an edge it does not own', () => {
    // Sub-flow previews, crew-member projections and composer ghosts are all
    // drawn onto the same canvas and are not in this array. They are marked
    // unreconnectable, and this is the second lock.
    const edges = [edge('fetch', 'send')];
    expect(reconnectEdges(edges, 'sub:step:a.main->b.main', to('fetch', 'log'))).toBe(edges);
  });

  it('carries the edge’s data across the move', () => {
    const edges: Edge[] = [{ ...edge('fetch', 'send'), data: { portLabel: 'true' } }];
    const next = reconnectEdges(edges, 'fetch.main->send.main', to('fetch', 'log'));
    expect(next[0].data).toEqual({ portLabel: 'true' });
  });
});
