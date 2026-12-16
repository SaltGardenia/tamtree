/**
 * Model-collections API mirrors: `/api/model-collections` — a named,
 * ordered list of model profiles that agents and workflow steps route through.
 *
 * **Order is the contract.** `position` 0 is the collection's default model;
 * everything after it is failover, tried in order. There is no separate
 * "default" flag, so "Make default" and "Move up" are the same write —
 * `setCollectionMembers`, which takes the whole ordered list rather than a
 * delta. Field names match the server's Pydantic models; the JSON is the
 * contract.
 *
 * This replaces `lib/routing.ts`. The three tiers (`fast`/`balanced`/`deep`)
 * are ordinary collections now, migrated with their slugs intact, so every
 * `model_tier` already stored on an agent or in a published flow keeps
 * resolving — but they are deletable, renameable, and no longer the only
 * options.
 */

import { api } from './api';
import type { Modality } from './models';

/** The two predefined collections. The row and its slug are permanent. */
export type CollectionBuiltin = 'composer' | 'embedding';

export interface ModelCollectionMember {
  profile_id: string;
  name: string;
  provider: string;
  model: string;
  modality: string;
  /** 0 is the collection's default — one truth, not a second column. */
  position: number;
}

export interface ModelCollection {
  id: string;
  /** Frozen at create — agents and published flow steps store this. */
  slug: string;
  name: string;
  description: string;
  builtin: CollectionBuiltin | null;
  modality: string;
  members: ModelCollectionMember[];
  /** Agents whose **active** version names this collection. Flow steps that
   *  reference it are not counted — a flow definition is opaque JSON — so copy
   *  that shows this number has to say so rather than imply a total. */
  used_by_agents: number;
  created_at: string;
  updated_at: string;
}

export interface ModelCollectionCreate {
  name: string;
  description?: string;
  modality?: Modality;
}

/** `slug` and `modality` are absent by design: stored references key off the
 *  slug, and a modality flip would strand every member. */
export interface ModelCollectionUpdate {
  name?: string;
  description?: string;
}

export const listModelCollections = () =>
  api<{ items: ModelCollection[] }>('/api/model-collections');

export const createModelCollection = (body: ModelCollectionCreate) =>
  api<ModelCollection>('/api/model-collections', { method: 'POST', body });

export const updateModelCollection = (id: string, body: ModelCollectionUpdate) =>
  api<ModelCollection>(`/api/model-collections/${id}`, { method: 'PATCH', body });

/** `force` overrides the in-use refusal — the runtime already tolerates a slug
 *  that no longer resolves by falling back to the workspace default. */
export const deleteModelCollection = (id: string, force = false) =>
  api<void>(`/api/model-collections/${id}${force ? '?force=true' : ''}`, { method: 'DELETE' });

/** The whole ordered list, index = position. The only write that sets order. */
export const setCollectionMembers = (id: string, profile_ids: string[]) =>
  api<ModelCollection>(`/api/model-collections/${id}/members`, {
    method: 'PUT',
    body: { profile_ids },
  });

/**
 * What to call a collection slug that came out of stored data.
 *
 * Agent versions and published flow steps hold a **slug**, not an id, and the
 * collection behind it may have been renamed since — or deleted, which the
 * runtime tolerates by falling back. So a read-through has to be given the live
 * list and degrade to the raw slug rather than assuming a lookup succeeds.
 * `MODEL_TIER_LABEL`'s fixed three-entry record could not express either case.
 */
export function collectionLabel(
  slug: string | null | undefined,
  /* Structural, not the whole record: the read-throughs carry a trimmed
     catalog, and widening this to `ModelCollection[]` would make them fetch
     members they never render. */
  collections: readonly Pick<ModelCollection, 'slug' | 'name'>[] | undefined,
): string {
  if (!slug) return '';
  return collections?.find((collection) => collection.slug === slug)?.name ?? slug;
}

/**
 * A collection with no members cannot be selected anywhere: it resolves to
 * nothing, and the runtime would silently fall back to the workspace default
 * while the agent claimed to route. Every picker disables it *with this reason*
 * rather than hiding it — an option you cannot see is one you cannot debug.
 */
export const EMPTY_COLLECTION_REASON = 'No models in it yet';

/**
 * Non-chat collections do not cascade: resolution takes position 0 only.
 *
 * Failing over between embedding models produces vectors in an unrelated space
 * at possibly identical width. The index side catches that loudly; the query
 * side (`knowledge_retrieval`) has no such guard and would return plausible
 * nonsense, which is the worst failure available because nothing reports it.
 * Members past the head are still stored — they are spares you promote by hand.
 */
export const cascades = (collection: Pick<ModelCollection, 'modality'>): boolean =>
  collection.modality === 'chat';

/**
 * Invalidate everything that reads model data, in one call.
 *
 * Three query keys hold overlapping answers — `['model-collections']`,
 * `['model-profiles']` and `['models']` (two names for the same list, from two
 * waves) — and membership is now writable from three places: the collection
 * detail page, the model form's collection multiselect, and the create drawer.
 * Every one of those writes changes what the other two would render.
 *
 * A helper rather than the two-line copy-paste that already exists in four
 * files, because the copy-paste is what gets forgotten on the fourth call site:
 * a stale picker showing a model that is no longer in the collection reads as a
 * save that did not happen.
 */
export function invalidateModelData(queryClient: {
  invalidateQueries: (filters: { queryKey: readonly unknown[] }) => Promise<void>;
}): void {
  for (const key of [['model-collections'], ['model-profiles'], ['models']]) {
    void queryClient.invalidateQueries({ queryKey: key });
  }
}

/**
 * The model a builtin collection currently resolves to, or `null`.
 *
 * Position 0 is the answer, and for a non-chat collection it is the *only*
 * answer — nothing after it is ever tried. Callers get the member rather
 * than the name because the one caller that matters, the knowledge-base create
 * form, pins the **name** into its own row while wanting the provider/model for
 * the copy that explains where the pre-fill came from.
 *
 * Returns `null` for a collection that is missing or empty, which is not an
 * error state: the server still falls back through `resolve_builtin`, so a
 * blank field stays a working field.
 */
export function builtinHead(
  collections: readonly ModelCollection[] | undefined,
  builtin: CollectionBuiltin,
): ModelCollectionMember | null {
  const collection = collections?.find((entry) => entry.builtin === builtin);
  return collection?.members.find((member) => member.position === 0) ?? null;
}
