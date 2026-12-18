/**
 * Storage, as the extension inventory describes it.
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

/** A per-workspace connection to a store somebody brought. */
export interface VectorStoreConnection {
  id: string;
  name: string;
  provider: string;
  credential_id: string | null;
  /** Whatever the adapter's manifest declared. Opaque here, as it is in core. */
  params: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  /** The API process's breaker for this connection. Absent on older rows. */
  health?: StoreHealth;
}

/** How a knowledge store has been answering lately. */
export type StoreHealth = 'healthy' | 'degraded' | 'open';

/** Plain-language copy for a store that is not healthy (no raw enum). */
export const STORE_HEALTH_LABEL: Record<StoreHealth, string> = {
  healthy: '',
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

/** What a store declares about itself, as the picker reads it. */
export interface StoreCapabilities {
  native_hybrid?: boolean;
  native_keyword?: boolean;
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
  return [...declared, ...derived];
}

/** Copy for each way a search can run short of what was asked. */
export const DEGRADED_NOTICE: Record<string, string> = {
  'dense-only': "This store doesn't support keyword search — hybrid runs as meaning-only here.",
  'embed_unavailable:keyword':
    'The embedding model was unreachable, so this searched by keywords only.',
  rerank_unavailable: 'The re-ranker was unavailable, so results are in retrieval order.',
  context_unavailable: 'Surrounding text could not be fetched for these results.',
  full_context_unavailable:
    'The whole knowledge base could not be sent, so this searched it instead.',
  judge_unavailable: 'The follow-up judge was unavailable, so the search stopped early.',
};

/** Tags that carry a name after the colon, worded with it. */
const DEGRADED_PREFIX: Record<string, (name: string) => string> = {
  source_unavailable: (name) => `${name} was unreachable, so its results are missing.`,
  transform_unavailable: (name) =>
    `The "${name}" question rewrite could not run, so the question was searched as asked.`,
};

/** The notice for the API's comma-joined `degraded`, one sentence per known
 *  tag. An unknown tag is skipped rather than shown raw. `nameOf` turns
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
