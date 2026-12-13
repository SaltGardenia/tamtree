/**
 * P8.2 (D-K12) storage, as the extension inventory describes it.
 *
 * There is **no list of vendors in this file**, and that is the point. Which
 * stores exist, what each is called, what it asks for and what it can do all
 * come from `GET /api/extensions?family=vector_stores` — so installing an
 * adapter adds a working option to every storage picker with no frontend
 * change. `VECTOR_STORE_LABEL`, which hardcoded two names, is what this
 * replaces.
 */

import { api } from './api';
import type { Extension } from './extensions';

/** A per-workspace connection to a store somebody brought (P8.1). */
export interface VectorStoreConnection {
  id: string;
  name: string;
  provider: string;
  credential_id: string | null;
  /** Whatever the adapter's manifest declared. Opaque here, as it is in core. */
  params: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  /** B1: the API process's breaker for this connection. Absent on older rows. */
  health?: StoreHealth;
  /** 3.4: the knowledge bases that live here or have an index generation here. */
  used_by?: { id: string; name: string }[];
  /** 3.4/2.4: collections here a drop failed to remove, still being retried. */
  pending_drops?: number;
}

/** 2.4: a collection a drop failed to remove. */
export interface PendingDrop {
  id: string;
  connection_id: string | null;
  /** `null` once the connection is deleted: nothing will retry it then. */
  connection_name: string | null;
  vector_store: string;
  index_key: string;
  reason: 'kb_deleted' | 'retired' | 'cancelled';
  attempts: number;
  last_error: string;
  created_at: string;
  last_attempt_at: string;
}

/** B5: what a health probe found. `ok` is `null` for a store with no probe. */
export interface StoreHealthCheck {
  ok: boolean | null;
  detail: string;
  latency_ms: number | null;
  breaker: StoreHealth;
  checked_at: string;
  cached: boolean;
}

/** knowledge-plugins B1: how a knowledge store has been answering lately. */
export type StoreHealth = 'healthy' | 'degraded' | 'open';

/** Plain-language copy for a store that is not healthy (WS3: no raw enum). */
export const STORE_HEALTH_LABEL: Record<StoreHealth, string> = {
  // The breaker has seen no failures. That is not a probe, so it does not
  // claim the store is answering: a store nothing has searched lately is
  // "healthy" here whether it is up or not.
  healthy: 'No recent errors',
  degraded: 'Recent errors',
  open: 'Unreachable — searches paused',
};

export interface VectorStoreConnectionCreate {
  name: string;
  provider: string;
  credential_id?: string | null;
  params?: Record<string, unknown>;
}

export const listVectorStoreConnections = () =>
  api<{ items: VectorStoreConnection[] }>('/api/vector-store-connections');

export const createVectorStoreConnection = (body: VectorStoreConnectionCreate) =>
  api<VectorStoreConnection>('/api/vector-store-connections', { method: 'POST', body });

export const deleteVectorStoreConnection = (id: string) =>
  api<void>(`/api/vector-store-connections/${id}`, { method: 'DELETE' });

export interface VectorStoreConnectionUpdate {
  name?: string;
  credential_id?: string | null;
  params?: Record<string, unknown>;
}

export const updateVectorStoreConnection = (id: string, body: VectorStoreConnectionUpdate) =>
  api<VectorStoreConnection>(`/api/vector-store-connections/${id}`, { method: 'PATCH', body });

/** B5: probe a saved connection now ("Check now" asks for a fresh answer). */
export const checkVectorStoreConnection = (id: string, refresh = false) =>
  api<StoreHealthCheck>(
    `/api/vector-store-connections/${id}/health${refresh ? '?refresh=true' : ''}`,
    { method: 'POST' },
  );

export const listPendingDrops = () =>
  api<{ items: PendingDrop[] }>('/api/vector-store-connections/pending-drops');

/** Stop retrying a drop: someone removed the collection themselves. */
export const forgetPendingDrop = (id: string) =>
  api<void>(`/api/vector-store-connections/pending-drops/${id}`, { method: 'DELETE' });

/** What a store declares about itself, as the picker reads it. */
export interface StoreCapabilities {
  native_hybrid?: boolean;
  native_keyword?: boolean;
  /** Phase 7: `false` when the deployment sets this store up once and every
   *  connection reaches that same store (no `for_connection`). */
  per_connection?: boolean;
  /** ADR D3: whether it can read a collection Tamtree did not make. */
  attach?: boolean;
}

export function storeCapabilities(extension: Extension): StoreCapabilities {
  return (extension.capabilities ?? {}) as StoreCapabilities;
}

/**
 * The label for one store — its manifest's, falling back to its own name.
 *
 * The fallback matters: an adapter that declares no manifest still has to
 * render as *something*, and its registered name is the only honest answer.
 * Inventing a prettier one here would mean guessing on a vendor's behalf.
 */
export function storeLabel(extension: Extension | undefined, name: string): string {
  return extension?.manifest.display_name || name;
}

/**
 * The badges a picker row shows, derived from declared capabilities.
 *
 * Phrased as what the user gets rather than what the adapter implements —
 * "meaning + keywords" is a search behaviour, `native_keyword` is a field on a
 * dataclass. Manifest-declared badges come first because a vendor knows things
 * about itself the capability flags cannot express (where it runs, what it
 * costs), and these two are appended rather than replacing them.
 */
export function storeBadges(extension: Extension): string[] {
  const capabilities = storeCapabilities(extension);
  const declared = extension.manifest.badges ?? [];
  const derived = capabilities.native_keyword
    ? ['meaning + keywords']
    : ['meaning-only search'];
  // Phase 7: said where a store is chosen, because it decides whether this
  // workspace's knowledge has a store of its own.
  const shared = capabilities.per_connection === false ? ['set up by the deployment'] : [];
  return [...declared, ...derived, ...shared];
}

/** Copy for each way a search can run short of what was asked (P8.2, B3). */
export const DEGRADED_NOTICE: Record<string, string> = {
  'dense-only': "This store doesn't support keyword search — hybrid runs as meaning-only here.",
  'attached:dense-only':
    'An attached collection is searched by meaning only, so this ran as a meaning search.',
  'embed_unavailable:keyword':
    'The embedding model was unreachable, so this searched by keywords only.',
  rerank_unavailable: 'The re-ranker was unavailable, so results are in retrieval order.',
  context_unavailable: 'Surrounding text could not be fetched for these results.',
  full_context_unavailable:
    'The whole knowledge base could not be sent, so this searched it instead.',
  judge_unavailable: 'The follow-up judge was unavailable, so the search stopped early.',
  // 5.3: found nothing because the base itself is not ready.
  kb_empty: 'This knowledge base has no documents yet, so there was nothing to search.',
  kb_indexing: 'This knowledge base is still indexing its documents; nothing is searchable yet.',
};

/** Tags that carry a name after the colon (D2/D3), worded with it. */
const DEGRADED_PREFIX: Record<string, (name: string) => string> = {
  source_unavailable: (name) => `${name} was unreachable, so its results are missing.`,
  transform_unavailable: (name) =>
    `The "${name}" question rewrite could not run, so the question was searched as asked.`,
};

/** The notice for the API's comma-joined `degraded`, one sentence per known
 *  tag. An unknown tag is skipped rather than shown raw (WS3). `nameOf` turns
 *  a knowledge base id in a `source_unavailable` tag into its name. */
export function degradedNotice(
  degraded: string | null | undefined,
  nameOf: (kbId: string) => string = () => 'A knowledge base',
): string {
  if (!degraded) return '';
  return degraded
    .split(',')
    .map((raw) => {
      const tag = raw.trim();
      if (DEGRADED_NOTICE[tag]) return DEGRADED_NOTICE[tag];
      const [prefix, ...rest] = tag.split(':');
      const word = DEGRADED_PREFIX[prefix];
      if (!word || rest.length === 0) return '';
      const value = rest.join(':');
      return word(prefix === 'source_unavailable' ? nameOf(value) : value);
    })
    .filter((notice) => notice !== '')
    .join(' ');
}

/** 4.8: whether an embedding model's vectors fit a connection's store. `ok` is
 *  `null` when a side could not be read; nothing is refused on a guess. */
export interface StoreFit {
  ok: boolean | null;
  dim: number | null;
  max_dims: number | null;
  metric: string;
  metrics: string[];
  connection_name: string;
  message: string;
}

export const checkStoreFit = (
  connectionId: string,
  body: { embed_profile: string; distance_metric?: string },
) =>
  api<StoreFit>(`/api/vector-store-connections/${connectionId}/fit`, { method: 'POST', body });

/** ADR D3: what an existing collection holds, for the attach form to map. */
export interface CollectionDescription {
  name: string;
  dim: number;
  metric: string | null;
  count: number;
  fields: string[];
  vectors: string[];
}

export const listConnectionCollections = (connectionId: string) =>
  api<{ items: string[] }>(`/api/vector-store-connections/${connectionId}/collections`);

export const describeConnectionCollection = (connectionId: string, collection: string) =>
  api<CollectionDescription>(
    `/api/vector-store-connections/${connectionId}/collections/${encodeURIComponent(collection)}`,
  );

