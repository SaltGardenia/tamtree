import { describe, expect, it } from 'vitest';

import { facetAnchorId, opensInCanvas } from './agent-config-drawer';

describe('facetAnchorId', () => {
  it('maps a facet to the section the drawer scrolls to', () => {
    expect(facetAnchorId('tools')).toBe('agent-tools');
    expect(facetAnchorId('guardrails')).toBe('agent-guardrails');
  });

  it('is null with no facet — the drawer opens at the top', () => {
    expect(facetAnchorId(null)).toBeNull();
    expect(facetAnchorId(undefined)).toBeNull();
  });
});

describe('opensInCanvas', () => {
  it('keeps a plain click in the canvas', () => {
    expect(opensInCanvas({ button: 0 })).toBe(true);
    expect(opensInCanvas({})).toBe(true);
  });

  it('lets a modified or middle click navigate to the agent page as any link would', () => {
    expect(opensInCanvas({ metaKey: true })).toBe(false);
    expect(opensInCanvas({ ctrlKey: true })).toBe(false);
    expect(opensInCanvas({ shiftKey: true })).toBe(false);
    expect(opensInCanvas({ altKey: true })).toBe(false);
    expect(opensInCanvas({ button: 1 })).toBe(false);
  });
});
