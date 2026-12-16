/**
 * The editor's keyboard rules, in one place.
 *
 * Two things live here, and they are here for the same reason: both are rules
 * about *the editor as a whole*, and both were previously decided independently
 * by whichever component happened to be listening.
 *
 * ## The modifier vocabulary
 *
 * Every editor-wide shortcut is a modifier chord, bound on `document`, and
 * chosen so it survives a focused text field — the editor autofocuses the
 * inspector the moment you select a step, so a bare letter is dead in exactly
 * the state you most want it (2026-08-17).
 *
 * | Chord | Does | Owner |
 * |---|---|---|
 * | `⌘Z` / `⌘⇧Z` / `⌘Y` | Undo / redo the graph | `FlowCanvas` |
 * | `⌘K` | Command palette | `CommandPalette` |
 * | `⌘\` | Toggle the side dock | `FlowCanvas` |
 * | `⌘.` | Focus mode | `FlowEditorPage` |
 * | `⌘S` | Save now (autosave aside) | `FlowEditorPage` |
 * | `⌘⇧F` | Expand / restore the run drawer | `FlowCanvas` |
 * | `Esc` | Dismiss the topmost transient layer | here |
 *
 * | `⌘E` | Code workspace, on a Code step | `ParamPanel` |
 *
 * `⌘E` was reserved and unbound until the surface it toggles was built —
 * a chord for something that does not exist is a keystroke that does nothing,
 * which is worse than a keystroke nobody knows. It is bound now, and only while
 * a Code step is selected: on every other step it is still the browser's.
 * Anything adding a chord adds a row above first — a vocabulary is only a
 * vocabulary while there is one list of it.
 *
 * ## The one Esc rule
 *
 * Escape dismisses **the topmost transient thing, and nothing else**. Before
 * this module that order was implied by three independent listeners
 * (`FlowCanvas`, `StepPanelHeader`, `CodeGenSection`) plus `dialog-stack`, none
 * of which could see the others — so an Escape pressed while renaming a step
 * reverted the name *and* collapsed the run drawer, one press undoing two
 * layers.
 *
 * `ESCAPE_ORDER` is that order, written down once. A layer's handler is also
 * its own liveness test — it returns `true` if it had something to dismiss and
 * `false` if it did not, and the chain stops at the first `true`. Splitting
 * that into an `isActive` predicate and a `dismiss` action would be two places
 * to get the same fact right, and `useRunDrawer.collapseOverlay` was already
 * written to this shape.
 *
 * ### The layer that is not here: a focused text field
 *
 * A first cut gave the chain a `field` layer above everything else — Escape in
 * a text surface blurs it, and only a second press reaches the editor, the way
 * most text editors behave. The browser threw it out (`run-drawer.spec.ts`).
 *
 * Selecting a step **autofocuses the inspector** — this is the whole finding —
 * so a blur-first rule meant that in the editor's most common state the first
 * Escape did nothing anyone could see: focus quietly left a field the user had
 * never typed in, and the drawer they pressed the key to close stayed open. A
 * dead keypress is a worse bug than the one the layer was there to prevent.
 *
 * So Escape belongs to the editor, and a field that means something by it says
 * so the standard way — `preventDefault`. Two do
 * (`StepPanelHeader`'s rename, `FlowEditorPage`'s title, `CodeGenSection`),
 * because in each the key means "revert", and reverting must not be reachable
 * from anywhere else on the screen.
 */

import { useEffect, useRef } from 'react';

import { isDialogOpen } from '../../lib/ui/dialog-stack';

/** Input types that hold no text, so they have no undo stack of their own to
 *  protect. A checkbox is the one that matters: the member inspector's tools and
 *  skills pickers leave one focused after a toggle, and treating that as "the
 *  browser will handle undo" made ⌘Z silently do nothing right after the edit
 *  the user would most want to take back (found in a real browser, CW-MC 1.3). */
const TEXTLESS_INPUT_TYPES = new Set([
  'checkbox',
  'radio',
  'button',
  'submit',
  'reset',
  'range',
  'color',
  'file',
]);

/** True when a keystroke landed inside something that owns its own text undo —
 * a text field, a contentEditable (PillInput), or a CodeMirror surface (the ƒx
 * expression editors). Canvas undo/redo must never intercept those keys. */
export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT') return !TEXTLESS_INPUT_TYPES.has((target as HTMLInputElement).type);
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable) return true;
  return target.closest('[contenteditable="true"], .cm-editor') !== null;
}

/**
 * The layers Escape can dismiss, shallowest first.
 *
 * - **`menu`** — the canvas right-click menu. A popup over everything else, and
 *   a menu only a click can dismiss is a trap for keyboard users.
 * - **`code-workspace`** — the full-height code surface, back to the panel.
 *   Registered from `ParamPanel` rather than passed in by the canvas: see
 *   `useEscapeLayer`.
 * - **`expanded-drawer`** — the run drawer over the whole editor, back to
 *   docked. Never further: collapsing a drawer you opened to read is not what
 *   the key was pressed for.
 * - **`run-detail`** — the drawer showing one run, back to the flow's run
 *   list. Below `expanded-drawer` because an expanded drawer is the louder
 *   thing on screen, and above `selection` because a reader who pressed Escape
 *   with a run open meant the run, not the step they clicked inside it.
 * - **`selection`** — deselect the step, which closes the inspector with it.
 * - **`proposal`** — the proposed diff, discarded. Deliberately **last**: it
 *   is the only layer whose dismissal destroys work, so Escape reaches it only
 *   once every cheap thing is already gone.
 */
export const ESCAPE_ORDER = [
  'menu',
  'code-workspace',
  'expanded-drawer',
  'run-detail',
  'selection',
  'proposal',
] as const;

export type EscapeLayer = (typeof ESCAPE_ORDER)[number];

/** Dismisses this layer if it is showing, and reports whether it was. Must be
 *  side-effect free when it returns `false` — the chain calls handlers to ask. */
export type EscapeHandler = () => boolean;

export type EscapeHandlers = Partial<Record<EscapeLayer, EscapeHandler>>;

/**
 * Walk the chain, dismissing the first layer that has anything to dismiss.
 *
 * Returns the layer that handled the press, or `null` when nothing did — a
 * press that dismissed nothing must not be swallowed, so the caller can leave
 * `preventDefault` alone and let the browser have it.
 */
export function runEscapeChain(handlers: EscapeHandlers): EscapeLayer | null {
  for (const layer of ESCAPE_ORDER) {
    if (handlers[layer]?.() === true) return layer;
  }
  return null;
}

/**
 * Layers registered by components that are **not** the chain's owner.
 *
 * The chain is bound by `FlowCanvas`, because Escape is a fact about the editor
 * as a whole. But a layer's liveness is a fact about the component showing it,
 * and the code workspace is owned by `ParamPanel` — three components down,
 * holding the code, the run and the open flag. Passing that up would put the
 * workspace's state on the canvas so that the canvas could ask a question about
 * it, which is the wrong direction for one boolean.
 *
 * So the same shape `editor-prefs.ts` uses for **Reset layout**: a module-level
 * registry, and the chain consults it in `ESCAPE_ORDER` alongside what it was
 * handed. The ordering is still decided in exactly one place — here — which is
 * the property the one-Esc rule actually rests on.
 */
const registeredLayers = new Map<EscapeLayer, Set<EscapeHandler>>();

/** Claim an Escape layer for as long as this component is showing it. The
 *  handler is its own liveness test, exactly as in `runEscapeChain`. */
export function useEscapeLayer(layer: EscapeLayer, handler: EscapeHandler): void {
  // A ref, so a handler re-created every render (they all are) is not a
  // register/unregister storm — and is never called stale.
  const latest = useRef(handler);
  latest.current = handler;

  useEffect(() => {
    const call: EscapeHandler = () => latest.current();
    const set = registeredLayers.get(layer) ?? new Set<EscapeHandler>();
    set.add(call);
    registeredLayers.set(layer, set);
    return () => {
      set.delete(call);
      if (set.size === 0) registeredLayers.delete(layer);
    };
  }, [layer]);
}

/** What the chain actually walks: the caller's handlers, plus anything that
 *  registered itself for a layer. The caller goes first — it is the component
 *  that declared it owns the layer. */
function withRegistered(handlers: EscapeHandlers): EscapeHandlers {
  if (registeredLayers.size === 0) return handlers;
  const merged: EscapeHandlers = { ...handlers };
  for (const [layer, set] of registeredLayers) {
    const own = handlers[layer];
    merged[layer] = () => {
      if (own?.() === true) return true;
      for (const handler of set) if (handler() === true) return true;
      return false;
    };
  }
  return merged;
}

/**
 * Bind the editor's Escape chain for as long as the component is mounted.
 *
 * Two things it refuses to act on, both of them "someone else already owns this
 * press":
 *
 * - **`defaultPrevented`** — a field-level handler that consumed Escape (the
 *   rename inputs reverting, `CodeGenSection` closing) calls `preventDefault`,
 *   and that is the contract for opting out. Anything that wants Escape to stop
 *   at it says so the standard way rather than by being listened to first, and
 *   this is the *only* protection a text field gets (see the note above).
 * - **An open dialog** — `dialog-stack` closes the topmost modal on its own
 *   `window` listener, which runs *after* this one. Without standing down, a
 *   single Escape under a modal would close the modal and collapse the drawer
 *   behind it.
 */
export function useEscapeChain(handlers: EscapeHandlers): void {
  // Handlers close over per-render state, so they are read through a ref: the
  // listener binds once and a stale closure here would dismiss a layer using
  // last render's idea of whether it was showing.
  const latest = useRef(handlers);
  latest.current = handlers;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (isDialogOpen()) return;
      const handled = runEscapeChain(withRegistered(latest.current));
      if (handled) event.preventDefault();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, []);
}
