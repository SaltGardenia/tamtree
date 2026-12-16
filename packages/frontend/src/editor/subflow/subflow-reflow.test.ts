import { describe, expect, it } from 'vitest';

import {
  frameMembership,
  inheritMembership,
  offsetOf,
  reflowOffsets,
  toDisplay,
  toStored,
  type ReflowMembership,
} from './subflow-reflow';
import { TILE_SIZE } from '../canvas/tiles';

const node = (id: string, x: number, y: number) => ({ id, position: { x, y } });

/* A row of steps with the sub-workflow in the middle — the shape the defect was
   reported on: expanding `loop_1` painted over everything after it. */
const ROW = [node('trigger_1', 0, 0), node('loop_1', 200, 0), node('store_1', 400, 0)];

describe('frameMembership', () => {
  it('takes everything that starts after the step, on each axis separately', () => {
    const members = frameMembership('loop_1', [...ROW, node('side_1', 200, 300)]);
    expect([...members.right]).toEqual(['store_1']);
    // Level with the frame's left edge, so the frame never reaches it in x.
    expect([...members.below]).toEqual(['side_1']);
  });

  it('never includes the step itself', () => {
    const members = frameMembership('loop_1', ROW);
    expect(members.right.has('loop_1')).toBe(false);
    expect(members.below.has('loop_1')).toBe(false);
  });

  it('leaves a node level with the step where it is', () => {
    // Strictly greater: a node at the same x is not in the way of a frame that
    // only ever grows rightwards.
    const members = frameMembership('loop_1', [...ROW, node('twin_1', 200, 0)]);
    expect(members.right.has('twin_1')).toBe(false);
    expect(members.below.has('twin_1')).toBe(false);
  });

  it('is empty for a step that is not on the canvas', () => {
    const members = frameMembership('gone_1', ROW);
    expect(members.right.size).toBe(0);
    expect(members.below.size).toBe(0);
  });
});

describe('reflowOffsets', () => {
  const membersOf = (...entries: [string, ReflowMembership][]) => new Map(entries);

  it('shifts a neighbour by the frame’s extra extent, not by its whole size', () => {
    const offsets = reflowOffsets(
      new Map([['loop_1', { width: 500, height: 300 }]]),
      membersOf(['loop_1', frameMembership('loop_1', ROW)]),
    );
    // The tile it replaced already occupied TILE_SIZE of that room.
    expect(offsetOf(offsets, 'store_1')).toEqual({ x: 500 - TILE_SIZE, y: 0 });
    // Before the frame, so untouched — and absent from the map entirely.
    expect(offsets.has('trigger_1')).toBe(false);
    expect(offsetOf(offsets, 'trigger_1')).toEqual({ x: 0, y: 0 });
  });

  it('composes two open frames, so a node after both clears both', () => {
    const nodes = [...ROW, node('loop_2', 300, 0)];
    const offsets = reflowOffsets(
      new Map([
        ['loop_1', { width: 500, height: 100 }],
        ['loop_2', { width: 300, height: 100 }],
      ]),
      membersOf(
        ['loop_1', frameMembership('loop_1', nodes)],
        ['loop_2', frameMembership('loop_2', nodes)],
      ),
    );
    // Right of the first frame only.
    expect(offsetOf(offsets, 'loop_2').x).toBe(500 - TILE_SIZE);
    // Right of both, so it clears both.
    expect(offsetOf(offsets, 'store_1').x).toBe(500 - TILE_SIZE + (300 - TILE_SIZE));
  });

  it('never pulls the flow inwards when a frame is narrower than the tile', () => {
    const offsets = reflowOffsets(
      new Map([['loop_1', { width: TILE_SIZE - 20, height: TILE_SIZE - 20 }]]),
      membersOf(['loop_1', frameMembership('loop_1', ROW)]),
    );
    expect(offsetOf(offsets, 'store_1')).toEqual({ x: 0, y: 0 });
  });

  it('ignores a frame whose membership was never captured', () => {
    const offsets = reflowOffsets(new Map([['loop_1', { width: 500, height: 300 }]]), new Map());
    expect(offsets.size).toBe(0);
  });
});

describe('toDisplay / toStored', () => {
  it('are exact inverses — a drag must commit the coordinate it started from', () => {
    /* The whole reflow rests on this pair. A mismatch would not look like a bug:
       it would look like the canvas quietly moving steps, and only once the
       frame collapsed. */
    const offset = { x: 440, y: 0 };
    const stored = { x: 400, y: 120 };
    expect(toStored(toDisplay(stored, offset), offset)).toEqual(stored);
  });
});

describe('inheritMembership', () => {
  it('gives a new node every membership its anchor holds', () => {
    const members = new Map([['loop_1', frameMembership('loop_1', ROW)]]);
    inheritMembership(members, 'store_1', 'http_1');
    expect(members.get('loop_1')?.right.has('http_1')).toBe(true);
  });

  it('gives it nothing when the anchor is not pushed aside', () => {
    // A step appended after the trigger sits *before* the frame, and must stay
    // there — inheriting would fling it past a frame it is nowhere near.
    const members = new Map([['loop_1', frameMembership('loop_1', ROW)]]);
    inheritMembership(members, 'trigger_1', 'http_1');
    expect(members.get('loop_1')?.right.has('http_1')).toBe(false);
    expect(members.get('loop_1')?.below.has('http_1')).toBe(false);
  });

  it('is idempotent, so StrictMode’s double invocation is harmless', () => {
    const members = new Map([['loop_1', frameMembership('loop_1', ROW)]]);
    inheritMembership(members, 'store_1', 'http_1');
    const size = members.get('loop_1')?.right.size;
    inheritMembership(members, 'store_1', 'http_1');
    expect(members.get('loop_1')?.right.size).toBe(size);
  });
});
