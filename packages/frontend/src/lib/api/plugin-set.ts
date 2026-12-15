/**
 * `/api/admin/plugin-set` mirrors — the declared plugin set and the
 * rollout convergence view. Field names match the server's Pydantic models
 * in `plugin_set_api.py`; the JSON is the contract, as in `extensions.ts`.
 *
 * **Declaring is not installing.** A revision is a list of pinned requirement
 * lines in a table, and writing one cannot cause code execution — which
 * is the property that makes exposing this surface safe at all. Code enters a
 * deployment only when an operator builds a new image from those lines
 * (`tamtree plugins export-requirements`), outside the running service, at the
 * moment the plugin allowlist has always placed it. Nothing here loads, imports, downloads or
 * installs anything, and no UI over it may imply otherwise.
 *
 * **Self-host only.** All three routes refuse with `403 not_available` under the
 * hosted multi-tenant profile (`_refuse_on_hosted`). Nothing in the frontend
 * exposes the profile ahead of time, so the refusal itself is the signal —
 * `isHostedRefusal` below, kept distinct from the role refusal that shares its
 * status code.
 */

import { api, ApiError } from './api';

export interface PluginSetRevision {
  /** Higher is newer; the id of the row, not a count. */
  revision: number;
  requirements: string[];
  set_hash: string;
  note: string;
  /** The acting principal, e.g. `user:<uuid>` — a raw id, not a display name;
   *  this API resolves no names. */
  created_by: string;
  created_at: string;
}

export interface PluginSet {
  /** Null on an instance that has never declared one. `set_hash` is still
   *  present (the empty set's), because "no third-party plugins declared" is a
   *  desired state like any other. */
  current: PluginSetRevision | null;
  set_hash: string;
  /** The revisions before `current`, newest first — `current` is not repeated. */
  history: PluginSetRevision[];
}

export interface ComponentState {
  component: string;
  booted_at: string | null;
  set_hash: string | null;
  requirements: string[];
  converged: boolean;
}

export interface Rollout {
  desired: PluginSetRevision | null;
  desired_set_hash: string;
  components: ComponentState[];
  /** False on an instance with **no** boot reports at all: nothing has confirmed
   *  anything, and the server deliberately refuses to let this flag mean "no
   *  evidence of divergence". Render that as honestly as it is reported. */
  converged: boolean;
}

export interface PluginSetDeclaration {
  /** Pinned pip requirement lines. Normalized and sorted server-side. This is
   *  the **whole** desired set, not a delta — omitting a line drops it. */
  requirements: string[];
  note: string;
}

export function getPluginSet(): Promise<PluginSet> {
  return api<PluginSet>('/api/admin/plugin-set');
}

/** Append a revision (owner-only server-side). Records pinned lines; runs
 *  nothing. See the module docstring — the UI must say so too. */
export function declarePluginSet(body: PluginSetDeclaration): Promise<PluginSetRevision> {
  return api<PluginSetRevision>('/api/admin/plugin-set', { method: 'POST', body });
}

export function getPluginSetRollout(): Promise<Rollout> {
  return api<Rollout>('/api/admin/plugin-set/rollout');
}

/** The hosted profile refuses this whole surface. `not_available` is a fact
 *  about the *instance*, so the right response is to stop offering the surface
 *  at all rather than to show an error. */
export function isHostedRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403 && error.code === 'not_available';
}

/** A `require_role` refusal — a fact about the *caller*, at the same status
 *  code. The surface exists; this account cannot read it. Conflating the two
 *  would hide a self-host operator surface from the whole instance because one
 *  viewer opened the page. */
export function isRoleRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403 && error.code === 'forbidden';
}
