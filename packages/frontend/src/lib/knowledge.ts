/**
 * Knowledge bases API mirrors (P6.1): `/api/knowledge-bases` CRUD plus per-KB
 * documents + ingestion controls. Field names match the server's Pydantic
 * models — the JSON is the contract.
 */

import { KNOWLEDGE_FOLDER, uploadAsset } from './assets';
import type { StoreHealthCheck } from './vectorStores';
import { api } from './api';

/** The three retrieval strategies a KB / search call can use (§17.5). */
export const RETRIEVER_MODES = ['hybrid', 'dense', 'keyword'] as const;
export type RetrieverMode = (typeof RETRIEVER_MODES)[number];

export const RETRIEVER_MODE_LABEL: Record<RetrieverMode, string> = {
  hybrid: 'Hybrid (meaning + keywords)',
  dense: 'Meaning (semantic)',
  keyword: 'Keywords only',
};

/**
 * How a document is split before it is embedded (D-K3). The labels say what the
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
 * How a KB measures "close" between a question and a chunk (D-K2). Cosine is
 * the default and the only metric the built-in store indexes, so it is the
 * recommendation rather than merely the first entry.
 */
/**
 * How much surrounding text to pull in beside each match (D-K4). Phrased as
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
 * How often the scheduled sweep re-fetches a KB's documents (D-K7). Phrased as
 * a cadence the user chooses, not as the interval the scan computes — and
 * "Manually" leads because it is the default and the pre-P6.1 behaviour.
 */
export const SYNC_FREQUENCIES = ['manual', '6h', 'daily', 'weekly'] as const;
export type SyncFrequency = (typeof SYNC_FREQUENCIES)[number];

export const SYNC_FREQUENCY_LABEL: Record<SyncFrequency, string> = {
  manual: 'Manually',
  '6h': 'Every 6 hours',
  daily: 'Daily',
  weekly: 'Weekly',
};

/** Document sources with nowhere to re-read from: an upload (pasted text is
 *  stored as one) and a workflow-written document. Mirrors the server's
 *  `kind_is_re_syncable`, which a Sync press honours by skipping these. */
export const NOT_RE_SYNCABLE_KINDS: ReadonlySet<string> = new Set(['upload', 'workflow']);

/**
 * The file name pasted text is stored under when the person gives none
 * (journey review, 2026-12-13). Every paste used to go in as `pasted.txt`, so
 * one starting `# Remote work` was parsed as plain text: no title (every paste
 * listed as "pasted.txt") and no splitting at its headings. Text with a
 * markdown heading is now `pasted.md`, sent as markdown (`pasteMimeType`), so
 * the title and the sections come from the same parser an uploaded `.md` gets.
 */
export function defaultPasteFilename(text: string): string {
  return /^ {0,3}#{1,6}[ \t]+\S/m.test(text) ? 'pasted.md' : 'pasted.txt';
}

/**
 * The mime type pasted text is sent with. A name ending `.md` is sent as
 * markdown: the server routes only record formats (`.csv`, `.json`) by name,
 * so `text/plain` would still parse `pasted.md` as plain text. Every other
 * name stays `text/plain`, which keeps `products.csv` routing as records by
 * its name.
 */
export function pasteMimeType(filename: string): string {
  return /\.(md|markdown)$/i.test(filename.trim()) ? 'text/markdown' : 'text/plain';
}

/** The listing card's sync word, or `null` where syncing does not apply. A
 *  base that has never synced and is not scheduled to is not "never synced":
 *  it is a base of uploads, and saying so read as a fault. */
export function cardSyncLabel(
  kb: Pick<KnowledgeBase, 'last_synced_at' | 'sync_frequency' | 'mode'>,
): 'synced' | 'never synced' | null {
  if (kb.mode === 'attached') return null;
  if (kb.last_synced_at) return 'synced';
  return kb.sync_frequency && kb.sync_frequency !== 'manual' ? 'never synced' : null;
}

const FIELD_LABEL: Record<string, string> = {
  filename: 'File name',
  mime: 'File type',
  mime_type: 'File type',
  url: 'Address',
  uri: 'Address',
  headings_path: 'Section',
  source_kind: 'Source',
  title: 'Title',
  page: 'Page',
  path: 'Path',
  asset_id: 'Asset',
};

/** A stored field name as a person reads it: `mime_type` is "File type", and a
 *  field nobody named reads as a sentence-case phrase ("crawl_depth" → "Crawl
 *  depth") rather than as a column name. */
export function fieldLabel(key: string): string {
  if (FIELD_LABEL[key]) return FIELD_LABEL[key];
  const words = key.replace(/[_-]+/g, ' ').trim();
  return words === '' ? key : words.charAt(0).toUpperCase() + words.slice(1);
}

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

/** P6.2 (D-K7) crawl bounds, mirroring the source's own constants. */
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

/** One key a KB's chunks carry, with a few short values seen under it (P4.2). */
export interface MetadataKey {
  name: string;
  sample_values: string[];
}

/** P7.3 (D-K14/D-K16): what happens to a document between parse and chunk.
 *  `{}` — the default — means nothing does, which is the pre-P7.3 pipeline. */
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
  /** Neural weight in [0,1]; `null` means unweighted (see D-K1). */
  retriever_hybrid_alpha: number | null;
  /** How many pieces either side of a match to include as context (0-2). */
  retriever_neighbor_radius: number;
  /** P5.2: the model profile a re-ranking pass uses; empty means no re-ranking
   *  with a dedicated model. */
  rerank_profile: string;
  /** How many results to keep after re-ranking; `null` uses the KB's own k. */
  rerank_top_n: number | null;
  distance_metric: string;
  vector_store: string;
  /** P8.1 (D-K12): the connection these vectors live in, or `null` for the
   *  built-in store — which is every knowledge base until someone brings one. */
  /** ADR D1: `null` for an unbound base (one a template carried in), which
   *  refuses documents and search with `needs_storage` until it is bound. */
  backing: KnowledgeBacking | null;
  provider: string | null;
  provider_config: Record<string, unknown>;
  /** C3 (ADR D2): parser, chunker, enrichers and on_error, or `null` for the
   *  built-in stages. Edited in Studio from Batch F; set over the API today. */
  pipeline?: KnowledgePipeline | null;
  /** D3: query transforms, their model profile and this KB's fusion weight. */
  query_pipeline?: KnowledgeQueryPipeline | null;
  /** G2: answers only on behalf of a known end user, through a source that
   *  can filter by them. */
  restricted?: boolean;
  vector_store_connection_id: string | null;
  /** ADR D3: `attached` reads an existing collection, read-only. */
  mode?: 'managed' | 'attached';
  /** ADR D3: the collection an attached base reads, and its mapping. */
  attached?: AttachedCollection | null;
  /** P3.4: the `provider/model` this KB's vectors were produced with; empty
   *  until its first successful ingest records one. */
  embed_model: string;
  /** P7.3: the preparation block. Always present; `{}` is "prepare nothing". */
  prep: PrepConfig;
  /** P6.1 (D-K7): how often the sweep re-fetches this KB's documents. */
  sync_frequency: string;
  /** When the sweep last ran for this KB; `null` until it first does. */
  last_synced_at: string | null;
  document_count: number;
  /** P6.3: how many documents are still being worked on, and how many failed.
   *  Counted server-side because the listing never loads the documents. */
  active_document_count: number;
  error_document_count: number;
  chunk_count: number;
  created_at: string;
  updated_at: string;
  /** H2: `draft` until its setup wizard is finished. Nothing can use a draft —
   *  agents cannot attach it, and searches and workflow nodes refuse it. */
  status: KnowledgeBaseStatus;
  /** H2: a draft's saved wizard state (`{}` once published). */
  draft: KnowledgeDraftState;
  /** 2.2/2.3: the index behind a vector-store KB, on the detail read only. */
  index?: KbIndex | null;
}

/** 2.3: a rebuild in progress — the generation being built, and how far. */
export interface KbRebuild {
  generation: number;
  started_at: string;
  total: number;
  done: number;
  /** Will not get there without someone acting (a failed ingest, a missing file). */
  failed: number;
  pending: number;
  embed_profile: string;
  connection_id: string | null;
  metric: string;
}

export interface KbIndex {
  generation: number;
  /** Saved settings that apply once a rebuild swaps. */
  needs_rebuild: boolean;
  rebuild: KbRebuild | null;
  /** 2.4: collections a drop failed to remove, retried every few minutes. */
  pending_drops: number;
}

/** 2.3: what a rebuild would do, asked before starting one. */
export interface RebuildPreflight {
  documents: number;
  cannot_rebuild: number;
  tokens: number;
  cost_usd: number | null;
  moving: boolean;
  supported: boolean;
  detail: string;
}

export type KnowledgeBaseStatus = 'draft' | 'active';

/** H2: what the create wizard saves so a draft reopens where it was left.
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
/** 5.3: where a knowledge base stands, as everything that offers one shows
 *  it — the agent picker, a workflow step's picker, the step's notice. */
export type KbReadinessState =
  | 'draft'
  | 'unbound'
  | 'store_unhealthy'
  | 'empty'
  | 'indexing'
  | 'failed'
  | 'ready';

export interface KbReadiness {
  state: KbReadinessState;
  /** A short phrase: "Indexing 3 documents", "2 failed". */
  label: string;
  tone: 'good' | 'warn' | 'danger' | 'neutral';
  /** Whether it can be chosen at all. A draft or a base with no storage
   *  refuses every search; the rest search what they have. */
  usable: boolean;
  /** Where the fix is. */
  fix: { label: string; href: string } | null;
}

type ReadinessInput = Pick<KnowledgeBase, 'id' | 'status' | 'backing'> &
  Partial<Pick<KnowledgeBase, 'mode' | 'attached'>> &
  Partial<
    Pick<
      KnowledgeBase,
      'document_count' | 'active_document_count' | 'error_document_count' | 'chunk_count'
    >
  >;

export function kbReadiness(kb: ReadinessInput, storeHealth?: string | null): KbReadiness {
  const page = `/knowledge/${kb.id}`;
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
  // ADR D3: an attached base reads a collection that is already full; it has
  // no documents of its own to count, so it is ready as soon as it exists.
  if (kb.mode === 'attached' && kb.status !== 'draft')
    return {
      state: 'ready',
      label: kb.attached ? `Reads ${kb.attached.collection}` : 'Reads an existing collection',
      tone: 'good',
      usable: true,
      fix: null,
    };
  if (kb.status === 'draft')
    return {
      state: 'draft',
      label: 'Draft — not set up yet',
      tone: 'neutral',
      usable: false,
      fix: { label: 'Finish setting it up', href: page },
    };
  if (kb.backing === null)
    return {
      state: 'unbound',
      label: 'No storage chosen',
      tone: 'warn',
      usable: false,
      fix: { label: 'Choose where it lives', href: `${page}?tab=settings` },
    };
  if (storeHealth === 'open')
    return {
      state: 'store_unhealthy',
      label: 'Its store isn’t answering',
      tone: 'danger',
      usable: true,
      fix: { label: 'Check the connection', href: '/settings/vector-stores' },
    };
  const documents = kb.document_count ?? 0;
  const active = kb.active_document_count ?? 0;
  const failed = kb.error_document_count ?? 0;
  if (documents === 0)
    return {
      state: 'empty',
      label: 'No documents yet',
      tone: 'warn',
      usable: true,
      fix: { label: 'Add documents', href: page },
    };
  if (active > 0 && (kb.chunk_count ?? 0) === 0)
    return {
      state: 'indexing',
      label: `Indexing ${plural(active, 'document')}`,
      tone: 'warn',
      usable: true,
      fix: { label: 'See progress', href: page },
    };
  if (failed > 0)
    return {
      state: 'failed',
      label: `${failed} failed`,
      tone: 'warn',
      usable: true,
      fix: { label: 'See what failed', href: page },
    };
  return { state: 'ready', label: 'Ready', tone: 'good', usable: true, fix: null };
}

/** 5.3: a knowledge base as a picker row: its name, and where it stands when
 *  that is not "ready", so an empty or indexing base is chosen knowingly. */
export function kbOptionLabel(kb: ReadinessInput & { name: string }): string {
  const readiness = kbReadiness(kb);
  return readiness.state === 'ready' ? kb.name : `${kb.name} — ${readiness.label.toLowerCase()}`;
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

/** ADR D1: where a knowledge base's knowledge lives. Nothing defaults it. */
export type KnowledgeBacking = 'vector_store' | 'provider';

/** ADR D3: how an existing collection's points read as passages. */
export interface AttachedCollection {
  collection: string;
  /** The vector to search; empty for the collection's one unnamed vector. */
  vector: string;
  text_field: string;
  id_field: string;
  title_field: string;
  uri_field: string;
  metadata_fields: string[];
}

export interface KnowledgeBaseCreate {
  name: string;
  /** ADR D3: attach an existing collection instead of building one. */
  mode?: 'managed' | 'attached';
  attached?: AttachedCollection;
  /** F1: the preset pipeline a use-case card chose; omitted for built-ins. */
  pipeline?: KnowledgePipeline | null;
  query_pipeline?: KnowledgeQueryPipeline | null;
  description?: string;
  embed_profile?: string;
  chunk_strategy?: string;
  retriever_mode?: string;
  retriever_hybrid_alpha?: number | null;
  distance_metric?: string;
  /** `vector_store` names a connection; `provider` names a registered provider.
   *  H2: a draft may leave it out until its "Where should it live?" step. */
  backing?: KnowledgeBacking;
  vector_store_connection_id?: string | null;
  provider?: string | null;
  provider_config?: Record<string, unknown>;
  sync_frequency?: string;
  /** H2: `draft` saves a base the wizard has not finished. */
  status?: KnowledgeBaseStatus;
  draft?: KnowledgeDraftState;
}

/** Editable retrieval settings (P6.7). Omitted fields are left unchanged. */
export interface KnowledgeBaseUpdate {
  /** 4.8: editable on the detail page (with `name`, below). */
  description?: string;
  /** Changing this clears `embed_dim`/`embed_model` server-side — the stored
   *  vectors were made by the old one, so the KB needs re-indexing (P3.4). */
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
  /** ADR D1: binding an unbound base, or moving a bound one. Moving a
   *  populated base needs a re-index; the old store is purged of it. */
  backing?: KnowledgeBacking;
  vector_store_connection_id?: string | null;
  provider?: string | null;
  provider_config?: Record<string, unknown>;
  /** C3/F2: the ingest pipeline; `null` returns it to the built-in stages. */
  pipeline?: KnowledgePipeline | null;
  /** D3/F2: query transforms and fusion weight; `null` for none. */
  query_pipeline?: KnowledgeQueryPipeline | null;
  /** G2: see `KnowledgeBase.restricted`. */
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
  /** H2: replaces a draft's saved wizard state; refused once published. */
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
  /** P6.3: how far this document currently is through its ingest. Empty when
   *  nothing is running. **Best-effort by contract** — a stale or empty value
   *  while `status` is `ingesting` is normal, so the UI treats it as a hint and
   *  never as the source of truth for whether work is happening. */
  ingest_stage: string;
  error: string;
  /** P6.2: the last ingest worked but not as asked — a DOM selector matched
   *  nothing, say. Blank when there is nothing to say. Not an error: the
   *  document is `ready` and searchable, just not scoped the way it was set up. */
  warning: string;
  /** P6.2: the crawl that discovered this page, or `null` for a top-level
   *  document. The table nests children under their parent. */
  parent_document_id: string | null;
  chunk_count: number;
  /** The declarative source-spec version this document's last ingest
   *  resolved; `null` for code-tier and built-in sources (D-H1). */
  source_version: number | null;
  /** P9.3: the pipeline run that wrote this document, for a
   *  `source_kind: 'workflow'` one; `null` for every other source. The server
   *  lifts it out of `source_config` rather than returning that column, so a
   *  source's credential binding and vendor params stay off the wire. */
  run_id: string | null;
  /** H4: the asset an upload came from. While it is in Assets, Re-ingest reads
   *  the file from it; once it is gone the document needs a re-upload. */
  asset_id?: string | null;
  /** Knowledge indexing 4.2: what the current or last ingest reported. */
  progress?: DocumentProgress;
  /** 2.3: added during a rebuild, so searchable once it swaps. */
  searchable_after_rebuild?: boolean;
  created_at: string;
  updated_at: string;
}

/** P9.3: one pipeline run that wrote into this knowledge base (server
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

/** Which record fields are searched on, and which stay as filters (P4.1). */
export interface FieldMap {
  embed: string[];
  metadata: string[];
}

export interface DocumentCreate {
  /** Knowledge indexing 1.6, uploads only: what to do when this knowledge base
   *  already has the same bytes. `ask` (the server's default) answers 409
   *  `duplicate`; `replace` refreshes that document; `keep_both` adds anyway. */
  on_duplicate?: 'ask' | 'replace' | 'keep_both';
  /** The four built-ins, or any *extension* source's kind (P7.2) — a
   *  declarative source names itself, so a closed union here would mean the
   *  frontend shipped a release per source. The union survives as
   *  documentation and still autocompletes; `(string & {})` is what keeps it
   *  from collapsing to plain `string`. */
  source_kind: 'url' | 'upload' | 'crawl' | 'local_volume' | (string & {});
  url?: string;
  text?: string;
  /** P11.1: an uploaded file's bytes, base64. The endpoint has taken this since
   *  P6.1 — only the client had never sent it, because until the wizard there
   *  was no upload affordance on any knowledge screen. */
  content_base64?: string;
  /** H1: an upload already in Assets (the wizard's `knowledge` folder). The
   *  server reads its bytes, name and type; a file that has expired answers
   *  `409 asset_expired`. */
  asset_id?: string;
  filename?: string;
  mime_type?: string;
  title?: string;
  tags?: string[];
  /** P6.2 DOM scoping, for `url` and `crawl`. A crawl passes both to every page
   *  it finds, which is what keeps a site's navigation out of every chunk. */
  content_selector?: string;
  exclude_selectors?: string[];
  /** `crawl` only. */
  max_pages?: number;
  use_sitemap?: boolean;
  /** P7.1 `local_volume` only: an absolute folder (or file) on the server, and
   *  which files under it to index. Whether the path is readable depends on the
   *  deployment's configured roots, so the server answers that — never the
   *  client, which cannot see the filesystem it is naming. */
  path?: string;
  glob?: string;
  mime_allowlist?: string[];
  /** P7.2: an extension source's own params, as its manifest declared them,
   *  plus the credential the user bound. Opaque to the client for the same
   *  reason it is opaque to core — the shape belongs to the source. */
  config?: Record<string, unknown>;
  credential_id?: string;
  /** Present only for a CSV/JSON file the user mapped; absent indexes the file
   *  as prose, which is what every document did before P4.1. */
  field_map?: FieldMap;
}

/** One field found in a structured file, as the picker shows it (P4.1). */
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

/** Editable document fields (P3.3). Neither re-ingests: a title is display
 *  only, and tags reach chunk metadata on the next ingest. */
export interface DocumentPatch {
  title?: string;
  tags?: string[];
}

/** A tuned one-off retrieval from the playground (P1.2). */
export interface KnowledgeSearchRequest {
  query: string;
  /** 4.5, editors only: search with exactly `filters`, not merged over the
   *  base's own. */
  filters_mode?: 'merge' | 'replace';
  /** 4.5, editors only: search with no relevance floor at all. */
  no_floor?: boolean;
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
  /** F3: more knowledge bases to search with this one, as one ranked list. */
  also_search?: string[];
  /** G2: search as this end user — what a restricted base would show them. */
  principal?: string;
  /** 4.6: question rewrites to run instead of the base's own; `[]` for none. */
  transforms?: string[];
  /** 4.6: above 1, a deep search of up to this many rounds. */
  max_rounds?: number;
  /** 4.6: pack the results for a context of this many tokens. */
  token_budget?: number;
}

export interface SearchChunk {
  /** F3: which knowledge base it came from (a search can cover several). */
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
   * Surrounding text pulled in beside a match rather than a match itself
   * (D-K4). `score` is 0 and means nothing here, so no match percentage may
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
  /** P8.2: `"dense-only"` when hybrid was asked for and the store cannot do
   *  keyword search. `null` means the search ran as configured. */
  degraded: string | null;
  /** D1: each retrieval stage that ran, in order. */
  stages?: SearchStageTrace[];
}

export interface SearchStageTrace {
  name: string;
  duration_ms: number;
  input_count: number;
  output_count: number;
  detail: Record<string, unknown>;
}

/**
 * Whether a search found something that answers the question (journey review
 * #1). Judged by the server from closeness in meaning, measured against the
 * embedding model's floor, and from the question's words in the top passage.
 * "% of top" could not say this: it scores every first result as perfect.
 */
export interface MatchVerdict {
  strength: 'strong' | 'weak' | 'unknown';
  reason:
    | 'close_in_meaning'
    | 'shares_words'
    | 'not_close'
    | 'no_shared_words'
    | 'unclear'
    | 'no_results';
  meaning: number | null;
  floor: number | null;
  shared_words: number | null;
}

export interface KnowledgeSearchResult {
  chunks: SearchChunk[];
  used: SearchUsedConfig;
  /** Absent only from a server that predates it. */
  match?: MatchVerdict | null;
}

export const listKnowledgeBases = () =>
  api<{ items: KnowledgeBase[] }>('/api/knowledge-bases');

export const searchKnowledgeBase = (kbId: string, body: KnowledgeSearchRequest) =>
  api<KnowledgeSearchResult>(`/api/knowledge-bases/${kbId}/search`, {
    method: 'POST',
    body,
  });

/** What this KB's chunks can be filtered on, read from the chunks themselves
 *  (P4.2) — there is no declared schema for chunk metadata to read instead. */
export const listMetadataKeys = (kbId: string) =>
  api<{ keys: MetadataKey[] }>(`/api/knowledge-bases/${kbId}/metadata-keys`);

export const createKnowledgeBase = (body: KnowledgeBaseCreate) =>
  api<KnowledgeBase>('/api/knowledge-bases', { method: 'POST', body });

export const updateKnowledgeBase = (id: string, body: KnowledgeBaseUpdate) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${id}`, { method: 'PATCH', body });

/** H2: finish a draft — it becomes usable, and its wizard state is dropped. */
export const publishKnowledgeBase = (id: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${id}/publish`, { method: 'POST' });

export const getKnowledgeBase = (id: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${id}`);

export const deleteKnowledgeBase = (id: string) =>
  api<void>(`/api/knowledge-bases/${id}`, { method: 'DELETE' });

export const listDocuments = (kbId: string) =>
  api<{ items: KbDocument[] }>(`/api/knowledge-bases/${kbId}/documents`);

/** P9.3: the runs that fed this knowledge base, newest first (at most ten).
 *  One request answers three views of the same join — which workflows feed it,
 *  what the recent runs did, and when it was last indexed — because three
 *  requests for three views of one join drift. */
export const listIndexingRuns = (kbId: string) =>
  api<{ items: IndexingRun[] }>(`/api/knowledge-bases/${kbId}/indexing-runs`);

/**
 * What the built-in pipeline can actually parse — the fallback for the first
 * render only. Knowledge indexing 1.6: the server serves the real list
 * (`GET /api/knowledge-bases/document-types`, from `SUPPORTED_DOCUMENT_TYPES`)
 * and `documentUploadRules` builds the dropzone from it, so this copy can no
 * longer drift from what an upload accepts. Word is in: the parser has read
 * `.docx` since P3.1, and leaving it out only turned away files that work.
 */
export const DOCUMENT_UPLOAD_ACCEPT =
  '.pdf,.docx,.md,.markdown,.txt,.html,.htm,.json,.jsonl,.ndjson,.csv';
export const DOCUMENT_UPLOAD_ACCEPT_HINT =
  'PDF, Word, Markdown, text, HTML, JSON or CSV. Up to 25 MB each — large PDFs can take a few minutes to process.';

/** Knowledge indexing 1.6: what an upload may be, as the server serves it. */
export interface DocumentTypes {
  types: { label: string; mime: string; extensions: string[] }[];
  max_bytes: number;
}

export const getDocumentTypes = () =>
  api<DocumentTypes>('/api/knowledge-bases/document-types');

/** The dropzone's `accept`, size limit and hint, from the served table when it
 *  has arrived and from the constants above until then. */
export function documentUploadRules(served?: DocumentTypes): {
  accept: string;
  maxBytes: number;
  hint: string;
} {
  if (!Array.isArray(served?.types) || served.types.length === 0) {
    return {
      accept: DOCUMENT_UPLOAD_ACCEPT,
      maxBytes: MAX_DOCUMENT_UPLOAD_BYTES,
      hint: DOCUMENT_UPLOAD_ACCEPT_HINT,
    };
  }
  const labels = served.types.map((type) => type.label);
  const named =
    labels.length > 1 ? `${labels.slice(0, -1).join(', ')} or ${labels[labels.length - 1]}` : labels[0];
  const mb = Math.round(served.max_bytes / (1024 * 1024));
  return {
    accept: served.types.flatMap((type) => type.extensions).join(','),
    maxBytes: served.max_bytes,
    hint: `${named}. Up to ${mb} MB each — large PDFs can take a few minutes to process.`,
  };
}

/**
 * Must stay equal to `MAX_DOCUMENT_BYTES` in `packages/nodes/tamtree_nodes/knowledge.py`,
 * which is the gate that actually refuses a document; this one exists so the
 * dropzone can say no without a round trip.
 *
 * **25 MB is now a size the pipeline can finish, which it previously was not.**
 * Ingestion declared a 30-minute budget and never heartbeated, so the true
 * ceiling for one document was 90 seconds of wall clock — a few hundred KB of
 * text — and a 20 MB PDF failed as a bare `Heartbeat timeout`. That gap is what
 * `changes/2026-08-14-kb-large-documents` closed: the beat is threaded and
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
 * A `File` as an upload document (P11.1).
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
 * H4: an upload, by way of Assets › knowledge. The file is stored as an asset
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

/** Describe the fields in a structured file, before indexing it (P4.1). Takes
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

/** B5/3.4: is the store this KB lives in answering? The header's chip. */
export const checkKnowledgeBaseHealth = (kbId: string) =>
  api<StoreHealthCheck>(`/api/knowledge-bases/${kbId}/health`, { method: 'POST' });

/** 5.5: what uses a knowledge base right now (drafts left out). */
export interface KnowledgeUsage {
  agents: { id: string; name: string }[];
  flows: { id: string; name: string; flow_type: string; via_agent: string | null }[];
}

export const getKnowledgeUsage = (kbId: string) =>
  api<KnowledgeUsage>(`/api/knowledge-bases/${kbId}/usage`);

/** 4.6: an answer written from a search, citing its passages as [n]. */
export interface KnowledgeAnswer {
  answer: string;
  citations: {
    n: number;
    chunk_id: string;
    document_id: string;
    document_title: string;
    text: string;
  }[];
  passages: number;
  search: KnowledgeSearchResult;
  /** 4.8: the agent that answered, `null` when a model answered directly. */
  agent_name?: string | null;
}

export const answerFromKnowledgeBase = (
  kbId: string,
  body: KnowledgeSearchRequest & { profile?: string; agent_id?: string },
) => api<KnowledgeAnswer>(`/api/knowledge-bases/${kbId}/answer`, { method: 'POST', body });

/** 4.4: how a document would be cut into pieces, without indexing it. */
export interface SplitPreview {
  pieces: {
    ord: number;
    text: string;
    tokens: number;
    headings_path: string[];
    page: number | null;
  }[];
  total_pieces: number;
  total_tokens: number;
  strategy: string;
  target_tokens: number;
  overlap_pct: number;
  warnings: string[];
}

export interface SplitPreviewRequest {
  document_id?: string;
  text?: string;
  content_base64?: string;
  filename?: string;
  mime_type?: string;
  chunk_strategy?: string;
  chunk_target_tokens?: number;
  chunk_overlap_pct?: number;
}

export const previewSplitting = (kbId: string, body: SplitPreviewRequest) =>
  api<SplitPreview>(`/api/knowledge-bases/${kbId}/split-preview`, { method: 'POST', body });

/** 4.7: a question this base should keep answering, and what should answer it. */
export interface TestQuestion {
  id: string;
  question: string;
  expected_document_id: string | null;
  expected_document_title: string;
  created_at: string;
}

export interface TestRunConfig {
  label: string;
  mode?: string;
  k?: number;
  alpha?: number;
  rerank?: boolean;
  threshold?: number;
  no_floor?: boolean;
}

export interface TestRun {
  label: string;
  k: number;
  scored: number;
  hit_rate: number | null;
  recall_at_k: number | null;
  /** `match`: a weak one fails the question even on the right document. */
  results: { question_id: string; rank: number | null; match?: MatchVerdict['strength'] }[];
}

export const listTestQuestions = (kbId: string) =>
  api<{ items: TestQuestion[] }>(`/api/knowledge-bases/${kbId}/test-questions`);

export const addTestQuestion = (
  kbId: string,
  body: { question: string; expected_document_id: string | null },
) => api<TestQuestion>(`/api/knowledge-bases/${kbId}/test-questions`, { method: 'POST', body });

export const deleteTestQuestion = (kbId: string, questionId: string) =>
  api<void>(`/api/knowledge-bases/${kbId}/test-questions/${questionId}`, { method: 'DELETE' });

export const runTestQuestions = (kbId: string, configs: TestRunConfig[]) =>
  api<{ runs: TestRun[] }>(`/api/knowledge-bases/${kbId}/test-questions/run`, {
    method: 'POST',
    body: { configs },
  });

/** G1/4.7: drafted questions, one per sampled passage, to review and keep. */
export const draftTestQuestions = (kbId: string, count = 5) =>
  api<{ cases: { name: string; input: string; source_document_id: string }[] }>(
    `/api/knowledge-bases/${kbId}/golden-set`,
    { method: 'POST', body: { count } },
  );

/** 2.3: what a rebuild on the KB's saved settings would do. */
export const getRebuildPreflight = (kbId: string) =>
  api<RebuildPreflight>(`/api/knowledge-bases/${kbId}/rebuild/preflight`);

/** 2.3: build a new index beside the current one, then swap. */
export const startRebuild = (kbId: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${kbId}/rebuild`, { method: 'POST' });

export const cancelRebuild = (kbId: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${kbId}/rebuild/cancel`, { method: 'POST' });

/** 2.3: swap now; documents not yet rebuilt become Not searchable. */
export const swapRebuild = (kbId: string) =>
  api<KnowledgeBase>(`/api/knowledge-bases/${kbId}/rebuild/swap`, { method: 'POST' });

/**
 * P6.4: re-fetch now, without waiting for the sweep.
 *
 * Distinct from `reindexKnowledgeBase`, which rebuilds the vectors. This
 * honours the change-detection skip, so a KB whose sources have not changed
 * costs nothing — which is what makes it safe to press repeatedly. It returns
 * only the documents it actually started, uploads being skipped.
 */
export const syncKnowledgeBase = (kbId: string) =>
  api<{ items: KbDocument[] }>(`/api/knowledge-bases/${kbId}/sync`, { method: 'POST' });

/** Plain-language ingestion status badge copy (WS3: no raw enum values). */
export const DOCUMENT_STATUS_LABEL: Record<string, string> = {
  pending: 'Queued',
  ingesting: 'Processing',
  ready: 'Ready',
  error: 'Failed',
  // ADR D1: an upload's file is deleted once it is indexed, so re-indexing it
  // needs the file again.
  needs_reupload: 'Re-upload to re-index',
  // 2.3: left out when a rebuild swapped without it. Not a failure of its own.
  not_searchable: 'Not searchable',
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
 * P6.3 (D-K6): what each ingest stage is called in plain language.
 *
 * Named for what is happening to the user's document, not for the pipeline
 * phase — "Reading…" rather than "fetching", "Saving…" rather than "indexing".
 * `discovering` is the crawl's own (P6.2): it is enumerating pages, and calling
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

/** Knowledge indexing 1.4: whether the indexing worker is there to pick up a
 *  queued document. `unknown` when the server could not ask. */
export interface IndexingHealth {
  worker: 'online' | 'offline' | 'unknown';
  checked_at: string;
}

export const getIndexingHealth = () =>
  api<IndexingHealth>('/api/knowledge-bases/indexing-health');

/** How often to re-ask while something is queued; the server caches for 30 s. */
export const INDEXING_HEALTH_POLL_MS = 30_000;

/**
 * Knowledge indexing 1.4: "Queued for 4 min" for a document that has waited
 * long enough for the wait itself to be news, `''` otherwise. A plain "Queued"
 * reads the same at one second and at one hour, and only one of those is fine.
 */
export function queuedForLabel(
  doc: Pick<KbDocument, 'status' | 'updated_at'>,
  now: number = Date.now(),
): string {
  if (doc.status !== 'pending') return '';
  // The API sends naive UTC; read it as UTC unless it names a zone itself.
  const zoned = /([zZ]|[+-]\d\d:?\d\d)$/.test(doc.updated_at);
  const since = Date.parse(zoned ? doc.updated_at : `${doc.updated_at}Z`);
  if (Number.isNaN(since)) return '';
  const minutes = Math.floor((now - since) / 60_000);
  if (minutes < 1) return '';
  if (minutes < 60) return `Queued for ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return `Queued for ${hours} h`;
}

/**
 * Knowledge indexing 1.3: "12 of 25 pages indexed" on a crawl (or a folder)
 * while what it found is still being ingested, `''` once every child has
 * settled. The parent's own status says only that *it* finished, which is the
 * least interesting part of a crawl.
 */
export function childProgressLabel(
  parent: Pick<KbDocument, 'id' | 'source_kind'>,
  docs: Pick<KbDocument, 'parent_document_id' | 'status'>[],
): string {
  const children = docs.filter((doc) => doc.parent_document_id === parent.id);
  if (children.length === 0) return '';
  const settled = children.every((doc) => doc.status !== 'pending' && doc.status !== 'ingesting');
  if (settled) return '';
  const done = children.filter((doc) => doc.status === 'ready').length;
  const noun = parent.source_kind === 'crawl' ? 'pages' : 'documents';
  return `${done} of ${children.length} ${noun} indexed`;
}

/**
 * Knowledge indexing 1.5: pair the files chosen in "Re-upload missing files"
 * with the documents that need them, by name. A document needs its file when it
 * was indexed before uploads were kept and its file is gone (`needs_reupload`).
 * Matched on the name the document shows (its uri, which for an upload is the
 * file name, or its title); each document takes at most one file.
 */
export function matchReuploads<F extends { name: string }>(
  files: F[],
  docs: Pick<KbDocument, 'id' | 'status' | 'uri' | 'title'>[],
): { matched: { file: F; documentId: string }[]; unmatched: F[] } {
  const waiting = docs.filter((doc) => doc.status === 'needs_reupload');
  const taken = new Set<string>();
  const matched: { file: F; documentId: string }[] = [];
  const unmatched: F[] = [];
  for (const file of files) {
    const doc = waiting.find(
      (candidate) =>
        !taken.has(candidate.id) &&
        (candidate.uri === file.name ||
          candidate.title === file.name ||
          candidate.uri.split('/').pop() === file.name),
    );
    if (doc) {
      taken.add(doc.id);
      matched.push({ file, documentId: doc.id });
    } else {
      unmatched.push(file);
    }
  }
  return { matched, unmatched };
}

/** Knowledge indexing 4.3: one document for the drawer — the row, what it was
 *  read from (Tamtree's own bookkeeping removed), and its passages' metadata keys. */
export interface KbDocumentDetail extends KbDocument {
  source: Record<string, unknown>;
  metadata_keys: string[];
}

/** One indexed passage, read back from the store (never kept by Tamtree). */
export interface DocumentChunk {
  id: string;
  ord: number;
  text: string;
  metadata: Record<string, unknown>;
}

export const getDocument = (kbId: string, documentId: string) =>
  api<KbDocumentDetail>(`/api/knowledge-bases/${kbId}/documents/${documentId}`);

export const listDocumentChunks = (kbId: string, documentId: string, offset = 0, limit = 50) =>
  api<{ items: DocumentChunk[]; next_offset: number | null }>(
    `/api/knowledge-bases/${kbId}/documents/${documentId}/chunks?offset=${offset}&limit=${limit}`,
  );

/** Knowledge indexing 4.2: what an ingest reports as it runs. Each field is
 *  `null` until it has been reported. */
export interface DocumentProgress {
  started_at: string | null;
  pieces_done: number | null;
  pieces_total: number | null;
  /** When it last finished indexing — not `updated_at`, which a retag moves. */
  finished_at?: string | null;
}

/** Stop a queued or running ingest (4.2). The document comes back failed with
 *  "Cancelled", ready for a Re-ingest. */
export const cancelDocument = (kbId: string, documentId: string) =>
  api<KbDocument>(`/api/knowledge-bases/${kbId}/documents/${documentId}/cancel`, {
    method: 'POST',
  });

/** 4.2: the summary bar's buckets, which are also the documents table's filter. */
export type DocumentFilter = 'all' | 'ready' | 'processing' | 'failed' | 'needs_file';

export function documentFilterOf(status: string): Exclude<DocumentFilter, 'all'> {
  if (status === 'ready') return 'ready';
  if (status === 'error' || status === 'not_searchable') return 'failed';
  if (status === 'needs_reupload') return 'needs_file';
  return 'processing';
}

export function documentCounts(
  docs: Pick<KbDocument, 'status'>[],
): Record<DocumentFilter, number> {
  const counts: Record<DocumentFilter, number> = {
    all: docs.length,
    ready: 0,
    processing: 0,
    failed: 0,
    needs_file: 0,
  };
  for (const doc of docs) counts[documentFilterOf(doc.status)] += 1;
  return counts;
}

const passages = new Intl.NumberFormat('en');

/** 4.2: "1,200 / 3,400 passages" while a document is being embedded, `''`
 *  otherwise — including before the pipeline has said how many there are. */
export function documentProgressLabel(doc: Pick<KbDocument, 'status' | 'progress'>): string {
  const progress = doc.progress;
  if (doc.status !== 'ingesting' || !progress?.pieces_total) return '';
  const done = Math.min(progress.pieces_done ?? 0, progress.pieces_total);
  return `${passages.format(done)} / ${passages.format(progress.pieces_total)} passages`;
}

/** How long a running ingest may go without a word before Studio says it may
 *  be stuck. The stranded-document sweep (1.4) restarts it at about this point. */
export const STUCK_AFTER_MS = 15 * 60_000;

export function isStuck(
  doc: Pick<KbDocument, 'status' | 'updated_at'>,
  now: number = Date.now(),
): boolean {
  if (doc.status !== 'ingesting') return false;
  const zoned = /([zZ]|[+-]\d\d:?\d\d)$/.test(doc.updated_at);
  const since = Date.parse(zoned ? doc.updated_at : `${doc.updated_at}Z`);
  return !Number.isNaN(since) && now - since > STUCK_AFTER_MS;
}

/** Whether anything in this list is still being worked on (P6.3). */
export function hasActiveDocument(docs: KbDocument[] | undefined): boolean {
  return (docs ?? []).some((doc) => doc.status === 'pending' || doc.status === 'ingesting');
}

/** How often to re-read the documents list: every 2s while work is in flight,
 *  never once it settles. Polling rather than SSE (D-K6) — this changes a few
 *  times per document, and a worker→API→client fanout is not worth building for
 *  that. */
export const DOCUMENT_POLL_MS = 2000;

export function documentsRefetchInterval(docs: KbDocument[] | undefined): number | false {
  return hasActiveDocument(docs) ? DOCUMENT_POLL_MS : false;
}

/** The listing's counterpart: poll while any KB has work in flight (P6.3). */
export function knowledgeBasesRefetchInterval(
  kbs: KnowledgeBase[] | undefined,
): number | false {
  const busy = (kbs ?? []).some((kb) => kb.active_document_count > 0);
  return busy ? DOCUMENT_POLL_MS : false;
}

/** "3 of 12 documents processing", or `''` when nothing is running (P6.3). */
export function ingestActivityLabel(docs: KbDocument[] | undefined): string {
  const all = docs ?? [];
  const active = all.filter(
    (doc) => doc.status === 'pending' || doc.status === 'ingesting',
  ).length;
  if (active === 0) return '';
  return `${active} of ${all.length} document${all.length === 1 ? '' : 's'} processing`;
}

/**
 * P8.2 (D-K12): store names come from the extension inventory, not from here.
 *
 * This used to be a two-entry map of vendor names — the frontend half of the
 * failure BC5 describes, since adding a store meant editing it. `storeLabel` in
 * `lib/vectorStores.ts` reads the manifest instead; the raw name is the
 * fallback, because an adapter that declares no manifest still has to render as
 * something and its own name is the only honest answer.
 */
export function vectorStoreLabel(name: string): string {
  return name;
}

/** ADR D3: one point of an attached collection, read through its mapping. */
export interface AttachedPoint {
  id: string;
  document_id: string;
  text: string;
  metadata: Record<string, unknown>;
}

/** A page of an attached base's points, for its chunk browser. */
export const browseAttachedPoints = (kbId: string, cursor: string | null, limit = 25) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (cursor) params.set('cursor', cursor);
  return api<{ items: AttachedPoint[]; next_cursor: string | null }>(
    `/api/knowledge-bases/${kbId}/attached/points?${params.toString()}`,
  );
};

