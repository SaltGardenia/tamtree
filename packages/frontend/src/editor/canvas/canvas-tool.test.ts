import { describe, expect, it } from 'vitest';

import {
  CANVAS_TOOLS,
  DEFAULT_CANVAS_TOOL,
  gesturesFor,
  toolForKeyCode,
  TOOL_HINTS,
  TOOL_LABELS,
} from './canvas-tool';

describe('canvas pointer modes', () => {
  it('rests on the hand — the reversal this whole module exists for', () => {
    expect(DEFAULT_CANVAS_TOOL).toBe('hand');
  });

  it('binds the left button to panning in hand', () => {
    // `true` is React Flow's "any button, including left". This is the literal
    // click-hold pan the 2026-08-05 decision refused.
    expect(gesturesFor('hand')).toEqual({ panOnDrag: true, selectionOnDrag: false });
  });

  it('gives the left button to the marquee in select, and pans on middle', () => {
    // The two are mutually exclusive in React Flow — there is only one left
    // button to spend — so select mode buys the marquee with the pan.
    expect(gesturesFor('select')).toEqual({ panOnDrag: [1], selectionOnDrag: true });
  });

  it('never leaves the canvas with no way to pan at all', () => {
    for (const tool of CANVAS_TOOLS) {
      const { panOnDrag } = gesturesFor(tool);
      expect(panOnDrag === true || (Array.isArray(panOnDrag) && panOnDrag.length > 0)).toBe(true);
    }
  });

  it('maps V/H to select/hand and nothing else', () => {
    expect(toolForKeyCode('KeyV')).toBe('select');
    expect(toolForKeyCode('KeyH')).toBe('hand');
    // `E` was edit mode's key. The mode is gone, so the key is free rather than
    // silently switching to something the user cannot see.
    expect(toolForKeyCode('KeyE')).toBeNull();
    expect(toolForKeyCode('KeyZ')).toBeNull();
    expect(toolForKeyCode('Space')).toBeNull();
  });

  it('names every tool, so no button ships without a label or a hint', () => {
    for (const tool of CANVAS_TOOLS) {
      expect(TOOL_LABELS[tool]).toBeTruthy();
      // The hint carries the shortcut; a mode nobody can find the key for is a
      // mode nobody uses.
      expect(TOOL_HINTS[tool]).toContain(')');
    }
    expect([...CANVAS_TOOLS].sort()).toEqual(['hand', 'select']);
  });
});
