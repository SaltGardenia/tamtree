import { describe, expect, it } from 'vitest';

import { convergeLanes, laneLabelAnchor, laneStepPosition } from './edge-lanes';

const edge = (id: string, target: string, targetHandle?: string | null) => ({
  id,
  target,
  targetHandle,
});

describe('convergeLanes', () => {
  it('says nothing about edges that land alone', () => {
    const lanes = convergeLanes([edge('a', 'send'), edge('b', 'log')]);
    expect(lanes.size).toBe(0);
  });

  it('indexes the edges that share one input handle', () => {
    // The reported case: an Approval's two ports both feeding one step.
    const lanes = convergeLanes([
      edge('approval.approved->generate.main', 'generate', 'in-main'),
      edge('approval.rejected->generate.main', 'generate', 'in-main'),
    ]);
    expect(lanes.get('approval.approved->generate.main')).toEqual({ index: 0, count: 2 });
    expect(lanes.get('approval.rejected->generate.main')).toEqual({ index: 1, count: 2 });
  });

  it('keys by handle, not by node', () => {
    // Two edges into a Merge's `a` and `b` arrive at different points on the
    // tile and were never the problem.
    const lanes = convergeLanes([edge('x', 'merge', 'in-a'), edge('y', 'merge', 'in-b')]);
    expect(lanes.size).toBe(0);
  });

  it('treats an absent handle as the main input', () => {
    const lanes = convergeLanes([edge('x', 'send'), edge('y', 'send', 'in-main')]);
    expect(lanes.size).toBe(2);
  });
});

describe('laneStepPosition', () => {
  it('leaves an edge that converges with nothing at the midpoint', () => {
    expect(laneStepPosition(undefined, 0, 400)).toBeUndefined();
  });

  it('turns each lane at its own point near the end of the run', () => {
    // 400px of run: the first turns 28px out, the second 54px — far enough
    // apart that the two bends read as two, and short enough that the stretch
    // they share before the arrowhead is a few dozen pixels rather than half
    // the canvas.
    const first = laneStepPosition({ index: 0, count: 2 }, 0, 400)!;
    const second = laneStepPosition({ index: 1, count: 2 }, 0, 400)!;
    expect(first * 400).toBeCloseTo(372);
    expect(second * 400).toBeCloseTo(346);
    expect(first).toBeGreaterThan(second);
  });

  it('never turns before halfway, however many lanes there are', () => {
    // Eight edges into one input on a short run would otherwise stagger their
    // way back past the source.
    const step = laneStepPosition({ index: 7, count: 8 }, 0, 200)!;
    expect(step).toBe(0.5);
  });

  it('leaves a short run alone', () => {
    // Two tiles side by side: there is no room to stagger inside, and bends
    // crowded against both ports read worse than the midpoint.
    expect(laneStepPosition({ index: 1, count: 2 }, 0, 90)).toBeUndefined();
  });

  it('leaves a backwards edge alone', () => {
    // A target to the left of its source takes a different path shape, and a
    // step position tuned for the forward case puts the bend behind the reader.
    expect(laneStepPosition({ index: 0, count: 2 }, 400, 100)).toBeUndefined();
  });
});

describe('laneLabelAnchor', () => {
  it('gives each lane a slot of its own along the run', () => {
    // The bug this exists for: `getSmoothStepPath` anchors the label at the
    // *average* of the two ends' y, which for two edges sharing a target is the
    // same place for both — one chip printed over the other.
    //
    // And height alone does not fix it. Ports on a 60px tile are ~20px apart
    // and a chip is ~22px tall, so the separation has to be horizontal.
    const a = laneLabelAnchor({ index: 0, count: 2 }, 0, 100, 400)!;
    const b = laneLabelAnchor({ index: 1, count: 2 }, 0, 120, 400)!;
    expect(a.y).toBe(100);
    expect(b.y).toBe(120);
    expect(a.x).toBe(300);
    expect(b.x).toBe(100);
    // Wider than a chip, which is what "they do not overlap" actually means.
    expect(a.x - b.x).toBeGreaterThan(80);
  });

  it('keeps every chip behind its own lane’s turn', () => {
    // Past the bend is the stretch all the lanes share, and a chip out there
    // names a port that the line under it no longer belongs to.
    for (let index = 0; index < 4; index += 1) {
      const anchor = laneLabelAnchor({ index, count: 4 }, 0, 100, 300)!;
      const bend = 300 * laneStepPosition({ index, count: 4 }, 0, 300)!;
      expect(anchor.x).toBeLessThan(bend);
    }
  });

  it('orders the slots the way the bends are ordered', () => {
    // Lane 0 turns last, so lane 0 gets the rightmost chip. The reverse would
    // cross every chip over its neighbour's line.
    const first = laneLabelAnchor({ index: 0, count: 3 }, 0, 100, 600)!;
    const last = laneLabelAnchor({ index: 2, count: 3 }, 0, 140, 600)!;
    expect(first.x).toBeGreaterThan(last.x);
  });

  it('defers to React Flow wherever the stagger does not apply', () => {
    expect(laneLabelAnchor(undefined, 0, 100, 400)).toBeNull();
    expect(laneLabelAnchor({ index: 0, count: 2 }, 0, 100, 90)).toBeNull();
  });
});
