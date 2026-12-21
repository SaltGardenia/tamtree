/** The settings form's draft of a knowledge base: built from it, compared
 *  with it, checked, and turned back into the patch that saves it. Moved out
 *  of `KnowledgeDetailPage`. */

import { type FilterMap } from '../../components/knowledge/FilterBuilder';
import { type StorageChoice } from '../../components/knowledge/StoragePicker';
import {
  type ChunkStrategy,
  type KnowledgeBase,
  type KnowledgeBaseUpdate,
  type KnowledgePipeline,
  type KnowledgeQueryPipeline,
  pipelineOf,
  type PrepConfig,
  queryPipelineOf,
  type RetrieverMode,
  storedPipeline,
  storedQueryPipeline,
  type SyncFrequency,
} from '../../lib/api/knowledge';

/**
 * One draft for every setting on this page, and one save bar for all of
 * them.
 *
 * The page used to carry six cards, each with its own `useState`, its own
 * mutation and its own Save button — so changing a chunk size and a sync
 * cadence was two saves, and forgetting the second one was silent. The
 * benchmark's answer is a single dirty draft and one sticky bar, which is also
 * the honest model: these are all fields of one record.
 *
 * The draft is **strings where the control is a text box** (`retriever_top_k`,
 * `chunk_target_tokens`) rather than numbers, because a half-typed number is a
 * real intermediate state and coercing it on every keystroke makes a field you
 * cannot clear. Validation happens once, at the bar.
 */
export interface SettingsDraft {
  retriever_mode: RetrieverMode;
  retriever_top_k: string;
  retriever_min_score: string;
  retriever_hybrid_alpha: number | null;
  retriever_neighbor_radius: number;
  distance_metric: string;
  retriever_filters: FilterMap;
  rerank_profile: string;
  rerank_top_n: string;
  chunk_strategy: ChunkStrategy;
  chunk_target_tokens: string;
  chunk_overlap_pct: string;
  embed_profile: string;
  storage: StorageChoice;
  sync_frequency: SyncFrequency;
  prep: PrepConfig;
  /** The ingest and query pipelines, filled out to their full shape. */
  pipeline: KnowledgePipeline;
  query_pipeline: KnowledgeQueryPipeline;
  restricted: boolean;
}

export function draftFromKb(kb: KnowledgeBase): SettingsDraft {
  return {
    retriever_mode: kb.retriever_mode as RetrieverMode,
    retriever_top_k: String(kb.retriever_top_k),
    retriever_min_score: kb.retriever_min_score === null ? '' : String(kb.retriever_min_score),
    retriever_hybrid_alpha: kb.retriever_hybrid_alpha,
    retriever_neighbor_radius: kb.retriever_neighbor_radius,
    distance_metric: kb.distance_metric,
    retriever_filters: kb.retriever_filters ?? {},
    rerank_profile: kb.rerank_profile,
    rerank_top_n: kb.rerank_top_n === null ? '' : String(kb.rerank_top_n),
    chunk_strategy: kb.chunk_strategy as ChunkStrategy,
    chunk_target_tokens: String(kb.chunk_target_tokens),
    chunk_overlap_pct: String(kb.chunk_overlap_pct),
    embed_profile: kb.embed_profile,
    storage: {
      vector_store: kb.vector_store,
      vector_store_connection_id: kb.vector_store_connection_id,
    },
    sync_frequency: kb.sync_frequency as SyncFrequency,
    prep: {
      redact: kb.prep.redact ?? false,
      mode: kb.prep.mode ?? 'none',
      profile: kb.prep.profile ?? '',
      prompt: kb.prep.prompt ?? '',
      output: kb.prep.output ?? 'replace',
      script: kb.prep.script ?? '',
    },
    pipeline: pipelineOf(kb),
    query_pipeline: queryPipelineOf(kb),
    restricted: Boolean(kb.restricted),
  };
}

/** The sections whose fields differ from what is stored. Named rather than
 *  counted, because "Retrieval and Splitting have unsaved changes" tells you
 *  where to look and "2 unsaved changes" does not. */
export function dirtySections(kb: KnowledgeBase, draft: SettingsDraft): string[] {
  const stored = draftFromKb(kb);
  const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  const sections: string[] = [];
  if (
    !same(
      [
        stored.retriever_mode,
        stored.retriever_top_k,
        stored.retriever_min_score,
        stored.retriever_hybrid_alpha,
        stored.retriever_neighbor_radius,
        stored.distance_metric,
        stored.retriever_filters,
        stored.rerank_profile,
        stored.rerank_top_n,
      ],
      [
        draft.retriever_mode,
        draft.retriever_top_k,
        draft.retriever_min_score,
        draft.retriever_hybrid_alpha,
        draft.retriever_neighbor_radius,
        draft.distance_metric,
        draft.retriever_filters,
        draft.rerank_profile,
        draft.rerank_top_n,
      ],
    )
  ) {
    sections.push('Retrieval');
  }
  if (
    !same(
      [stored.chunk_strategy, stored.chunk_target_tokens, stored.chunk_overlap_pct],
      [draft.chunk_strategy, draft.chunk_target_tokens, draft.chunk_overlap_pct],
    )
  ) {
    sections.push('Splitting');
  }
  if (!same([stored.embed_profile, stored.storage], [draft.embed_profile, draft.storage])) {
    sections.push('Storage & embedding');
  }
  if (stored.sync_frequency !== draft.sync_frequency) sections.push('Sync');
  if (!same(stored.prep, draft.prep)) sections.push('Prepare content');
  if (
    !same(
      [stored.pipeline, stored.query_pipeline, stored.restricted],
      [draft.pipeline, draft.query_pipeline, draft.restricted],
    )
  ) {
    sections.push('Pipeline');
  }
  return sections;
}

/** Whether every field a control could have put out of range is in range. One
 *  answer for the whole page, because there is one Save. */
export function draftIsValid(draft: SettingsDraft): boolean {
  const k = Number(draft.retriever_top_k);
  if (!Number.isInteger(k) || k < 1 || k > 50) return false;
  if (draft.retriever_min_score.trim() !== '' && !(Number(draft.retriever_min_score) >= 0)) {
    return false;
  }
  if (draft.rerank_top_n.trim() !== '') {
    const n = Number(draft.rerank_top_n);
    if (!Number.isInteger(n) || n < 1 || n > 50) return false;
  }
  const target = Number(draft.chunk_target_tokens);
  if (!Number.isInteger(target) || target < 64 || target > 4000) return false;
  const overlap = Number(draft.chunk_overlap_pct);
  if (!Number.isInteger(overlap) || overlap < 0 || overlap > 50) return false;
  return true;
}

/**
 * The PATCH body — **only what actually changed**.
 *
 * Sending the whole draft every time would work, but it would also mean a save
 * of a sync cadence re-sends `embed_profile`, and the endpoint clears
 * `embed_dim`/`embed_model` whenever that field arrives with a different value.
 * Sending only dirty fields keeps an unrelated save from touching the drift
 * guard.
 */
export function patchFromDraft(kb: KnowledgeBase, draft: SettingsDraft): KnowledgeBaseUpdate {
  const stored = draftFromKb(kb);
  const patch: KnowledgeBaseUpdate = {};
  const changed = (key: keyof SettingsDraft) =>
    JSON.stringify(stored[key]) !== JSON.stringify(draft[key]);

  if (changed('retriever_mode')) patch.retriever_mode = draft.retriever_mode;
  if (changed('retriever_top_k')) patch.retriever_top_k = Number(draft.retriever_top_k);
  if (changed('retriever_min_score')) {
    patch.retriever_min_score =
      draft.retriever_min_score.trim() === '' ? null : Number(draft.retriever_min_score);
  }
  if (changed('retriever_hybrid_alpha')) patch.retriever_hybrid_alpha = draft.retriever_hybrid_alpha;
  if (changed('retriever_neighbor_radius')) {
    patch.retriever_neighbor_radius = draft.retriever_neighbor_radius;
  }
  if (changed('distance_metric')) patch.distance_metric = draft.distance_metric;
  if (changed('retriever_filters')) patch.retriever_filters = draft.retriever_filters;
  if (changed('rerank_profile')) patch.rerank_profile = draft.rerank_profile;
  if (changed('rerank_top_n')) {
    patch.rerank_top_n = draft.rerank_top_n.trim() === '' ? null : Number(draft.rerank_top_n);
  }
  if (changed('chunk_strategy')) patch.chunk_strategy = draft.chunk_strategy;
  if (changed('chunk_target_tokens')) patch.chunk_target_tokens = Number(draft.chunk_target_tokens);
  if (changed('chunk_overlap_pct')) patch.chunk_overlap_pct = Number(draft.chunk_overlap_pct);
  if (changed('embed_profile')) patch.embed_profile = draft.embed_profile;
  if (changed('storage')) {
    patch.backing = 'vector_store';
    patch.vector_store_connection_id = draft.storage.vector_store_connection_id;
  }
  if (changed('sync_frequency')) patch.sync_frequency = draft.sync_frequency;
  if (changed('prep')) patch.prep = draft.prep;
  if (changed('pipeline')) patch.pipeline = storedPipeline(draft.pipeline);
  if (changed('query_pipeline')) patch.query_pipeline = storedQueryPipeline(draft.query_pipeline);
  if (changed('restricted')) patch.restricted = draft.restricted;
  return patch;
}
