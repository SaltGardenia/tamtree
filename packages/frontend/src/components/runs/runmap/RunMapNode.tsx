/**
 * One step on the run map — **the canvas's own tile**, with what the run did to
 * it, drawn as a real `<button>`.
 *
 * restated because this component is where it was broken: *the map must
 * derive its tiles from `editor/canvas/tiles.ts` or it forks the canvas's vocabulary.*
 * The section's own description promises "the same picture as the flow editor",
 * and what shipped was a 168px horizontal card with a `size-8` icon and the
 * name inside it — borrowing `tileFor` for the **colour** and nothing else. Put
 * the two windows side by side and they were two different products.
 *
 * The fork was argued in code, and the argument rested on a false premise:
 * `run-map.ts` said the card is wide "because a map is read by someone who did
 * not draw the workflow and needs the name, not the glyph" — and the canvas
 * **already prints the name**, under every tile, which is what `NODE_SLOT_W`'s
 * own docstring is about. So the fork bought nothing that conformance would not
 * have given for free.
 *
 * What this adds to the canvas's tile, and all of it is about a *run* rather
 * than about a workflow:
 *
 * - the **duration under the name** — `60ms`, `1.2s` — which is the one number
 *   a map of an execution can give that a map of a workflow cannot;
 * - the state as a **word**, in the accessible name and the tooltip. The tile
 *   carries it as colour and the badge carries it as a glyph (never
 *   colour alone), and on a 60px tile the word itself has nowhere to go.
 *
 * The handles are anchors, not ports. A map has one line into a card and one
 * out of it whatever the flow's ports are — which branch a line left by is
 * carried on the line's own chip (`rejected`), where a reader can read it,
 * rather than by which pixel it starts from.
 *
 * **The box is the tile, and the name hangs below it** — `TamtreeNode`'s own
 * arrangement (`style={{ width: TILE_SIZE, height: TILE_SIZE }}` with the name
 * absolutely placed at `top: TILE_SIZE + 10`), and it is load-bearing rather
 * than cosmetic. React Flow anchors a handle to the *node box*, so a node sized
 * to `NODE_SLOT_W` puts its handles 55px clear of the tile on each side and
 * every edge stops in mid-air short of the step it points at. That is what
 * `NODE_SLOT_W` is still for — the horizontal room a step *occupies*, which is
 * `MAP_X_SCALE`'s business — not the size of the box.
 */

import type { NodeProps, Node } from '@xyflow/react';

import { cn } from '../../../lib/ui/utils';
import { formatStepDuration } from '../../../editor/run/last-run';
import { MemberIcon } from '../../../editor/canvas/node-icons';
import { PortHandle, StepTile, StepTileLabel } from '../../../editor/canvas/step-tile';
import { badgeFor } from '../../../editor/canvas/tile-status-badge';
import {
  MEMBER_TILE,
  STATE_CLASS,
  TILE_RADIUS,
  TILE_SIZE,
  tileFor,
  tileState,
  tileStyle,
} from '../../../editor/canvas/tiles';
import type { RunMapCard } from './run-map';
import { cardStateWord } from './run-map';

export interface RunMapNodeData extends Record<string, unknown> {
  card: RunMapCard;
  runFinished: boolean;
  selected: boolean;
  onSelect: (nodeId: string) => void;
}

export type RunMapFlowNode = Node<RunMapNodeData, 'runMapCard'>;

/** What the second line under the name says when there is no duration to
 *  print — a run map's cards are not all steps that ran. A step nothing has
 *  reached is missing here on purpose: it takes the legend's word
 *  (`cardStateWord`: *queued*, or *didn't run* once the run is over), so the
 *  tile and the key name the state once. */
const NO_DURATION: Partial<Record<RunMapCard['state'], string>> = {
  running: 'running…',
  waiting: 'waiting…',
  skipped: 'skipped',
};

/** A member nobody asked has not "not started": the lead chose not to. */
const MEMBER_NOT_ASKED = 'not asked';

/** The member tile `editor/canvas/MemberNode.tsx` draws: its colour, its box and its
 *  24px `Bot`, which is a wide drawing and reads a size larger at 26. */
const MEMBER_BOX_CLASS =
  'relative flex h-full w-full items-center justify-center border-solid transition-[transform,box-shadow,border-color,border-width] duration-short ease-standard hover:-translate-y-0.5 hover:shadow-[0_8px_18px_-10px_rgba(17,24,39,.26)]';
const MEMBER_ICON_SIZE = 24;

export function RunMapNode({ data }: NodeProps<RunMapFlowNode>) {
  const { card, runFinished, selected, onSelect } = data;
  const notAsked = Boolean(card.member) && (card.state === 'idle' || card.state === 'queued');
  const word = notAsked && runFinished ? 'Not asked' : cardStateWord(card.state, runFinished);
  const tile = card.manifest ? tileFor(card.manifest) : undefined;
  /* The canvas's own precedence, borrowed rather than restated: an outcome
     beats the selection ring, and "hasn't run"/"won't run" lose to it — those
     are exactly the states you click a step to ask about.

     **With one deliberate exception: a finished step is not tinted green.**
     The two prototypes disagree here and each is right about its own surface.
     The canvas draws `.node[data-s=success] .box{border-color:rgba(47,158,139,.55)}`
     — worth it there, where a *live* run is being watched and the green edge
     creeping through the flow is the progress bar. This page is a picture of a
     run that is over, where all-but-one tile is green by definition; the design
     (`.mn-tile` has trigger/action/ai/loop/gate and no success variant) marks
     the outcome on the corner badge alone and leaves the tile carrying what
     kind of step it is. That is the same argument `badgeFor` already makes
     about washing success rather than filling it: *marked, not shouted* — and
     it is what makes the one failed tile on a map of forty findable.

     Only `succeeded` folds. `failed`, `waiting` and `running` keep the ring
     they share with the canvas: those are the states worth interrupting a
     reader for, and they are never the whole map. */
  const state = tileState(card.state === 'succeeded' ? 'idle' : card.state, selected);
  /* The canvas's own corner badge (the state as a *shape*, so the tile
     survives greyscale and a screenshot in a ticket). Two adjustments, both
     because this is a picture of a run and the canvas's is not: a step the run
     never reached takes `skipped`'s dash rather than idle's bare "Ready" dot
     once the run is over, and the announced word is the run's own — `Didn't
     run`, not `Ready`. `decorative`, because the button's `aria-label` already
     says it. */
  const badge = badgeFor(card.state === 'idle' && runFinished ? 'skipped' : card.state, {
    label: word,
    decorative: true,
  });
  const sub =
    card.durationMs !== undefined
      ? formatStepDuration(card.durationMs)
      : notAsked
        ? MEMBER_NOT_ASKED
        : card.state === 'idle' || card.state === 'queued'
          ? word.toLowerCase()
          : (NO_DURATION[card.state] ?? '');

  return (
    <>
      <button
        type="button"
        onClick={() => onSelect(card.id)}
        aria-current={selected ? 'true' : undefined}
        /* Both, and they say the same thing. The visible text is a name over a
           duration, which a screen reader would otherwise read as two fragments
           run together; the label makes it the sentence a sighted reader
           assembles from the tile's colour and its badge. The `title` is the
           mouse's version of the same. */
        aria-label={`${card.name} — ${word}`}
        title={`${card.name} — ${word}`}
        className={cn(
          /* `pointer-events-auto` is not decoration. With dragging, connecting
             and selection all off, React Flow marks the node wrapper
             `pointer-events: none` and its pane takes every click — so the
             card was visible, focusable by keyboard, and unclickable by mouse.
             `nopan` stops a press on the card panning the map underneath it. */
          'nopan pointer-events-auto',
          'relative rounded focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus',
        )}
        style={{ width: TILE_SIZE, height: TILE_SIZE }}
      >
        {card.member ? (
          <span
            aria-hidden
            className={cn(MEMBER_BOX_CLASS, STATE_CLASS[state])}
            style={{ borderRadius: TILE_RADIUS, ...tileStyle(MEMBER_TILE) }}
          >
            <MemberIcon size={MEMBER_ICON_SIZE} />
            {badge}
          </span>
        ) : (
          <StepTile as="span" decorative state={state} ink={tile?.ink} type={card.type} manifest={card.manifest}>
            {badge}
          </StepTile>
        )}
        {/* The canvas's own label block — its placement, its measure and the
            fact that it is out of the box React Flow measures are all
            `StepTileLabel`'s, not restated here. */}
        <StepTileLabel as="span">
          {/* The design's `.mn-name`: 13px at **650** on a 1.25 line box. It
              had been 700 on `leading-none` — a step bolder than the drawing
              and with no line box to sit in, so the duration under it read as
              a second half of the same word rather than as a caption. */}
          <span className="max-w-full truncate text-sm leading-[1.25] font-[650] tracking-[-0.01em] text-ink">
            {card.name}
          </span>
          <span className="flex max-w-full items-center gap-1 text-xs leading-tight text-ink-3">
            {/* The `3 passes`. On the tile rather than in the tree, because
                the tree already draws each pass as a row — what the map adds is
                how many there were without opening anything. */}
            {card.passes !== undefined && (
              <span className="shrink-0 rounded-sm bg-surface-2 px-[5px] py-px font-semibold">
                {card.passes} pass{card.passes === 1 ? '' : 'es'}
              </span>
            )}
            {sub && <span className="truncate tabular-nums">{sub}</span>}
          </span>
        </StepTileLabel>
      </button>
      {/* **One handle per port the flow actually connects**, at the canvas's
          own spread — `card.inPorts`/`outPorts`, read off the definition's
          connections so a step's two branches leave from two pixels rather
          than sharing one. Outside the `<button>`, because a `<Handle>` is a
          positioned div and a button may only contain phrasing content; the
          canvas puts its ports outside the tile box for the same reason. */}
      {card.inPorts.map((port, index) => (
        <PortHandle
          key={`in-${port.name}`}
          port={port}
          index={index}
          count={card.inPorts.length}
          direction="in"
          labeled={false}
          decorative
        />
      ))}
      {card.outPorts.map((port, index) => (
        <PortHandle
          key={`out-${port.name}`}
          port={port}
          index={index}
          count={card.outPorts.length}
          direction="out"
          labeled={false}
          ink={tile?.ink}
          decorative
        />
      ))}
    </>
  );
}
