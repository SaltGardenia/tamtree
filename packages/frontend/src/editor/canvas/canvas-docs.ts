/**
 * canvas-docs — the documents the canvas is currently editing.
 *
 * The parent flow plus every child whose frame is open. Editable frames make a child's
 * steps editable in the parent's canvas, and a child is a **separate flow
 * record** — its own `GET /flows/{id}`, its own `PUT`, its own draft. So the
 * canvas stops being an editor of one definition and becomes an editor of
 * several, and this is the registry of them.
 *
 * What it deliberately is *not*: a merge. The display graph is merged (that is
 * what the projection is for) and storage stays separate, with the id prefix as
 * the seam. Putting a child's nodes into the parent's array would be exactly
 * the failure IC1 exists to prevent — another flow's steps saved into this
 * flow's definition.
 *
 * Pure and React-free, like every other module in this family: it takes
 * definitions as arguments and returns a new registry. The canvas owns the
 * queries and the state.
 *
 * ## Reference stability is a requirement, not a nicety
 *
 * `buildRegistry` takes the previous registry so an unchanged document keeps
 * its existing `CanvasDoc` object. This is load-bearing twice over. The
 * `useQueries` `combine` in `FlowCanvas` exists for exactly this reason — a raw
 * result array is a fresh reference every render, and any memo depending on it
 * would rebuild forever — and a registry that minted fresh objects would throw
 * that away one layer up, rebuilding the projection on every render. The undo
 * stack leans on it too: `history.ts` snapshots are shallow maps of references,
 * so an untouched document must *be* the same object from one entry to the
 * next.
 */

import { parseSubflowNodeId } from '../subflow/subflow-projection';
import type { FlowDefinition } from '../types';

export interface CanvasDoc {
  readonly flowId: string;
  /** The live draft. The parent's entry is the definition the history reducer
   *  holds; a child's is the fetched draft plus whatever has been edited into
   *  it since. */
  readonly definition: FlowDefinition;
  /** Edited since the last successful save. Drives the dirty dot on the tile
   *  and the save fan-out. */
  readonly dirty: boolean;
  /** Someone else holds this document's edit lock —
   *  their name. Edits into it are refused (`withDocEdit`), so a child being
   *  edited in another tab is read-only in this frame, not the whole canvas. */
  readonly lockedBy?: string | null;
}

/** Keyed by flow id. The parent is in here too; it is not special. */
export type DocRegistry = ReadonlyMap<string, CanvasDoc>;

export const EMPTY_REGISTRY: DocRegistry = new Map();

/** A document the canvas wants in the registry this render. */
export interface DocSource {
  readonly flowId: string;
  /** The freshly fetched definition, or nullish while the query is still in
   *  flight — or when the record has no definition at all, which the flow API
   *  types as `null`. Either way there is nothing to edit, so no entry is
   *  created. */
  readonly definition: FlowDefinition | null | undefined;
  /** Whether this document's frame is currently open. A clean document whose
   *  frame has closed is evicted; a dirty one is kept — see below. */
  readonly open: boolean;
  /** Who else holds this document's edit lock, from its fetched record. */
  readonly lockedBy?: string | null;
}

/**
 * Rebuild the registry from what the canvas has this render.
 *
 * Three rules, and the second is the one that matters:
 *
 * 1. **An existing entry wins over a fetched definition.** Once a document is
 *    in the registry the canvas owns its draft; a later refetch must not
 *    silently overwrite edits with the server's copy.
 * 2. **A dirty document survives its frame closing.** Collapsing is a *view*
 *    action — `subflow-expansion.ts` is explicit that expansion is a view
 *    preference, not a property of the workflow — so it must never discard
 *    edits. The registry is therefore keyed independently of which frames are
 *    open, and an entry is evicted only when it is clean *and* closed.
 * 3. **An unchanged document keeps its object.** See the module note above.
 */
export function buildRegistry(sources: readonly DocSource[], previous: DocRegistry): DocRegistry {
  const next = new Map<string, CanvasDoc>();
  for (const source of sources) {
    const existing = previous.get(source.flowId);
    if (existing) {
      /* Rule 1 and rule 3: the canvas's draft stands, and its object with it —
         unless who holds the document's lock changed, which is news. */
      const lockedBy = source.lockedBy ?? null;
      next.set(
        source.flowId,
        (existing.lockedBy ?? null) === lockedBy ? existing : { ...existing, lockedBy },
      );
      continue;
    }
    if (!source.definition) continue; // still loading — nothing to edit yet
    next.set(source.flowId, {
      flowId: source.flowId,
      definition: source.definition,
      dirty: false,
      ...(source.lockedBy ? { lockedBy: source.lockedBy } : {}),
    });
  }
  /* Rule 2: anything the caller no longer lists is gone *unless* it is dirty.
     A dirty document with no source left is a child whose frame was collapsed
     with unsaved edits in it. */
  for (const [flowId, doc] of previous) {
    if (next.has(flowId) || !doc.dirty) continue;
    next.set(flowId, doc);
  }
  return sameRegistry(previous, next) ? previous : next;
}

/** True when nothing about the registry changed, so the caller can keep the
 *  old reference and every memo downstream of it can stay put. */
function sameRegistry(a: DocRegistry, b: DocRegistry): boolean {
  if (a.size !== b.size) return false;
  for (const [flowId, doc] of a) if (b.get(flowId) !== doc) return false;
  return true;
}

/** Record an edit to one document. Marks it dirty; every other entry keeps its
 *  object, which is what makes the resulting history snapshot shallow. */
export function withDocEdit(
  registry: DocRegistry,
  flowId: string,
  next: FlowDefinition,
): DocRegistry {
  const existing = registry.get(flowId);
  if (existing && existing.definition === next) return registry;
  /* One editor at a time, per document. Every edit path into a child goes
     through here, so this one gate covers them all. */
  if (existing?.lockedBy) return registry;
  const updated = new Map(registry);
  updated.set(flowId, { flowId, definition: next, dirty: true });
  return updated;
}

/** Every document with unsaved edits — what one Save press has to persist.
 *  Each goes through its own `PUT /flows/{id}`. */
export function dirtyDocs(registry: DocRegistry): CanvasDoc[] {
  return [...registry.values()].filter((doc) => doc.dirty);
}

/** Clear the dirty flag on documents that just saved. Documents that did *not*
 *  save keep theirs, so a partial failure leaves exactly the unsaved ones
 *  marked rather than declaring the whole canvas clean. */
export function markSaved(registry: DocRegistry, flowIds: readonly string[]): DocRegistry {
  const saved = new Set(flowIds);
  let changed = false;
  const next = new Map<string, CanvasDoc>();
  for (const [flowId, doc] of registry) {
    if (saved.has(flowId) && doc.dirty) {
      next.set(flowId, { ...doc, dirty: false });
      changed = true;
    } else {
      next.set(flowId, doc);
    }
  }
  return changed ? next : registry;
}

/** The definitions the undo stack should snapshot, as `history.ts` wants them. */
export function docsSnapshot(registry: DocRegistry): Readonly<Record<string, FlowDefinition>> {
  const snapshot: Record<string, FlowDefinition> = {};
  for (const [flowId, doc] of registry) snapshot[flowId] = doc.definition;
  return snapshot;
}

/** What the step panel needs when the selected step lives in another document. */
export interface SelectedChildContext {
  /** The parent step whose frame the selection is inside. */
  readonly stepId: string;
  /** The selected step's id *within* the child. */
  readonly childNodeId: string;
  readonly childId: string;
  readonly definition: FlowDefinition;
}

/**
 * Resolve a selection to the document it belongs to, or `null` for the parent's.
 *
 * Pure, and separated from the canvas on purpose. Everything the step panel
 * shows hangs off this answer, and the design named it the silent
 * failure of inline subflows: a panel fed the **parent's** variables while
 * a child's step is selected looks entirely normal and offers the wrong list.
 * There is no error and no empty state — you write an expression against a
 * variable that does not exist where the step will run, and find out when it
 * runs. A rule that fails that quietly is a rule that has to be testable
 * without mounting a canvas.
 */
export function selectedChildContext(
  selectedId: string | null,
  childIdForStep: ReadonlyMap<string, string>,
  registry: DocRegistry,
): SelectedChildContext | null {
  const projected = selectedId ? parseSubflowNodeId(selectedId) : null;
  if (!projected) return null;
  const childId = childIdForStep.get(projected.stepId);
  if (!childId) return null;
  const doc = registry.get(childId);
  if (!doc) return null;
  return {
    stepId: projected.stepId,
    childNodeId: projected.childNodeId,
    childId,
    definition: doc.definition,
  };
}
