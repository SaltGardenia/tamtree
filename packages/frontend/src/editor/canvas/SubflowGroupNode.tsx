/**
 * SubflowGroupNode — an expanded sub-workflow step, drawn as a named frame
 * around its child's real steps (workflow-v3 phase 2).
 *
 * This renders the *same node* a collapsed step renders as `TamtreeNode`: same
 * id, same manifest, same `in-`/`out-` handles. Only the shape changes. That is
 * what lets a step expand without a single edge being rewritten — the
 * connections were never attached to the tile, they were attached to the node,
 * and the frame is that node wearing a different size.
 *
 * Everything inside is read-only, per the phase-2 decision: editing always
 * drills in. The header is the only interactive strip, and the only drag
 * handle — so a finger landing anywhere inside the frame pans the canvas
 * rather than dragging a preview nobody can save.
 */

import type { NodeProps } from '@xyflow/react';
import { ChevronUp, SquareArrowOutUpRight } from 'lucide-react';
import { memo } from 'react';
import { Link } from 'react-router';

import {
  FRAME_HEADER_COUNTER_CAP,
  canvasTapProps,
  counterScaleStyle,
  useCanvasCounterScale,
} from './canvas-touch';
import { useDrillInLink } from '../subflow/drill-in';
import { NodeIcon } from './node-icons';
import { DATA_PORT_TYPES } from './ports';
import { PortHandle } from './TamtreeNode';
import { TILE_RADIUS, tileFor } from './tiles';
import type { SubflowGroupNodeType } from '../subflow/subflow-types';

/** The header strip's own class, kept beside the component that draws it.
 *  `nodrag` is absent deliberately — this strip *is* the drag handle, named by
 *  the node's `dragHandle` selector. */
export const SUBFLOW_HEADER_CLASS = 'tamtree-subflow-header';

export const SubflowGroupNode = memo(function SubflowGroupNode({
  data,
  selected,
}: NodeProps<SubflowGroupNodeType>) {
  const { instance, manifest, subflow } = data;
  // The header's two controls hold their on-screen size as the canvas
  // zooms out — capped, because they live inside a fixed 56px header and a
  // control that grows out of its own bar is not an improvement. See
  // `canvas-touch.ts` for why capping beats raising `FRAME_HEADER`.
  const counter = useCanvasCounterScale(FRAME_HEADER_COUNTER_CAP);
  /* The step's own hue, from the one place every tile chip in the app takes it
     (`tiles.ts`) — so changing a category's colour moves the frame with it. */
  const tile = tileFor(manifest ?? { category: '', kind: 'action' });
  const inputs = manifest?.inputs ?? [];
  const outputs = manifest?.outputs ?? [];
  const dataIn = inputs.filter((port) => DATA_PORT_TYPES.has(port.type));
  const aiIn = inputs.filter((port) => !DATA_PORT_TYPES.has(port.type));
  const dataOut = outputs.filter((port) => DATA_PORT_TYPES.has(port.type));
  const aiOut = outputs.filter((port) => !DATA_PORT_TYPES.has(port.type));

  const { to, state } = useDrillInLink(subflow.childFlowId);

  return (
    <div
      data-testid="subflow-group"
      data-step={instance.id}
      className={[
        'relative h-full w-full border border-dashed bg-surface-2/40',
        'transition-[border-color,box-shadow] duration-short ease-standard',
        selected ? 'border-brand shadow-[0_0_0_3px_var(--brand-ring)]' : 'border-line-strong',
      ].join(' ')}
      style={{ borderRadius: TILE_RADIUS }}
    >
      {/* The same layered edge the collapsed tile draws, so a step and its
          expanded frame read as one object at two sizes rather than as two
          different things. Behind the frame and `pointer-events-none`, so it
          never takes a click meant for the header or for a step inside.

          Below the selected ring rather than over it: the ring is a state and
          this is an identity, and a state that a decoration can hide is a state
          nobody trusts. It sits before the header in the DOM and the ring is a
          box-shadow on the frame itself, so the ring wins for free. */}
      <span
        aria-hidden
        data-testid="subflow-frame-stack"
        className="pointer-events-none absolute border border-dashed border-line-strong opacity-40"
        style={{ inset: -6, borderRadius: TILE_RADIUS + 6 }}
      />
      {/* The header wears the step's own colour, the same wash `tileStyle` puts
          behind every tile chip in the app. A plain `bg-surface` strip made an
          expanded Loop and an expanded Sub-workflow the same object with
          different words in it; the hue is how every other surface in this
          product says which kind of step it belongs to, and the frame is the
          only one that was not saying it. */}
      <div
        className={[
          SUBFLOW_HEADER_CLASS,
          'flex h-14 items-center gap-2 rounded-t-[inherit] border-b border-line px-3',
          'transition-opacity duration-moderate ease-standard',
          /* On the way out the frame is shrinking to a tile, and a header full
             of text squeezed into 60px reads as a rendering fault rather than
             as a close. It goes first; the box follows. */
          subflow.closing ? 'opacity-0' : 'opacity-100',
        ].join(' ')}
        style={{ background: tile.soft }}
      >
        {/* Read-only. This name is the **child flow's**, not a step's — renaming
            it is a write to a different document, and nothing here can save one
            yet. Making it look editable before that exists would be the worse
            of the two options. The pencil beside it opens the child, which is
            where it can be renamed today. */}
        <span className="flex min-w-0 flex-1 items-center gap-1.5">
          {/* Which *kind* of step this frame is, in the step's own icon. The
              header named the child flow and nothing named the parent, so an
              expanded Loop and an expanded Sub-workflow looked identical — and
              they are not: one runs its child once, the other runs it per item.
              That difference decides how everything inside is read, so it
              belongs at the top of the frame rather than only on the tile the
              frame replaced. */}
          <span
            aria-label={manifest?.display_name ?? instance.type}
            title={manifest?.display_name ?? instance.type}
            className="flex size-7 shrink-0 items-center justify-center rounded-lg bg-surface"
            style={{ color: tile.ink }}
          >
            <NodeIcon type={instance.type} manifest={manifest} size={16} />
          </span>
          <span className="min-w-0 truncate text-sm font-medium text-ink" title={subflow.childName}>
            {subflow.childName}
          </span>
          {/* Edited here, not yet on the server. A dot rather than a word —
              the header is already carrying a name, a step count and possibly a
              Draft chip, and "unsaved" spelled out would crowd all three. */}
          {subflow.dirty && (
            <span
              role="status"
              aria-label={`${subflow.childName} has unsaved changes`}
              title="Edited here and not saved yet. Save the workflow to keep it."
              data-testid="subflow-dirty"
              className="size-1.5 shrink-0 rounded-full bg-brand"
            />
          )}
        </span>

        <span className="shrink-0 rounded-sm bg-surface-2 px-[7px] py-[2px] text-xs font-medium text-ink-2">
          {subflow.steps} {subflow.steps === 1 ? 'step' : 'steps'}
        </span>

        {/* One editor at a time, per workflow. A child someone else is
            editing is read-only in this frame — the rest of the canvas isn't. */}
        {subflow.lockedBy && (
          <span
            role="status"
            data-testid="subflow-locked"
            title={`${subflow.lockedBy} is editing ${subflow.childName}. Its steps are read-only here until they stop.`}
            className="shrink-0 rounded-sm bg-surface-2 px-[7px] py-[2px] text-xs font-medium text-ink-2"
          >
            {subflow.lockedBy} is editing · read-only
          </span>
        )}

        {/* The preview is the child's draft; the engine runs its published
            version. The chip is the only place that difference is visible, and
            it is worth saying out loud rather than showing a preview that
            quietly disagrees with what a run would do.

            Since the frame became editable this stopped being a footnote and
            became the answer to "why didn't my change take effect?" — so it
            carries that answer rather than leaving it to be worked out. */}
        {subflow.unpublishedChanges && (
          <span
            title="This workflow has never been published. Runs use a published version, so edits here won’t take effect until it is published from its own editor."
            className="shrink-0 rounded-sm bg-warn-soft px-[7px] py-[2px] text-xs font-medium text-warn-ink"
          >
            Draft
          </span>
        )}

        {/* ≥44px, always visible, never hover-revealed — the phase-1 baseline.
            `nodrag`/`nopan` so tapping a control never starts a canvas drag. */}
        <Link
          to={to}
          state={state}
          aria-label={`Edit ${subflow.childName}`}
          title={`Edit ${subflow.childName}`}
          style={counterScaleStyle(counter)}
          className="canvas-counter nodrag nopan flex size-9 shrink-0 items-center justify-center rounded-btn text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:size-11"
        >
          <SquareArrowOutUpRight size={15} aria-hidden />
        </Link>
        <button
          type="button"
          aria-label={`Collapse ${subflow.childName}`}
          title={`Collapse ${subflow.childName}`}
          onClick={subflow.onCollapse}
          {...canvasTapProps(subflow.onCollapse)}
          style={counterScaleStyle(counter)}
          className="canvas-counter nodrag nopan flex size-9 shrink-0 items-center justify-center rounded-btn text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:size-11"
        >
          <ChevronUp size={16} aria-hidden />
        </button>
      </div>

      {/* The child's steps are projected as real React Flow nodes parented to
          this one, so they are drawn by React Flow *over* this frame rather
          than as children of this element. Nothing renders here. */}

      {dataIn.map((port, index) => (
        <PortHandle
          key={`in-${port.name}`}
          port={port}
          index={index}
          count={dataIn.length}
          direction="in"
          labeled={false}
        />
      ))}
      {aiIn.map((port, index) => (
        <PortHandle
          key={`in-${port.name}`}
          port={port}
          index={index}
          count={aiIn.length}
          direction="in"
          labeled={false}
        />
      ))}
      {dataOut.map((port, index) => (
        <PortHandle
          key={`out-${port.name}`}
          port={port}
          index={index}
          count={dataOut.length}
          direction="out"
          labeled={false}
        />
      ))}
      {aiOut.map((port, index) => (
        <PortHandle
          key={`out-${port.name}`}
          port={port}
          index={index}
          count={aiOut.length}
          direction="out"
          labeled={false}
        />
      ))}
    </div>
  );
});
