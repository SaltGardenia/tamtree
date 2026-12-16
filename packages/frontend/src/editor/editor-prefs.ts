/**
 * What the editor remembers about how you like it (phase-4).
 *
 * Two preferences, two different scopes, and the difference is deliberate:
 *
 * - **The composer dock** is per user. Whether you want the AI composer beside
 *   your canvas is a fact about you, not about a workflow, and re-collapsing it
 *   on every flow you open would be the kind of memory that is worse than none.
 *   It opens on a first visit so the composer is discoverable, then obeys you.
 * - **Focus mode** is per user *per flow*. A twelve-step pipeline you are
 *   drafting wants the whole screen; a two-step flow you keep publishing wants
 *   the toolbar. Which one you are looking at is the thing that decides, so the
 *   flow id is part of the key.
 *
 * Both reads and writes are guarded: `localStorage` throws rather than returning
 * null under blocked cookies and in private-mode Safari, and a remembered
 * preference is worth less than an editor that renders (the `lib/ui/list-view.ts`
 * rule, same reasoning).
 */

import { useCallback, useEffect, useState } from 'react';

/* Type-only, and so erased at compile time: `crew-layout.ts` imports the two
   functions below, and a value import back would be a real cycle. */
import type { CrewLayout } from './canvas/crew-layout';

const DOCK_KEY = 'tamtree.editor.dock';
const FOCUS_PREFIX = 'tamtree.editor.focus.';
const RECENT_KEY = 'tamtree.editor.recent-steps';
const DRAWER_HEIGHT_KEY = 'tamtree.editor.drawer-h';
const CODE_HEIGHT_KEY = 'tamtree.editor.code-h';
const CODE_SPLIT_KEY = 'tamtree.editor.code-split';
const INSPECTOR_WIDTH_KEY = 'tamtree.editor.inspector-w';
const CREW_LAYOUT_PREFIX = 'tamtree.editor.crew-layout.';

/**
 * The keys **Reset layout** clears — the docks' sizes and open states, and
 * nothing else.
 *
 * Five independently draggable, independently persisted docks is five ways to
 * end up with a layout you cannot undo, and a dock dragged to nothing is
 * hardest to drag back precisely because it is now the thinnest target on the
 * screen. One button, every default.
 *
 * Two neighbours are deliberately **not** on this list:
 *
 * - **Focus mode.** Its default is *on*, so resetting it would hide the toolbar
 *   the Reset layout button lives on — a control that removes itself when
 *   pressed. It is also already reversible two ways (⌘. and a menu item), which
 *   is the thing a drag-resized dock is not.
 * - **Recently used steps.** A shortcut built from what you actually do, not a
 *   layout; wiping it is a different button nobody asked for.
 *
 * Anything that persists a dock size adds its key here *and* re-reads it on
 * `useLayoutReset` — a key cleared while a component holds the old value in
 * state resets the next reload rather than this press, which is not a reset.
 */
const LAYOUT_KEYS = [
  DOCK_KEY,
  DRAWER_HEIGHT_KEY,
  CODE_HEIGHT_KEY,
  CODE_SPLIT_KEY,
  INSPECTOR_WIDTH_KEY,
];

/** Subscribers that hold a layout value in React state and must snap back when
 *  it is cleared underneath them. A module-level set rather than props: the
 *  docks live in three different subtrees (canvas, side panel, run drawer) and
 *  the button that resets them lives in a fourth, above all of them. */
const layoutResetListeners = new Set<() => void>();

/**
 * Restore every dock to its default: clears the persisted sizes, then tells the
 * live ones to let go of what they are holding.
 *
 * Storage first, listeners second — a listener that re-reads its key must find
 * it already gone, or the reset lasts until the next render.
 */
export function resetEditorLayout(): void {
  try {
    for (const key of LAYOUT_KEYS) localStorage.removeItem(key);
  } catch {
    // storage unavailable: the live docks below still snap back
  }
  for (const listener of layoutResetListeners) listener();
}

/** Snap this dock back to its default whenever **Reset layout** is pressed. */
export function useLayoutReset(onReset: () => void): void {
  // The callback is re-created every render by most callers; subscribing to the
  // latest one each time keeps that from being a resubscribe storm's problem
  // while still never calling a stale closure.
  useEffect(() => {
    layoutResetListeners.add(onReset);
    return () => {
      layoutResetListeners.delete(onReset);
    };
  }, [onReset]);
}

/** How many steps the "Recently used" row carries. Six is one row of cards at
 *  the dialog's width, and a "recent" list long enough to scroll is a second
 *  catalogue to search rather than a shortcut. */
export const RECENT_STEPS_MAX = 6;

/**
 * Focus mode is the **landing state** (user decision, 2026-08-14, overriding
 * the plan's recommendation). Opening a workflow gives you the canvas and
 * two floating pills; ⌘. brings the chrome back, and that choice sticks for
 * this flow.
 *
 * The objection — that Publish, run state and autosave lose their home — is
 * answered by floating that cluster rather than hiding it, not by keeping a
 * 46px band reserved for it at all times.
 */
export const FOCUS_MODE_DEFAULT = true;

function read(key: string, fallback: boolean): boolean {
  try {
    const value = localStorage.getItem(key);
    return value === null ? fallback : value === '1';
  } catch {
    return fallback;
  }
}

function write(key: string, value: boolean): void {
  try {
    localStorage.setItem(key, value ? '1' : '0');
  } catch {
    // storage unavailable: the choice still applies for this editor session
  }
}

/** Whether the composer/inspector dock is open. Open on a first visit. */
export function readDockOpen(): boolean {
  return read(DOCK_KEY, true);
}

export function writeDockOpen(open: boolean): void {
  write(DOCK_KEY, open);
}

/**
 * How tall you last dragged the run drawer — per user, like the dock, and for
 * the same reason: how much room you want a run to take is a fact about how you
 * work, not about a particular workflow.
 *
 * Only the **docked** height is remembered. Expanded is a mode you enter to
 * read something and leave when you have read it, so a drawer that opened
 * full-screen tomorrow because it was full-screen today would be exactly the
 * memory that is worse than none. Callers clamp what comes back
 * (`clampDrawerHeight`): a height saved on a taller monitor must still open
 * something here.
 *
 * `null` for "never set", so the caller's default stays the caller's — a
 * sentinel number here would be a second place the default lives.
 */
export function readDrawerHeight(): number | null {
  try {
    const raw = localStorage.getItem(DRAWER_HEIGHT_KEY);
    if (raw === null) return null;
    const value = Number(raw);
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

export function writeDrawerHeight(height: number): void {
  try {
    localStorage.setItem(DRAWER_HEIGHT_KEY, String(Math.round(height)));
  } catch {
    // storage unavailable: the drag still applies for this editor session
  }
}

/** Forget the dragged height, so the drawer opens at the caller's default again.
 *  Back to `null` — "never dragged" — rather than to the default written
 *  down, which would put the default in a second place. */
export function clearDrawerHeight(): void {
  try {
    localStorage.removeItem(DRAWER_HEIGHT_KEY);
  } catch {
    // storage unavailable: nothing was remembered to forget
  }
}

/** A remembered positive number, or `null` for "never set" — the same contract
 *  `readDrawerHeight` states above, factored out once the code editor's height
 *  and the workspace's split became the third and fourth of these. Callers own
 *  their own defaults and their own clamps; storage only remembers. */
function readNumber(key: string): number | null {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return null;
    const value = Number(raw);
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

function writeNumber(key: string, value: number): void {
  try {
    localStorage.setItem(key, String(Math.round(value)));
  } catch {
    // storage unavailable: the drag still applies for this editor session
  }
}

function clearNumber(key: string): void {
  try {
    localStorage.removeItem(key);
  } catch {
    // storage unavailable: nothing was remembered to forget
  }
}

/**
 * How tall you last dragged the Code step's in-panel editor — per user,
 * like the drawer, and for the same reason: how much of the panel you want
 * given over to code is a fact about how you work, not about one step.
 *
 * Deliberately **not** per node. A flow with six Code steps would otherwise ask
 * you to size each of them, and the height you want is the height of the editor
 * you are looking at, not of the function inside it.
 */
export const readCodeHeight = () => readNumber(CODE_HEIGHT_KEY);
export const writeCodeHeight = (height: number) => writeNumber(CODE_HEIGHT_KEY, height);
export const clearCodeHeight = () => clearNumber(CODE_HEIGHT_KEY);

/** Where you last dragged the code workspace's divider, as a percentage of its
 *  width. A percentage, not a pixel column — see `code-layout.ts`. */
export const readCodeSplit = () => readNumber(CODE_SPLIT_KEY);
export const writeCodeSplit = (pct: number) => writeNumber(CODE_SPLIT_KEY, pct);
export const clearCodeSplit = () => clearNumber(CODE_SPLIT_KEY);

/**
 * How wide you last dragged the step inspector — per user, like every
 * other dock size here, and for the same reason: how much of the screen a
 * step's form is worth is a fact about how you work, not about one workflow.
 *
 * Pixels rather than the workspace split's percentage, and the difference is
 * the one `code-layout.ts` draws: the split divides a box that is always the
 * full editor, so a share survives a change of monitor. The inspector is a
 * *column of labelled fields* laid beside a canvas — the width it needs is the
 * width those fields read at, which is the same number of pixels on a laptop
 * as on a 27". What does not survive the move is the room left for the canvas,
 * and that is `clampInspectorWidth`'s job on the way back out, not storage's.
 *
 * `null` for "never dragged", so the viewport clamp stays the default rather
 * than being written down here as a second copy of itself.
 */
export const readInspectorWidth = () => readNumber(INSPECTOR_WIDTH_KEY);
export const writeInspectorWidth = (width: number) => writeNumber(INSPECTOR_WIDTH_KEY, width);
export const clearInspectorWidth = () => clearNumber(INSPECTOR_WIDTH_KEY);

/**
 * What this author reached for last in one catalogue, most recent first.
 *
 * Per user rather than per flow: "the six things I actually use" is a fact
 * about how someone builds, and the shortcut is worth most on a workflow they
 * have not opened before. Stored as opaque keys, never objects — a key that no
 * longer resolves (a plugin uninstalled since, an agent deleted) is dropped at
 * render time rather than pinned here, so the list cannot outlive what exists.
 *
 * **Keyed per catalogue**, which is why this takes a `key` rather than owning
 * one. A pipeline's habits and a crew's are different habits: six agents at the
 * top of the step picker would be six rows of noise, and the reverse is worse.
 * `CataloguePicker` passes its adapter's key straight through.
 */
export function readRecent(key: string): string[] {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((entry): entry is string => typeof entry === 'string');
  } catch {
    // Unreadable or corrupt: no shortcut beats a dialog that will not open.
    return [];
  }
}

/** Records a pick. Moves an existing entry to the front rather than duplicating
 *  it, and never grows past `RECENT_STEPS_MAX`. */
export function pushRecent(key: string, id: string): string[] {
  const next = [id, ...readRecent(key).filter((entry) => entry !== id)].slice(0, RECENT_STEPS_MAX);
  try {
    localStorage.setItem(key, JSON.stringify(next));
  } catch {
    // storage unavailable: the pick still lands, it just is not remembered
  }
  return next;
}

/** The step picker's own recents key, and the crew picker's. Named here beside
 *  every other storage key rather than in the dialogs, so one file still
 *  answers "what does the editor write to `localStorage`". */
export const RECENT_STEPS_KEY = RECENT_KEY;
export const RECENT_CREW_KEY = 'tamtree.editor.recent-crew';

/** The step catalogue's own recents, as the two calls its tests make. Thin
 *  wrappers rather than a second implementation: `RECENT_STEPS_KEY` is the only
 *  thing that distinguishes them from the crew's. */
export const readRecentSteps = () => readRecent(RECENT_STEPS_KEY);
export const pushRecentStep = (typeName: string) => pushRecent(RECENT_STEPS_KEY, typeName);

/**
 * Where this flow's crew members have been dragged — offsets from the
 * lead, keyed by synthetic member id. Per user per flow, like focus mode, and
 * for a harder reason than taste: `crew-layout.ts` explains why the document
 * itself cannot carry a member's position.
 *
 * The parse is defensive to the point of paranoia because this is the one
 * preference read straight into geometry: a hand-edited or half-written value
 * that got through as `NaN` would put a member at `translate(NaN, NaN)` and
 * take it off the canvas with no way back. Anything that is not a finite
 * `{dx, dy}` pair is dropped, entry by entry — one bad key never costs you the
 * others.
 */
export function readCrewLayout(flowId: string): CrewLayout {
  try {
    const raw = localStorage.getItem(`${CREW_LAYOUT_PREFIX}${flowId}`);
    if (raw === null) return {};
    const parsed: unknown = JSON.parse(raw);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const layout: CrewLayout = {};
    for (const [id, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (value === null || typeof value !== 'object') continue;
      const { dx, dy } = value as { dx?: unknown; dy?: unknown };
      if (typeof dx !== 'number' || typeof dy !== 'number') continue;
      if (!Number.isFinite(dx) || !Number.isFinite(dy)) continue;
      layout[id] = { dx, dy };
    }
    return layout;
  } catch {
    return {};
  }
}

/** Remember the arrangement. An empty layout removes the key rather than
 *  writing `{}` — "nothing has been dragged" is the absence of a preference,
 *  and a flow deleted tomorrow should not leave a record behind. */
export function writeCrewLayout(flowId: string, layout: CrewLayout): void {
  const key = `${CREW_LAYOUT_PREFIX}${flowId}`;
  try {
    if (Object.keys(layout).length === 0) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(layout));
  } catch {
    // storage unavailable: the arrangement still holds for this editor session
  }
}

/** Whether this flow opens in focus mode. */
export function readFocusMode(flowId: string): boolean {
  return read(`${FOCUS_PREFIX}${flowId}`, FOCUS_MODE_DEFAULT);
}

export function writeFocusMode(flowId: string, focus: boolean): void {
  write(`${FOCUS_PREFIX}${flowId}`, focus);
}

/** The dock's open state, remembered — and given up on **Reset layout**. */
export function useDockOpen(): [boolean, (open: boolean) => void] {
  const [open, setOpenState] = useState<boolean>(() => readDockOpen());
  const setOpen = useCallback((next: boolean) => {
    setOpenState(next);
    writeDockOpen(next);
  }, []);
  // Re-read rather than hard-coding `true`: the default lives in `readDockOpen`
  // and a second copy of it here is a second thing to change.
  useLayoutReset(useCallback(() => setOpenState(readDockOpen()), []));
  return [open, setOpen];
}

/**
 * Focus mode for one flow, remembered.
 *
 * Keyed on `flowId` through a lazy initialiser *and* a stored id: the editor
 * does not remount between workflows (composing navigates editor→editor on the
 * same route), so a `useState` initialiser alone would leave the second flow
 * wearing the first one's preference. Re-reading during render when the id
 * changes is the same shape `EditorSidePanel` uses for `selectedId`.
 */
export function useFocusMode(flowId: string): [boolean, (focus: boolean) => void] {
  const [state, setState] = useState<{ flowId: string; focus: boolean }>(() => ({
    flowId,
    focus: readFocusMode(flowId),
  }));
  if (state.flowId !== flowId) {
    setState({ flowId, focus: readFocusMode(flowId) });
  }
  const setFocus = useCallback(
    (next: boolean) => {
      setState({ flowId, focus: next });
      writeFocusMode(flowId, next);
    },
    [flowId],
  );
  return [state.flowId === flowId ? state.focus : readFocusMode(flowId), setFocus];
}
