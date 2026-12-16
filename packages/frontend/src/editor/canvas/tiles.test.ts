import { describe, expect, it } from 'vitest';

import { CATEGORY_ORDER } from '../palette-mode';
import {
  CATEGORY_TILE,
  KIND_TILE,
  TILED_CATEGORIES,
  categoryTile,
  tileFor,
  tileLine,
  tileStyle,
  tileWash,
} from './tiles';
import type { NodeManifest } from '../types';

function manifest(category: string, kind: NodeManifest['kind'] = 'action') {
  return { category, kind };
}

describe('CATEGORY_TILE', () => {
  /* The whole point of colouring by category is that the canvas and the
     palette show the same picture. A category shipped in CATEGORY_ORDER
     without a tile here doesn't fail loudly — it quietly falls back to the
     kind colour, so a whole section of the palette goes grey and nobody
     notices until a screenshot. */
  it('covers every first-party category', () => {
    expect(TILED_CATEGORIES).toEqual([...CATEGORY_ORDER]);
  });

  /* A tile declares its colour as a token reference and nothing else. A literal
     here would be a colour the theme cannot reach — no dark-mode value, and no
     way to change the category's hue in one place. */
  it('names a token for every ink, and never a literal colour', () => {
    for (const [category, tile] of Object.entries(CATEGORY_TILE)) {
      expect(tile.ink, category).toMatch(/^var\(--[a-z0-9-]+\)$/);
      expect(tile.glyph, category).not.toBe('');
    }
  });

  /* The bug this pins, and the reason `tile()` exists: retargeted `ink` to
     the `--node-*` hues and left the wash and the Tailwind pair behind, so one
     category was three colours at once — a Logic step was indigo on the canvas,
     pink in the palette and pink-washed in the inspector. Derived values cannot
     drift; this is the assertion that says they are still derived. */
  it('derives every wash and hairline from that category’s own ink', () => {
    for (const [category, tile] of Object.entries(CATEGORY_TILE)) {
      expect(tile.soft, category).toBe(tileWash(tile.ink));
      expect(tile.line, category).toBe(tileLine(tile.ink));
      // …and `tileStyle`, which is what every chip in the app actually paints.
      expect(tileStyle(tile), category).toEqual({ background: tile.soft, color: tile.ink });
    }
  });

  /* The kind fallbacks are the same contract: a plugin node in a category we
     ship no colour for still gets one hue, derived the same way. */
  it('derives the kind fallbacks the same way', () => {
    for (const [kind, tile] of Object.entries(KIND_TILE)) {
      expect(tile.ink, kind).toMatch(/^var\(--[a-z0-9-]+\)$/);
      expect(tile.soft, kind).toBe(tileWash(tile.ink));
      expect(tile.line, kind).toBe(tileLine(tile.ink));
    }
  });

  /* Two categories sharing a hue makes the canvas unreadable at a glance,
     which is the one thing this map exists to prevent. */
  it('assigns a distinct ink to every category', () => {
    const inks = Object.values(CATEGORY_TILE).map((tile) => tile.ink);
    expect(new Set(inks).size).toBe(inks.length);
  });

  it('anchors AI on the brand', () => {
    // Ink reads from the canvas-scoped --node-* tokens (tokens.css), not
    // --brand-ink directly — --node-ai is itself `var(--brand)`.
    expect(CATEGORY_TILE.AI.ink).toBe('var(--node-ai)');
  });
});

describe('tileFor', () => {
  it('prefers the category over the kind', () => {
    // An `action` in the AI category is brand-coloured, not action-blue.
    expect(tileFor(manifest('AI', 'action'))).toBe(CATEGORY_TILE.AI);
  });

  /* Plugin and declarative nodes carry categories we've never seen. They must
     degrade to the kind colour, not crash and not render undefined classes. */
  it('falls back to the kind for an unlisted (plugin) category', () => {
    expect(tileFor(manifest('Acme CRM', 'trigger'))).toBe(KIND_TILE.trigger);
    expect(tileFor(manifest('Acme CRM', 'ai_sub'))).toBe(KIND_TILE.ai_sub);
  });
});

describe('categoryTile', () => {
  it('resolves a known category', () => {
    expect(categoryTile('Knowledge')).toBe(CATEGORY_TILE.Knowledge);
  });

  it('gives an unknown category a real tile rather than undefined', () => {
    // The quiet `ai_sub` fallback, wash and all — a plugin category with no
    // colour of ours must still render something, and rendering `undefined`
    // into a `background` is how a whole rail goes transparent.
    expect(categoryTile('Acme CRM')).toBe(KIND_TILE.ai_sub);
    expect(categoryTile('Acme CRM').soft).toBe(tileWash('var(--ink-2)'));
  });
});
