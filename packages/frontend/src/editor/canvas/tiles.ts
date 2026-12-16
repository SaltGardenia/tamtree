/**
 * Icon-tile colour, shared by the canvas node, the palette, the node library
 * rail, the picker popup, the minimap and the inspector header.
 *
 * Two maps, one lookup contract (`tileFor`): **category wins, kind is the
 * fallback**. Category is the axis users actually navigate — the palette groups
 * by it (`CATEGORY_ORDER`), so colouring by it makes the canvas and the palette
 * the same picture. `kind` is a four-value engine concept (trigger/action/
 * ai_root/ai_sub) that can't tell Slack from a CSV, and it stays as the
 * graceful degradation for plugin and declarative nodes whose category isn't
 * one we ship — never hard-code a plugin category into `CATEGORY_TILE`.
 *
 * **A tile declares exactly one colour — `ink` — and everything else is derived
 * from it** (`tile()`, `tileWash`, `tileLine`, `tileStyle`). Change a category's
 * hue in `tokens.css` and the palette, the picker popup, the canvas tile, the
 * minimap, the run's step list and the inspector's identity band all move
 * together, because none of them holds a colour of its own.
 *
 * That is the fix for a real bug, and the reason the entries no longer carry a
 * Tailwind `className` pair: they used to hold the same colour twice, once as
 * `bg-identity-9-soft text-identity-9-ink` for the palette-side surfaces and
 * once as raw `soft`/`ink` custom properties for the ones a class cannot reach
 * (React Flow's `MiniMap` `nodeColor`, SVG strokes, `color-mix()`). A later change then
 * retargeted `ink` to the saturated `--node-*` hues and left the other two
 * behind, so a single category was **three** colours at once: a Logic step was
 * indigo on the canvas, pink in the palette and pink-washed in the inspector.
 * Two of the three were never chosen by anyone — they were what a duplicated
 * value looks like once one copy moves.
 *
 * The cost of deriving is that the tile chips are inline styles rather than
 * classes (`tileStyle`), because Tailwind's scanner only sees classes written
 * out as literal text and `--node-*` cannot be spelled as one. That is the
 * right trade here: a class name that has to be typed out per category is
 * exactly the duplication that caused this.
 *
 * AI takes the brand itself — the agent story is the product's centre of
 * gravity. Data is the quietest hue on the canvas, because "some data moved" is
 * the one thing on a canvas that shouldn't shout.
 */

import { CATEGORY_ORDER } from '../palette-mode';
import type { TileRunState } from '../run/run-graph';
import type { NodeManifest } from '../types';

/** Tile geometry, constant in every state (see `TamtreeNode`). Selection is a
 *  ring and a shadow — never a size change, so the label stack below never
 *  reflows and a row of tiles never shifts.
 *  60, down from 72 — "Workflow Canvas 03"'s size, taken literally (see
 *  the design's "three decisions"). Selection also drops the GPU
 *  `scale()` the 72px tile used: the mock doesn't scale on selection either. */
export const TILE_SIZE = 60;
export const TILE_RADIUS = 18;
/**
 * The glyph inside the tile.
 *
 * 26 on a 60px tile. The ratio drops from 61% to 43% against the icon-filled
 * square this replaced, which is what gives "Workflow Canvas 03"'s tile its
 * airy feel — `TamtreeNode` carried that reasoning and the number as a private
 * `ICON_SIZE` while this constant sat here at **44**, unread by anything. A
 * second surface drawing the canvas's tile (the run map) is exactly what would
 * have picked the dead one up.
 */
export const TILE_ICON_SIZE = 26;

/** The same tile as the inspector header draws it: the canvas tile's shape and
 *  colour, at a size that sits with a two-line title rather than towering over
 *  it. Its own three constants rather than a scale factor on the canvas ones —
 *  a radius is not a linear function of a size (18px on 72 is a squircle; 18px
 *  on 56 is a lozenge), and the two are free to be judged separately. */
export const PANEL_TILE_SIZE = 42;
export const PANEL_TILE_RADIUS = 12;
export const PANEL_TILE_ICON_SIZE = 25;

/**
 * The same tile again, at the size a **row** can carry — the head of the run
 * detail pane, on `/runs/:id` and in the editor's run drawer alike.
 *
 * It is the run detail design's `.dh-tile` (`tamtreerundetail.html`), which is
 * 34px on `var(--r)` with its border at the category ink. What shipped was
 * `size-8` and `rounded-btn` written inline — 32 on 8, with a flat
 * `var(--line)` edge — so the one square that appears on *both* surfaces in
 * this redesign was the only one that dropped the category from its edge.
 *
 * Named constants for the same reason the panel's are, and stated in
 * `tileStyle`'s own note long before this: "the palette row, the picker popup's
 * chip, the crew member tile, the run's step list and the canvas tile are
 * supposed to be the same picture, and five call sites each choosing their own
 * pair is how they stopped being one."
 */
export const ROW_TILE_SIZE = 34;
export const ROW_TILE_RADIUS = 10;
export const ROW_TILE_ICON_SIZE = 18;

/** Horizontal room one step occupies. Wider than the tile because the *pill*
 *  below it is what's widest — space two tiles a tile's width apart and their
 *  names run into each other, which is what actually makes a canvas unreadable
 *  (the tiles themselves are fine). Matches the pill's own `max-w`. */
export const NODE_SLOT_W = 170;

/**
 * How far a tile's furniture reaches outside its own `TILE_SIZE` box.
 *
 * A tile is 60×60 and almost nothing about it stops there. The name sits below
 * it, centred and up to 150px wide, so it hangs 45px past each side. The
 * add-after `+` sits at `TILE_SIZE + 10` and is 28px across — 44px on a coarse
 * pointer, which is the number that has to fit.
 *
 * Nothing on the open canvas needs these: a tile bleeding into the empty space
 * beside it is exactly right. They matter where something is *sized to hold*
 * tiles — the sub-workflow frame — because a box measured on the 60×60 alone
 * cuts the labels and the `+` off at its edge (reported 2026-08-21, with the
 * last step's `+` sitting outside the frame entirely).
 */
export const TILE_BLEED = {
  /** Half the label's max width, less half the tile. */
  left: 45,
  /** The `+` at its coarse-pointer size, which is wider than the label's
   *  overhang and therefore what decides this edge. */
  right: 54,
  /** The tile is the topmost thing it owns. */
  top: 0,
  /** The 10px gap under the tile, a line of name, and room under that. A name
   *  can wrap to a second line, and one sitting flat on the frame's bottom rule
   *  reads as clipped even when every pixel of it is inside. */
  bottom: 48,
} as const;

/** Below this zoom the label pill collapses to a single letter. Chosen because
 *  the pill's 12px text stops being readable around here, and a canvas of
 *  unreadable pills is worse than a canvas of icons: at that zoom you are
 *  looking at the *shape* of the workflow, and the tiles alone carry it. */
export const LABEL_COLLAPSE_ZOOM = 0.6;

export interface Tile {
  /** A representative glyph. Real per-type icons arrive in PR 2's
   *  `node-icons`; this stays as that module's last-resort fallback. */
  glyph: string;
  /** **The one colour a tile declares** — a `var()` reference, never a literal,
   *  so the theme owns the value and dark mode comes for free. */
  ink: string;
  /** `ink` as a wash. Derived by `tile()`; never written by hand. */
  soft: string;
  /** `ink` as a hairline. Derived by `tile()`; never written by hand. */
  line: string;
}

/** Builds a tile from its one colour, so a mismatched wash/ink pair cannot be
 *  written at all. Every entry in both maps below goes through this. */
function tile(glyph: string, ink: string): Tile {
  return { glyph, ink, soft: tileWash(ink), line: tileLine(ink) };
}

/** How every tile chip in the app is painted: the wash behind, the ink in front.
 *  Icons inherit `currentColor`, so one style covers the drawing too — and a
 *  border of `currentColor` at some alpha covers the frame, which is what the
 *  canvas tile does on top of this.
 *
 *  Spread it, don't reimplement it: the palette row, the picker popup's chip,
 *  the crew member tile, the run's step list and the canvas tile are supposed to
 *  be the same picture, and five call sites each choosing their own pair is how
 *  they stopped being one. */
export function tileStyle(t: Tile): { background: string; color: string } {
  return { background: t.soft, color: t.ink };
}

/** The tile's fill. "Workflow Canvas 03"'s tiles are visibly pastel —
 *  `#e6f7ee`, `#ece9fe`, `#ffece0` — and every one of them is its category ink
 *  mixed ~12% into white. This reproduces the mock's *construction rule* rather
 *  than its literal hexes: it keeps the audited hues, matches the mock's
 *  saturation, and derives itself correctly in dark mode for free (mixing 12%
 *  of a saturated hue into a dark `--surface` stays dark).
 *
 *  It is also the only definition of "the wash for this ink": `tile()` is the
 *  only caller that stores one, and the maps below cannot spell a wash without
 *  going through it. */
export function tileWash(ink: string): string {
  return `color-mix(in srgb, ${ink} 12%, var(--surface))`;
}

/** The hairline that goes with a wash — the prototype's `--id-*-ln`, which is
 *  its category ink at 20%. Used where a wash **band** meets an untinted surface
 *  and would otherwise end in nothing (the inspector band's foot).
 *
 *  Not the same job as `tileEdge` below, which is the border of a *tile*. Two
 *  functions and two numbers, because they answer different questions: one is
 *  where a fill stops, the other is what holds a square together. */
export function tileLine(ink: string): string {
  return `color-mix(in srgb, ${ink} 20%, transparent)`;
}

/**
 * A tile's own border — its category ink at 30%.
 *
 * The number is not new; it was typed three times. `STATE_CLASS` spelled it
 * inline for the canvas tile, `StepPanelHeader` spelled it inline again for the
 * inspector's, and `RunNodeTile` used `var(--line)` instead — a flat grey where
 * the other two carried the category. Both prototypes paint the edge from the
 * hue (`.mn-tile` at 26–45%, `.dh-tile` at 35–40%); 30 is the product's single
 * answer across them, and now there is one place to change it.
 */
export function tileEdge(ink: string): string {
  return `color-mix(in srgb, ${ink} ${TILE_EDGE_PCT}%, transparent)`;
}

/** How much of the ink the edge takes. One number, two spellings — see
 *  `TILE_EDGE_CLASS`. */
export const TILE_EDGE_PCT = 30;

/**
 * `tileEdge` as a Tailwind class, resolved against the tile's own `color`.
 *
 * Two spellings of one number is not ideal and is unavoidable: Tailwind
 * compiles from literal source text, so an interpolated class would never be
 * generated. They are kept adjacent, and `tiles.test.ts` asserts they agree —
 * which is the part that actually prevents drift.
 */
export const TILE_EDGE_CLASS = '[border-color:color-mix(in_srgb,currentColor_30%,transparent)]';

/** The engine's four kinds, for a node whose category we ship no colour for.
 *  Their inks are the app's own status/brand tokens rather than `--node-*`: a
 *  plugin node has no category to be, and borrowing a category's hue would say
 *  it belongs to one. */
export const KIND_TILE: Record<NodeManifest['kind'], Tile> = {
  trigger: tile('⚡', 'var(--warn-ink)'),
  action: tile('◇', 'var(--running-ink)'),
  ai_root: tile('✦', 'var(--brand-ink)'),
  ai_sub: tile('◈', 'var(--ink-2)'),
};

/**
 * The crew member's tile — its own entry rather than a category or a kind.
 *
 * A member is not a node type: it is a projection of one entry in the lead's
 * `params.members`, so it has no manifest, no category and no kind to look up.
 * It took `KIND_TILE.ai_sub` for want of anything better, which painted every
 * delegate in the grey this app reserves for "a node we ship no colour for" —
 * on a canvas whose *only* two species are the lead and its members, that grey
 * was the member's identity, and it said nothing.
 *
 * One colour, `--node-member`, derived like every other tile: see the token's
 * own note in `tokens.css` for why the hue is violet. Exported from here rather
 * than re-declared at each site, because the canvas tile, the inspector's
 * identity band and the crew catalogue's cards are supposed to be the same
 * picture — the three-way drift in this module's header is what happens when
 * they are not.
 *
 * The glyph stays as the last-resort text mark. What actually draws a member is
 * `MemberIcon` (`node-icons.tsx`), the same way a step draws `NodeIcon`.
 */
export const MEMBER_TILE: Tile = tile('◈', 'var(--node-member)');

/** Keyed on the `CATEGORY_ORDER` strings. Deliberately a plain string-keyed
 *  record, not a map over `CATEGORY_ORDER` — the point of `tileFor`'s fallback
 *  is that a category *absent* from this table is a supported case.
 *
 *  The inks are the canvas-scoped `--node-*` tokens (`tokens.css`) — nine
 *  saturated hues lifted from "Workflow Canvas 03"'s own category map, replacing
 *  the muted audited-contrast ramp. `tokens.css` is where a category's colour is
 *  *changed*; this table only says which token each one uses, and every surface
 *  in the editor derives its wash, border and icon colour from that one value
 *  (see the module header for the three-way drift that taught us to).
 *
 *  Nine entries, nine tokens, nothing else: a new category is one line here plus
 *  one token there. */
export const CATEGORY_TILE: Record<string, Tile> = {
  // What starts a flow — the one "something arrived" colour.
  Triggers: tile('⚡', 'var(--node-triggers)'),
  // The brand itself: this is what the product is for.
  AI: tile('✦', 'var(--node-ai)'),
  Knowledge: tile('◍', 'var(--node-knowledge)'),
  Logic: tile('⑂', 'var(--node-logic)'),
  // The quietest hue on the canvas — "some data moved" shouldn't shout.
  Data: tile('▤', 'var(--node-data)'),
  Human: tile('☺', 'var(--node-human)'),
  Connectors: tile('⇄', 'var(--node-connectors)'),
  'Files & media': tile('▣', 'var(--node-files)'),
  Flow: tile('↻', 'var(--node-flow)'),
};

/** The lookup contract, in one place: category first, kind as the fallback.
 *  Call this rather than indexing either map directly. */
export function tileFor(manifest: Pick<NodeManifest, 'category' | 'kind'>): Tile {
  return CATEGORY_TILE[manifest.category] ?? KIND_TILE[manifest.kind];
}

/** The tile for a category name alone (rail tabs, popup category rail, group
 *  headers) — no manifest, so no kind to fall back to. Unknown categories get
 *  the neutral wash, which is what a plugin category should look like until
 *  someone gives it a colour. */
export function categoryTile(category: string): Tile {
  return CATEGORY_TILE[category] ?? KIND_TILE.ai_sub;
}

/** Every category we ship a colour for, in palette order. Exported so a test
 *  can pin the two lists together — a category added to `CATEGORY_ORDER`
 *  without a tile here would silently fall back to grey. */
export const TILED_CATEGORIES: readonly string[] = CATEGORY_ORDER.filter(
  (category) => category in CATEGORY_TILE,
);

/* ── tile state ───────────────────────────────────────────────────────────
 *
 * What a tile *is*, and what that looks like — lifted out of `TamtreeNode` so
 * the run map can draw the canvas's tile rather than a second one.
 *
 * That is the rule this file's header already makes about colour, applied
 * to the rest of the tile: a run surface that draws its own picture of a node
 * forks the vocabulary the editor spent a phase making consistent, and the fork
 * is invisible until somebody puts the two windows side by side. `RunMapNode`
 * borrowed `tileFor`/`tileStyle` for the hue and then wrote its own 168px
 * horizontal card with its own seven-entry ring table — so the map and the
 * canvas were two pictures of one workflow, with the colours agreeing.
 *
 * Pure strings and a pure function, no React: `TamtreeNode` adds the badges,
 * the handles, the child-flow stack and the `+`; `RunMapNode` adds a duration
 * and a link. Neither of them owns what a running tile looks like.
 */

export type TileState =
  | 'running'
  /** An approval gate is parked here. Warn-toned and still, not running:
   *  a spinner on a step that has stopped and is waiting for a person is the
   *  one claim a run surface must not make. */
  | 'waiting'
  | 'errored'
  | 'selected'
  | 'succeeded'
  /** The run is coming here but hasn't arrived. */
  | 'queued'
  /** A branch decision means it never will. */
  | 'skipped'
  /** A step the composer proposes adding. Not a run state and not in the
   *  precedence list below — a ghost has no run to report and cannot be
   *  selected, so it is the whole of what this tile is. */
  | 'proposed'
  | 'idle';

/** The single active state, in precedence order (see the header). `hover` is
 *  left to CSS — it is the one state that doesn't need to beat anything.
 *  Lint is not in this list: it never owns the border.
 *
 *  `queued` and `skipped` sit *below* selection, where the outcome states
 *  sit above it: an outcome is a fact worth interrupting a selection to show,
 *  whereas "hasn't run" and "won't run" are exactly the states you select a
 *  tile to ask about, so the selection ring has to survive them. */
export function tileState(
  runState: TileRunState,
  selected: boolean,
  /** What the Composer is proposing here, where anything is (`convert.ts`).
   *  Spelled out rather than imported off the canvas node's data, so this
   *  module stays free of the editor's React Flow types. */
  proposed?: 'added' | 'edited' | 'removed' | 'applied',
): TileState {
  /* A ghost is drawn from the proposal, not from the document — there is
     no run row behind it and React Flow never lets it be selected, so nothing
     below can apply. The *other* proposal marks (`edited`, `removed`,
     `applied`) are deliberately **not** here: they sit on a tile that has a
     real run state and a real selection, and swallowing either would mean
     clicking a change row lit a tile that then refused to show it was
     selected. They are an outline and a tag over whatever this says. */
  if (proposed === 'added') return 'proposed';
  if (runState === 'running') return 'running';
  /* Above selection, with the other outcomes: "this is why the run stopped"
     is a fact worth interrupting a selection to show. */
  if (runState === 'waiting') return 'waiting';
  if (runState === 'failed') return 'errored';
  if (selected) return 'selected';
  if (runState === 'succeeded') return 'succeeded';
  if (runState === 'queued') return 'queued';
  if (runState === 'skipped') return 'skipped';
  return 'idle';
}

/** Border and shadow per state. **Every state is a 2px edge**, at a low alpha.
 *
 *  This has moved twice, and both moves were made against a prototype — which
 *  is the whole problem, because there are two of them and they disagree.
 *  `tamtreecanvas.html` draws `.box{border:1px solid rgba(96,44,186.3)}`, and
 *  reading that literally is where the 1px hairline came from. The run detail
 *  design (`tamtreerundetail.html`, `.mn-tile{border:2px solid}`) draws the
 *  same tile at 2px, and it is the one that is right about what a tile has to
 *  survive: the canvas prototype is a static mock at 100%, while a real tile is
 *  drawn at whatever zoom `fitView` picked. On `/runs/:id` that is ~0.93, where
 *  a 1px border at 30% alpha resolves to under a pixel of near-nothing and the
 *  tile reads as a floating wash with no edge at all — reported, in as many
 *  words, as "cannot see any border".
 *
 *  Alpha, not weight, is what keeps a 2px edge from competing with the glyph,
 *  and that is the lesson the 1px move was really carrying: what had been wrong
 *  before was 2px at *full* ink, plus 3px outcome borders and a halo on every
 *  tile. The alphas below are unchanged from the hairline vocabulary.
 *  Widths never move the box regardless: `box-sizing: border-box` keeps the
 *  60×60 constant, so the only thing at stake here is weight.
 *
 *  Two rules carry the whole set:
 *
 *  - **Colour, not thickness, tells the states apart.** Idle is the tile's own
 *    ink at 30% (`currentColor`, resolving against the `color: tile.ink` set
 *    below — a static Tailwind class rather than a per-render inline string);
 *    outcomes take `--good`/`--danger`/`--running` at the prototype's alphas.
 *  - **Only a state that is *about* this instant rings.** Done gets a 2px
 *    ring at 20%, errored a 3px one (`--danger-ring`), selected a 3px brand
 *    one plus the lift; idle, queued and skipped carry no ring at all, which
 *    is what lets the three that do read as emphasis.
 *
 *  Ring colours are `color-mix(… %, transparent)` off the saturated source
 *  token — **not** the `-soft` tokens, which are pre-mixed near-white pastels
 *  (`--good-soft` renders barely distinguishable from `--canvas-bg`) meant for
 *  opaque fills like the failure-text badge below. Mixing against a saturated
 *  source is what keeps a low-alpha ring visible on the near-white canvas; do
 *  not swap back to a `-soft` token here. */
/*   (answered 2026-08-17), and the reason this map changed: brand orange
 *  used to mean *running* and *selected* at once, so the one moment you most
 *  need to tell them apart — clicking the step that is running — was the one
 *  moment the tile could not. Running now takes `--running` (the same blue
 *  `RunChip` already uses for it, so the two surfaces agree), and selection
 *  keeps brand. Brand is the app's action colour and selection is the closest
 *  thing on a canvas to an action; a status has no business borrowing it. */
export const STATE_CLASS: Record<TileState, string> = {
  /* The halo (`tamtree-tile-running`) is applied at the call site, not here —
     it is conditional on the stream still being live. */
  running: 'border-2 border-running',
  /* Solid, not dashed, and no halo: something *is* here, it is simply not
     moving. The ring is warn's, at succeeded's weight, so a parked gate reads
     as a state of its own beside a finished step rather than as a variant of
     running. */
  waiting:
    'border-2 border-warn shadow-[0_0_0_3px_color-mix(in_srgb,var(--warn)_22%,transparent)]',
  errored: 'border-2 border-danger shadow-[0_0_0_3px_var(--danger-ring)]',
  /* **A ring outside the tile, not a repaint of it.** Both prototypes draw
     selection the same way and neither of them touches the box: the canvas's
     `.node.sel .box{outline:2px solid var(--focus);outline-offset:3px}` and the
     run map's `.mnode[aria-current=true] .mn-tile{outline:3px solid var(--brand);
     outline-offset:3px}`. What shipped swapped the border to brand and added a
     glow and a lift, which costs the tile the one thing it is for: a selected
     Trigger stopped being green, so picking a step changed what kind of step it
     looked like. An outline sits *outside* the border and takes no layout, so
     the category edge survives being chosen.

     Brand rather than the canvas prototype's `--focus`, because brand is what
     the product picked for selection everywhere a row or a tile is chosen
     (owner, 2026-08-23 — see `RunTree`'s row). Written as an arbitrary property
     so the width, colour and offset stay one declaration; `outline-*` utilities
     would be three classes that `cn` can merge apart. */
  selected: `border-2 ${TILE_EDGE_CLASS} [outline:3px_solid_var(--brand)] [outline-offset:3px]`,
  succeeded:
    'border-2 [border-color:color-mix(in_srgb,var(--good)_38%,transparent)] shadow-[0_0_0_2px_color-mix(in_srgb,var(--good)_10%,transparent)]',
  /* Both are *absences*, and both say so by going dashed and quiet rather
     than by taking a colour — a colour would claim something happened here.
     Queued keeps the tile's own ink (it is still going to run, and which step
     it is still matters); skipped drops further and loses the ring entirely,
     because the branch not taken is the single most common thing a person
     misreads on a canvas and it needs to recede, not compete. */
  queued: 'border-2 border-dashed border-current opacity-[.55]',
  skipped: 'border-2 border-dashed border-line-2 opacity-[.42]',
  /* Compose violet, dashed, and lighter than anything real. Violet because
     the Composer is the only thing on this canvas that speaks in it, and a
     proposal is the one thing here that is not yours yet. It used to be
     `brand` — the hue the selection and the running step already own — which
     left a ghost distinguishable from your own state by dash pattern alone.
     Dashed for the same reason the absences are (this step is not there yet)
     and translucent so a ghost never reads as a step someone forgot to
     configure. No ring: idle's halo is what makes a real tile sit on the
     canvas, and a ghost is supposed to hover above it. */
  proposed: 'border-2 border-dashed border-compose opacity-[.62]',
  /* No resting shadow: the prototype's tiles sit flat on the canvas and are
     lifted only by the pointer, which is what makes the hover read as an
     affordance rather than as decoration every tile already wears. */
  /* The hover lift used to live here. It moved to `StepTile`, gated on the
     `tile` size: a canvas node and a run-map card are things you point at (the
     prototype lifts both — `.mnode:hover .mn-tile`), and the inspector header's
     square and the detail pane's are not. A static tile that rose under the
     cursor read as clickable and was not. */
  idle: `border-2 ${TILE_EDGE_CLASS}`,
};
