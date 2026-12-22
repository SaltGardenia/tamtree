/**
 * Knowledge bases API mirrors: `/api/knowledge-bases` CRUD plus per-KB
 * documents + ingestion controls. Field names match the server's Pydantic
 * models — the JSON is the contract.
 */

import { KNOWLEDGE_FOLDER, uploadAsset } from './assets';
import { api } from './api';

/** The three retrieval strategies a KB / search call can use. */
export const RETRIEVER_MODES = ['hybrid', 'dense', 'keyword'] as const;
export type RetrieverMode = (typeof RETRIEVER_MODES)[number];

export const RETRIEVER_MODE_LABEL: Record<RetrieverMode, string> = {
  hybrid: 'Hybrid (meaning + keywords)',
  dense: 'Meaning (semantic)',
  keyword: 'Keywords only',
};

/**
 * How a document is split before it is embedded. The labels say what the
 * setting *does* rather than what it is called internally: "fixed" and "whole"
 * mean nothing to someone who has never chunked a document, and whoever is
 * choosing here is usually choosing for the first time.
 */
export const CHUNK_STRATEGIES = ['auto', 'heading', 'fixed', 'whole'] as const;
export type ChunkStrategy = (typeof CHUNK_STRATEGIES)[number];

export const CHUNK_STRATEGY_LABEL: Record<ChunkStrategy, string> = {
  auto: 'Automatic (recommended)',
  heading: 'By heading',
  fixed: 'Fixed size',
  whole: "Don't split (one piece per document)",
};

export const CHUNK_STRATEGY_HINT: Record<ChunkStrategy, string> = {
  auto: 'Splits by heading where a document has them, by size where it does not.',
  heading: 'One piece per section, so a result is a section someone actually wrote.',
  fixed: 'Even pieces that end at sentence boundaries and overlap a little.',
  whole: 'For short documents that lose their meaning when cut up. Long ones are refused.',
};

/** `whole` sizes nothing, so the size controls belong to the other three. */
export const STRATEGIES_WITH_SIZE: readonly ChunkStrategy[] = ['auto', 'heading', 'fixed'];

export function chunkStrategyLabel(strategy: string): string {
  return CHUNK_STRATEGY_LABEL[strategy as ChunkStrategy] ?? strategy;
}

/**
 * How a KB measures "close" between a question and a chunk. Cosine is
 * the default and the only metric the built-in store indexes, so it is the
 * recommendation rather than merely the first entry.
 */
/**
 * How much surrounding text to pull in beside each match. Phrased as
 * an amount rather than a radius: "±1" is a retrieval term, "one piece either
 * side" is what it does.
 */
export const NEIGHBOR_RADII = [0, 1, 2] as const;

export const NEIGHBOR_RADIUS_LABEL: Record<number, string> = {
  0: 'Off',
  1: 'One piece either side',
  2: 'Two pieces either side',
};

/**
 * How often the scheduled sweep re-fetches a KB's documents. Phrased as
 * a cadence the user chooses, not as the interval the scan computes — and
 * "Manually" leads because it is the default and the earlier behaviour.
 */
export const SYNC_FREQUENCIES = ['manual', '6h', 'daily', 'weekly'] as const;
export type SyncFrequency = (typeof SYNC_FREQUENCIES)[number];

export const SYNC_FREQUENCY_LABEL: Record<SyncFrequency, string> = {
  manual: 'Manually',
  '6h': 'Every 6 hours',
  daily: 'Daily',
  weekly: 'Weekly',
};

export function syncFrequencyLabel(frequency: string): string {
  return SYNC_FREQUENCY_LABEL[frequency as SyncFrequency] ?? frequency;
}

/**
 * "Last synced 2h ago", or a plain "Never" before the first sweep. Deliberately
 * coarse: the sweep ticks every 30 minutes, so a to-the-minute reading would
 * imply a precision the schedule does not have.
 */
export function lastSyncedLabel(iso: string | null, now: Date = new Date()): string {
  if (!iso) return 'Never synced';
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return 'Never synced';
  const minutes = Math.max(0, Math.floor((now.getTime() - then) / 60000));
  if (minutes < 1) return 'Last synced just now';
  if (minutes < 60) return `Last synced ${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `Last synced ${hours}h ago`;
  return `Last synced ${Math.floor(hours / 24)}d ago`;
}

/** Crawl bounds, mirroring the source's own constants. */
export const DEFAULT_CRAWL_PAGES = 25;
export const MAX_CRAWL_PAGES = 100;

export const DISTANCE_METRICS = ['cosine', 'dot', 'l2'] as const;
export type DistanceMetric = (typeof DISTANCE_METRICS)[number];

export const DISTANCE_METRIC_LABEL: Record<DistanceMetric, string> = {
  cosine: 'Meaning match (cosine) — recommended',
  dot: 'Dot product',
  l2: 'Euclidean distance',
};

export function distanceMetricLabel(metric: string): string {
  return DISTANCE_METRIC_LABEL[metric as DistanceMetric] ?? metric;
}

/** What a metadata filter can be compared against — the API's `_FilterScalar`.
 *  No floats: one store's match value rejects them, and float equality on
 *  metadata is fragile wherever it is allowed. */
export type FilterValue = string | number | boolean;

/** One key a KB's chunks carry, with a few short values seen under it. */
export interface MetadataKey {
  name: string;
  sample_values: string[];
}

/** What happens to a document between parse and chunk.
 *  `{}` — the default — means nothing does, which is the earlier pipeline. */
export interface PrepConfig {
  /** Orthogonal to `mode`: redaction with no other preparation is the common
   *  case, not a special one. */
  redact?: boolean;
  mode?: 'none' | 'summarize' | 'code';
  profile?: string;
  prompt?: string;
  output?: 'replace' | 'abstract';
  script?: string;
}

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string;
  embed_profile: string;
  embed_dim: number;
  chunk_target_tokens: number;
  chunk_overlap_pct: number;
  chunk_strategy: string;
  retriever_mode: string;
  retriever_top_k: number;
  retriever_min_score: number | null;
  retriever_filters: Record<string, string | number | boolean>;
  /** Neural weight in [0,1]; `null` means unweighted. */
  retriever_hybrid_alpha: number | null;
  /** How many pieces either side of a match to include as context (0-2). */
  retriever_neighbor_radius: number;
  /** The model profile a re-ranking pass uses; empty means no re-ranking
   *  with a dedicated model. */
  rerank_profile: string;
  /** How many results to keep after re-ranking; `null` uses the KB's own k. */
  rerank_top_n: number | null;
  distance_metric: string;
  vector_store: string;
  /** The connection these vectors live in, or `null` for the
   *  built-in store — which is every knowledge base until someone brings one. */
  /** `null` for an unbound base (one a template carried in), which
   *  refuses documents and search with `needs_storage` until it is bound. */
  backing: KnowledgeBacking | null;
  provider: string | null;
  provider_config: Record<string, unknown>;
  /** Parser, chunker, enrichers and on_error, or `null` for the
   *  built-in stages. Edited in Studio from Batch F; set over the API today. */
  pipeline?: KnowledgePipeline | null;
  /** Query transforms, their model profile and this KB's fusion weight. */
  query_pipeline?: KnowledgeQueryPipeline | null;
  /** Answers only on behalf of a known end user, through a source that
   *  can filter by them. */
  restricted?: boolean;
  vector_store_connection_id: string | null;
  /** The `provider/model` this KB's vectors were produced with; empty
   *  until its first successful ingest records one. */
  embed_model: string;
  /** The preparation block. Always present; `{}` is "prepare nothing". */
  prep: PrepConfig;
  /** How often the sweep re-fetches this KB's documents. */
  sync_frequency: string;
  /** When the sweep last ran for this KB; `null` until it first does. */
  last_synced_at: string | null;
  document_count: number;
  /** How many documents are still being worked on, and how many failed.
   *  Counted server-side because the listing never loads the documents. */
  active_document_count: number;
  error_document_count: number;
  chunk_count: number;
  created_at: string;
  updated_at: string;
  /** `draft` until its setup wizard is finished. Nothing can use a draft —
   *  agents cannot attach it, and searches and workflow nodes refuse it. */
  status: KnowledgeBaseStatus;
  /** A draft's saved wizard state (`{}` once published). */
  draft: KnowledgeDraftState;
}

export type KnowledgeBaseStatus = 'draft' | 'active';

/** What the create wizard saves so a draft reopens where it was left.
 *  The page owns its shape; the server stores it as given. */
export interface KnowledgeDraftState {
  /** The furthest step completed, 0 when only the name is saved. */
  step?: number;
  use_case?: string | null;
  source_kind?: string | null;
  url?: string;
  text?: string;
  /** Files already uploaded to Assets › knowledge, waiting for Finish. */
  files?: { asset_id: string; name: string; size_bytes: number; mime_type: string }[];
}

/** Drafts are left out of everything that would use a knowledge base. */
export function isUsable(kb: Pick<KnowledgeBase, 'status'>): boolean {
  return kb.status !== 'draft';
}


export interface KnowledgePipelineStage {
  name: string;
  params?: Record<string, unknown>;
}

export interface KnowledgePipeline {
  parser: KnowledgePipelineStage | null;
  chunker: KnowledgePipelineStage | null;
  enrichers: KnowledgePipelineStage[];
  on_error: 'fallback' | 'fail';
}

export interface KnowledgeQueryPipeline {
  transforms: KnowledgePipelineStage[];
  profile: string;
  weight: number;
}

/** The built-in stages: what a KB with no stored pipeline runs. */
export const DEFAULT_PIPELINE: KnowledgePipeline = {
  parser: null,
  chunker: null,
  enrichers: [],
  on_error: 'fallback',
};

export const DEFAULT_QUERY_PIPELINE: KnowledgeQueryPipeline = {
  transforms: [],
  profile: '',
  weight: 1,
};

/** The stored pipeline, filled out to its full shape. */
export function pipelineOf(kb: Pick<KnowledgeBase, 'pipeline'>): KnowledgePipeline {
  return { ...DEFAULT_PIPELINE, ...(kb.pipeline ?? {}) };
}

export function queryPipelineOf(kb: Pick<KnowledgeBase, 'query_pipeline'>): KnowledgeQueryPipeline {
  return { ...DEFAULT_QUERY_PIPELINE, ...(kb.query_pipeline ?? {}) };
}

/** What to store: `null` for the built-in stages, so a KB that never changed
 *  its pipeline keeps saying so. */
export function storedPipeline(pipeline: KnowledgePipeline): KnowledgePipeline | null {
  const builtIn =
    pipeline.parser === null &&
    pipeline.chunker === null &&
    pipeline.enrichers.length === 0 &&
    pipeline.on_error === 'fallback';
  return builtIn ? null : pipeline;
}

export function storedQueryPipeline(
  query: KnowledgeQueryPipeline,
): KnowledgeQueryPipeline | null {
  return query.transforms.length === 0 && query.profile === '' && query.weight === 1
    ? null
    : query;
}

/** Where a knowledge base's knowledge lives. Nothing defaults it. */
export type KnowledgeBacking = 'vector_store' | 'provider';

export interface KnowledgeBaseCreate {
  name: string;
  /** The preset pipeline a use-case card chose; omitted for built-ins. */
  pipeline?: KnowledgePipeline | null;
  query_pipeline?: KnowledgeQueryPipeline | null;
  description?: string;
  embed_profile?: string;
  chunk_strategy?: string;
  retriever_mode?: string;
  retriever_hybrid_alpha?: number | null;
  distance_metric?: string;
  /** `vector_store` names a connection; `provider` names a registered provider.
   *  A draft may leave it out until its "Where should it live?" step. */
  backing?: KnowledgeBacking;
  vector_store_connection_id?: string | null;
  provider?: string | null;
  provider_config?: Record<string, unknown>;
  sync_frequency?: string;
  /** `draft` saves a base the wizard has not finished. */
  status?: KnowledgeBaseStatus;
  draft?: KnowledgeDraftState;
}

/** Editable retrieval settings. Omitted fields are left unchanged. */
export interface KnowledgeBaseUpdate {
  /** Changing this clears `embed_dim`/`embed_model` server-side — the stored
   *  vectors were made by the old one, so the KB needs re-indexing. */
  embed_profile?: string;
  /** Splitting settings. Changing any of these applies on the next re-ingest. */
  chunk_strategy?: string;
  chunk_target_tokens?: number;
  chunk_overlap_pct?: number;
  retriever_mode?: string;
  retriever_top_k?: number;
  retriever_min_score?: number | null;
  retriever_filters?: Record<string, string | number | boolean>;
  /** Sent whole, never merged: the card edits the block as one thing, and a
   *  partial merge would make "clear the prompt" unexpressible. */
  prep?: PrepConfig;
  /** Binding an unbound base, or moving a bound one. Moving a
   *  populated base needs a re-index; the old store is purged of it. */
  backing?: KnowledgeBacking;
  vector_store_connection_id?: string | null;
  provider?: string | null;
  provider_config?: Record<string, unknown>;
  /** The ingest pipeline; `null` returns it to the built-in stages. */
  pipeline?: KnowledgePipeline | null;
  /** Query transforms and fusion weight; `null` for none. */
  query_pipeline?: KnowledgeQueryPipeline | null;
  /** See `KnowledgeBase.restricted`. */
  restricted?: boolean;
  /** Send `null` to return the KB to unweighted fusion. */
  retriever_hybrid_alpha?: number | null;
  retriever_neighbor_radius?: number;
  rerank_profile?: string;
  /** Send `null` to fall back to the KB's own results-per-search. */
  rerank_top_n?: number | null;
  distance_metric?: string;
  /** Sync settings. Takes effect from the next sweep tick, not immediately. */
  sync_frequency?: string;
  name?: string;
  /** Replaces a draft's saved wizard state; refused once published. */
  draft?: KnowledgeDraftState;
}

export interface KbDocument {
  id: string;
  kb_id: string;
  source_kind: string;
  uri: string;
  /** Extracted at ingest or set by hand; blank means "nothing extracted yet",
   *  in which case the UI shows the uri. */
  title: string;
  tags: string[];
  mime_type: string;
  status: string;
  /** How far this document currently is through its ingest. Empty when
   *  nothing is running. **Best-effort by contract** — a stale or empty value
   *  while `status` is `ingesting` is normal, so the UI treats it as a hint and
   *  never as the source of truth for whether work is happening. */
  ingest_stage: string;
  error: string;
  /** The last ingest worked but not as asked — a DOM selector matched
   *  nothing, say. Blank when there is nothing to say. Not an error: the
   *  document is `ready` and searchable, just not scoped the way it was set up. */
  warning: string;
  /** The crawl that discovered this page, or `null` for a top-level
   *  document. The table nests children under their parent. */
  parent_document_id: string | null;
  chunk_count: number;
  /** The declarative source-spec version this document's last ingest
   *  resolved; `null` for code-tier and built-in sources. */
  source_version: number | null;
  /** The pipeline run that wrote this document, for a
   *  `source_kind: 'workflow'` one; `null` for every other source. The server
   *  lifts it out of `source_config` rather than returning that column, so a
   *  source's credential binding and vendor params stay off the wire. */
  run_id: string | null;
  /** The asset an upload came from. While it is in Assets, Re-ingest reads
   *  the file from it; once it is gone the document needs a re-upload. */
  asset_id?: string | null;
  created_at: string;
  updated_at: string;
}

/** One pipeline run that wrote into this knowledge base (server
 *  `IndexingRunOut`). `documents`/`chunks` are what that run put *in this base*,
 *  counted off `kb_documents` — not what the run did overall. */
export interface IndexingRun {
  run_id: string;
  flow_id: string;
  flow_name: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  documents: number;
  chunks: number;
}

/** Which record fields are searched on, and which stay as filters. */
export interface FieldMap {
  embed: string[];
  metadata: string[];
}

export interface DocumentCreate {
  /** The four built-ins, or any *extension* source's kind — a
   *  declarative source names itself, so a closed union here would mean the
   *  frontend shipped a release per source. The union survives as
   *  documentation and still autocompletes; `(string & {})` is what keeps it
   *  from collapsing to plain `string`. */
  source_kind: 'url' | 'upload' | 'crawl' | 'local_volume' | (string & {});
  url?: string;
  text?: string;
  /** An uploaded file's bytes, base64. The endpoint has taken this since
   *  Only the client had never sent it, because until the wizard there
   *  was no upload affordance on any knowledge screen. */
  content_base64?: string;
  /** An upload already in Assets (the wizard's `knowledge` folder). The
   *  server reads its bytes, name and type; a file that has expired answers
   *  `409 asset_expired`. */
  asset_id?: string;
  filename?: string;
  mime_type?: string;
  title?: string;
  tags?: string[];
  /** DOM scoping, for `url` and `crawl`. A crawl passes both to every page
   *  it finds, which is what keeps a site's navigation out of every chunk. */
  content_selector?: string;
  exclude_selectors?: string[];
  /** `crawl` only. */
  max_pages?: number;
  use_sitemap?: boolean;
  /** `local_volume` only: an absolute folder (or file) on the server, and
   *  which files under it to index. Whether the path is readable depends on the
   *  deployment's configured roots, so the server answers that — never the
   *  client, which cannot see the filesystem it is naming. */
  path?: string;
  glob?: string;
  mime_allowlist?: string[];
  /** An extension source's own params, as its manifest declared them,
   *  plus the credential the user bound. Opaque to the client for the same
   *  reason it is opaque to core — the shape belongs to the source. */
  config?: Record<string, unknown>;
  credential_id?: string;
  /** Present only for a CSV/JSON file the user mapped; absent indexes the file
   *  as prose, which is what every document did before. */
  field_map?: FieldMap;
}

/** One field found in a structured file, as the picker shows it. */
export interface PreviewField {
  name: string;
  sample_values: string[];
  type_guess: 'string' | 'number' | 'boolean' | 'list' | 'object';
}

export interface DocumentPreview {
  format: string;
  fields: PreviewField[];
  record_count_estimate: number;
}

/**
 * Whether a file name looks like records, and so whether to offer the field
 * picker. A guess, deliberately: the server decides for real from the mime type
 * when it reads the file, and a wrong guess here costs a preview request that
 * comes back with a clear "this isn't a CSV or JSON file".
 */
export function structuredFormat(name: string): 'csv' | 'json' | 'jsonl' | null {
  const clean = name.split('?')[0].split('#')[0].toLowerCase();
  if (clean.endsWith('.csv')) return 'csv';
  if (clean.endsWith('.jsonl') || clean.endsWith('.ndjson')) return 'jsonl';
  if (clean.endsWith('.json')) return 'json';
  return null;
}

export const STRUCTURED_FORMAT_LABEL: Record<string, string> = {
  csv: 'spreadsheet (CSV)',
  json: 'JSON',
  jsonl: 'line-delimited JSON',
};

/** Editable document fields. Neither re-ingests: a title is display
 *  only, and tags reach chunk metadata on the next ingest. */
export interface DocumentPatch {
  title?: string;
  tags?: string[];
}

/** A tuned one-off retrieval from the playground. */
export interface KnowledgeSearchRequest {
  query: string;
  k?: number;
  mode?: string;
  alpha?: number | null;
  filters?: Record<string, string | number | boolean>;
  threshold?: number | null;
  /** 0-2 pieces either side of each match; omitted uses the KB's setting. */
  neighbor_radius?: number;
  /** `undefined` inherits the KB's setting; `true` re-ranks even without a
   *  rerank profile (the chat-model fallback), `false` never does. */
  rerank?: boolean;
  explain?: boolean;
  /** More knowledge bases to search with this one, as one ranked list. */
  also_search?: string[];
  /** Search as this end user — what a restricted base would show them. */
  principal?: string;
}

export interface SearchChunk {
  /** Which knowledge base it came from (a search can cover several). */
  kb_id?: string;
  id: string;
  document_id: string;
  document_title: string;
  ord: number;
  text: string;
  score: number;
  metadata: Record<string, unknown>;
  /**
   * Position in each pre-fusion candidate list, present only when `explain`
   * was requested. `null` means the chunk was not in that list at all — which
   * the UI must show differently from ranking last.
   */
  dense_rank: number | null;
  keyword_rank: number | null;
  /**
   * Surrounding text pulled in beside a match rather than a match itself.
   * `score` is 0 and means nothing here, so no match percentage may
   * be drawn for it.
   */
  is_context: boolean;
}

/** What the search actually ran with, after per-call args merged over the KB's
 * own settings. Echoed back because the surprising result is usually a KB
 * default the user forgot, not the ranking. */
export interface SearchUsedConfig {
  mode: string;
  k: number;
  alpha: number | null;
  distance_metric: string;
  embed_profile: string;
  vector_store: string;
  neighbor_radius: number;
  /** Whether a second pass actually reordered these — `false` covers both "not
   *  asked for" and "asked for and could not run". */
  reranked: boolean;
  /** `"dense-only"` when hybrid was asked for and the store cannot do
   *  keyword search. `null` means the search ran as configured. */
  degraded: string | null;
  /** Each retrieval stage that ran, in order. */
  stages?: SearchStageTrace[];
}

export interface SearchStageTrace {
  name: string;
  duration_ms: number;
  input_count: number;
  output_count: number;
  detail: Record<string, unknown>;
}

export interface KnowledgeSearchResult {
  chunks: SearchChunk[];
  used: SearchUsedConfig;
}

export const listKnowledgeBases = () =>
  api<{ items: KnowledgeBase[] }>('/api/knowledge-bases');

export const searchKnowledgeBase = (kbId: string, body: KnowledgeSearchRequest) =>
  api<KnowledgeSearchResult>(`/api/knowledge-bases/${kbId}/search`, {
    method: 'POST',
    body,
  });

/** What this KB's chunks can be filtered on, read from the chunks themselves
 *  — there is no declared schema for chunk metadata to read instead. */
export const listMetadataKeys = (kbId: string) =>
  api<{ keys: MetadataKey[] }>(`/api/knowledge-bases/${kbId}/metadata-keys`);

export const createKnowledgeBase = (body: KnowledgeBaseCreate) =>
  api<KnowledgeBase>('/api/knowledge-bases', { method: 'POST', body });

export const updateKnowledgeBase = (id: string, body: KnowledgeBaseUpdate) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${id}`, { method: 'PATCH', body });

/** Finish a draft — it becomes usable, and its wizard state is dropped. */
export const publishKnowledgeBase = (id: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${id}/publish`, { method: 'POST' });

export const getKnowledgeBase = (id: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${id}`);

export const deleteKnowledgeBase = (id: string) =>
  api<void>(`/api/knowledge-bases/${id}`, { method: 'DELETE' });

export const listDocuments = (kbId: string) =>
  api<{ items: KbDocument[] }>(`/api/knowledge-bases/${kbId}/documents`);

/** The runs that fed this knowledge base, newest first (at most ten).
 *  One request answers three views of the same join — which workflows feed it,
 *  what the recent runs did, and when it was last indexed — because three
 *  requests for three views of one join drift. */
export const listIndexingRuns = (kbId: string) =>
  api<{ items: IndexingRun[] }>(`/api/knowledge-bases/${kbId}/indexing-runs`);

/**
 * What the built-in pipeline can actually parse (`parse_blocks`).
 *
 * **Word is deliberately absent** — the pre-wizard copy advertised
 * "PDF/Word/MD/text" while no phase ever specified a `.docx` parser. A dropzone
 * that accepts a file the pipeline cannot read produces a document that fails
 * at ingest, which is a worse experience than not offering it. Shared between
 * every place a document dropzone appears, so the two never drift apart.
 */
export const DOCUMENT_UPLOAD_ACCEPT = '.pdf,.md,.markdown,.txt,.html,.htm,.json,.jsonl,.csv';
export const DOCUMENT_UPLOAD_ACCEPT_HINT =
  'PDF, Markdown, text, HTML, JSON or CSV. Up to 25 MB each — large PDFs can take a few minutes to process.';

/**
 * Must stay equal to `MAX_DOCUMENT_BYTES` in `packages/nodes/tamtree_nodes/knowledge/sources.py`,
 * which is the gate that actually refuses a document; this one exists so the
 * dropzone can say no without a round trip.
 *
 * **25 MB is now a size the pipeline can finish, which it previously was not.**
 * Ingestion declared a 30-minute budget and never heartbeated, so the true
 * ceiling for one document was 90 seconds of wall clock — a few hundred KB of
 * text — and a 20 MB PDF failed as a bare `Heartbeat timeout`. That gap is what
 * the large-documents work closed: the beat is threaded and
 * called, the parse runs off the event loop, embedding is sliced into
 * provider-sized requests, and the upsert writes many rows per statement.
 *
 * Why the hint now mentions minutes: a large PDF genuinely takes them, and the
 * 30-minute activity budget is a real ceiling rather than an unreachable one.
 * A 25 MB *scanned* PDF is still a poor document to upload — it is images, so
 * it yields almost no text however long it is given.
 */
export const MAX_DOCUMENT_UPLOAD_BYTES = 25 * 1024 * 1024;

/**
 * A `File` as an upload document.
 *
 * Base64 through `FileReader` rather than a multipart POST, because that is the
 * shape the endpoint has always accepted and adding a second content channel to
 * it would mean two code paths for "the bytes of a document". The cost is ~33%
 * on the wire for files the dropzone already caps.
 */
export function fileToDocument(file: File): Promise<DocumentCreate> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error(`Couldn’t read ${file.name}`));
    reader.onload = () => {
      const result = String(reader.result ?? '');
      // `readAsDataURL` yields `data:<mime>;base64,<payload>`; the endpoint
      // wants the payload alone.
      const comma = result.indexOf(',');
      resolve({
        source_kind: 'upload',
        filename: file.name,
        // The browser's guess is often '' for markdown and text; the server
        // sniffs the extension, so an empty string is better than a wrong one.
        mime_type: file.type || 'text/plain',
        content_base64: comma >= 0 ? result.slice(comma + 1) : '',
      });
    };
    reader.readAsDataURL(file);
  });
}

/**
 * An upload, by way of Assets › knowledge. The file is stored as an asset
 * first (tagged, deleted 24 hours after upload), and the document names it, so
 * Re-ingest can read it again for as long as it is there.
 */
export async function uploadToKnowledge(file: File): Promise<DocumentCreate> {
  const asset = await uploadAsset(file, { folder: KNOWLEDGE_FOLDER });
  return {
    source_kind: 'upload',
    asset_id: asset.id,
    filename: asset.name,
    mime_type: asset.mime_type,
  };
}

export const createDocument = (kbId: string, body: DocumentCreate) =>
  api<KbDocument>(`/api/knowledge-bases/${kbId}/documents`, { method: 'POST', body });

/** Describe the fields in a structured file, before indexing it. Takes
 *  the same payload as `createDocument`, so nothing is reshaped between
 *  previewing a file and adding it. */
export const previewDocument = (kbId: string, body: DocumentCreate) =>
  api<DocumentPreview>(`/api/knowledge-bases/${kbId}/documents/preview`, {
    method: 'POST',
    body,
  });

export const updateDocument = (kbId: string, docId: string, body: DocumentPatch) =>
  api<KbDocument>(`/api/knowledge-bases/${kbId}/documents/${docId}`, {
    method: 'PATCH',
    body,
  });

export const reingestDocument = (kbId: string, docId: string) =>
  api<KbDocument>(`/api/knowledge-bases/${kbId}/documents/${docId}/reingest`, {
    method: 'POST',
  });

export const deleteDocument = (kbId: string, docId: string) =>
  api<void>(`/api/knowledge-bases/${kbId}/documents/${docId}`, { method: 'DELETE' });

export const reindexKnowledgeBase = (kbId: string) =>
  api<{ items: KbDocument[] }>(`/api/knowledge-bases/${kbId}/reindex`, { method: 'POST' });

/**
 * Re-fetch now, without waiting for the sweep.
 *
 * Distinct from `reindexKnowledgeBase`, which rebuilds the vectors. This
 * honours the change-detection skip, so a KB whose sources have not changed
 * costs nothing — which is what makes it safe to press repeatedly. It returns
 * only the documents it actually started, uploads being skipped.
 */
export const syncKnowledgeBase = (kbId: string) =>
  api<{ items: KbDocument[] }>(`/api/knowledge-bases/${kbId}/sync`, { method: 'POST' });

/** Plain-language ingestion status badge copy (no raw enum values). */
export const DOCUMENT_STATUS_LABEL: Record<string, string> = {
  pending: 'Queued',
  ingesting: 'Processing',
  ready: 'Ready',
  error: 'Failed',
  // An upload's file is deleted once it is indexed, so re-indexing it
  // needs the file again.
  needs_reupload: 'Re-upload to re-index',
};

/** What to call a document in a list. Falls back to the uri, then to the
 *  source kind — a row with no name at all is worse than a technical one. */
export function documentLabel(doc: Pick<KbDocument, 'title' | 'uri' | 'source_kind'>): string {
  return doc.title || doc.uri || doc.source_kind;
}

export function documentStatusLabel(status: string): string {
  return DOCUMENT_STATUS_LABEL[status] ?? status;
}

/**
 * What each ingest stage is called in plain language.
 *
 * Named for what is happening to the user's document, not for the pipeline
 * phase — "Reading…" rather than "fetching", "Saving…" rather than "indexing".
 * `discovering` is the crawl's own: it is enumerating pages, and calling
 * that "Reading…" would suggest it had started on the content.
 */
export const INGEST_STAGE_LABEL: Record<string, string> = {
  discovering: 'Finding pages…',
  fetching: 'Reading…',
  parsing: 'Splitting…',
  preparing: 'Preparing…',
  embedding: 'Indexing…',
  indexing: 'Saving…',
};

/**
 * The stage to show for a document, or `''` for none.
 *
 * Only ever shown for a document that is actually `ingesting`. The stage is
 * best-effort by contract — a write may be lost, and the column is not cleared
 * until a terminal status — so trusting it on its own would leave "Embedding…"
 * on a document that finished minutes ago. `status` is the truth; the stage
 * only refines it.
 */
export function ingestStageLabel(doc: Pick<KbDocument, 'status' | 'ingest_stage'>): string {
  if (doc.status !== 'ingesting') return '';
  return INGEST_STAGE_LABEL[doc.ingest_stage] ?? '';
}

/** Whether anything in this list is still being worked on. */
export function hasActiveDocument(docs: KbDocument[] | undefined): boolean {
  return (docs ?? []).some((doc) => doc.status === 'pending' || doc.status === 'ingesting');
}

/** How often to re-read the documents list: every 2s while work is in flight,
 *  never once it settles. Polling rather than SSE — this changes a few
 *  times per document, and a worker→API→client fanout is not worth building for
 *  that. */
export const DOCUMENT_POLL_MS = 2000;

export function documentsRefetchInterval(docs: KbDocument[] | undefined): number | false {
  return hasActiveDocument(docs) ? DOCUMENT_POLL_MS : false;
}

/** The listing's counterpart: poll while any KB has work in flight. */
export function knowledgeBasesRefetchInterval(
  kbs: KnowledgeBase[] | undefined,
): number | false {
  const busy = (kbs ?? []).some((kb) => kb.active_document_count > 0);
  return busy ? DOCUMENT_POLL_MS : false;
}

/** "3 of 12 documents processing", or `''` when nothing is running. */
export function ingestActivityLabel(docs: KbDocument[] | undefined): string {
  const all = docs ?? [];
  const active = all.filter(
    (doc) => doc.status === 'pending' || doc.status === 'ingesting',
  ).length;
  if (active === 0) return '';
  return `${active} of ${all.length} document${all.length === 1 ? '' : 's'} processing`;
}

/**
 * Store names come from the extension inventory, not from here.
 *
 * This used to be a two-entry map of vendor names — the frontend half of
 * naming vendors in core, since adding a store meant editing it. `storeLabel` in
 * `lib/api/vector-stores.ts` reads the manifest instead; the raw name is the
 * fallback, because an adapter that declares no manifest still has to render as
 * something and its own name is the only honest answer.
 */
export function vectorStoreLabel(name: string): string {
  return name;
}
