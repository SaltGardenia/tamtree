/**
 * The little square at the head of the detail pane: **what kind of thing
 * this row is, before a word of it is read.**
 *
 * It is the canvas's own tile, not a new one. `tileFor` decides the colour and
 * `NodeIcon` draws the glyph, which is the rule:
 * a run surface that draws its own picture of a node type forks the
 * vocabulary the editor spent making consistent, and the fork is invisible
 * until someone puts the two windows side by side.
 *
 * The manifest is **handed in, never fetched** — `manifestOf` is the same seam
 * `describe` uses for words, and for the same reason: the model is pure over
 * `StepOut[]`, and who can turn a node type into a category is a property of the
 * surface. Without one the tile still draws: `NodeIcon` knows the built-in types
 * by name, so the glyph survives and only the tint falls back to neutral.
 *
 * The rows that are not a node at all — the run root, a loop, a sub-flow, a pass,
 * a step that never ran — get a glyph for what they *are*. A loop is not a node
 * type and borrowing one's colour would say it was.
 */

import { Layers, Minus, Repeat, RotateCw, Workflow } from 'lucide-react';

import { cn } from '../../../lib/ui/utils';
import {
  ROW_TILE_ICON_SIZE,
  ROW_TILE_RADIUS,
  ROW_TILE_SIZE,
  tileFor,
} from '../../../editor/canvas/tiles';
import { StepTile } from '../../../editor/canvas/step-tile';
import type { NodeManifest } from '../../../editor/types';
import type { RunNode } from './run-tree';

/** How a surface turns a node type into the manifest facts a tile needs. The
 *  page has `/api/node-types` in hand already; anything that does not simply
 *  passes nothing. */
export type ManifestLookup = (
  nodeType: string,
) => (Pick<NodeManifest, 'category' | 'kind'> & Partial<Pick<NodeManifest, 'icon'>>) | undefined;

const KIND_GLYPH = {
  run: Layers,
  loop: Repeat,
  iteration: RotateCw,
  subrun: Workflow,
  'never-ran': Minus,
} as const;

export function RunNodeTile({
  node,
  manifestOf,
  className,
}: {
  node: RunNode;
  manifestOf?: ManifestLookup;
  className?: string;
}) {
  const glyph = KIND_GLYPH[node.kind as keyof typeof KIND_GLYPH];
  if (glyph || !node.nodeType) {
    /* The rows that are not a node type at all — the run root, a loop, a pass, a
       sub-flow, a step that never ran. They get a glyph for what they *are*, on
       neutral ground: borrowing a category's colour would say they belonged to
       one. `StepTile` draws node types, so this half stays here, and it borrows
       only the geometry so the two are the same square.

       A step with no type is the one case with nothing to say: a row whose
       `run_steps` row has not landed yet. `Layers` is the neutral shape — a
       dash would read as *skipped*, which is a claim about the run. */
    const Glyph = glyph ?? Layers;
    return (
      <span
        aria-hidden
        style={{ width: ROW_TILE_SIZE, height: ROW_TILE_SIZE, borderRadius: ROW_TILE_RADIUS }}
        className={cn(
          'grid shrink-0 place-items-center border-2 border-line bg-surface-2 text-ink-3',
          className,
        )}
      >
        <Glyph style={{ width: ROW_TILE_ICON_SIZE, height: ROW_TILE_ICON_SIZE }} />
      </span>
    );
  }

  const manifest = manifestOf?.(node.nodeType);
  return (
    <StepTile
      as="span"
      size="row"
      state="idle"
      decorative
      type={node.nodeType}
      manifest={manifest}
      ink={manifest ? tileFor(manifest).ink : undefined}
      className={className}
    />
  );
}
