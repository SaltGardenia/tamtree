/**
 * Where the editor's side panel sits, and who is in it.
 *
 * The node inspector is a **docked column**. With a step selected it takes its
 * own grid track on the right and everything else — toolbar, canvas, the rail
 * above it — is pushed left to make room for it. Nothing is laid over the
 * workflow: the canvas keeps every pixel the panel is not using, stays live,
 * and re-fits into the narrower column instead of hiding under a sheet.
 *
 * This replaces workflow-v3 the *expanded* panel, which covered the editor
 * and left an 88px peek of canvas down the left edge. The peek was meant to say
 * "there is a workflow under this"; in practice a panel wide enough to swallow
 * the canvas made configuring one step feel like leaving the workflow, which is
 * the complaint itself raised against Make's modal dialogs. A column you
 * can see the whole graph beside says the same thing without the trade.
 *
 * `sidePanelOccupant` is the one place that decides which of the cell's
 * occupants (node inspector, member inspector, agent config) holds it, because
 * two callers need the same answer for different reasons: `EditorSidePanel`
 * renders that occupant, and `FlowCanvas` sizes the grid's right track from it.
 *
 * **: the chat dock is no longer one of those occupants.** The Composer sits
 * in its own track down the *left* of the editor, which is where the prototype
 * always had it, and the two panels no longer take turns holding one cell. That
 * was not a cosmetic swap: sharing the right cell is what made "aim a context
 * chip at a step, then read that step's fields while you describe the change"
 * unreachable — selecting the step was what closed the Composer you were typing
 * into. On opposite edges they simply coexist, and the canvas keeps whatever is
 * between them. `editorGridColumns` is the one place that arithmetic lives.
 */

/** The inspector's width: about three tenths of the screen, floored and capped.
 *  A step's form is a column of labelled fields with code editors, key/value
 *  rows and schema builders among them — below ~360px those stop fitting, and
 *  past ~560px a text input runs so far from its label that the extra width
 *  costs more than it gives.
 *
 *  The floor is that 360px plus `FLOAT_INSET_PX` on both sides: the panel is a
 *  card floating inside this box, so the box is always wider than the form it
 *  carries. Floor the box at the form's own minimum instead and the gutter eats
 *  into it, which is how a "minimum" quietly stops being one.
 *
 *  `vw`, not `%`: the panel sits in an `auto` grid track that is sized *by* the
 *  panel, so a percentage width would be resolving against the thing it is
 *  deciding. The viewport is the fixed reference — and a share of the screen is
 *  what this is meant to be. */
/** The one gutter every floating thing in the editor keeps: the step panel's
 *  card, the focus-mode toolbar pills, the identity pill, the banners, and the
 *  minimap and zoom bar in the far corner. They are all objects laid on the
 *  same ground, so one of them sitting 24px in while the rest sit 12px in reads
 *  as a mistake rather than as emphasis.
 *
 *  It is measured to the *card*, not to the box the card floats in — the card
 *  is the object, and its positioning box is a device. That is why the callers
 *  that clear the panel subtract this from `--inspector-w` (the box's width)
 *  rather than adding it.
 *
 *  The width floor is derived from it too, so a wider gutter can never eat into
 *  the form's own minimum. */
export const FLOAT_INSET_PX = 12;

/** The gutter as the utilities that draw it — Tailwind needs the literals. */
export const FLOAT_INSET_CLASS = 'p-3';
export const FLOAT_TOP_CLASS = 'top-3';
export const FLOAT_BOTTOM_CLASS = 'bottom-3';

/** The narrowest and widest the *form* is designed to work at. The panel box's
 *  own bounds are these plus the gutter on both sides — see above. */
export const INSPECTOR_FORM_MIN_PX = 360;
export const INSPECTOR_FORM_MAX_PX = 560;

/** The widest the form goes when the *user* asks for it.
 *
 *  Deliberately past `INSPECTOR_FORM_MAX_PX`, and the gap between the two is
 *  the point: 560px is the widest the layout will choose **for** you, 700px is
 *  the widest you may ask for. The 560 cap exists because a text input dragged
 *  far from its label costs more than the width gives — that is an argument
 *  about a *column of labelled fields*, and it is still right for the width
 *  nobody picked. It is not an argument about a Code step, whose panel is now
 *  a code editor with a status bar under it, and where 700px is the
 *  difference between reading a line and wrapping it.
 *
 *  So: automatic stays conservative, explicit is allowed to be wider. A
 *  preference nobody set should not be the widest thing on the screen; one
 *  someone dragged to should be exactly what they dragged to. */
export const INSPECTOR_FORM_DRAG_MAX_PX = 700;

/** What the canvas keeps no matter how far the grip is dragged. A panel is a
 *  thing laid *on* a workflow, and past this there is no workflow left under
 *  it — the drag has quietly become a full-screen form, which is the modal
 *  this whole layout exists to avoid. It also does the job `clampDrawerHeight`
 *  does for the drawer: a width dragged on a 27" monitor has to still open
 *  something on a laptop, and this is what makes the remembered number safe to
 *  restore anywhere. */
export const CANVAS_MIN_PX = 480;

export const INSPECTOR_MIN_PX = INSPECTOR_FORM_MIN_PX + 2 * FLOAT_INSET_PX;
export const INSPECTOR_MAX_PX = INSPECTOR_FORM_MAX_PX + 2 * FLOAT_INSET_PX;
export const INSPECTOR_DRAG_MAX_PX = INSPECTOR_FORM_DRAG_MAX_PX + 2 * FLOAT_INSET_PX;
export const INSPECTOR_VW = 30;

/** The width as the utility that applies it, via the `--inspector-w` custom
 *  property `editor/tokens.css` defines. The property rather than the literal
 *  because two things need the same number and neither can read the other: this
 *  class, and the drawer keyframe that opens from zero to it — a keyframe
 *  cannot interpolate to a value it does not name.
 *  `inspector-layout.test.ts` holds the CSS declaration to these constants. */
export const INSPECTOR_WIDTH_CLASS = 'w-[var(--inspector-w)]';

/** The run plan dock's own width. It floats over the canvas like the
 *  inspector but no longer shares its width: a step opens in the full-width
 *  workbench now, so the inspector's (dragged, remembered) width says nothing
 *  about the plan, and its 384px floor squeezed the plan's three header
 *  fields and its rows. Nothing measures the dock, so a literal clamp will do.
 *  Spelled out: Tailwind only compiles class names it can read whole. */
export const RUN_PLAN_WIDTH_CLASS = 'w-[clamp(440px,34vw,600px)]';

/** The drawer opening from nothing. A transition cannot animate an element that
 *  mounts already open, so arrival is a keyframe and every later open/close is
 *  the `transition-[width]` beside it — two mechanisms, one motion.
 *
 *  On `--motion-duration-short`, which is the token that names this exact job
 *  ("popup, tooltip, inspector swap"). It was `moderate` (350ms), and with the
 *  canvas waiting for the drawer before framing the step, opening the panel
 *  cost 550ms before anything settled. The canvas now moves *with* the drawer
 *  rather than after it, and at 200ms the whole thing lands in a single beat. */
export const INSPECTOR_DRAWER_CLASS =
  'animate-[inspectorDrawerIn_var(--motion-duration-short)_var(--motion-easing-standard)]';

/** The widest the grip may drag to on *this* viewport: the drag ceiling, or
 *  whatever is left once the canvas has kept its minimum, whichever is less —
 *  and never below the floor, so a window too narrow for both does not invert
 *  the range and hand back a ceiling under the floor. */
export function inspectorDragMaxPx(viewportWidth: number): number {
  return Math.max(INSPECTOR_MIN_PX, Math.min(INSPECTOR_DRAG_MAX_PX, viewportWidth - CANVAS_MIN_PX));
}

/** Keep a dragged width inside the bounds this viewport allows. Also the guard
 *  on what comes back from storage — a width remembered on a wide monitor has
 *  to still leave a canvas on a laptop, and `viewportWidth` is the only thing
 *  that knows which of those we are on now.
 *
 *  A non-number falls back to the settled width rather than to the floor: it
 *  means "nothing usable was remembered", and the answer to that is the layout
 *  nobody dragged, not the narrowest one. */
export function clampInspectorWidth(width: number, viewportWidth: number): number {
  if (!Number.isFinite(width)) return inspectorWidthPx(viewportWidth);
  return Math.min(inspectorDragMaxPx(viewportWidth), Math.max(INSPECTOR_MIN_PX, Math.round(width)));
}

/** The width a drag on the panel's **left** edge lands on: the panel is
 *  anchored right, so leftwards is wider — the sign flip that makes this a
 *  different function from `codeHeightFromDrag` rather than a shared one. */
export function inspectorWidthFromDrag(
  startWidth: number,
  startX: number,
  currentX: number,
  viewportWidth: number,
): number {
  return clampInspectorWidth(startWidth - (currentX - startX), viewportWidth);
}

/** The inspector's width for a given viewport width: what the user dragged it
 *  to, or — for `null`, which is "never dragged" — the CSS `clamp` above, in
 *  JS.
 *
 *  The canvas needs this number at the instant a step is selected: it frames
 *  that step against the width it is *about* to have, so that the pan can run
 *  alongside the drawer instead of queueing behind it. Measuring the panel
 *  would measure a drawer mid-slide and answer for a layout that is gone a
 *  frame later; a pure function of the viewport is the one form of that number
 *  which is already true before the motion starts. A dragged width keeps that
 *  property — it is settled before the panel opens, not measured off it. */
export function inspectorWidthPx(viewportWidth: number, dragged?: number | null): number {
  if (dragged != null) return clampInspectorWidth(dragged, viewportWidth);
  const share = (viewportWidth * INSPECTOR_VW) / 100;
  return Math.min(INSPECTOR_MAX_PX, Math.max(INSPECTOR_MIN_PX, share));
}

/** The insert-data dock's own width (design spec the `dock` frame): a
 *  column to the left of the inspector, Code step/⌘E-workspace-only and only
 *  at `usePickerFrame`'s `DOCK_AT_OR_ABOVE_PX` (1280px) floor. Sized like the
 *  Composer's own pipeline dock (`CHAT_DOCK_PX`) rather than the narrower
 *  380px popover: the popover is content people dismiss after one pick, the
 *  dock is meant to sit open beside a code editor for a whole session, and
 *  380px of that reads as cramped once the star/type/sample columns are
 *  competing with the code for the same 1280px window `INSPECTOR_MAX_PX`
 *  already claims a third of. */
export const DOCK_WIDTH_PX = 320;

/** What the dock costs the canvas beyond the inspector's own width — its
 *  width plus one `FLOAT_INSET_PX` gutter, the same gutter the inspector's
 *  card keeps from the box it floats in (`FLOAT_INSET_CLASS`). Zero when the
 *  dock is closed, so a caller who never opens it (every caller before this
 *  phase) computes exactly what it always computed — the "off by default"
 *  half of the plan's Risks note. */
export function insertPickerDockInsetPx(dockOpen: boolean): number {
  return dockOpen ? DOCK_WIDTH_PX + FLOAT_INSET_PX : 0;
}

/**
 * The width the canvas has to frame a selected step against — `FlowCanvas`'s
 * own "frame the step" `getViewportForBounds` call, extracted so the
 * arithmetic is a pure function with a test rather than four lines inlined at
 * the call site.
 *
 * `gridRight`/`boxLeft` come from `getBoundingClientRect()` (the editor
 * grid's right edge and the canvas wrapper's left edge) and already carry
 * whatever the Composer dock and any crew palette/right dock cost — they are
 * *measured*, not computed, which is exactly why this file's own comment
 * above (`inspectorWidthPx`) reads the inspector's width from a pure function
 * instead: measuring it mid-slide would answer for a layout that is a frame
 * from being replaced. The insert-data dock is the same kind of thing the
 * inspector is — sized by a constant, not by a rect a `ResizeObserver` is
 * still catching up to — so it is subtracted the same way: once, here,
 * **never** folded into `inspectorWidthPx`/`--inspector-w` itself. Doing that
 * would move the inspector card a second time for the same reason it moved
 * once already (`--inspector-w` is read by the card, the drawer keyframe, the
 * furniture row and the read-through strip's right inset — see this file's
 * header) — the "double-shifted canvas" the plan's Risks section warns about.
 */
export function canvasFitWidthPx(
  gridRight: number,
  boxLeft: number,
  viewportWidth: number,
  inspectorDragged: number | null,
  dockOpen: boolean,
): number {
  return (
    gridRight - inspectorWidthPx(viewportWidth, inspectorDragged) - insertPickerDockInsetPx(dockOpen) - boxLeft
  );
}

export type SidePanelOccupant =
  /** A selected crew member's inspector. */
  | 'member'
  /** The node inspector, with a step selected — the floating step panel. */
  | 'node'
  /** Nothing. The right edge is canvas, and the canvas runs to it. */
  | 'none';

export interface SidePanelState {
  selectedMember: boolean;
  /** A pipeline/crew step is selected. */
  selectedNode: boolean;
}

/** Who holds the right-hand cell right now. Priority order, highest first:
 *  a selected member, a selected step — and otherwise nobody.
 *
 *  The "select a step" placeholder went along with the chat occupant. It
 *  existed to keep a cell that was reserved anyway from sitting visibly empty;
 *  with the Composer moved to the left the cell is not reserved at all, and an
 *  empty state you have to build a track for is a wall where canvas should be.
 */
export function sidePanelOccupant(state: SidePanelState): SidePanelOccupant {
  if (state.selectedMember) return 'member';
  if (state.selectedNode) return 'node';
  return 'none';
}

/** True when the inspector holds the cell with a step selected — the step
 *  panel, which floats over the canvas at `INSPECTOR_WIDTH_CLASS` rather than
 *  taking a track, and can be closed. */
export function isStepInspector(occupant: SidePanelOccupant): boolean {
  return occupant === 'node';
}

/** The Composer's own track. Narrower than the crew dock below because a
 *  pipeline's Composer is a transcript and a prompt box — no tab strip, no
 *  member cards — and 320px is where its change rows stop wrapping. */
export const CHAT_DOCK_PX = 320;

/** The same dock on a crew, where it carries the **Build | Test** tab strip and
 *  a Test transcript of full agent turns. The extra 60px is that tab row's
 *  keep and the width those turns need to not read as a column of fragments. */
export const CHAT_DOCK_CREW_PX = 380;

/** The collapsed rail: the icon, the vertical label and the in-flight dot. A
 *  track rather than zero, so opening the dock moves the canvas by exactly the
 *  dock's width and not by a hair more. */
export const CHAT_RAIL_PX = 52;

/* `PALETTE_PX = 240` stood here — the crew node palette's own track, between
   the Composer and the canvas. The canvas rework deleted the column: a crew adds from the
   same catalogue dialog a pipeline does, so there is nothing to drag *onto* the
   graph and nothing to reserve 240px for. The canvas is that much wider at
   every width. */

/** The track the crew right dock takes — member inspector and agent config
 *  facet — as the CSS width, not a number: it is `--inspector-w`, the very
 *  property the floating step panel is drawn at.
 *
 *  It used to be a flat `380px`, and before it was picked from `dockOpen`
 *  alone, which is what made a collapsed Composer squeeze the agent-config
 *  drawer into a 40px track it then overflowed. A later change broke the tie to the dock;
 *  this breaks the last of it. **These panels are inspectors, not the dock**,
 *  and the dock's open/collapsed preference has no business sizing them: the
 *  question "how wide does a column of labelled fields read at" already has an
 *  answer in this file, and 380px was a second, quieter copy of it that
 *  happened to sit 4px *under* the 384px floor the clamp itself defines.
 *
 *  Accepted consequence: with the Composer open these panels widen from 380px
 *  to `--inspector-w` (~540px at 1800px). That is the width the step panel
 *  beside them has always had — the two are the same kind of object, and
 *  makes them the same drawing.
 *
 *  A `var()` rather than a literal for the same reason `INSPECTOR_WIDTH_CLASS`
 *  is: a width the reader has dragged lives on that property, so a track that
 *  names it follows the drag without this function hearing about it. */
export const RIGHT_DOCK_TRACK = 'var(--inspector-w)';

export interface EditorGridState {
  /** The Composer dock is open rather than collapsed to the rail. */
  chatDockOpen: boolean;
  /** A crew — which now decides one thing only: the Composer dock carries the
   *  Build | Test tab strip and full agent turns, so it is wider. It used to
   *  add a whole palette track as well; see the note above `CHAT_DOCK_PX`'s
   *  neighbourhood. */
  crew: boolean;
  /** A real track down the right. Nothing takes one at present: the step
   *  panel and the member drawer float over the canvas. */
  rightDock: boolean;
  /** No dock is mounted at all — a viewed run on a pipeline has no Composer
   *  and no crew chat (run view modes). Its track has to go with it: grid
   *  children are auto-placed, so a reserved track nobody fills is taken by
   *  the canvas, which is then squeezed into the dock's 52–400px. */
  noDock?: boolean;
}

/**
 * The editor grid's columns, left to right: Composer, canvas, (right dock).
 *
 * Built as a string rather than as a ladder of `grid-cols-[…]` classes. Three
 * independent inputs is eight arms, every one of them a literal that has to
 * stay in step with the constants above and with the collapsed rail's own
 * width — and Tailwind cannot compile an arbitrary value it does not see
 * spelled out, so the ladder could never have been generated anyway. One
 * function with one unit test is the honest shape of an eight-way answer.
 *
 * It is a *three*-track grid now, not four: deleted the crew palette,
 * which is the only thing `crew` ever added a column for. What `crew` still
 * decides is how wide the Composer's own track is.
 *
 * The canvas track is `minmax(0,1fr)`, never bare `1fr`: a grid item defaults
 * to `min-width:auto` and so refuses to shrink under its content, which is how
 * a wide graph used to push the docks off the edge instead of scrolling itself.
 */
/** The Composer column's width: what the step workbench drawer stays clear of. */
export function editorLeftTrackPx(state: Pick<EditorGridState, 'chatDockOpen' | 'crew'>): number {
  return state.chatDockOpen ? (state.crew ? CHAT_DOCK_CREW_PX : CHAT_DOCK_PX) : CHAT_RAIL_PX;
}

export function editorGridColumns(state: EditorGridState): string {
  const chat = state.chatDockOpen ? (state.crew ? CHAT_DOCK_CREW_PX : CHAT_DOCK_PX) : CHAT_RAIL_PX;
  const columns = state.noDock ? ['minmax(0,1fr)'] : [`${chat}px`, 'minmax(0,1fr)'];
  if (state.rightDock) columns.push(RIGHT_DOCK_TRACK);
  return columns.join(' ');
}
