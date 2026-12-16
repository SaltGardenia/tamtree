import { describe, expect, it } from 'vitest';

import { upstreamIds } from './upstream-steps';

/** The shape that motivated the walk: `start → refund → gate`, where the
 *  trigger's schema is two hops back from the step being edited. */
const chain = [
  { source: 'start', target: 'refund' },
  { source: 'refund', target: 'gate' },
  { source: 'gate', target: 'pay' },
];

describe('upstreamIds', () => {
  it('reaches past the direct input to the trigger', () => {
    expect(upstreamIds('gate', chain)).toEqual(['refund', 'start']);
  });

  it('orders nearest first, so the direct input leads', () => {
    expect(upstreamIds('pay', chain)).toEqual(['gate', 'refund', 'start']);
  });

  it('never offers the selected step or anything downstream of it', () => {
    expect(upstreamIds('start', chain)).toEqual([]);
    expect(upstreamIds('refund', chain)).toEqual(['start']);
  });

  it('lists a diamond ancestor once', () => {
    const diamond = [
      { source: 'start', target: 'left' },
      { source: 'start', target: 'right' },
      { source: 'left', target: 'merge' },
      { source: 'right', target: 'merge' },
    ];
    expect(upstreamIds('merge', diamond)).toEqual(['left', 'right', 'start']);
  });

  it('terminates on a cycle', () => {
    const cycle = [
      { source: 'a', target: 'b' },
      { source: 'b', target: 'a' },
      { source: 'b', target: 'end' },
    ];
    expect(upstreamIds('end', cycle)).toEqual(['b', 'a']);
  });
});
