/**
 * Canvas undo/redo: a bounded, FE-only history of draft snapshots.
 * The stack lives entirely in editor memory — it is never persisted or sent to
 * the server, and it is reset (`reset`) whenever the draft is replaced from
 * outside the local edit session (a fresh canvas mount / flow load). Restoring
 * a snapshot flows through the normal draft-save path, so undo/redo add no new
 * persistence surface.
 *
 * Push granularity is the caller's responsibility: the canvas dispatches
 * exactly one `commit` per user-visible mutation (add/delete node,
 * connect/disconnect, a drag coalesced on drag-end, a param field committed on
 * blur) and never on selection or viewport changes. `commit` is idempotent for
 * a byte-identical draft, so an echo of the current present is a no-op.
 *
 * ## One stack, several documents
 *
 * A snapshot is a **map of documents**, not a single definition: the parent
 * flow plus every child whose frame is open on the canvas. That is what makes
 * ⌘Z walk backwards through edits in the order they were made regardless of
 * which document each one landed in — there is no focus to track and no "which
 * document does undo apply to" rule to explain, because there is only ever one
 * stack and each entry is the whole canvas.
 *
 * Whole-canvas snapshots are cheap precisely because they are shallow: an
 * untouched document keeps the *same object reference* from one entry to the
 * next, so an entry is a map of references, not a deep copy. `sameDraft` leans
 * on the same property — see its comment.
 */

import type { FlowDefinition } from '../types';

/** Maximum number of undo steps kept; older entries are dropped. */
export const HISTORY_CAP = 100;

/** Every document the canvas is editing, keyed by flow id. The parent is one
 *  of them; it is not special here. */
export type DocSnapshot = Readonly<Record<string, FlowDefinition>>;

export interface HistoryState {
  /** Older snapshots, oldest first; `past[past.length - 1]` is the undo target. */
  past: DocSnapshot[];
  /** The documents currently on the canvas. */
  present: DocSnapshot;
  /** Undone snapshots, next-redo first. */
  future: DocSnapshot[];
}

export type HistoryAction =
  | { type: 'commit'; snapshot: DocSnapshot }
  | { type: 'undo' }
  | { type: 'redo' }
  | { type: 'reset'; snapshot: DocSnapshot };

/**
 * Structural equality over two snapshots.
 *
 * Reference-first, per key. Both definitions are produced by the same
 * serializer (`graphToFlow`), so key order is stable and a JSON compare is a
 * faithful "did anything the user can see change?" test — but running it over
 * *every* open document on every commit would stringify a whole canvas to
 * discover that one step moved. An untouched document keeps its reference, so
 * the reference check settles every key except the one or two that actually
 * changed, and only those are stringified.
 */
function sameDraft(a: DocSnapshot, b: DocSnapshot): boolean {
  const keys = Object.keys(a);
  if (keys.length !== Object.keys(b).length) return false;
  for (const key of keys) {
    const left = a[key];
    const right = b[key];
    if (left === right) continue;
    // A key present in one and absent from the other: a document opened or
    // closed, which is a change even if nothing in it was edited.
    if (!left || !right) return false;
    if (JSON.stringify(left) !== JSON.stringify(right)) return false;
  }
  return true;
}

function capPast(past: DocSnapshot[]): DocSnapshot[] {
  const overflow = past.length - HISTORY_CAP;
  return overflow > 0 ? past.slice(overflow) : past;
}

export function initHistory(snapshot: DocSnapshot): HistoryState {
  return { past: [], present: snapshot, future: [] };
}

/** The single-document snapshot the canvas starts from, before any child frame
 *  is open. Named so call sites read as what they mean rather than building a
 *  one-key object literal in five places. */
export function docSnapshot(flowId: string, definition: FlowDefinition): DocSnapshot {
  return { [flowId]: definition };
}

export function historyReducer(state: HistoryState, action: HistoryAction): HistoryState {
  switch (action.type) {
    case 'reset':
      return { past: [], present: action.snapshot, future: [] };
    case 'commit': {
      if (sameDraft(action.snapshot, state.present)) return state;
      return {
        past: capPast([...state.past, state.present]),
        present: action.snapshot,
        future: [],
      };
    }
    case 'undo': {
      if (state.past.length === 0) return state;
      const present = state.past[state.past.length - 1]!;
      return {
        past: state.past.slice(0, -1),
        present,
        future: [state.present, ...state.future],
      };
    }
    case 'redo': {
      if (state.future.length === 0) return state;
      const [present, ...future] = state.future;
      return { past: capPast([...state.past, state.present]), present: present!, future };
    }
    default:
      return state;
  }
}

export const canUndo = (state: HistoryState): boolean => state.past.length > 0;
export const canRedo = (state: HistoryState): boolean => state.future.length > 0;
