import type { NodeChange } from '@xyflow/react';
import { describe, expect, it } from 'vitest';

import type { CanvasNode } from '../convert';
import { mergeMemberDims, partitionCanvasChanges, type MemberDims } from './member-dims';

type Change = NodeChange<CanvasNode>;

describe('partitionCanvasChanges', () => {
  /* A `sub:` change is now *routed* to the child it belongs to rather
     than dropped. The three id families each have their own rule, and mixing
     them up is invisible until something saves to the wrong document. */
  it('routes a child’s changes to its own step, stripped back to the child’s ids', () => {
    const changes: Change[] = [
      { id: 'sub:each_ticket:fetch', type: 'position', position: { x: 40, y: 10 } },
      { id: 'sub:each_ticket:shape', type: 'remove' },
      { id: 'sub:run_child:start', type: 'position', position: { x: 5, y: 5 } },
    ];
    const { realChanges, subflowChanges } = partitionCanvasChanges(changes);
    // Never the parent's: a child's step is not in `definition.nodes`.
    expect(realChanges).toEqual([]);
    expect([...subflowChanges.keys()].sort()).toEqual(['each_ticket', 'run_child']);
    expect(subflowChanges.get('each_ticket')).toEqual([
      { id: 'fetch', type: 'position', position: { x: 40, y: 10 } },
      { id: 'shape', type: 'remove' },
    ]);
    expect(subflowChanges.get('run_child')).toEqual([
      { id: 'start', type: 'position', position: { x: 5, y: 5 } },
    ]);
  });

  it('routes a child’s dimensions and selection on as well as capturing them', () => {
    /* Both, not either: the side map is what keeps the node visible
       and the canvas owns the selection, while the child's own document needs
       the same select to keep its node flags in step. */
    const changes: Change[] = [
      { id: 'sub:each_ticket:fetch', type: 'dimensions', dimensions: { width: 60, height: 60 } },
      { id: 'sub:each_ticket:fetch', type: 'select', selected: true },
    ];
    const { memberDims, projectedSelection, subflowChanges } = partitionCanvasChanges(changes);
    expect(memberDims['sub:each_ticket:fetch']).toEqual({ width: 60, height: 60 });
    expect(projectedSelection).toEqual([{ id: 'sub:each_ticket:fetch', selected: true }]);
    expect(subflowChanges.get('each_ticket')).toHaveLength(2);
  });

  it('routes a crew member’s own changes to the canvas, never to a document', () => {
    /* A member's position is not in any document — the editor keeps it per user
       per flow (`crew-layout.ts`) — so a drag comes out as a `memberMove` and
       nothing is routed to a child. The crew projection must otherwise be
       untouched by the sub-workflow rename. */
    const changes: Change[] = [
      { id: 'member:a:0', type: 'position', position: { x: 1, y: 2 }, dragging: true },
      { id: 'delegate:a:0', type: 'remove' },
      { id: 'member:a:0', type: 'select', selected: true },
    ];
    const { realChanges, projectedSelection, memberMoves, subflowChanges } =
      partitionCanvasChanges(changes);
    expect(realChanges).toEqual([]);
    expect(subflowChanges.size).toBe(0);
    expect(projectedSelection).toEqual([{ id: 'member:a:0', selected: true }]);
    expect(memberMoves).toEqual([{ id: 'member:a:0', position: { x: 1, y: 2 }, dragging: true }]);
  });

  /* The frame that ends the gesture is the one worth storing, so the flag
     has to survive the partition rather than being folded away here. */
  it('reports the settled frame of a member drag as dragging: false', () => {
    const changes: Change[] = [
      { id: 'member:agent_1:0', type: 'position', position: { x: 9, y: 9 } },
    ];
    const { memberMoves } = partitionCanvasChanges(changes);
    expect(memberMoves).toEqual([
      { id: 'member:agent_1:0', position: { x: 9, y: 9 }, dragging: false },
    ]);
  });

  it('never mistakes a child’s drag for a member’s — a `sub:` position is the child’s', () => {
    const changes: Change[] = [
      { id: 'sub:each_ticket:fetch', type: 'position', position: { x: 40, y: 10 } },
    ];
    const { memberMoves, subflowChanges } = partitionCanvasChanges(changes);
    expect(memberMoves).toEqual([]);
    expect(subflowChanges.get('each_ticket')).toHaveLength(1);
  });

  it('forwards real-node changes untouched and captures no member dims', () => {
    const changes: Change[] = [
      { id: 'http_1', type: 'dimensions', dimensions: { width: 200, height: 80 } },
      { id: 'http_1', type: 'position', position: { x: 10, y: 20 } },
      { id: 'agent_1', type: 'select', selected: true },
    ];
    const { realChanges, memberDims } = partitionCanvasChanges(changes);
    expect(realChanges).toEqual(changes);
    expect(memberDims).toEqual({});
  });

  it('diverts a synthetic member node dimensions change into the side map', () => {
    const changes: Change[] = [
      { id: 'agent_1', type: 'dimensions', dimensions: { width: 200, height: 80 } },
      { id: 'member:agent_1:0', type: 'dimensions', dimensions: { width: 180, height: 92 } },
    ];
    const { realChanges, memberDims } = partitionCanvasChanges(changes);
    expect(realChanges).toEqual([changes[0]]);
    expect(memberDims).toEqual({ 'member:agent_1:0': { width: 180, height: 92 } });
  });

  it('drops synthetic changes that belong to no state (remove)', () => {
    /* A member is removed through the inspector's confirm flow, never by React
       Flow — `crewMemberGraph` marks it `deletable: false` — so a `remove` here
       has no state to apply to and no store to route to. Its *position* does
       have somewhere to go now, which is the test above. */
    const changes: Change[] = [{ id: 'member:agent_1:0', type: 'remove' }];
    const { realChanges, memberDims, projectedSelection, memberMoves } =
      partitionCanvasChanges(changes);
    expect(realChanges).toEqual([]);
    expect(memberDims).toEqual({});
    expect(projectedSelection).toEqual([]);
    expect(memberMoves).toEqual([]);
  });

  /* The 2026-07-20 defect: a member's `select` change used to be dropped here.
     Its `selected` flag is stamped by the canvas from `selectedId`, and
     `selectedId` was only ever set from `onSelectionChange` — which React Flow
     fires off that same flag. Dropping the change closed the loop with the flag
     stuck false, so a member node could never be selected and its inspector was
     unreachable in a real browser (jsdom can't click a React Flow node). */
  it('diverts a member select so the canvas can own selection', () => {
    const changes: Change[] = [{ id: 'member:agent_1:0', type: 'select', selected: true }];
    const { realChanges, projectedSelection } = partitionCanvasChanges(changes);
    expect(realChanges).toEqual([]);
    expect(projectedSelection).toEqual([{ id: 'member:agent_1:0', selected: true }]);
  });

  it('reports a deselect too, so clicking away clears the inspector', () => {
    const changes: Change[] = [{ id: 'member:agent_1:0', type: 'select', selected: false }];
    expect(partitionCanvasChanges(changes).projectedSelection).toEqual([
      { id: 'member:agent_1:0', selected: false },
    ]);
  });

  /* Moving the selection emits a deselect for the old node and a select for the
     new one in ONE batch, and BOTH halves have to come out. Keeping only the
     last was the 2026-08-21 defect: the deselect never reached `selectedIds`,
     and a projected node's `selected` flag is stamped from `selectedIds`, so the
     node the user clicked away from was re-reported as selected on the next
     render. Inside a frame that meant clicking through a child's steps piled
     them up instead of moving between them. */
  it('reports both halves when a click moves the selection', () => {
    const changes: Change[] = [
      { id: 'sub:each_ticket:fetch', type: 'select', selected: false },
      { id: 'sub:each_ticket:store', type: 'select', selected: true },
    ];
    expect(partitionCanvasChanges(changes).projectedSelection).toEqual([
      { id: 'sub:each_ticket:fetch', selected: false },
      { id: 'sub:each_ticket:store', selected: true },
    ]);
  });

  it('reports a whole batch of deselects, so clicking the pane clears them all', () => {
    const changes: Change[] = [
      { id: 'sub:each_ticket:fetch', type: 'select', selected: false },
      { id: 'sub:each_ticket:store', type: 'select', selected: false },
    ];
    expect(partitionCanvasChanges(changes).projectedSelection).toHaveLength(2);
  });

  it('leaves a real node select to useNodesState', () => {
    const changes: Change[] = [{ id: 'agent_1', type: 'select', selected: true }];
    const { realChanges, projectedSelection } = partitionCanvasChanges(changes);
    expect(realChanges).toEqual(changes);
    expect(projectedSelection).toEqual([]);
  });

  it('ignores a synthetic dimensions change with no dimensions payload', () => {
    const changes: Change[] = [
      { id: 'member:agent_1:0', type: 'dimensions', resizing: true },
    ];
    const { realChanges, memberDims } = partitionCanvasChanges(changes);
    expect(realChanges).toEqual([]);
    expect(memberDims).toEqual({});
  });
});

describe('mergeMemberDims', () => {
  it('returns the SAME reference when nothing changed (no re-render / measure loop)', () => {
    const prev: MemberDims = { 'member:a:0': { width: 180, height: 92 } };
    const result = mergeMemberDims(prev, { 'member:a:0': { width: 180, height: 92 } });
    expect(result).toBe(prev);
  });

  it('adds a newly measured member', () => {
    const prev: MemberDims = { 'member:a:0': { width: 180, height: 92 } };
    const result = mergeMemberDims(prev, { 'member:a:1': { width: 180, height: 60 } });
    expect(result).not.toBe(prev);
    expect(result).toEqual({
      'member:a:0': { width: 180, height: 92 },
      'member:a:1': { width: 180, height: 60 },
    });
  });

  it('updates a member whose measured size changed', () => {
    const prev: MemberDims = { 'member:a:0': { width: 180, height: 48 } };
    const result = mergeMemberDims(prev, { 'member:a:0': { width: 180, height: 110 } });
    expect(result).not.toBe(prev);
    expect(result['member:a:0']).toEqual({ width: 180, height: 110 });
  });

  it('keeps unrelated existing entries when merging', () => {
    const prev: MemberDims = {
      'member:a:0': { width: 180, height: 92 },
      'member:a:1': { width: 180, height: 60 },
    };
    const result = mergeMemberDims(prev, { 'member:a:1': { width: 180, height: 61 } });
    expect(result['member:a:0']).toBe(prev['member:a:0']);
    expect(result['member:a:1']).toEqual({ width: 180, height: 61 });
  });
});
