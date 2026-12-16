import { describe, expect, it } from 'vitest';

import { edgePortLabel } from './edge-run-state';

/* `edgeRunState`'s tests moved to `run-graph.test.ts` with the function — see
   this module's header. Each case survived the move: `flowing` is now `hot`,
   `untaken` split into `skipped` and `blocked`, and `done` kept its name but
   became the earlier fallback for `taken`. */

describe('edgePortLabel', () => {
  /* `main` is the default and naming it on every edge is noise; anything else
     is a real routing choice and belongs on the canvas. */
  it('names a non-default port and stays quiet about main', () => {
    expect(edgePortLabel('out-true')).toBe('true');
    expect(edgePortLabel('out-failed')).toBe('failed');
    expect(edgePortLabel('out-main')).toBeUndefined();
    expect(edgePortLabel(null)).toBeUndefined();
    expect(edgePortLabel(undefined)).toBeUndefined();
  });

  it('handles a handle that carries no prefix', () => {
    expect(edgePortLabel('true')).toBe('true');
    expect(edgePortLabel('main')).toBeUndefined();
  });
});
