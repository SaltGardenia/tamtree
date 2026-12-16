/**
 * Models API mirrors: `/api/models` profile CRUD, the test-connection
 * probe, and the global price book. Field names match the server's Pydantic
 * models — the JSON is the contract. API keys only ever travel inward; the
 * server answers with `has_credential`.
 */

import { api } from './api';

/**
 * What a model profile is *for*. Not a capability claim — LiteLLM decides
 * what a model can actually do at call time — but what the pickers filter on and
 * what shape "Test connection" uses. Every profile made before profiles had a kind is `chat`.
 */
export const MODALITIES = ['chat', 'embedding', 'rerank'] as const;
export type Modality = (typeof MODALITIES)[number];

export const MODALITY_LABEL: Record<Modality, string> = {
  chat: 'Chat',
  embedding: 'Embeddings',
  rerank: 'Re-ranking',
};

/** Plain-language, in the question the form actually asks. */
export const MODALITY_HINT: Record<Modality, string> = {
  chat: 'Writes and reasons — agents, workflows, judges.',
  embedding: 'Turns text into vectors so knowledge bases can be searched.',
  rerank: 'Reorders search results by how well they answer the question.',
};

export const modalityLabel = (modality: string): string =>
  MODALITY_LABEL[modality as Modality] ?? modality;

export interface ModelCredentialRef {
  id: string;
  name: string;
  type: string;
}

export interface ModelProfile {
  id: string;
  name: string;
  provider: string;
  model: string;
  params: Record<string, unknown>;
  is_default: boolean;
  has_credential: boolean;
  /** Which credential row the profile points at, never what is in it. An
   *  `aws_role` one is a shared connection; `api_key`/`aws_sigv4` are the
   *  model's own key. Absent or null when nothing is stored. */
  credential?: ModelCredentialRef | null;
  modality: string;
  /** Which model collections this profile is in — a flat set, not an order.
   *  Where it sits inside each one (and therefore whether it is that
   *  collection's default) is set on the collection's own page. */
  collection_ids: string[];
  created_at: string;
  updated_at: string;
}

export interface ModelProfileCreate {
  name: string;
  provider: string;
  model: string;
  params?: Record<string, unknown>;
  api_key?: string;
  /** Per-workspace Bedrock SigV4 keys (mutually exclusive with `api_key`). */
  aws_credential?: Record<string, string>;
  /** A Bedrock model that signs in through a shared `aws_role` connection
   *  (mutually exclusive with the two above). */
  connection_id?: string;
  is_default?: boolean;
  modality?: string;
  /** Collections to join. Each join appends to that collection's tail — a new
   *  model never becomes a collection's default by being created. */
  collection_ids?: string[];
}

/**
 * Each credential is tri-state: omitted = keep the stored credential, an empty
 * value ('' for `api_key` or `connection_id`, `{}` for `aws_credential`) =
 * remove it, else replace. At most one of the three per request.
 */
export interface ModelProfileUpdate {
  name?: string;
  provider?: string;
  model?: string;
  params?: Record<string, unknown>;
  api_key?: string;
  aws_credential?: Record<string, string>;
  connection_id?: string;
  is_default?: boolean;
  modality?: string;
  /** Omitted = leave membership alone. Sent = the complete set. Positions
   *  inside collections the profile is already in are never disturbed, so
   *  saving this form cannot re-point a collection's default. */
  collection_ids?: string[];
}

export interface TestConnectionResult {
  ok: boolean;
  message: string;
  latency_ms: number;
  /** Vector width, from an embedding probe only. `null` everywhere else — the
   *  question has no answer for a chat model, which is not the same as 0. */
  dim: number | null;
}

export interface ModelPricing {
  id: string;
  provider: string;
  model: string;
  input_per_1k: string;
  output_per_1k: string;
  /**
   * `operator` for a rate somebody typed or negotiated, `catalog` for a
   * public rate written by `tamtree pricing refresh`. A catalog row is
   * rewritten by the next refresh and prices as an *estimate*; editing one
   * claims it as the operator's and stops both.
   */
  source: 'operator' | 'catalog';
  updated_at: string;
}

export const listModelProfiles = () => api<{ items: ModelProfile[] }>('/api/models');

/**
 * Only the profiles of one modality — filtered server-side, because a
 * picker that must not show chat models should not be shipped them.
 *
 * A separate function rather than an optional argument on `listModelProfiles`:
 * that one is passed directly as a TanStack `queryFn` in ten places, and a
 * `queryFn` is called with the query context, so an optional first parameter
 * would silently receive an object instead of a modality. `tsc` catches it;
 * having nothing to catch is better.
 */
export const listModelProfilesByModality = (modality: Modality) =>
  api<{ items: ModelProfile[] }>(`/api/models?modality=${modality}`);

export const createModelProfile = (body: ModelProfileCreate) =>
  api<ModelProfile>('/api/models', { method: 'POST', body });

export const updateModelProfile = (id: string, body: ModelProfileUpdate) =>
  api<ModelProfile>(`/api/models/${id}`, { method: 'PUT', body });

export const deleteModelProfile = (id: string) =>
  api<void>(`/api/models/${id}`, { method: 'DELETE' });

export const testModelProfile = (id: string) =>
  api<TestConnectionResult>(`/api/models/${id}/test`, { method: 'POST' });

/**
 * A `(provider, model)` pair this workspace ran and nothing could price.
 *
 * The inverse of the price book — a hole in it, read back off `usage_ledger`
 * with the same predicate the spend rollups count with, so the dashboard's
 * "N calls could not be priced" and this list can never disagree.
 */
export interface UnpricedModel {
  provider: string;
  model: string;
  calls: number;
  tokens_in: number;
  tokens_out: number;
  last_seen_at: string;
}

export interface ModelPricingWrite {
  /** `Decimal` on the server — sent as a string so a rate never round-trips
   *  through a float on its way to a money column. */
  input_per_1k: string;
  output_per_1k: string;
}

export interface ModelPricingCreate extends ModelPricingWrite {
  provider: string;
  model: string;
}

export const listModelPricing = () => api<{ items: ModelPricing[] }>('/api/models/pricing');

export const listUnpricedModels = (days = 30) =>
  api<{ items: UnpricedModel[]; window_days: number }>(
    `/api/models/pricing/unpriced?days=${days}`,
  );

export const createModelPricing = (body: ModelPricingCreate) =>
  api<ModelPricing>('/api/models/pricing', { method: 'POST', body });

export const updateModelPricing = (id: string, body: ModelPricingWrite) =>
  api<ModelPricing>(`/api/models/pricing/${id}`, { method: 'PUT', body });

export const deleteModelPricing = (id: string) =>
  api<void>(`/api/models/pricing/${id}`, { method: 'DELETE' });
