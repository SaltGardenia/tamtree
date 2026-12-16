/**
 * Canvas node — a 60×60 icon tile with its name as plain text below it.
 *
 * It used to be a 190px card carrying an icon, a title, a subtitle, an id row
 * and a lint banner. A canvas of those is a canvas of paragraphs: at eight
 * steps you are reading, not seeing, and the shape of the workflow — the thing
 * the canvas exists to show — is buried in text. The tile inverts that. Colour
 * and drawing carry identity, the name and a single meta line carry the rest,
 * and everything else is a badge, a chip, or nothing at all.
 *
 * ## Geometry is constant
 *
 * 60×60, radius 18, in every single state (down from 72, and selection
 * no longer scales — "Workflow Canvas 03" is the literal form here, see the
 * design's "three decisions"). Run outcomes swap the border *colour
 * and width* within the same box; selection swaps the border colour and adds a
 * ring shadow. Nothing here ever changes layout size, so the label stack below
 * never reflows and a row of tiles never shifts as a run walks through it.
 *
 * ## Badge corners — one badge per corner, fixed
 *
 *     top-left      pinned (always visible — pinning changes what a test run
 *                   does, so unlike the mock's hover-gated notes badge it
 *                   cannot be hover-gated)
 *     top-right     run status — a 19px disc carrying the outcome as a glyph
 *                   (spinner · ✓ · ! · –), or the quiet 13px "ready" dot
 *                   before a run.: colour is never the only signal.
 *     bottom-right  lint / warning — the TriangleAlert glyph itself, inset
 *                   from the tile edge (no filled circle, no knockout
 *                   border). Status owns the circular-dot vocabulary;
 *                   doubling it here for a sentence-long lint made the
 *                   corner read as a second status chip.
 *     bottom-left   note — a small `StickyNote` badge when `instance.note` is
 *                   non-empty, title/aria-label carry the note text
 *                   itself rather than a generic label (there is no separate
 *                   surface to read the full note from except the inspector).
 *
 * Trigger health is the one signal that is *not* a corner badge — it is a
 * status dot inline after the name, because it describes the trigger's
 * standing over time rather than this run, and the corners are about this run.
 *
 * ## State precedence — exactly one state is active
 *
 *     running > errored > selected > succeeded > queued > skipped > hover > idle
 *
 * A step that failed while selected reads as failed. Selection is recoverable
 * information (you clicked it, you know); a failure is not. `queued` and
 * `skipped` sit *below* selection for the mirror-image reason: they are
 * the states you click a tile to ask about, so the ring has to survive them.
 * Lint is not a tile state — the TriangleAlert glyph carries it, and the border
 * stays the category ink (idle) or the run outcome (green / red). Painting lint
 * as a whole-tile `--warn` border made a flagged agent look like a different
 * kind of step.
 *
 * The state comes from `data.runState` — `run-graph.ts`'s whole-graph verdict,
 * not this step's own wire status, because `skipped` is a statement no single
 * step can make about itself. `data.runStatus` is still the wire's word and
 * still owns the live-only chrome (the elapsed ticker, the failure text).
 *
 * The `data.proposed` is the one thing that can pre-empt the list, and only in
 * its `added` form — a ghost tile has no run and no selection to compete with.
 * Its other three values are an outline and a tag laid *over* whatever the
 * precedence above decided, because a step the Composer wants to edit is still
 * a step that succeeded, failed, or is the one you have selected.
 *
 * ## Ports
 *
 * Unchanged in behaviour from the card: data ports (`main`/`error`) enter left
 * and leave right, `ai_*` cluster ports enter at the bottom and leave from the
 * top, accents from `PORT_COLORS`. Only the box they are anchored to changed.
 */

import { useNodeConnections, useStore, type NodeProps } from '@xyflow/react';
import { useQuery } from '@tanstack/react-query';
import { Layers, Pencil, Pin, Send, ShieldCheck, StickyNote, TriangleAlert } from 'lucide-react';
import { memo, useEffect, useState } from 'react';
import { Link } from 'react-router';

import { listFlows } from '../../lib/api/flows';
import { listKnowledgeBases } from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import { useCanvasActions } from './canvas-actions';
import { canvasTapProps, counterScaleStyle, useCanvasCounterScale } from './canvas-touch';
import type { CanvasNode, TamtreeNodeData } from '../convert';
import { isKnowledgeBound, knowledgeSubtitle } from '../knowledge-nodes';
import { formatStepDuration } from '../run/last-run';
import { waitingLabel } from '../run/run';
import { useNow } from '../../hooks/useNow';
import { isChildFlowStep, subflowSubtitle, type SubflowSummary } from '../subflow/subflow-nodes';
import { DATA_PORT_TYPES } from './ports';
import { tileFromStatus, type TileRunState } from '../run/run-graph';
import { splitTags, tileTags } from './tile-tags';
import { NodeLabelStack, NodeMetaLine } from './node-label';
import {
  LABEL_COLLAPSE_ZOOM,
  TILE_RADIUS,
  TILE_SIZE,
  tileFor,
  tileState,
} from './tiles';
import { badgeFor } from './tile-status-badge';
/* The tile, its label and its ports are **one drawing shared with the run
   map**, not a convention two components each follow — see `step-tile.tsx`.
   `PortHandle` is re-exported below because `SubflowGroupNode` has imported it
   from here for a while and the import path is not what this change is about. */
import { PortHandle, StepTile } from './step-tile';

export { PortHandle };
import { TONE_DOT, healthBadge } from '../trigger-health';

/** The trailing `+`'s distance from the tile's right edge, where its stub
 *  starts, and the height both sit at. Lifted off the centre line, where the
 *  output port is, to the upper part of the edge — below the corner status
 *  badge — so the port reads as its own control rather than the stub's start. */
const APPEND_GAP = 36;
const APPEND_STUB_FROM = 2;
const APPEND_Y = 18;

/** The *additive* marks, for the three states that sit on a tile that is
 *  really there. An `outline` rather than a border: the border is spoken for by
 *  the run outcome and the selection ring, and this has to be readable over
 *  both. It follows the tile's `borderRadius`, so it reads as a second edge of
 *  the same shape rather than a box drawn around it. */
const PROPOSAL_OUTLINE: Record<'edited' | 'removed' | 'applied', string> = {
  edited: 'outline-2 outline-dashed outline-compose outline-offset-4',
  removed: 'outline-2 outline-dashed outline-danger outline-offset-4',
  /* Solid and green: this one is not a proposal any more, it is the proof that
     what you approved is what landed. */
  applied: 'outline-2 outline-good outline-offset-4',
};

/** The tag above the tile. Four words for four states, all of them sparkled —
 *  the Composer's own mark, so "this is not something you did" needs no
 *  explaining. */
const PROPOSAL_TAG: Record<NonNullable<TamtreeNodeData['proposed']>, { text: string; className: string }> = {
  added: { text: '✦ Proposed', className: 'bg-compose-soft text-compose-ink' },
  edited: { text: '✦ Edits', className: 'bg-compose-soft text-compose-ink' },
  removed: { text: '✦ Removing', className: 'bg-danger-soft text-danger-ink' },
  applied: { text: '✦ Added', className: 'bg-good-soft text-good-ink' },
};

/** A corner badge. Each caller supplies its own `placement` (position, size,
 *  radius) as a literal Tailwind string — pinned is the mock's 22px/radius-7
 *  knockout, note is a 19px circle, lint is a 14px inset glyph with no
 *  chrome — so there is no shared geometry to derive from the corner alone.
 *
 *  `tooltip`, when given, layers a rich hover/focus bubble. Status dots keep
 *  the native `title` (their label is one word: Ready / Done / Failed);
 *  lint copy is a sentence, so the bubble is the only hover surface — a
 *  native `title` on the same element would fire a second OS tooltip on
 *  top of it. Reuses `components/ui/tooltip.tsx`'s markup rather than that
 *  component itself: `Tooltip` wraps its trigger in an extra `position:
 *  relative` span, which would split this badge's position/role/testable
 *  classes across two elements; kept to one element here so every existing
 *  query against the badge itself still resolves.
 *
 *  `chrome` (default true) is the knockout circle pin/note still use. Lint
 *  passes false so only the glyph shows. */
/** The tile's lint glyph, bottom-right. Exported so a crew member's tile
 *  (`MemberNode`) carries the same mark a step does. */
export function LintBadge({ message }: { message: string }) {
  return (
    <Badge
      placement="right-[4px] bottom-[4px] h-[14px] w-[14px]"
      role="alert"
      ariaLabel={message}
      tooltip={message}
      chrome={false}
      className="text-warn"
    >
      <TriangleAlert size={14} strokeWidth={2.2} aria-hidden />
    </Badge>
  );
}

function Badge({
  placement,
  className,
  title,
  role,
  ariaLabel,
  tooltip,
  chrome = true,
  children,
}: {
  placement: string;
  className: string;
  title?: string;
  role?: string;
  ariaLabel?: string;
  tooltip?: string;
  chrome?: boolean;
  children: React.ReactNode;
}) {
  const [tooltipOpen, setTooltipOpen] = useState(false);
  return (
    <span
      role={role}
      aria-label={ariaLabel}
      title={title}
      tabIndex={tooltip ? 0 : undefined}
      onMouseEnter={tooltip ? () => setTooltipOpen(true) : undefined}
      onMouseLeave={tooltip ? () => setTooltipOpen(false) : undefined}
      onFocus={tooltip ? () => setTooltipOpen(true) : undefined}
      onBlur={tooltip ? () => setTooltipOpen(false) : undefined}
      className={cn(
        'absolute z-[2] flex items-center justify-center',
        chrome && 'border-2 border-page',
        placement,
        className,
      )}
    >
      {children}
      {tooltip && (
        <span
          role="tooltip"
          className={cn(
            'glass pointer-events-none absolute bottom-[calc(100%+8px)] left-1/2 z-40 w-[220px] -translate-x-1/2 rounded-md border border-line-2 px-3 py-2.5 text-left text-xs leading-[1.45] font-normal text-ink shadow-pop transition-[opacity,transform] duration-[var(--fast)] [transition-timing-function:var(--ease)]',
            tooltipOpen ? 'translate-y-0 opacity-100' : 'translate-y-[3px] opacity-0',
          )}
        >
          {tooltip}
        </span>
      )}
    </span>
  );
}

/** The same 1s-resolution clock `RunChip` ticks the header with, scoped
 *  to one node — starts and stops with the step, not the component's own
 *  mount/unmount. */
function useTickingElapsed(startedAt: number | null | undefined): string | null {
  const active = startedAt != null;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return active ? formatStepDuration(Math.max(0, now - startedAt)) : null;
}

/**
 * The tile's name.
 *
 * Plain text, and only ever that. It used to turn into an input while the canvas
 * was in edit mode — a mode that has since gone, because its only two powers
 * (a click that opens the panel, a click that starts a rename) were both
 * reachable without it and both made a plain click on a busy canvas do something
 * the user had not asked for.
 *
 * Renaming lives in the step panel's header, which is the one rename path and
 * the place you already are when you are naming a step. A step's name **is** its
 * id, so committing one is a refactor of the whole definition; that is not a
 * thing to start by clicking a label.
 */
function TileName({
  name,
  collapsedInitial,
  tooltip,
}: {
  name: string;
  /** Zoomed out the tile shows one letter instead of the name. */
  collapsedInitial: string | null;
  tooltip?: string;
}) {
  return (
    <span
      title={tooltip}
      className={cn(
        'text-sm font-bold leading-none tracking-[-0.01em] text-ink',
        collapsedInitial !== null ? '' : 'truncate',
      )}
    >
      {collapsedInitial ?? name}
    </span>
  );
}

/* `id` is React Flow's, and it is deliberately not `data.instance.id`.

   For a step in the parent's own graph the two are the same string. For a step
   *projected into a frame* they are not: the node is `sub:{step}:{child}` while
   `data.instance` is the child's own record, carrying its bare id. Every canvas
   action is addressed in the *canvas's* namespace — `openNodePanel` parses the
   prefix to know which document a step belongs to, and `addAfterStep` the same —
   so a tile handing over `instance.id` names a node the canvas cannot find.

   That was a real defect twice over: the pencil on a step inside a frame looked
   dead (the panel reopened on whatever was selected before, which is often
   nothing), and `+` inside a frame took the parent branch and did nothing. The
   bare id is still the right thing for the *label* — it is what expressions
   reference — so `label` keeps it and only the actions changed. */
export const TamtreeNode = memo(function TamtreeNode({
  data,
  id: nodeId,
  selected,
}: NodeProps<CanvasNode>) {
  const {
    instance,
    manifest,
    runStatus,
    pinned,
    health,
    lintMessage,
    runError,
    runId,
    startedAt,
    entering,
    expansion,
    childDirty,
    proposed,
  } = data;
  const tile = manifest ? tileFor(manifest) : tileFor({ category: '', kind: 'action' });
  /* What the *graph* concluded, which is a superset of what the wire said.
     `runStatus` is still the wire's own word and still owns everything that is
     strictly about a live step — the elapsed ticker, the failure text, the link
     to the trace. `runState` owns what is drawn, because only the graph knows
     that a step with no row at all was skipped rather than simply untouched.
     Absent (a synthetic node, a test, an unmounted canvas) it falls back to the
     wire, which is exactly the old behaviour. */
  const runState: TileRunState = data.runState ?? tileFromStatus(runStatus);
  const state = tileState(runState, Boolean(selected), proposed);
  /* Only while this step is actually running — a step that already finished
     has no "elapsed" left to tick, whatever `startedAt` still holds. A later fix adds
     the second condition: nor does one whose stream is gone. A clock counting
     up off a connection that stopped delivering is the most literal form of
     stale state shown as current — it is *generating* new numbers from old
     news. It freezes; the run chip says why. */
  /* A suspended step is not "running for 14 min" — nothing runs while
     it waits. It says what it is waiting for and how long it has left, on a
     half-minute tick; a stale stream freezes it like the elapsed. */
  const waiting = runStatus === 'running' && !data.runStale ? (data.runWaiting ?? null) : null;
  const now = useNow(30_000);
  const waitingText = waiting ? waitingLabel(waiting, now) : null;
  // Two lines, what then how long: on one line the tile's 150px cut it to
  // "Waiting for callback · 61 m…", dropping the part that changes.
  const [waitingWhat, waitingLeft] = waitingText ? waitingText.split(' · ') : [];
  const elapsed = useTickingElapsed(
    runStatus === 'running' && !data.runStale && !waiting ? startedAt : null,
  );

  // Below `LABEL_COLLAPSE_ZOOM` the pill's text is unreadable anyway, so it
  // becomes a single letter. Subscribing to the transform here (rather than
  // threading zoom down from FlowCanvas) keeps the read local; React Flow's
  // store is already the source of truth and only re-renders on change.
  const zoom = useStore((store) => store.transform[2]);
  const collapsed = zoom < LABEL_COLLAPSE_ZOOM;
  // A control declared at 44px paints at `44 × zoom`, so at the ~0.65
  // `fitView` lands on in iPad portrait it is 28.6px — under the floor. The
  // control counter-scales; the tile does not, because the tile shrinking is
  // the whole point of zooming out.
  const counter = useCanvasCounterScale();
  const { onAddAfter, onEditNode } = useCanvasActions();

  // Only registered triggers carry health, so the dot's presence
  // is itself the "this is live" signal.
  const badge = health ? healthBadge(health) : null;
  // A KB-bound step names the base it is bound to — "indexes into
  // Support docs" is the fact somebody scanning a canvas needs. `enabled`
  // keeps a flow with no knowledge step from fetching the list at all; every
  // node that does want it shares one query, so a canvas of ten makes one
  // request.
  const bound = isKnowledgeBound(instance.type);
  const bases = useQuery({
    queryKey: ['knowledge-bases'],
    queryFn: listKnowledgeBases,
    enabled: bound,
  });
  const knowledge = bound
    ? knowledgeSubtitle(
        instance.type,
        instance.params.kb_id,
        new Map((bases.data?.items ?? []).map((kb) => [kb.id, kb.name])),
      )
    : null;

  // A child-flow step names the flow it runs and how big it is —
  // "Enrich leads · 7 steps". Until now the child's name was not on the canvas
  // at all, so a Loop was an anonymous tile. Same `enabled`-gated single-query
  // shape as the KB read above, and `['flows']` is the key
  // `LoopBodyReferenceControl` already uses, so this adds no request.
  const childFlow = isChildFlowStep(instance.type);
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows(), enabled: childFlow });
  const childFlows = flows.data
    ? new Map<string, SubflowSummary>(
        flows.data.items.map((item) => [
          item.id,
          { name: item.name, steps: item.step_count },
        ]),
      )
    : null;
  const subtitle = childFlow
    ? subflowSubtitle(instance.type, instance.params, childFlows)
    : knowledge
      ? { text: knowledge, tone: 'normal' as const }
      : null;

  /* The pill names the *instance*, not the type. Three "Set Fields" steps are
     distinguishable only by their ids — which are also what expressions
     reference (`$node("seed")`) — so the id is the useful label and the type
     is carried by the icon, the colour and the tooltip. The old card showed
     both, which is exactly the paragraph the tile is getting rid of. */
  const typeName = manifest?.display_name ?? instance.type;
  const label = instance.id;
  const tooltip = `${typeName} · ${instance.id}`;
  const { shown, overflow } = splitTags(tileTags(instance));

  /* The meta line — the mock's single quiet line under the name. Two
     things used to be separate pills (the KB/child-flow subtitle, the tag
     strip); now they're one line, joined ' · ', in the same 11px meta style —
     "the meta slot is a convergence, not a conflict" (the design). The
     danger tone belongs to the whole line when the subtitle carries it (a
     dangling child-flow reference), never to an individual tag. */
  const infoParts = [
    ...(subtitle ? [subtitle.text] : []),
    ...shown,
    ...(overflow.length > 0 ? [`+${overflow.length}`] : []),
  ];
  const infoLine = infoParts.length > 0 ? infoParts.join(' · ') : null;
  const infoTitle =
    overflow.length > 0
      ? [...(subtitle ? [subtitle.text] : []), ...shown, ...overflow].join(' · ')
      : infoLine;
  const infoDanger = subtitle?.tone === 'danger';

  const inputs = manifest?.inputs ?? [];
  const outputs = manifest?.outputs ?? [];
  const dataIn = inputs.filter((port) => DATA_PORT_TYPES.has(port.type));
  const aiIn = inputs.filter((port) => !DATA_PORT_TYPES.has(port.type));
  const dataOut = outputs.filter((port) => DATA_PORT_TYPES.has(port.type));
  // Only a step that can feed another one offers to add one after it. A
  // Respond to Webhook has no main output, and a `+` there would open a picker
  // whose every choice fails to connect.
  const hasMainOut = outputs.some((port) => port.name === 'main');
  const aiOut = outputs.filter((port) => !DATA_PORT_TYPES.has(port.type));
  // The trailing `+` only reads as unambiguous "and then…" on a true
  // dead end. `appendAfter` (what it calls) always *adds* an edge from
  // `main`, never reroutes an existing one — so once this step already has
  // somewhere to go, the trailing `+` and the mid-edge insert `+` on that
  // same connection would sit on top of each other implying the same
  // "continue the chain" action while actually doing two different things
  // (fan out a second branch vs. splice into the one that exists). Matches
  // the mock's own model, where the terminal `+` only ever appears on its
  // one true dead-end step.
  const mainConnections = useNodeConnections({ id: instance.id, handleType: 'source', handleId: 'out-main' });
  const isDeadEnd = mainConnections.length === 0;

  /* The visible way to expand a child flow in place. The context menu and
     the frame header's chevron do the same thing; a canvas that only reveals a
     feature to whoever guesses to double-tap has not shipped it — which is
     exactly the argument that made it safe for the panel to take the double-click away
     and give it to the panel.

     Lifted out of the JSX because it now has two homes: beside the pencil when
     there is one, and alone in the meta row when there is not. ≥44px on a
     coarse pointer, and `nodrag`/`nopan` so tapping it never starts a canvas
     gesture. */
  const expansionPill =
    expansion && !expansion.refused && !collapsed ? (
      <button
        type="button"
        aria-expanded={expansion.expanded}
        data-testid="subflow-expand"
        onClick={(event) => {
          event.stopPropagation();
          expansion.onToggle();
        }}
        // A tap never became a click inside the canvas — React Flow
        // preventDefaults the touch sequence to own panning.
        {...canvasTapProps(expansion.onToggle)}
        style={counterScaleStyle(counter, 'top center')}
        className="canvas-counter nodrag nopan pointer-events-auto flex items-center gap-1 rounded-sm bg-surface-2 px-[7px] py-[2px] text-xs font-medium text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:h-11 pointer-coarse:px-3"
      >
        {/* The glyph carries the "there is a workflow in here" half, so the pill
            says what it opens rather than only that it opens. "Expand" alone is
            true of a disclosure triangle on anything; a collapsed child-flow
            step needs to be legible as a container before anyone thinks to
            press it. */}
        <Layers className="h-3 w-3" aria-hidden />
        {expansion.expanded ? 'Collapse ▴' : 'Expand ▾'}
      </button>
    ) : null;

  return (
    /* The wrapper is exactly the tile. Everything below it is absolutely
       positioned and so contributes nothing to React Flow's measured node
       size — which is what keeps edges anchored to the tile's edges and keeps
       a long name from changing where a connection lands. */
    <div
      className={cn(
        'group relative',
        /* Outside the scope "Run from here" would touch. A dim, not a
           state — the tile keeps whatever it is already saying about its last
           run, and this is a transient answer to "what would that button do".
           On the wrapper rather than the tile box so the label and the badges
           fade with it; a tile at 35% under a full-strength name reads as a
           rendering fault rather than an explanation. */
        data.outOfScope && 'opacity-35 transition-opacity duration-short ease-standard',
        /* A step the proposal would delete. Dimmed on the wrapper, like
           the scope dim above, so its name goes with it — a full-strength
           label under a faded tile reads as a rendering fault. */
        proposed === 'removed' && 'opacity-55',
      )}
      style={{ width: TILE_SIZE, height: TILE_SIZE }}
    >
      {/* What the Composer is proposing here, said in words. The outline
          alone cannot distinguish "this step changes" from "this step goes",
          and the whole point of proposing is that the user can tell. */}
      {proposed && !collapsed && (
        <span
          className={cn(
            'pointer-events-none absolute left-1/2 z-[4] -translate-x-1/2 whitespace-nowrap rounded-full px-1.5 py-px text-xs font-bold tracking-wide',
            PROPOSAL_TAG[proposed].className,
          )}
          style={{ top: -20 }}
        >
          {PROPOSAL_TAG[proposed].text}
        </span>
      )}
      {/* "there is a workflow inside me", said by the shape rather than by
          a gesture. Two dashed rounded rects standing off behind the tile, so a
          loop, a sub-workflow and a crew step read as a *container* at a glance
          and at any zoom. This is what a child-flow step gains in exchange for
          double-click, which now opens its panel like every other node's.

          All three child-flow types, not only loop: they all contain a
          workflow, and a rule that fires on one of the three reads as a bug.

          Only on a **resolved** child. A dangling reference already speaks up
          in danger tone in the meta line, and drawing a container around
          nothing would contradict it.

          Kept below the label-collapse zoom, unlike every other adornment: down
          there you are reading the *shape* of the workflow, and that is exactly
          where a loop must not look like a plain step. Pure CSS off the tile's
          own category hue, no new data, and `pointer-events-none` so it can
          never eat a click meant for the tile.

          Opacities raised from 0.3/0.15 on 2026-08-22: at those values the
          stack was invisible against the canvas dot grid at anything but full
          zoom, so a collapsed loop read as an ordinary step and the one thing
          this decoration exists to say went unsaid. */}
      {/* This step's child flow has edits that are not on the server.
          Deliberately drawn even when the frame is *collapsed*, which is the
          case it exists for: collapsing hides the edits, and without a mark
          here there is nothing anywhere on screen saying unsaved work exists.
          It sits on the layered stack's own corner rather than taking a badge
          slot, because all four of those are spoken for. */}
      {/* Ask 5 — the way into a step's panel that does not require knowing about
          double-click. A bubble hung off the tile's outer top-left corner.

          It used to sit in the meta row beside the Expand pill, on the rule
          that all four tile corners were spoken for (pinned TL, run status TR,
          note BL, lint BR). Down there it read as part of the *label*, and on a
          child-flow step it shared a row with the Expand pill and had to be
          pulled out of the flow to stop shoving that pill off centre. On the
          corner it reads as belonging to the tile, which is what it acts on.

          The corners rule still holds — this is *outside* the box, where only
          the child-dirty dot lives (outer bottom-left). The one real collision
          is the pinned badge at `-left-[9px] -top-[9px]`, so when a step is
          pinned the pencil steps along the top edge instead of sitting on it: a
          control must not cover a state, and a state a decoration can hide is a
          state nobody trusts. */}
      {onEditNode && !collapsed && (
        <button
          type="button"
          data-testid="node-edit"
          aria-label={`Edit ${label}`}
          title={`Edit ${label}`}
          onClick={(event) => {
            event.stopPropagation();
            onEditNode(nodeId);
          }}
          // A tap never became a click inside the canvas — React Flow
          // preventDefaults the touch sequence to own panning.
          {...canvasTapProps(() => onEditNode(nodeId))}
          style={{
            left: pinned ? 16 : -10,
            top: -10,
            ...counterScaleStyle(counter, 'bottom right'),
          }}
          className={cn(
            'canvas-counter nodrag nopan pointer-events-auto absolute z-[6]',
            'flex size-[22px] items-center justify-center rounded-full',
            'border border-line bg-surface text-ink-2 shadow-pop',
            'hover:bg-hover hover:text-ink',
            'transition-opacity duration-short ease-standard',
            'pointer-coarse:size-11',
            selected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          )}
        >
          <Pencil className="h-3 w-3" aria-hidden />
        </button>
      )}
      {childDirty && (
        <span
          role="status"
          aria-label={`${label} has unsaved sub-workflow changes`}
          title="This sub-workflow has changes that aren’t saved yet."
          data-testid="child-dirty"
          className="pointer-events-none absolute z-[5] size-2 rounded-full bg-brand ring-2 ring-page"
          style={{ left: -11, bottom: -11 }}
        />
      )}

      {childFlow && subtitle?.tone === 'normal' && (
        <div
          aria-hidden
          data-testid="child-flow-stack"
          className="pointer-events-none absolute inset-0"
          style={{ color: tile.ink }}
        >
          {/* Each rect keeps the tile's corner curve at its own radius, so the
              stack reads as the same shape three times rather than as three
              shapes. Geometry and opacity travel together inline: they are one
              fact about how far back a layer stands. */}
          <span
            className="absolute border border-dashed border-current"
            style={{ inset: -4, borderRadius: TILE_RADIUS + 4, opacity: 0.55 }}
          />
          <span
            className="absolute border border-dashed border-current"
            style={{ inset: -9, borderRadius: TILE_RADIUS + 9, opacity: 0.3 }}
          />
        </div>
      )}
      {/* The run panel's row under the pointer, ringed on the
          canvas so a row and its step read as one thing. Outside the tile, like
          the stack, so it never covers the run-status border. */}
      {data.planHover && (
        <span
          aria-hidden
          data-testid="plan-hover-ring"
          className="pointer-events-none absolute z-[3] border-2 border-brand"
          style={{ inset: -6, borderRadius: TILE_RADIUS + 6 }}
        />
      )}
      <StepTile
        dataState={state}
        dataProposed={proposed}
        title={tooltip}
        state={state}
        ink={tile.ink}
        type={instance.type}
        manifest={manifest}
        className={cn(
          /* The halo is an assertion that something is happening *right
             now*, so it is kept out of `STATE_CLASS` and applied only while the
             stream is actually delivering. With the connection down the border
             colour stays — that is still the last thing we were told — and the
             animation stops making a claim nobody can back. */
          state === 'running' && !data.runStale && 'tamtree-tile-running',
          /* Additive, so the tile underneath keeps saying whatever it was
             already saying about the run and the selection. */
          proposed && proposed !== 'added' && PROPOSAL_OUTLINE[proposed],
          /* The entrance scales *this* box, never the wrapper. React Flow
             measures each handle's offset inside the node element, so a
             transform on anything the handles sit inside is measured along
             with them — and a tile caught mid-entrance anchors its edges
             inside itself, permanently. The handles are siblings of this box,
             so they are out of its way. */
          entering && 'tamtree-tile-in',
        )}
      >

        {/* -- badges: one per corner, ever (see header) -------------------- */}
        {pinned && (
          <Badge
            placement="-left-[9px] -top-[9px] h-[22px] w-[22px] rounded-sm"
            title={
              manifest?.kind === 'trigger'
                ? 'Test runs start with this pinned payload'
                : 'Test runs reuse this step’s pinned output'
            }
            ariaLabel="Pinned"
            role="img"
            className="border-page bg-surface text-ink-3"
          >
            <Pin size={11} strokeWidth={2} aria-hidden />
          </Badge>
        )}
        {/* Edited since the run on screen — its result,
            and everything after it, is no longer what the flow would do. The
            bottom-left corner, the one no other badge uses. */}
        {data.changedSinceRun && (
          <Badge
            placement="-left-[9px] -bottom-[9px] h-[22px] w-[22px] rounded-sm"
            title="Changed since this run: its output is not what it would do now"
            ariaLabel="Changed since this run"
            role="img"
            className="border-page bg-surface text-warn-ink"
          >
            <span aria-hidden="true" className="text-xs font-[750]">⟳</span>
          </Badge>
        )}
        {/* One badge, chosen from the *graph's* verdict rather than from
            the wire's status — which is what lets `skipped` have a badge at
            all, since nothing on the wire ever reports it. `queued` gets
            none: the dashed tile already says "not yet", and a badge on every
            step ahead of the frontier would turn a running canvas into a wall
            of markers. The "Ready" dot survives as `idle`'s. */}
        {/* Never on a ghost — a step that is not there yet has no run to
            report, and "Ready" on a proposal claims it is part of the flow. */}
        {proposed !== 'added' &&
          /* With no run on screen, the step's last
             attempt is what the corner reports — tested or not. */
          (runState === 'idle' && data.buildState === 'tested'
            ? badgeFor('succeeded', { label: 'Tested' })
            : runState === 'idle' && data.buildState === 'failed'
              ? badgeFor('failed', { label: 'Test failed' })
              : badgeFor(runState))}
        {lintMessage && <LintBadge message={lintMessage} />}
        {/* The note affordance the header long reserved this corner for. */}
        {instance.note && (
          <Badge
            placement="-left-[9px] -bottom-[7px] h-[19px] w-[19px] rounded-full"
            title={instance.note}
            ariaLabel={`Note: ${instance.note}`}
            role="img"
            className="border-page bg-surface text-ink-3"
          >
            <StickyNote size={11} strokeWidth={2} aria-hidden />
          </Badge>
        )}
      </StepTile>

      {/* The trailing `+`: add the next step from the step it follows.
          Adding became `+`-driven, but every `+` was a *global* one — the
          floating Add step, ⌘K, an edge's insert — and the anchor was
          whatever happened to be selected. On a canvas with a branch that is
          a guess. Here the anchor is the tile you pressed, so "and then…" is
          one gesture from the step you are reading. Gated to `isDeadEnd`
          (see above) — this is the mock's actual "terminal +", not a
          generalised one, once it got an always-on treatment that a
          "works on any step" reading collided with the mid-edge insert `+`
          the moment a step already had somewhere to go.

          Dashed, brand-tinted and breathing, always visible on a
          dead end — reversing the call to keep it hover/selection-
          revealed and static. That call was chrome-diet caution about
          animating at rest; the user has since asked for the mock's
          treatment back explicitly, so this is no longer a judgement call.
          Size stays the deviation (28px / 44px on coarse pointers, not
          the mock's literal 22px) — under the touch floor is still under the
          touch floor regardless of what asked for the pixel back. Counter-
          scaled like every other canvas control.

          Stood off on a dashed stub, *above* the port rather than beside it.
          At 10px the `+` and its pulse ring sat on top of the output port, so
          the two read as one control: people took the port for part of the
          button, a drag started a few pixels too far right pressed the `+`
          instead, and nothing said the port could be dragged to a step that
          already exists. On the centre line, even a stub still read as the
          port's own line. So the `+` leaves from the upper part of the edge,
          and the port keeps the centre to itself (still hover-revealed, like
          every port). Dashed and brand-tinted like the
          button, and inert, so a drag from the port is never caught by it. */}
      {onAddAfter && hasMainOut && isDeadEnd && !collapsed && (
        <span
          aria-hidden
          data-testid="add-after-stub"
          className="pointer-events-none absolute z-[3] border-t-[1.5px] border-dashed border-[color-mix(in_srgb,var(--brand)_45%,transparent)]"
          style={{
            left: TILE_SIZE + APPEND_STUB_FROM,
            width: APPEND_GAP - APPEND_STUB_FROM,
            top: APPEND_Y - 0.75,
          }}
        />
      )}
      {onAddAfter && hasMainOut && isDeadEnd && !collapsed && (
        <button
          type="button"
          data-testid="add-after"
          aria-label={`Add a step after ${label}`}
          title={`Add a step after ${label}`}
          onClick={(event) => {
            event.stopPropagation();
            onAddAfter(nodeId);
          }}
          {...canvasTapProps(() => onAddAfter(nodeId))}
          style={{
            left: TILE_SIZE + APPEND_GAP,
            top: APPEND_Y - 14,
            ...counterScaleStyle(counter, 'left center'),
          }}
          className={cn(
            'canvas-counter nodrag nopan absolute z-[4] flex size-7 items-center justify-center rounded-full',
            'border-[1.5px] border-dashed border-[color-mix(in_srgb,var(--brand)_45%,transparent)]',
            'bg-surface text-brand shadow-[0_3px_8px_-4px_rgba(var(--brand-rgb),.5)]',
            'hover:bg-hover',
            'pointer-coarse:size-11',
            'tamtree-breathing tamtree-terminal-ring',
          )}
        >
          <span className="text-base leading-none">+</span>
        </button>
      )}

      {/* -- the name, as plain text below the tile ------------------------ */}
      {/* The stack's geometry moved to `node-label.tsx` when the crew
          member became a tile too. Two label stacks agreeing by coincidence is
          how the three-colours bug happened. */}
      <NodeLabelStack>
        {/* Plain text, no pill — "Workflow Canvas 03"'s name treatment
            taken literally (no background, no border). The trigger-health
            dot used to live inside the pill next to the name; it still sits
            right after it, just without the pill around either. */}
        <span className="flex max-w-[150px] items-center gap-1">
          {/* Zoomed out, the name is unreadable — so it says one letter and the
              tiles carry the shape of the workflow on their own. */}
          <TileName
            name={label}
            collapsedInitial={collapsed ? label.charAt(0) : null}
            tooltip={tooltip}
          />
          {badge && !collapsed && (
            <span
              role="status"
              aria-label={`Trigger: ${badge.label}`}
              title={badge.tooltip}
              className={cn('h-2 w-2 shrink-0 rounded-full', TONE_DOT[badge.tone])}
            />
          )}
        </span>

        {/* Step Workbench: this step ran as a dry run, so what it handed on
            is a placeholder — no response, no file. Said under the name, not
            in a corner (all four are taken), with a glowing shield so a run
            that "failed at the S3 upload" reads as "nothing was fetched
            upstream" at a glance. Collapsed, only the shield stays. */}
        {data.runDryRun && (
          <span
            role="img"
            aria-label="Ran as a dry run: nothing was sent"
            title="Ran as a dry run: it built its request and sent nothing, so its output is a placeholder"
            data-testid="tile-dry-run"
            className="inline-flex max-w-[150px] items-center gap-1 rounded-full bg-dry-run-soft px-[7px] py-[1px] text-xs font-semibold text-dry-run-ink"
          >
            <ShieldCheck className="tamtree-dry-run-glow h-3 w-3 shrink-0 text-dry-run" aria-hidden />
            {!collapsed && 'Dry run'}
          </span>
        )}

        {/* The other outcome — this step sent for real. Quiet on
            purpose: sending is what a step is for; the chip is there so the
            canvas states both outcomes, not only the dry one. */}
        {data.runSent && (
          <span
            role="img"
            aria-label="Sent for real"
            data-testid="tile-sent"
            className="inline-flex max-w-[150px] items-center gap-1 rounded-full bg-surface-2 px-[7px] py-[1px] text-xs font-semibold text-ink-2"
          >
            <Send className="h-3 w-3 shrink-0 text-danger" aria-hidden />
            {!collapsed && 'Sent'}
          </span>
        )}

        {/* Why this step will not expand, in place of the pill. An affordance
            that does nothing reads as broken, so the pill is replaced rather
            than disabled. */}
        {expansion?.refused && !collapsed && (
          <span className="max-w-[150px] truncate rounded-sm bg-warn-soft px-[7px] py-[2px] text-xs font-medium text-warn-ink">
            {expansion.refused}
          </span>
        )}

{expansionPill}

        {/* The meta slot. One line, chosen by precedence — (1) running
            → the ticking elapsed, mono + brand-ink; (2) otherwise → the
            last-run telemetry — plus at most one more line underneath it: (3)
            the subtitle and tags, joined ' · '. A convergence, not a
            conflict: this is exactly the line the mock already draws under
            every node's name. */}
        {waitingText && !collapsed && (
          <span
            role="status"
            title={waitingText}
            className="flex max-w-[150px] flex-col text-xs font-semibold leading-tight"
            style={{ color: 'var(--brand-ink)' }}
          >
            <span className="truncate">{waitingWhat}</span>
            {waitingLeft && (
              <>
                {/* Read as one sentence by screen readers and text matchers. */}
                <span className="sr-only"> · </span>
                <span className="truncate tabular-nums">{waitingLeft}</span>
              </>
            )}
          </span>
        )}

        {elapsed && !collapsed && (
          <span
            role="status"
            aria-label={`Running for ${elapsed}`}
            className="max-w-[150px] truncate text-xs font-semibold tabular-nums"
            style={{ fontFamily: 'var(--font-mono)', color: 'var(--brand-ink)' }}
          >
            {elapsed}
          </span>
        )}

        {/* This step's last finished-run telemetry — "ran 2m ago · 180ms ·
            $0.002". History only: suppressed while this session's own run is
            actively running this node (the running elapsed above owns the
            slot then), and returns the moment it stops. Selection-driven
            first, same `opacity-100`/`group-hover` split as the trailing `+`
            — a tablet's tap selects; a mouse can also just hover. */}
        {!elapsed && !waitingText && data.lastRun && !collapsed && runStatus !== 'running' && (
          <span
            role="status"
            title={data.lastRun.label}
            className={cn(
              'max-w-[150px] truncate text-xs font-semibold tabular-nums',
              'transition-opacity duration-short ease-standard',
              data.lastRun.tone === 'danger' ? 'text-danger-ink' : 'text-ink-3',
              selected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
            )}
          >
            {data.lastRun.label}
          </span>
        )}

        {/* The KB a knowledge step is bound to, the flow a child-flow step
            runs, and the derived tags — one quieter line, folded together
            rather than a stack of separate chips. Which base this step reads
            or writes, or which child it runs, is not derivable from anything
            else on screen. A dangling child reference is the one state that
            speaks up in danger tone; it will not resolve itself. */}
        {infoLine && !collapsed && (
          <NodeMetaLine
            title={infoTitle ?? infoLine}
            className={infoDanger ? 'text-danger-ink' : undefined}
          >
            {infoLine}
          </NodeMetaLine>
        )}

        {/* A failure states itself on the canvas rather than in a tooltip: the
            whole point of a red tile is that you then need to know *what*, and
            hunting for it in a hover is the worst version of that. Deliberately
            not mirrored as field-level highlighting in the inspector — one
            error surface, not two. */}
        {runStatus === 'failed' && runError && !collapsed && (
          <span className="pointer-events-auto max-w-[250px] rounded-btn border border-danger-soft bg-danger-soft px-[10px] py-[6px] text-center">
            <span className="block text-xs font-semibold leading-[1.4] text-danger-ink">
              {runError}
            </span>
            {runId && (
              <Link
                to={`/runs/${runId}`}
                className="mt-1 inline-block text-xs font-bold text-danger hover:underline"
              >
                Open trace →
              </Link>
            )}
          </span>
        )}
      </NodeLabelStack>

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
      {dataOut.map((port, index) => (
        <PortHandle
          key={`out-${port.name}`}
          port={port}
          index={index}
          count={dataOut.length}
          direction="out"
          /* Was `dataOut.length > 1` — a gate's `approved`/`rejected`
             rendered here *and* as the mid-edge chip (`DataEdge.tsx`,
             `edgePortLabel`), doubled up right next to the tile. The
             mid-edge chip already carries the same text, so this one goes;
             the user's instruction was explicit: "remove the ones near the
             node, keep the newly added ones." */
          labeled={false}
          ink={tile.ink}
        />
      ))}
      {aiIn.map((port, index) => (
        <PortHandle
          key={`in-${port.name}`}
          port={port}
          index={index}
          count={aiIn.length}
          direction="in"
          labeled={aiIn.length > 1}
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
