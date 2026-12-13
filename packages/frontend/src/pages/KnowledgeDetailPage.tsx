/**
 * /knowledge/:id — a single knowledge base (P6.1/P6.7). Manage its documents
 * (add a link or pasted text, watch ingestion, re-ingest/remove), tune the
 * default retrieval settings, and re-index after an embedding change. Promoted
 * out of the /knowledge master-detail split so a KB is deep-linkable and its
 * own editing surface can grow.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, BookOpen, CircleStop, Database, FileText, Library, Link2, MoreHorizontal, Plus, RefreshCw, Upload, Scissors, Search, Settings2, Trash2, Wand2, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router';

import { DocumentDrawer } from '../components/knowledge/DocumentDrawer';
import { SplitControls, splitErrors } from '../components/knowledge/SplitControls';
import { PassageText } from '../components/knowledge/PassageText';
import { RebuildBanner } from '../components/knowledge/RebuildBanner';
import { RebuildDialog } from '../components/knowledge/RebuildDialog';
import { SplitPreview } from '../components/knowledge/SplitPreview';
import { TestSetPanel } from '../components/knowledge/TestSetPanel';
import { SearchPlayground } from '../components/knowledge/SearchPlayground';
import { FilterBuilder, type FilterMap } from '../components/knowledge/FilterBuilder';
import {
  EmbeddingProfileSelect,
  WORKSPACE_DEFAULT,
} from '../components/knowledge/EmbeddingProfileSelect';
import { RerankProfileSelect } from '../components/knowledge/RerankProfileSelect';
import { Button, Checkbox, ConfirmDialog, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, Disclosure, EditableLede, EmptyState, Field, FilterChipGroup, IdentityTile, Input, Label, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Meter, MetaBar, Notice, noticeBox, noticeInk, PageHeader, Pagination, RailEmpty, RailStat, RailWidget, Section, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Skeleton, Slider, StatusDot, StickyActionBar, Table, Tabs, TabsContent, TabsList, TabsTrigger, TagInput, Td, Textarea, Th, Timestamp, Tooltip, Tr, useToast } from '../components/ui';
import { usePageHeader, useLeaveGuard } from '../layouts/AppShell';
import { KnowledgeIndexedWith } from './KnowledgeRail';
import { ExtensionConfigForm, type ExtensionConfigValue } from '../components/knowledge/ExtensionConfigForm';
import { TemplateOriginChip } from '../components/TemplateOriginChip';
import { ApiError } from '../lib/api';
import { listExtensions } from '../lib/extensions';
import {
  describeConnectionCollection,
  listVectorStoreConnections,
  type StoreHealthCheck,
  storeLabel,
} from '../lib/vectorStores';
import { PipelineSettings } from '../components/knowledge/PipelineSettings';
import { ProviderSettings, providerChoiceOf } from '../components/knowledge/ProviderSettings';
import {
  ProviderPicker,
  providerConfigOf,
  type ProviderChoice,
} from '../components/knowledge/ProviderPicker';
import { StoragePicker, type StorageChoice } from '../components/knowledge/StoragePicker';
import {
  chunkStrategyLabel,
  pasteMimeType,
  defaultPasteFilename,
  browseAttachedPoints,
  createDocument,
  deleteDocument,
  deleteKnowledgeBase,
  distanceMetricLabel,
  documentLabel,
  documentStatusLabel,
  uploadToKnowledge,
  pipelineOf,
  queryPipelineOf,
  storedPipeline,
  storedQueryPipeline,
  type KnowledgePipeline,
  type KnowledgeQueryPipeline,
  listDocuments,
  listIndexingRuns,
  listKnowledgeBases,
  knowledgeBasesRefetchInterval,
  cancelDocument,
  documentCounts,
  documentFilterOf,
  type DocumentFilter,
  childProgressLabel,
  documentsRefetchInterval,
  documentProgressLabel,
  isStuck,
  matchReuploads,
  getIndexingHealth,
  INDEXING_HEALTH_POLL_MS,
  queuedForLabel,
  ingestActivityLabel,
  ingestStageLabel,
  lastSyncedLabel,
  listMetadataKeys,
  previewDocument,
  cancelRebuild,
  checkKnowledgeBaseHealth,
  getKnowledgeUsage,
  getKnowledgeBase,
  startRebuild,
  swapRebuild,
  reingestDocument,
  syncKnowledgeBase,
  structuredFormat,
  updateDocument,
  updateKnowledgeBase,
  DISTANCE_METRICS,
  NEIGHBOR_RADII,
  NEIGHBOR_RADIUS_LABEL,
  RETRIEVER_MODES,
  RETRIEVER_MODE_LABEL,
  DEFAULT_CRAWL_PAGES,
  MAX_CRAWL_PAGES,
  NOT_RE_SYNCABLE_KINDS,
  STRUCTURED_FORMAT_LABEL,
  SYNC_FREQUENCIES,
  SYNC_FREQUENCY_LABEL,
  type ChunkStrategy,
  type DocumentCreate,
  type IndexingRun,
  type DocumentPreview,
  type KbDocument,
  type KnowledgeBase,
  type KnowledgeBaseUpdate,
  type PrepConfig,
  type PreviewField,
  type RetrieverMode,
  type SyncFrequency,
} from '../lib/knowledge';
import { useDocumentUploadRules } from '../lib/useDocumentUploadRules';
import { useCan } from '../lib/session';
import { formatDuration } from '../lib/format';
import { cn } from '../lib/utils';
import { Dropzone, type StagedFile } from '../components/upload/Dropzone';

const EMPTY_DOC = {
  url: '',
  text: '',
  filename: '',
  // P6.2: crawl and its DOM scoping. Kept as form strings rather than parsed
  // values so a half-typed selector or page count round-trips unchanged — the
  // same reason P4.2's FilterBuilder owns its rows.
  crawl: false,
  contentSelector: '',
  excludeSelectors: '',
  maxPages: String(DEFAULT_CRAWL_PAGES),
  useSitemap: true,
  // P7.1: a folder on the server. Only reachable where the deployment
  // configured volume roots — see `serverFolderEnabled` below.
  path: '',
  glob: '',
  // P7.2: the extension source chosen, by kind. Empty means none — the built-in
  // link/paste/folder inputs then behave exactly as they did.
  sourceKind: '',
};

/** 4.8: where documents can come from, one tab each. Service and Folder
 *  show only where one is installed or allowed. */
type SourceTab = 'upload' | 'link' | 'service' | 'folder' | 'paste';
const SOURCE_TABS: { key: SourceTab; label: string }[] = [
  { key: 'upload', label: 'Upload' },
  { key: 'link', label: 'Link or site' },
  { key: 'service', label: 'Service' },
  { key: 'folder', label: 'Folder' },
  { key: 'paste', label: 'Paste' },
];

/** The kinds this page builds a form for itself. Everything else in the
 *  inventory is an extension source and renders from its own manifest. */
const BUILTIN_SOURCE_KINDS = ['upload', 'url', 'crawl', 'local_volume'];

/**
 * P6.2: crawled pages under the crawl that found them, everything else in the
 * order the server sent.
 *
 * A crawl turns one row into up to a hundred, and flat they read as unrelated
 * documents that happen to share a domain. Nesting is done here rather than by
 * asking the server for a tree because the list is already bounded and one
 * pass over it is cheaper than a second endpoint.
 *
 * An orphan — a child whose parent is not in this page of results — stays at
 * the top level rather than being hidden. A document nobody can see is a
 * document nobody can delete.
 */
export function orderDocuments(docs: KbDocument[]): { doc: KbDocument; isChild: boolean }[] {
  const present = new Set(docs.map((doc) => doc.id));
  const children = new Map<string, KbDocument[]>();
  const roots: KbDocument[] = [];
  for (const doc of docs) {
    const parent = doc.parent_document_id;
    if (parent && present.has(parent)) {
      children.set(parent, [...(children.get(parent) ?? []), doc]);
    } else {
      roots.push(doc);
    }
  }
  return roots.flatMap((doc) => [
    { doc, isChild: false },
    ...(children.get(doc.id) ?? []).map((child) => ({ doc: child, isChild: true })),
  ]);
}

/** Comma-separated selectors as the API's list, blanks dropped (P6.2). */
function splitSelectors(value: string): string[] {
  return value
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry !== '');
}

function statusClass(status: string): string {
  if (status === 'ready') return 'text-good-ink';
  if (status === 'error') return 'text-danger-ink';
  if (status === 'ingesting') return 'text-running-ink';
  if (status === 'needs_reupload' || status === 'not_searchable') return 'text-warn-ink';
  return 'text-ink-3';
}

/**
 * P11.2 one draft for every setting on this page, and one save bar for all of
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
  /** 4.8: the base's own name and description, edited here like the rest. */
  name: string;
  description: string;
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
  /** 4.8: a provider-backed base's provider and its settings. */
  provider: ProviderChoice;
  sync_frequency: SyncFrequency;
  prep: PrepConfig;
  /** F2: the ingest and query pipelines, filled out to their full shape. */
  pipeline: KnowledgePipeline;
  query_pipeline: KnowledgeQueryPipeline;
  restricted: boolean;
}

export function draftFromKb(kb: KnowledgeBase): SettingsDraft {
  return {
    name: kb.name,
    description: kb.description ?? '',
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
    provider: providerChoiceOf(kb.provider, kb.provider_config ?? {}),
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
  // Journey review #4: named as the Settings tab now groups them, so the save
  // bar's "Unsaved changes in Search, Preparation" points at headings that are
  // on the page.
  const stored = draftFromKb(kb);
  const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  const sections: string[] = [];
  if (!same([stored.name, stored.description], [draft.name, draft.description])) {
    sections.push('About');
  }
  if (
    !same(
      [
        stored.retriever_mode,
        stored.retriever_top_k,
        stored.retriever_hybrid_alpha,
        stored.retriever_neighbor_radius,
        stored.distance_metric,
        stored.retriever_filters,
        stored.rerank_profile,
        stored.rerank_top_n,
        stored.query_pipeline,
        stored.restricted,
      ],
      [
        draft.retriever_mode,
        draft.retriever_top_k,
        draft.retriever_hybrid_alpha,
        draft.retriever_neighbor_radius,
        draft.distance_metric,
        draft.retriever_filters,
        draft.rerank_profile,
        draft.rerank_top_n,
        draft.query_pipeline,
        draft.restricted,
      ],
    )
  ) {
    sections.push('Search');
  }
  if (
    !same(
      [
        stored.chunk_strategy,
        stored.chunk_target_tokens,
        stored.chunk_overlap_pct,
        stored.prep,
        stored.pipeline,
      ],
      [draft.chunk_strategy, draft.chunk_target_tokens, draft.chunk_overlap_pct, draft.prep, draft.pipeline],
    )
  ) {
    sections.push('Preparation');
  }
  if (!same([stored.embed_profile, stored.storage], [draft.embed_profile, draft.storage])) {
    sections.push('Storage & embedding');
  }
  if (stored.sync_frequency !== draft.sync_frequency) sections.push('Sync');
  if (stored.retriever_min_score !== draft.retriever_min_score) sections.push('Advanced settings');
  return sections;
}

/**
 * The changed sections that reach a document only when it is read again
 * (journey review, 2026-12-13): splitting, content preparation and the ingest
 * stages. Saving one changes nothing already indexed. The page used to say so
 * in one sentence pointing at the ⋯ menu, so a person changed the piece size,
 * re-tested, and saw the same results. Saving one of these now offers to apply
 * it to what is already here. Query stages and retrieval are left out: they
 * take effect on the next search.
 */
export function ingestChangedSections(kb: KnowledgeBase, draft: SettingsDraft): string[] {
  const stored = draftFromKb(kb);
  const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  const sections: string[] = [];
  if (
    !same(
      [stored.chunk_strategy, stored.chunk_target_tokens, stored.chunk_overlap_pct],
      [draft.chunk_strategy, draft.chunk_target_tokens, draft.chunk_overlap_pct],
    )
  ) {
    sections.push('Splitting');
  }
  if (!same(stored.prep, draft.prep)) sections.push('Prepare content');
  if (!same(stored.pipeline, draft.pipeline)) sections.push('Pipeline');
  return sections;
}

/** How the save bar names an ingest section in a sentence. */
const INGEST_SECTION_WORDS: Record<string, string> = {
  Splitting: 'splitting',
  'Prepare content': 'content preparation',
  Pipeline: 'pipeline',
};

/** A settings field holding a value Save would refuse, said in words. */
export interface DraftProblem {
  field: keyof SettingsDraft;
  /** The field's label, as the page shows it. */
  label: string;
  /** What a valid value is: shown under the field and named in the save bar. */
  message: string;
  /** The control's DOM id, so the save bar can take you to it. */
  controlId: (kbId: string) => string;
}

const inIntRange = (value: string, low: number, high: number) => {
  const n = Number(value);
  return value.trim() !== '' && Number.isInteger(n) && n >= low && n <= high;
};

/**
 * Every field Save would refuse, in page order (journey review, 2026-12-13).
 *
 * Save used to go quietly grey on an out-of-range value. The splitting fields
 * had no message at all, so "Unsaved changes in Splitting" sat over a Save that
 * would not press, and nothing said why. One list now drives each field's own
 * error, the save bar's sentence and `draftIsValid`, so they cannot disagree.
 */
export function draftProblems(draft: SettingsDraft): DraftProblem[] {
  const problems: DraftProblem[] = [];
  if (draft.name.trim() === '') {
    problems.push({
      field: 'name',
      label: 'Name',
      message: 'A name is required.',
      controlId: (id) => `kb-name-${id}`,
    });
  }
  if (!inIntRange(draft.retriever_top_k, 1, 50)) {
    problems.push({
      field: 'retriever_top_k',
      label: 'Results per search',
      message: 'Between 1 and 50.',
      controlId: (id) => `ret-k-${id}`,
    });
  }
  if (draft.retriever_min_score.trim() !== '' && !(Number(draft.retriever_min_score) >= 0)) {
    problems.push({
      field: 'retriever_min_score',
      label: 'Relevance floor',
      message: 'Zero or more, or blank for no floor.',
      controlId: (id) => `ret-min-${id}`,
    });
  }
  if (draft.rerank_top_n.trim() !== '' && !inIntRange(draft.rerank_top_n, 1, 50)) {
    problems.push({
      field: 'rerank_top_n',
      label: 'Results to keep after re-ranking',
      message: 'Between 1 and 50, or blank.',
      controlId: (id) => `ret-rerank-n-${id}`,
    });
  }
  // The split ranges and their words are SplitControls', shared with the wizard.
  const split = splitErrors(draft);
  if (split.chunk_target_tokens) {
    problems.push({
      field: 'chunk_target_tokens',
      label: 'Piece size',
      message: split.chunk_target_tokens,
      controlId: (id) => `split-target-${id}`,
    });
  }
  if (split.chunk_overlap_pct) {
    problems.push({
      field: 'chunk_overlap_pct',
      label: 'Overlap',
      message: split.chunk_overlap_pct,
      controlId: (id) => `split-overlap-${id}`,
    });
  }
  return problems;
}

/** Whether every field a control could have put out of range is in range. One
 *  answer for the whole page, because there is one Save. */
export function draftIsValid(draft: SettingsDraft): boolean {
  return draftProblems(draft).length === 0;
}

/** The message for one field, or undefined when it is fine. */
function problemFor(draft: SettingsDraft, field: keyof SettingsDraft): string | undefined {
  return draftProblems(draft).find((problem) => problem.field === field)?.message;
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

  if (changed('name')) patch.name = draft.name.trim();
  if (changed('description')) patch.description = draft.description.trim();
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
  if (changed('provider') && draft.provider.provider) {
    // 4.8: a provider's settings, or an unbound base given a provider.
    patch.backing = 'provider';
    patch.provider = draft.provider.provider;
    patch.provider_config = providerConfigOf(draft.provider);
  }
  if (changed('sync_frequency')) patch.sync_frequency = draft.sync_frequency;
  if (changed('prep')) patch.prep = draft.prep;
  if (changed('pipeline')) patch.pipeline = storedPipeline(draft.pipeline);
  if (changed('query_pipeline')) patch.query_pipeline = storedQueryPipeline(draft.query_pipeline);
  if (changed('restricted')) patch.restricted = draft.restricted;
  return patch;
}

/* The frame, wrapper and grid were private constants here — the same three
   measurements as the exports, hoisted for the same good reason (the skeleton
   branch and the loaded branch cannot drift apart) and then maintained
   separately from the other four detail pages, which is the drift that reason
   was meant to prevent one level up. The exports carry the mandatory
   `minmax(0, …)` this page needs for its `truncate` cells, and one thing the
   fork could not: `DETAIL_GRID` is a class, so it stacks under a container
   query below 880px of wrapper. */

export function KnowledgeDetailPage() {
  const { id } = useParams<{ id: string }>();
  // 4.2: polled while any document is in flight, so the header and rail
  // counts move with the table instead of going stale until a reload.
  const kbs = useQuery({
    queryKey: ['knowledge-bases'],
    queryFn: listKnowledgeBases,
    refetchInterval: (query) => knowledgeBasesRefetchInterval(query.state.data?.items),
  });
  const kb = kbs.data?.items.find((entry) => entry.id === id) ?? null;
  usePageHeader({ title: kb?.name || 'Knowledge Base', icon: BookOpen, back: '/knowledge' });

  if (kbs.isLoading) {
    // Shaped like the real layout, so the page's proportions do not jump when
    // content swaps in.
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <Skeleton className="h-9 w-64" />
          {/* 4.1: the tab strip, so it does not push the grid down on arrival. */}
          <Skeleton className="h-10 w-80" />
          <div className={DETAIL_GRID}>
            <div className={DETAIL_COLUMN}>
              <Skeleton className="h-48 w-full" />
              <Skeleton className="h-64 w-full" />
            </div>
            <div className="flex flex-col gap-4">
              <Skeleton className="h-64 w-full" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (!kb) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <p className="text-sm text-ink-3">This knowledge base doesn’t exist, or it was removed.</p>
      </div>
    );
  }

  // H3: a draft has no page of its own yet — it is finished in its wizard,
  // which flags it as a draft and picks up where it was left.
  if (kb.status === 'draft') {
    return <Navigate to={`/knowledge/new?draft=${kb.id}`} replace />;
  }

  return <KnowledgeBaseDetail kb={kb} />;
}

/** 4.1: the page's three tabs, kept in `?tab=` so a link or a reload lands on
 *  the right one. Documents is the default and leaves the URL bare. */
export const KB_TABS = ['documents', 'test', 'settings'] as const;
export type KbTab = (typeof KB_TABS)[number];

/** 4.2: documents table rows per page. */
const DOC_PAGE_SIZE = 50;
/** 2.3: how often the page asks how a rebuild is going. */
const REBUILD_POLL_MS = 3000;

function KnowledgeBaseDetail({ kb }: { kb: KnowledgeBase }) {
  // ADR D3: a base that reads an existing collection, read-only.
  const attached = kb.mode === 'attached';
  // 4.5: whether the playground may shed the base's filters or floor, search
  // as someone, or copy its tuning into Settings. The server checks it again.
  const canManage = useCan('write:knowledge');
  const [params, setParams] = useSearchParams();
  const requested = params.get('tab');
  const tab: KbTab = (KB_TABS as readonly string[]).includes(requested ?? '')
    ? (requested as KbTab)
    : 'documents';
  const setTab = (next: string) =>
    setParams(
      (current) => {
        const updated = new URLSearchParams(current);
        if (next === 'documents') updated.delete('tab');
        else updated.set('tab', next);
        return updated;
      },
      { replace: true },
    );
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const documents = useQuery({
    queryKey: ['kb-documents', kb.id],
    queryFn: () => listDocuments(kb.id),
    // P6.3 (D-K6): poll only while something is actually running, and stop the
    // moment it settles. An always-on interval would keep a settled KB talking
    // to the server forever for a list that cannot change on its own.
    refetchInterval: (query) => documentsRefetchInterval(query.state.data?.items),
  });
  // 2.3: the index behind the base — its rebuild, if one runs, and settings
  // waiting for one. Only the detail read carries it; polled while a rebuild
  // runs, so the progress and the switch-over show up without a reload.
  const detail = useQuery({
    queryKey: ['knowledge-base', kb.id],
    queryFn: () => getKnowledgeBase(kb.id),
    enabled: kb.backing === 'vector_store',
    refetchInterval: (query) => (query.state.data?.index?.rebuild ? REBUILD_POLL_MS : false),
  });
  const index = detail.data?.index ?? null;
  // 3.4: whether the store answers, for the header. Cached server-side for
  // half a minute, so a visit costs one probe at most.
  const health = useQuery({
    queryKey: ['kb-health', kb.id],
    queryFn: () => checkKnowledgeBaseHealth(kb.id),
    enabled: kb.backing !== null,
    retry: false,
    staleTime: 30_000,
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['kb-documents', kb.id] });
    void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
    void queryClient.invalidateQueries({ queryKey: ['knowledge-base', kb.id] });
  };

  const [adding, setAdding] = useState(false);
  const [confirming, setConfirming] = useState(false);
  // 5.5: what depends on this base, for the rail and the delete confirmation.
  const usage = useQuery({
    queryKey: ['kb-usage', kb.id],
    queryFn: () => getKnowledgeUsage(kb.id),
  });
  const usedAgents = usage.data?.agents ?? [];
  const usedFlows = usage.data?.flows ?? [];
  const usedBy = usedAgents.length + usedFlows.length;
  const dependents = [...usedAgents.map((agent) => agent.name), ...usedFlows.map((flow) => flow.name)];
  const [confirmingDoc, setConfirmingDoc] = useState<KbDocument | null>(null);
  const { toast } = useToast();

  // P11.2: one draft for every setting on the page, replacing six independent
  // cards each with its own Save. Re-seeded whenever the stored record changes
  // — after a save, and after a poll brings back a base someone else edited —
  // but never while there are unsaved edits to lose.
  const [draft, setDraft] = useState<SettingsDraft>(() => draftFromKb(kb));
  const storedSignature = JSON.stringify(draftFromKb(kb));
  const [seededFrom, setSeededFrom] = useState(storedSignature);
  if (storedSignature !== seededFrom && dirtySections(kb, draft).length === 0) {
    setSeededFrom(storedSignature);
    setDraft(draftFromKb(kb));
  }
  const edit = (patch: Partial<SettingsDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const reingest = useMutation({
    mutationFn: (docId: string) => reingestDocument(kb.id, docId),
    onSuccess: invalidate,
  });
  // 4.2: stop a queued or running ingest.
  const cancelDoc = useMutation({
    mutationFn: (docId: string) => cancelDocument(kb.id, docId),
    onSuccess: invalidate,
    onError: () => toast('Couldn’t stop that ingest.', 'error'),
  });
  // 4.2: one action over many documents — each its own request, so one
  // refusal does not sink the rest, and the toast says how many landed.
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmingBulkDelete, setConfirmingBulkDelete] = useState(false);
  const bulk = useMutation({
    mutationFn: async ({ action, ids }: { action: 'reingest' | 'delete'; ids: string[] }) => {
      const outcomes = await Promise.allSettled(
        ids.map((id) => (action === 'reingest' ? reingestDocument(kb.id, id) : deleteDocument(kb.id, id))),
      );
      return { action, done: outcomes.filter((o) => o.status === 'fulfilled').length, of: ids.length };
    },
    onSuccess: ({ action, done, of }) => {
      const verb = action === 'reingest' ? 'Re-ingesting' : 'Removed';
      toast(
        done === of
          ? `${verb} ${done} document${done === 1 ? '' : 's'}.`
          : `${verb} ${done} of ${of}; the rest couldn’t be ${action === 'reingest' ? 'started' : 'removed'}.`,
        done === of ? 'success' : 'error',
      );
      setSelected(new Set());
    },
    onSettled: invalidate,
  });
  const retag = useMutation({
    mutationFn: ({ docId, tags }: { docId: string; tags: string[] }) =>
      updateDocument(kb.id, docId, { tags }),
    onSuccess: invalidate,
  });
  const removeDoc = useMutation({
    mutationFn: (docId: string) => deleteDocument(kb.id, docId),
    onSuccess: invalidate,
  });
  // F4: an uploaded document whose original was deleted after indexing (ADR
  // D1) cannot be re-read after a model or pipeline change. Re-uploading adds
  // the file again, with the same tags, and removes the stale row.
  const reuploadInput = useRef<HTMLInputElement>(null);
  const [reuploading, setReuploading] = useState<KbDocument | null>(null);
  const reupload = useMutation({
    mutationFn: async ({ doc, file }: { doc: KbDocument; file: File }) => {
      const body = await uploadToKnowledge(file);
      await createDocument(kb.id, { ...body, tags: doc.tags });
      await deleteDocument(kb.id, doc.id);
    },
    onSettled: () => {
      setReuploading(null);
      invalidate();
    },
  });
  // 1.5: one pass for every file a set of old uploads needs, matched by name,
  // each file its own request so one bad file does not sink the rest.
  const bulkInput = useRef<HTMLInputElement>(null);
  const bulkReupload = useMutation({
    mutationFn: async (files: File[]) => {
      const { matched, unmatched } = matchReuploads(files, documents.data?.items ?? []);
      const byId = new Map((documents.data?.items ?? []).map((doc) => [doc.id, doc]));
      const outcomes = await Promise.allSettled(
        matched.map(async ({ file, documentId }) => {
          const doc = byId.get(documentId)!;
          const body = await uploadToKnowledge(file);
          await createDocument(kb.id, { ...body, tags: doc.tags });
          await deleteDocument(kb.id, doc.id);
        }),
      );
      const failed = outcomes.filter((outcome) => outcome.status === 'rejected').length;
      return { done: matched.length - failed, failed, unmatched: unmatched.map((f) => f.name) };
    },
    onSuccess: ({ done, failed, unmatched }) => {
      const parts = [`Re-uploaded ${done} file${done === 1 ? '' : 's'}.`];
      if (failed > 0) parts.push(`${failed} failed.`);
      if (unmatched.length > 0)
        parts.push(`No document was waiting for ${unmatched.join(', ')}.`);
      toast(parts.join(' '), failed > 0 || unmatched.length > 0 ? 'error' : 'success');
    },
    onError: () => toast('Couldn’t re-upload those files.', 'error'),
    onSettled: invalidate,
  });

  // 2.3: a rebuild builds a second index and switches over when it is
  // complete, so search never goes short. Asked first: it re-embeds
  // everything, and the store holds two copies meanwhile.
  const [rebuildDialog, setRebuildDialog] = useState<'rebuild' | 'save' | null>(null);
  // The ingest sections a save just changed, while the documents already here
  // still carry the old ones: the save bar offers to rebuild them.
  const [applyPrompt, setApplyPrompt] = useState<string[] | null>(null);
  const rebuildFailed = (error: unknown) =>
    toast(
      error instanceof ApiError && error.message
        ? error.message
        : 'Couldn’t start the rebuild. Nothing was changed.',
      'error',
    );
  const rebuild = useMutation({
    mutationFn: () => startRebuild(kb.id),
    onSuccess: () => {
      invalidate();
      setApplyPrompt(null);
      toast('Rebuilding. Search keeps using the current index until it finishes.', 'success');
    },
    onError: rebuildFailed,
    onSettled: () => setRebuildDialog(null),
  });
  const saveAndRebuild = useMutation({
    mutationFn: async () => {
      await updateKnowledgeBase(kb.id, patchFromDraft(kb, draft));
      return startRebuild(kb.id);
    },
    onSuccess: () => {
      invalidate();
      setApplyPrompt(null);
      toast('Saved. Rebuilding with the new settings; search keeps using the current index.', 'success');
    },
    onError: (error) => {
      invalidate();
      rebuildFailed(error);
    },
    onSettled: () => setRebuildDialog(null),
  });
  const cancelRebuilding = useMutation({
    mutationFn: () => cancelRebuild(kb.id),
    onSuccess: () => {
      invalidate();
      toast('Rebuild cancelled. The index is as it was.', 'success');
    },
    onError: () => toast('Couldn’t cancel the rebuild.', 'error'),
  });
  const switchOver = useMutation({
    mutationFn: () => swapRebuild(kb.id),
    onSuccess: invalidate,
    onError: () => toast('Couldn’t switch to the new index.', 'error'),
  });
  const syncNow = useMutation({
    mutationFn: () => syncKnowledgeBase(kb.id),
    onSuccess: invalidate,
  });
  const removeKb = useMutation({
    mutationFn: () => deleteKnowledgeBase(kb.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      navigate('/knowledge');
    },
  });

  const docs = documents.data?.items ?? [];
  const attachedInfo = useAttachedCollection(kb);
  // Sync re-fetches documents from where they came from. Uploads (and pasted
  // text, stored as one) and workflow-written documents have nowhere to be
  // re-read from, so a base of only those offers no Sync and no sync age.
  const syncable = docs.some((doc) => !NOT_RE_SYNCABLE_KINDS.has(doc.source_kind));
  const showSync =
    kb.mode !== 'attached' &&
    (syncable || kb.last_synced_at !== null || kb.sync_frequency !== 'manual');
  // 4.2: the summary bar's buckets double as the table's filter; the table
  // pages at DOC_PAGE_SIZE rows so a 100-page crawl is not one long scroll.
  const [docFilter, setDocFilter] = useState<DocumentFilter>('all');
  const [docPage, setDocPage] = useState(1);
  const counts = documentCounts(docs);
  const filteredRows = orderDocuments(
    docFilter === 'all' ? docs : docs.filter((doc) => documentFilterOf(doc.status) === docFilter),
  );
  const docPageCount = Math.max(1, Math.ceil(filteredRows.length / DOC_PAGE_SIZE));
  const pageRows = filteredRows.slice(
    (Math.min(docPage, docPageCount) - 1) * DOC_PAGE_SIZE,
    Math.min(docPage, docPageCount) * DOC_PAGE_SIZE,
  );
  const failedIds = docs.filter((doc) => doc.status === 'error').map((doc) => doc.id);
  const toggleSelected = (id: string, on: boolean) =>
    setSelected((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  // 1.4: only asked while something is queued — a settled base has nothing
  // waiting on the worker, and a banner about it would be noise.
  const waiting = docs.some((doc) => doc.status === 'pending');
  const indexingHealth = useQuery({
    queryKey: ['kb-indexing-health'],
    queryFn: getIndexingHealth,
    enabled: waiting,
    refetchInterval: waiting ? INDEXING_HEALTH_POLL_MS : false,
  });
  const workerOffline = waiting && indexingHealth.data?.worker === 'offline';
  // P9.3: only ask when something in this base actually came from a pipeline.
  // A KB filled by uploads would otherwise pay for a join on every visit to
  // render nothing, and "no workflows feed this" is already visible from the
  // absence of the panel.
  const fedByWorkflow = docs.some((doc) => doc.source_kind === 'workflow');
  const indexingRuns = useQuery({
    queryKey: ['kb-indexing-runs', kb.id],
    queryFn: () => listIndexingRuns(kb.id),
    enabled: fedByWorkflow,
  });
  const runs = indexingRuns.data?.items ?? [];
  const runById = new Map(runs.map((run) => [run.run_id, run]));

  // 1.5: the uploads still waiting for their file, for the bulk re-upload.
  const missingFiles = docs.filter((doc) => doc.status === 'needs_reupload');
  // 2.3: on a base with vectors, a new model, store or metric is applied by
  // a rebuild, so Save asks first and starts one.
  const needsRebuildOnSave =
    kb.backing === 'vector_store' &&
    kb.chunk_count > 0 &&
    (draft.embed_profile !== kb.embed_profile ||
      draft.storage.vector_store_connection_id !== kb.vector_store_connection_id ||
      draft.distance_metric !== kb.distance_metric);
  // 4.3: the document drawer, and the passage to scroll to when a search
  // result opened it.
  // 5.7: `?document=…&passage=…` opens a document at a passage, which is
  // where an answer's citation links.
  const [openDoc, setOpenDoc] = useState<{ id: string; chunkId?: string } | null>(() => {
    const id = params.get('document');
    return id ? { id, chunkId: params.get('passage') ?? undefined } : null;
  });

  // 4.1: the rail is read-only facts, the same beside Documents and Settings.
  const rail = (
    <div className={DETAIL_RAIL_SCROLLING}>
      {/* 5.5: who would notice a change here, one click from each. */}
      <RailWidget icon={Link2} label="Used by">
        {usage.isLoading ? (
          <Skeleton className="h-10 w-full" />
        ) : usedBy === 0 ? (
          <p className="text-sm text-ink-3">
            No agent or workflow uses it yet. Attach it to an agent, or search it in a workflow
            step.
          </p>
        ) : (
          <ul className="flex flex-col gap-1.5 text-sm" aria-label="Used by">
            {usedAgents.map((agent) => (
              <li key={`agent-${agent.id}`}>
                <Link to={`/agents/${agent.id}`} className="text-brand-ink hover:underline">
                  {agent.name}
                </Link>{' '}
                <span className="text-ink-3">· agent</span>
              </li>
            ))}
            {usedFlows.map((flow) => (
              <li key={`flow-${flow.id}`}>
                <Link to={`/flows/${flow.id}/edit`} className="text-brand-ink hover:underline">
                  {flow.name}
                </Link>{' '}
                <span className="text-ink-3">
                  · {flow.flow_type === 'crew' ? 'crew' : 'workflow'}
                  {flow.via_agent ? `, through ${flow.via_agent}` : ''}
                </span>
              </li>
            ))}
          </ul>
        )}
      </RailWidget>
      {/* 4.2: once there is something to search, say what to do with it. */}
      {counts.ready > 0 && (
        <RailWidget icon={ArrowRight} label="Next steps">
          <ul className="flex flex-col gap-2 text-sm">
            <li>
              <button
                type="button"
                className="text-brand-ink hover:underline"
                onClick={() => setTab('test')}
              >
                Ask it a question
              </button>
            </li>
            <li>
              <Link className="text-brand-ink hover:underline" to="/agents">
                Attach it to an agent
              </Link>
            </li>
            <li>
              <Link className="text-brand-ink hover:underline" to="/flows">
                Use it in a workflow
              </Link>
            </li>
          </ul>
        </RailWidget>
      )}
      {/* Lives in `KnowledgeRail` beside the empty state `/knowledge/new`
          renders in its place, so the two cannot drift. */}
      {kb.mode === 'attached' ? (
        <RailWidget icon={Library} label="Collection">
          {attachedInfo.data ? (
            <>
              <RailStat
                label="Points"
                value={<span className="tabular-nums">{countFormat.format(attachedInfo.data.count)}</span>}
              />
              <RailStat
                label="Dimensions"
                value={<span className="tabular-nums">{attachedInfo.data.dim}</span>}
              />
              <RailStat label="Metric" value={attachedInfo.data.metric ?? 'Not reported'} />
            </>
          ) : (
            <RailEmpty>
              {attachedInfo.isError ? 'The collection couldn’t be read just now' : 'Reading the collection…'}
            </RailEmpty>
          )}
        </RailWidget>
      ) : (
        <KnowledgeIndexedWith kb={kb} />
      )}

      {fedByWorkflow && <IndexingRunsPanel runs={runs} loading={indexingRuns.isLoading} />}
    </div>
  );

  const draftDirty = dirtySections(kb, draft);
  const dirty = draftDirty.length > 0;
  const problems = draftProblems(draft);
  const valid = problems.length === 0;

  // Taken at click time and handed to the mutation, so onSuccess knows what
  // this save changed rather than what the draft says by the time it lands.
  const ingestChanges =
    kb.backing === 'vector_store' && kb.chunk_count > 0 ? ingestChangedSections(kb, draft) : [];
  const save = useMutation<Awaited<ReturnType<typeof updateKnowledgeBase>>, Error, string[]>({
    mutationFn: () => updateKnowledgeBase(kb.id, patchFromDraft(kb, draft)),
    onSuccess: (_kb, changed) => {
      invalidate();
      if (changed.length > 0) setApplyPrompt(changed);
      else toast('Saved.', 'success');
    },
    onError: () => toast('Couldn’t save these settings.', 'error'),
  });

  // The shell reads this at click time; the listener covers reload and close.
  const guardLeave = dirty
    ? () => window.confirm('You have unsaved changes. Leave anyway?')
    : null;

  useLeaveGuard(guardLeave);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/knowledge', label: 'Knowledge', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <div className="flex flex-wrap items-center gap-2">
              <MetaBar
                items={[
                  ...(health.data
                    ? [
                        <StoreHealthChip key="health" health={health.data} />,
                      ]
                    : []),
                  // ADR D3: an attached base has no documents of its own; what
                  // it reads is the collection's points.
                  attached
                    ? attachedInfo.data
                      ? `${pointsLabel(attachedInfo.data.count)} in ${kb.attached?.collection ?? 'its collection'}`
                      : `Reads ${kb.attached?.collection ?? 'a collection'}`
                    : `${docs.length} ${docs.length === 1 ? 'document' : 'documents'} · ${kb.chunk_count.toLocaleString('en')} ${kb.chunk_count === 1 ? 'passage' : 'passages'} indexed`,
                  <span key="storage">
                    Storage: <StorageName kb={kb} />
                  </span>,
                  // Only where there is something to re-fetch: an upload has no
                  // origin, and "Never synced" on one reads as a fault.
                  ...(showSync ? [lastSyncedLabel(kb.last_synced_at)] : []),
                ]}
              />
              <TemplateOriginChip kind="KnowledgeBase" resourceId={kb.id} />
            </div>
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={kb.id} label={kb.name} />
              {kb.name}
            </span>
          }
          lede={
            // 4.8: click-to-edit, into the same draft Save writes.
            <EditableLede
              value={draft.description}
              onChange={(description) => edit({ description })}
              placeholder="What this knowledge base is for"
            />
          }
          actions={
            <>
              {/* P6.4: ordered by how often they are wanted and how much they
                  cost. Sync is the everyday one and is nearly free when nothing
                  changed; re-index rebuilds every vector, so it sits in the
                  overflow beside the destructive one. */}
              {/* ADR D3: an attached base is read-only, so it offers none of
                  the actions that would write to its collection. */}
              {!attached && (
                <>
              {syncable && (
              <Button
                variant="ghost"
                disabled={syncNow.isPending}
                onClick={() => syncNow.mutate()}
                icon={<RefreshCw className="h-4 w-4" aria-hidden />}
              >
                {syncNow.isPending ? 'Checking…' : 'Sync now'}
              </Button>
              )}
              <Button
                variant="ghost"
                onClick={() => setAdding((open) => !open)}
                icon={
                  adding ? (
                    <X className="h-4 w-4" aria-hidden />
                  ) : (
                    <Plus className="h-4 w-4" aria-hidden />
                  )
                }
              >
                {/* Open, it closes the form (and drops what was chosen in it),
                    so it says so rather than reading as a second "add". */}
                {adding ? 'Cancel adding' : 'Add documents'}
              </Button>
                </>
              )}
              <Menu>
                <Tooltip content={`More actions for ${kb.name}`}>
                  <MenuTrigger aria-label={`More actions for ${kb.name}`}>
                    <MoreHorizontal size={15} aria-hidden />
                  </MenuTrigger>
                </Tooltip>
                <MenuContent>
                  {!attached && (
                    <>
                  <MenuItem
                    icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                    disabled={
                      rebuild.isPending || docs.length === 0 || Boolean(index?.rebuild)
                    }
                    // Unsaved changes would be left out of a rebuild of the
                    // saved settings, so with a valid draft it saves them first.
                    onSelect={() => setRebuildDialog(dirty && valid ? 'save' : 'rebuild')}
                  >
                    Rebuild index
                  </MenuItem>
                  <MenuSeparator />
                    </>
                  )}
                  <MenuItem
                    danger
                    icon={<Trash2 className="h-4 w-4" aria-hidden />}
                    disabled={removeKb.isPending}
                    onSelect={() => setConfirming(true)}
                  >
                    Delete
                  </MenuItem>
                </MenuContent>
              </Menu>
              {/* Last in the cluster, and `disabled` rather than absent while
                  the form is clean — a save button that appears when you touch
                  a field is one you cannot find before you touch one. */}
              <Button
                disabled={!dirty || save.isPending || !valid}
                onClick={() =>
                  needsRebuildOnSave ? setRebuildDialog('save') : save.mutate(ingestChanges)
                }
              >
                {save.isPending ? 'Saving…' : 'Save'}
              </Button>
            </>
          }
        />

        <input
          ref={reuploadInput}
          type="file"
          className="hidden"
          aria-label="Choose the file to re-upload"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = '';
            if (file && reuploading) reupload.mutate({ doc: reuploading, file });
          }}
        />

        <input
          ref={bulkInput}
          type="file"
          multiple
          className="hidden"
          aria-label="Choose the missing files to re-upload"
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = '';
            if (files.length > 0) bulkReupload.mutate(files);
          }}
        />

        <RebuildBanner
          index={index}
          busy={rebuild.isPending || cancelRebuilding.isPending || switchOver.isPending}
          onRebuild={() => setRebuildDialog('rebuild')}
          onCancel={() => cancelRebuilding.mutate()}
          onRetryFailed={() =>
            bulk.mutate({
              action: 'reingest',
              ids: docs
                .filter((doc) => doc.status === 'error' || doc.status === 'not_searchable')
                .map((doc) => doc.id),
            })
          }
          onSwap={() => switchOver.mutate()}
        />

        {missingFiles.length > 0 && (
          <div
            role="status"
            className={cn('mb-4 rounded border p-4', noticeBox('warn'))}
            data-testid="missing-files-banner"
          >
            <p className={cn('text-sm font-semibold', noticeInk('warn'))}>
              {missingFiles.length} document{missingFiles.length === 1 ? ' needs its' : 's need their'}{' '}
              file again
            </p>
            <p className="mt-1 text-sm text-ink-2">
              {missingFiles.length === 1 ? 'It was' : 'They were'} indexed before Tamtree kept
              uploaded files. Choose the files and each is matched to its document by name.
            </p>
            <Button
              variant="secondary"
              className="mt-2"
              disabled={bulkReupload.isPending}
              onClick={() => bulkInput.current?.click()}
            >
              {bulkReupload.isPending ? 'Re-uploading…' : 'Re-upload missing files…'}
            </Button>
          </div>
        )}

        {kb.backing === null && (
          // F4 (ADR D1): a knowledge base from a template never decides where
          // a customer's data goes. Until someone does, it takes no documents
          // and answers no searches — say so before they try either.
          <div
            role="status"
            className={cn('mb-4 rounded border p-4', noticeBox('warn'))}
            data-testid="unbound-banner"
          >
            <p className={cn('text-sm font-semibold', noticeInk('warn'))}>
              Choose where this knowledge lives
            </p>
            <p className="mt-1 text-sm text-ink-2">
              This knowledge base came from a template, which never picks a store for you. Until
              you choose a vector store connection or a provider, it can&apos;t take documents or
              answer searches.
            </p>
            <a
              href="?tab=settings#kb-storage"
              className="mt-2 inline-block text-sm text-brand-ink hover:underline"
              onClick={(event) => {
                // The field lives on the Settings tab, which is only mounted
                // while it is open: switch first, then scroll once it renders.
                event.preventDefault();
                setTab('settings');
                requestAnimationFrame(() => {
                  const storage = document.getElementById('kb-storage');
                  if (storage) revealControl(storage);
                });
              }}
            >
              Choose storage
            </a>
          </div>
        )}

        {workerOffline && (
          <div
            role="status"
            className={cn('mb-4 rounded border p-4', noticeBox('warn'))}
            data-testid="worker-offline-banner"
          >
            <p className={cn('text-sm font-semibold', noticeInk('warn'))}>
              The indexing worker is offline
            </p>
            <p className="mt-1 text-sm text-ink-2">
              Documents start when it is back. Nothing you added is lost.
            </p>
          </div>
        )}

        {/* 4.1: three tabs. Documents is what the base holds, Test asks it a
            question at full width (it was a 320px rail widget), and Settings is
            how it indexes and searches. The draft lives above the tabs, so
            switching keeps unsaved edits and the bar that warns about them. */}
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList aria-label={`${kb.name} views`} variant="underline" className="mb-6">
            <TabsTrigger value="documents">
              <FileText className="h-4 w-4" aria-hidden />
              Documents
            </TabsTrigger>
            <TabsTrigger value="test">
              <Search className="h-4 w-4" aria-hidden />
              Test
            </TabsTrigger>
            <TabsTrigger value="settings">
              <Settings2 className="h-4 w-4" aria-hidden />
              Settings
              {dirty && (
                <span
                  className="h-1.5 w-1.5 rounded-full bg-warn"
                  role="img"
                  aria-label="unsaved changes"
                />
              )}
            </TabsTrigger>
          </TabsList>

          <TabsContent value="documents">
            <div className={DETAIL_GRID}>
              <div className={DETAIL_COLUMN}>
                {attached && kb.attached ? (
                  <AttachedCollectionBanner kb={kb} />
                ) : (
                <>
                {/* The documents are what this page is about, so they open it. */}
                <Section
                  density="page"
                  icon={FileText}
                  title="Documents"
                  description="What this knowledge base can answer from. Each one is split into passages and indexed."
                  count={ingestActivityLabel(docs) ? <>· {ingestActivityLabel(docs)}</> : undefined}
                >
                  {adding && (
                    <div className="border-b border-line-2 p-5">
                      <AddDocumentForm
                        kbId={kb.id}
                        onAdded={() => {
                          invalidate();
                          setAdding(false);
                        }}
                      />
                    </div>
                  )}
                  {documents.isLoading && <p className="p-5 text-sm text-ink-3">Loading documents…</p>}
                  {docs.length === 0 && !documents.isLoading && !adding && (
                    <div className="p-5">
                      <EmptyState
                        title="No documents yet."
                        detail="Add a file, a web page or anything else this deployment can read, and it will be indexed for retrieval."
                        action={
                          <Button variant="secondary" onClick={() => setAdding(true)}>
                            Add documents
                          </Button>
                        }
                      />
                    </div>
                  )}
                  {docs.length > 0 && (
                    <div
                      className="flex flex-col gap-3 border-b border-line-2 p-4"
                      data-testid="documents-summary"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <FilterChipGroup
                          aria-label="Show documents"
                          value={docFilter}
                          onChange={(value) => {
                            setDocFilter(value);
                            setDocPage(1);
                            setSelected(new Set());
                          }}
                          items={(
                            [
                              ['all', 'All'],
                              ['ready', 'Ready'],
                              ['processing', 'Processing'],
                              ['failed', 'Failed'],
                              ['needs_file', 'Needs file'],
                            ] as const
                          )
                            .filter(([value]) => value === 'all' || counts[value] > 0)
                            .map(([value, label]) => ({ value, label, count: counts[value] }))}
                        />
                        {failedIds.length > 0 && (
                          <Button
                            variant="secondary"
                            disabled={bulk.isPending}
                            onClick={() => bulk.mutate({ action: 'reingest', ids: failedIds })}
                          >
                            <RefreshCw className="h-4 w-4" aria-hidden />
                            Retry failed
                          </Button>
                        )}
                      </div>
                      <Meter
                        value={counts.all > 0 ? counts.ready / counts.all : 0}
                        tone={counts.failed > 0 ? 'warn' : 'good'}
                        label={`${counts.ready} of ${counts.all} document${counts.all === 1 ? '' : 's'} ready`}
                      />
                      {selected.size > 0 && (
                        <div
                          className="flex flex-wrap items-center gap-2 text-sm text-ink-2"
                          role="region"
                          aria-label="Selected documents"
                        >
                          <span className="font-medium text-ink">{selected.size} selected</span>
                          <Button
                            variant="secondary"
                            disabled={bulk.isPending}
                            onClick={() => bulk.mutate({ action: 'reingest', ids: [...selected] })}
                          >
                            Re-ingest
                          </Button>
                          <Button
                            variant="danger"
                            disabled={bulk.isPending}
                            onClick={() => setConfirmingBulkDelete(true)}
                          >
                            Remove
                          </Button>
                          <Button variant="ghost" onClick={() => setSelected(new Set())}>
                            Clear
                          </Button>
                        </div>
                      )}
                    </div>
                  )}
                  {docs.length > 0 && (
                    <div className="overflow-x-auto">
                      <Table>
                        <thead>
                          <Tr>
                            <Th fit>
                              <Checkbox
                                aria-label="Select every document on this page"
                                checked={pageRows.length > 0 && pageRows.every(({ doc }) => selected.has(doc.id))}
                                indeterminate={
                                  pageRows.some(({ doc }) => selected.has(doc.id)) &&
                                  !pageRows.every(({ doc }) => selected.has(doc.id))
                                }
                                onChange={(event) =>
                                  pageRows.forEach(({ doc }) => toggleSelected(doc.id, event.target.checked))
                                }
                              />
                            </Th>
                            <Th>Document</Th>
                            <Th>Tags</Th>
                            <Th fit>Status</Th>
                            <Th fit>Passages</Th>
                            <Th fit />
                          </Tr>
                        </thead>
                        <tbody>
                          {pageRows.map(({ doc, isChild }) => (
                            <Tr key={doc.id}>
                              <Td fit>
                                <Checkbox
                                  aria-label={`Select ${documentLabel(doc)}`}
                                  checked={selected.has(doc.id)}
                                  onChange={(event) => toggleSelected(doc.id, event.target.checked)}
                                />
                              </Td>
                              <Td
                                className={cn('relative max-w-[16rem] text-ink', isChild && 'pl-9')}
                                title={doc.uri}
                              >
                                <span className="block truncate">
                                  {/* A crawled page sits under the crawl that found
                                      it. Indented rather than in a collapsible
                                      group: 25 rows is a list worth reading, and a
                                      group that has to be opened hides exactly the
                                      per-page status the crawl exists to give. */}
                                  {isChild && <span className="text-ink-3">↳ </span>}
                                  {/* 4.3: the name opens what was indexed from it.
                                      Journey review (2026-12-13): it read as plain
                                      text, with an underline on hover only, and the
                                      filename under it opened nothing. Clicking the
                                      filename is what people did. It is set as a
                                      link now, and its click area stretches over
                                      the cell (the EntityCard pattern), so the
                                      filename opens it too while staying plain
                                      text a screen reader reads with the row. */}
                                  <button
                                    type="button"
                                    className="text-left font-medium text-ink underline decoration-line-2 underline-offset-2 after:absolute after:inset-0 hover:decoration-current"
                                    onClick={() => setOpenDoc({ id: doc.id })}
                                  >
                                    {documentLabel(doc)}
                                  </button>
                                </span>
                                {/* The uri stays visible under a real title: the
                                    title says what the document is, the uri says
                                    which file it came from. */}
                                {doc.title && doc.uri && doc.title !== doc.uri && (
                                  <span className="block truncate text-xs text-ink-3">
                                    {doc.uri}
                                  </span>
                                )}
                                {/* Above the name's stretched click area, so a
                                    run link in here still opens the run. */}
                                <div className="relative z-[1]">
                                <DocumentProvenance
                                  doc={doc}
                                  run={doc.run_id ? runById.get(doc.run_id) : undefined}
                                />
                                </div>
                              </Td>
                              <Td className="max-w-[12rem]">
                                <TagsCell
                                  tags={doc.tags}
                                  disabled={retag.isPending}
                                  onChange={(tags) => retag.mutate({ docId: doc.id, tags })}
                                />
                              </Td>
                              <Td fit className={cn('font-medium', statusClass(doc.status))}>
                                <DocumentStatusCell
                                  doc={doc}
                                  progress={isChild ? '' : childProgressLabel(doc, docs)}
                                />
                              </Td>
                              <Td fit className="text-ink-2 tabular-nums">{doc.chunk_count}</Td>
                              <Td fit numeric>
                                <Menu>
                                  <Tooltip content={`Actions for ${documentLabel(doc)}`}>
                                    <MenuTrigger
                                      aria-label={`Actions for ${documentLabel(doc)}`}
                                      className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                                    >
                                      <MoreHorizontal size={15} aria-hidden />
                                    </MenuTrigger>
                                  </Tooltip>
                                  <MenuContent>
                                    {(doc.status === 'pending' || doc.status === 'ingesting') && (
                                      <MenuItem
                                        icon={<CircleStop className="h-4 w-4" aria-hidden />}
                                        disabled={cancelDoc.isPending}
                                        onSelect={() => cancelDoc.mutate(doc.id)}
                                      >
                                        Cancel
                                      </MenuItem>
                                    )}
                                    {/* H4: an upload with its file still in Assets
                                        re-ingests from there, even after it was
                                        flagged — the file may have been restored. */}
                                    {(doc.status !== 'needs_reupload' || doc.asset_id) && (
                                      <MenuItem
                                        icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                                        disabled={reingest.isPending}
                                        onSelect={() => reingest.mutate(doc.id)}
                                      >
                                        Re-ingest
                                      </MenuItem>
                                    )}
                                    {doc.status === 'needs_reupload' && (
                                      <MenuItem
                                        icon={<Upload className="h-4 w-4" aria-hidden />}
                                        disabled={reupload.isPending}
                                        onSelect={() => {
                                          setReuploading(doc);
                                          reuploadInput.current?.click();
                                        }}
                                      >
                                        Re-upload…
                                      </MenuItem>
                                    )}
                                    <MenuSeparator />
                                    <MenuItem
                                      danger
                                      icon={<Trash2 className="h-4 w-4" aria-hidden />}
                                      disabled={removeDoc.isPending}
                                      onSelect={() => setConfirmingDoc(doc)}
                                    >
                                      Remove
                                    </MenuItem>
                                  </MenuContent>
                                </Menu>
                              </Td>
                            </Tr>
                          ))}
                        </tbody>
                      </Table>
                      {docPageCount > 1 && (
                        <Pagination
                          className="border-t border-line-2 px-4 py-3"
                          page={Math.min(docPage, docPageCount)}
                          pageCount={docPageCount}
                          onPageChange={setDocPage}
                          total={filteredRows.length}
                          pageSize={DOC_PAGE_SIZE}
                        />
                      )}
                    </div>
                  )}
                </Section>
                </>
                )}
              </div>
              {rail}
            </div>
          </TabsContent>

          <TabsContent value="test">
            <SearchPlayground
              kb={kb}
              canManage={canManage}
              onOpenDocument={(documentId, chunkId) => {
                setTab('documents');
                setOpenDoc({ id: documentId, chunkId });
              }}
              onShowDocuments={() => setTab('documents')}
              onApply={(tuning) => {
                // 4.5: into the draft, not saved — the Settings tab shows it
                // as unsaved, and Save is still the one way to change the base.
                edit({
                  ...(tuning.mode !== undefined && { retriever_mode: tuning.mode }),
                  ...(tuning.k !== undefined && { retriever_top_k: String(tuning.k) }),
                  ...(tuning.threshold !== undefined && {
                    retriever_min_score: tuning.threshold === null ? '' : String(tuning.threshold),
                  }),
                  ...(tuning.alpha !== undefined && { retriever_hybrid_alpha: tuning.alpha }),
                  ...(tuning.radius !== undefined && {
                    retriever_neighbor_radius: tuning.radius,
                  }),
                  ...(tuning.filters !== undefined && { retriever_filters: tuning.filters }),
                });
                setTab('settings');
                toast('Copied to the settings. Save to make agents use them.', 'success');
              }}
            />
            {/* 4.7: questions it should keep answering, and how well it does. */}
            <TestSetPanel kbId={kb.id} documents={docs} canManage={canManage} />
          </TabsContent>

          <TabsContent value="settings">
            <div className={DETAIL_GRID}>
              <div className={DETAIL_COLUMN}>
                {/* 4.8: what it is called and what it is for — what an agent
                    reads when deciding whether to search it. */}
                <Section
                  density="page"
                  icon={FileText}
                  title="About"
                  description="Agents read the name and description to decide whether this knowledge base can answer a question, so say what is in it."
                >
                  <div className="flex flex-col gap-4 p-5">
                    <Field
                      htmlFor={`kb-name-${kb.id}`}
                      label="Name"
                      error={problemFor(draft, 'name')}
                    >
                      {(field) => (
                        <Input
                          {...field}
                          value={draft.name}
                          onChange={(event) => edit({ name: event.target.value })}
                        />
                      )}
                    </Field>
                    <Field
                      htmlFor={`kb-description-${kb.id}`}
                      label="Description"
                      hint="One or two sentences: what it covers, and who it is for."
                    >
                      {(field) => (
                        <Textarea
                          {...field}
                          rows={3}
                          value={draft.description}
                          onChange={(event) => edit({ description: event.target.value })}
                        />
                      )}
                    </Field>
                  </div>
                </Section>

                {/* Journey review (2026-12-13, decided #4): the everyday settings
                    lead, and the plumbing folds. The page used to run to about
                    200 lines, with a Pipeline card that repeated the Splitting,
                    Embed and Store sections below it. Each folded section says in
                    one line what it is set to, and "Fix it" opens it. */}
                <Section
                  density="page"
                  icon={Search}
                  title="Search"
                  description="How agents search this knowledge base, and what happens to a question first. Takes effect on the next search; an agent can still override it per call."
                  anchorId="kb-search"
                >
                  <RetrievalSettings kb={kb} draft={draft} onChange={edit} />
                  <div className="border-t border-line-2 p-5">
                    <PipelineSettings
                      kb={kb}
                      parts="query"
                      value={{
                        pipeline: draft.pipeline,
                        query: draft.query_pipeline,
                        restricted: draft.restricted,
                      }}
                      onChange={(next) =>
                        edit({ query_pipeline: next.query, restricted: Boolean(next.restricted) })
                      }
                    />
                  </div>
                </Section>

                {/* 4.8: a provider prepares what it is given itself; an attached
                    collection is filled elsewhere. */}
                {kb.backing !== 'provider' && !attached && (
                  <Disclosure
                    icon={Scissors}
                    title="Preparation"
                    description={preparationSummary(draft)}
                  >
                    <div className="flex flex-col gap-5" id="kb-preparation">
                      <p className="text-sm text-ink-2">
                        What happens to each document on its way in. A change here reaches a
                        document the next time it is read; saving one offers to apply it to every
                        document already here.
                      </p>
                      <PipelineSettings
                        kb={kb}
                        parts="ingest"
                        value={{
                          pipeline: draft.pipeline,
                          query: draft.query_pipeline,
                          restricted: draft.restricted,
                        }}
                        onChange={(next) => edit({ pipeline: next.pipeline })}
                        splitting={
                          <div className="flex flex-col gap-4">
                            <SplitControls
                              idSuffix={kb.id}
                              value={{
                                chunk_strategy: draft.chunk_strategy,
                                chunk_target_tokens: draft.chunk_target_tokens,
                                chunk_overlap_pct: draft.chunk_overlap_pct,
                              }}
                              onChange={edit}
                            />
                            {/* 4.4: what these settings do to one document,
                                before a rebuild applies them to all of them. */}
                            <SplitPreview
                              kbId={kb.id}
                              documents={docs}
                              settings={{
                                chunk_strategy: draft.chunk_strategy,
                                ...(!splitErrors(draft).chunk_target_tokens && {
                                  chunk_target_tokens: Number(draft.chunk_target_tokens),
                                }),
                                ...(!splitErrors(draft).chunk_overlap_pct && {
                                  chunk_overlap_pct: Number(draft.chunk_overlap_pct),
                                }),
                              }}
                            />
                          </div>
                        }
                      />
                      <Section
                        density="compact"
                        icon={Wand2}
                        title="Prepare content"
                        description="Applied when a document is read, before it is split."
                      >
                        <PrepSettings kb={kb} draft={draft} onChange={edit} />
                      </Section>
                    </div>
                  </Disclosure>
                )}
                {kb.backing === 'provider' && (
                  <PipelineSettings
                    kb={kb}
                    parts="ingest"
                    value={{
                      pipeline: draft.pipeline,
                      query: draft.query_pipeline,
                      restricted: draft.restricted,
                    }}
                    onChange={(next) => edit({ pipeline: next.pipeline })}
                  />
                )}

                {attached ? null : kb.backing === 'provider' ? (
                  <Disclosure
                    icon={Database}
                    title="Provider"
                    description={`Held by ${kb.provider ?? 'a provider'}. Its settings and credential; changes take effect on the next search and ingest.`}
                  >
                    <ProviderSettings
                      value={draft.provider}
                      onChange={(provider) => edit({ provider })}
                    />
                  </Disclosure>
                ) : (
                  <Disclosure
                    icon={Database}
                    title="Storage & embedding"
                    description={
                      kb.backing === null ? (
                        storageSummary(kb, draft)
                      ) : (
                        <>
                          {storageSummary(kb, draft)} · vectors in <StorageName kb={kb} />
                        </>
                      )
                    }
                    defaultOpen={kb.backing === null}
                  >
                    <p className="mb-4 text-sm text-ink-2">
                      What turns text into vectors, and where those vectors live. Both are identity:
                      saving a change to either on a base with documents rebuilds the index, and
                      search keeps using the current one until that is done.
                    </p>
                    <div className="-mx-4 -mb-4">
                      <EmbeddingSettings kb={kb} draft={draft} onChange={edit} />
                    </div>
                    {kb.backing === null && (
                      // 4.8: an unbound base (a template's) can be given a
                      // provider instead of a vector store, as the banner says.
                      <div className="mt-5 border-t border-line-2 pt-5" id="kb-provider">
                        <p className="mb-2 text-sm font-medium text-ink">
                          Or let a knowledge provider hold it
                        </p>
                        <ProviderPicker
                          value={draft.provider}
                          onChange={(provider) => edit({ provider })}
                        />
                      </div>
                    )}
                  </Disclosure>
                )}

                {/* Sync only where it applies: something here can be fetched
                    again, or a schedule is already set. Uploads have nowhere to
                    be re-read from. An attached collection is filled elsewhere. */}
                {!attached && (syncable || kb.sync_frequency !== 'manual') && (
                  <Section
                    density="page"
                    icon={RefreshCw}
                    title="Sync"
                    description="Documents that came from a web page or another system can be fetched again on a schedule. Uploaded files are left alone: there is nowhere to re-read them from."
                  >
                    <SyncSettings kb={kb} draft={draft} onChange={edit} />
                  </Section>
                )}

                {/* Advanced last and collapsed: a setting that needs its scale
                    explained must not compete with the ones people change. */}
                <Disclosure
                  icon={Settings2}
                  title="Advanced settings"
                  description="You usually don’t need to touch these."
                >
                  <RelevanceFloorSetting kb={kb} draft={draft} onChange={edit} />
                </Disclosure>
              </div>
              {rail}
            </div>
          </TabsContent>
        </Tabs>
      </div>

      <StickyActionBar
        visible={dirty || applyPrompt !== null}
        left={
          !dirty && applyPrompt !== null ? (
            <span data-testid="apply-prompt">
              Saved. The {kb.document_count === 1 ? 'document' : `${kb.document_count} documents`} already here
              were prepared with the old {applyPrompt.map((section) => INGEST_SECTION_WORDS[section] ?? section).join(' and ')}.
              New documents get the new settings.
            </span>
          ) : 
          save.isError ? (
            <span className="text-danger-ink">Couldn’t save these settings.</span>
          ) : problems.length > 0 ? (
            // Save is greyed out: say which field stops it, and take you there.
            // The bar follows you across tabs; the field may be on another one.
            <span data-testid="save-blocked">
              Unsaved changes in {draftDirty.join(', ')}.{' '}
              <span className="text-danger-ink">
                {problems[0].label}: {problems[0].message}
                {problems.length > 1 && ` And ${problems.length - 1} more.`}
              </span>{' '}
              <button
                type="button"
                className="font-medium text-brand-ink hover:underline"
                onClick={() => {
                  const id = problems[0].controlId(kb.id);
                  setTab('settings');
                  // Settings mounts only while open, and the tab switch re-renders
                  // it more than once (a field can be replaced after it first
                  // appears), so focus is re-applied until it has held on the
                  // field for a few frames, for up to a second.
                  let frames = 0;
                  let held = 0;
                  const focusWhenThere = () => {
                    const control = document.getElementById(id);
                    if (control && document.activeElement === control) held += 1;
                    else if (control) {
                      held = 0;
                      revealControl(control);
                      control.focus();
                    }
                    if (held < 3 && frames++ < 60) requestAnimationFrame(focusWhenThere);
                  };
                  requestAnimationFrame(focusWhenThere);
                }}
              >
                Fix it
              </button>
            </span>
          ) : (
            <span>Unsaved changes in {draftDirty.join(', ')}.</span>
          )
        }
        actions={
          !dirty && applyPrompt !== null ? (
            <>
              <Button variant="ghost" onClick={() => setApplyPrompt(null)}>
                Later
              </Button>
              <Button
                variant="secondary"
                icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                disabled={rebuild.isPending || Boolean(index?.rebuild)}
                onClick={() => setRebuildDialog('rebuild')}
              >
                Apply to {kb.document_count === 1 ? 'it' : `all ${kb.document_count}`}
              </Button>
            </>
          ) : (
          <Button
            variant="ghost"
            disabled={save.isPending}
            onClick={() => setDraft(draftFromKb(kb))}
          >
            Discard
          </Button>
          )
        }
      />

      <ConfirmDialog
        isOpen={confirming}
        title={`Delete “${kb.name}”?`}
        description={
          // 5.5: in use, the confirmation names what breaks and asks for the
          // name, so it cannot be clicked through.
          usedBy > 0
            ? `Its documents and everything indexed from them are removed. ${dependents.join(', ')} ${usedBy === 1 ? 'uses' : 'use'} it and will lose access immediately.`
            : 'Its documents and everything indexed from them are removed.'
        }
        requireTypedConfirmation={usedBy > 0 ? kb.name : undefined}
        confirmLabel="Delete"
        danger
        isConfirming={removeKb.isPending}
        onClose={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          removeKb.mutate();
        }}
      />

      <RebuildDialog
        kbId={kb.id}
        kbName={kb.name}
        isOpen={rebuildDialog !== null}
        mode={rebuildDialog ?? 'rebuild'}
        isConfirming={rebuild.isPending || saveAndRebuild.isPending}
        onClose={() => setRebuildDialog(null)}
        onConfirm={() =>
          rebuildDialog === 'save' ? saveAndRebuild.mutate() : rebuild.mutate()
        }
      />

      <DocumentDrawer
        kbId={kb.id}
        documentId={openDoc?.id ?? null}
        focusChunkId={openDoc?.chunkId ?? null}
        onClose={() => setOpenDoc(null)}
        onReingest={(documentId) => reingest.mutate(documentId)}
      />

      <ConfirmDialog
        isOpen={confirmingBulkDelete}
        title={`Remove ${selected.size} document${selected.size === 1 ? '' : 's'}?`}
        description="Everything indexed from them is removed too, and any page a removed crawl found."
        confirmLabel="Remove"
        danger
        isConfirming={bulk.isPending}
        onClose={() => setConfirmingBulkDelete(false)}
        onConfirm={() => {
          setConfirmingBulkDelete(false);
          bulk.mutate({ action: 'delete', ids: [...selected] });
        }}
      />

      <ConfirmDialog
        isOpen={confirmingDoc !== null}
        title={`Remove “${confirmingDoc ? documentLabel(confirmingDoc) : ''}”?`}
        description="Everything indexed from it is removed too. The original file or page is untouched."
        confirmLabel="Remove"
        danger
        isConfirming={removeDoc.isPending}
        onClose={() => setConfirmingDoc(null)}
        onConfirm={() => {
          if (confirmingDoc) removeDoc.mutate(confirmingDoc.id);
          setConfirmingDoc(null);
        }}
      />
    </div>
  );
}

/**
 * P9.3: "Fed by workflow" — which pipelines write into this base, and what
 * their recent runs put in it.
 *
 * The chips and the list come from one request (`listIndexingRuns`), because
 * they are three readings of one join: the distinct flows are the chips, the
 * rows are the runs, and the newest finish is "last indexed". Asking three
 * times would let the three drift apart on a page that exists to explain where
 * documents came from.
 *
 * A run whose flow has since been deleted never appears — the join drops it —
 * but the document it wrote is still in the table below with its provenance,
 * which is where "this came from a pipeline" has to survive.
 */
function IndexingRunsPanel({ runs, loading }: { runs: IndexingRun[]; loading: boolean }) {
  // First appearance, not alphabetical: the list is newest-first, so the flow
  // that indexed most recently is the one named first — which is the answer to
  // "what is filling this?" for anyone reading it while something is running.
  const flows = new Map(runs.map((run) => [run.flow_id, run.flow_name]));
  const lastIndexed = runs.find((run) => run.finished_at)?.finished_at ?? null;

  return (
    <section className="mt-5">
      <div className="flex items-baseline justify-between">
        <h2 className="text-sm font-semibold text-ink">Fed by workflow</h2>
        {lastIndexed && (
          <span className="text-xs text-ink-3">
            Last indexed <Timestamp iso={lastIndexed} />
          </span>
        )}
      </div>

      {loading && <p className="mt-2 text-sm text-ink-3">Loading indexing runs…</p>}

      {flows.size > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {[...flows].map(([flowId, name]) => (
            <Link
              key={flowId}
              to={`/flows/${flowId}`}
              className="rounded-full bg-brand-soft-2 px-2.5 py-0.5 text-xs font-semibold text-brand-ink hover:underline"
            >
              {name}
            </Link>
          ))}
        </div>
      )}

      {!loading && runs.length === 0 && (
        // The panel only renders when a workflow-written document exists, so an
        // empty list means the runs behind those documents are gone — aged out
        // of retention. Said plainly, because "no runs" under a heading that
        // claims a workflow feeds this would read as a bug.
        <p className="mt-2 text-sm text-ink-3">
          The runs that wrote these documents are no longer kept.
        </p>
      )}

      {runs.length > 0 && (
        <Table>
          <thead>
            <Tr>
              <Th className="py-1.5 pr-3">Run</Th>
              <Th fit className="py-1.5 pr-3">Status</Th>
              <Th fit className="py-1.5 pr-3">Took</Th>
              <Th fit className="py-1.5 pr-3">Docs</Th>
              <Th fit className="py-1.5">Passages</Th>
            </Tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <Tr key={run.run_id}>
                <Td fit className="pr-3">
                  <Link to={`/runs/${run.run_id}`} className="text-brand-ink hover:underline">
                    {run.started_at ? <Timestamp iso={run.started_at} format="relative" /> : 'not started'}
                  </Link>
                </Td>
                <Td fit className={cn('py-2 pr-3 font-medium', statusClass(run.status))}>
                  {run.status}
                </Td>
                <Td fit className="pr-3 text-ink-2">
                  {formatDuration(
                    run.started_at && run.finished_at
                      ? new Date(run.finished_at).getTime() - new Date(run.started_at).getTime()
                      : null,
                  )}
                </Td>
                <Td fit className="pr-3 text-ink-2">{run.documents}</Td>
                <Td fit className="text-ink-2">{run.chunks}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      )}
    </section>
  );
}

/** P9.3: where a workflow-written document came from, under its title.
 *
 *  Only for workflow documents, and only when its run is still in the list — a
 *  short id linking to a run that no longer exists is a dead end wearing the
 *  clothes of a link. The document is still listed either way; what it loses is
 *  the trail, which is the honest thing for it to lose. */
function DocumentProvenance({ doc, run }: { doc: KbDocument; run: IndexingRun | undefined }) {
  if (doc.source_kind !== 'workflow' || !doc.run_id) return null;
  const shortId = doc.run_id.slice(0, 8);
  return (
    <span className="block truncate text-xs text-ink-3">
      via {run ? run.flow_name : 'a workflow'} ·{' '}
      <Link to={`/runs/${doc.run_id}`} className="text-brand-ink hover:underline">
        run {shortId}
      </Link>
    </span>
  );
}

/**
 * Add a document — a link or pasted text, plus the P4.1 field picker for the
 * ones that are records rather than prose.
 *
 * The picker is offered rather than imposed: a CSV *can* be indexed as prose
 * (that is what happened before P4.1, and still happens if the user just
 * presses Add), but doing so buries every row in a wall of commas and gives the
 * filter machinery nothing to filter on. Naming which fields are searched and
 * which are kept as filters is the whole difference.
 */
/** ADR D3: what an attached base's Documents tab shows instead of documents:
 *  where they really are, and how many points that collection holds. */
/** ADR D3: what the collection an attached base reads holds. One query key,
 *  so the header, the Documents tab and the rail share one request. */
function useAttachedCollection(kb: KnowledgeBase) {
  const connectionId = kb.vector_store_connection_id;
  const collection = kb.attached?.collection ?? '';
  return useQuery({
    queryKey: ['connection-collection', connectionId, collection],
    queryFn: () => describeConnectionCollection(connectionId!, collection),
    enabled: kb.mode === 'attached' && connectionId !== null && collection !== '',
    retry: false,
  });
}

const countFormat = new Intl.NumberFormat('en');

/** "1 point", "1,204 points". */
function pointsLabel(count: number): string {
  return `${countFormat.format(count)} ${count === 1 ? 'point' : 'points'}`;
}

function AttachedCollectionBanner({ kb }: { kb: KnowledgeBase }) {
  const attachedTo = kb.attached!;
  const connectionId = kb.vector_store_connection_id;
  const connections = useQuery({
    queryKey: ['vector-store-connections'],
    queryFn: listVectorStoreConnections,
  });
  const described = useAttachedCollection(kb);
  const connectionName =
    connections.data?.items.find((row) => row.id === connectionId)?.name ?? 'its connection';
  return (
    <Section
      density="page"
      icon={FileText}
      title="Documents"
      description="This knowledge base reads a collection that is filled elsewhere."
    >
      <div className="flex flex-col gap-3 p-5">
        <Notice tone="info" title={`Reads ${attachedTo.collection} in ${connectionName}`}>
          Its documents are added and removed wherever that collection is filled. Tamtree only
          searches it, so adding, re-indexing and deleting documents are not offered here.
        </Notice>
        {described.data && (
          <p className="text-sm text-ink-2">
            {pointsLabel(described.data.count)} ·{' '}
            {described.data.dim} dimensions
            {described.data.metric ? ` · ${described.data.metric}` : ''}
          </p>
        )}
        {described.isError && (
          <p className="text-sm text-warn-ink">
            The collection couldn’t be read just now. Searches will say so too.
          </p>
        )}
        <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-ink-3">Text</dt>
          <dd className="text-ink">{attachedTo.text_field}</dd>
          {attachedTo.title_field && (
            <>
              <dt className="text-ink-3">Title</dt>
              <dd className="text-ink">{attachedTo.title_field}</dd>
            </>
          )}
          {attachedTo.uri_field && (
            <>
              <dt className="text-ink-3">Link</dt>
              <dd className="text-ink">{attachedTo.uri_field}</dd>
            </>
          )}
          {attachedTo.metadata_fields.length > 0 && (
            <>
              <dt className="text-ink-3">Metadata</dt>
              <dd className="text-ink">{attachedTo.metadata_fields.join(', ')}</dd>
            </>
          )}
        </dl>
        <AttachedPassages kbId={kb.id} />
      </div>
    </Section>
  );
}

/** Phase 6: the attached collection's passages, a page at a time, as the
 *  mapping reads them — the chunk browser for a base with no documents. */
function AttachedPassages({ kbId }: { kbId: string }) {
  const pages = useInfiniteQuery({
    queryKey: ['kb-attached-points', kbId],
    queryFn: ({ pageParam }) => browseAttachedPoints(kbId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: false,
  });
  const points = (pages.data?.pages ?? []).flatMap((page) => page.items);
  if (pages.isError) {
    return (
      <p className="text-sm text-ink-3">
        {pages.error instanceof ApiError
          ? pages.error.message
          : 'The passages couldn’t be listed just now.'}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-2 border-t border-line-2 pt-3">
      <p className="text-sm font-medium text-ink">Passages</p>
      {pages.isPending && <Skeleton className="h-16" />}
      {pages.isSuccess && points.length === 0 && (
        <p className="text-sm text-ink-3">The collection has no passages with text.</p>
      )}
      <ol className="flex flex-col gap-2" aria-label="Passages in the collection">
        {points.map((point) => (
          <li key={point.id} className="rounded border border-line-2 bg-nested p-2">
            <p className="text-xs text-ink-3">
              {String(point.metadata.title ?? point.document_id)}
            </p>
            <p className="mt-1 line-clamp-3 whitespace-pre-wrap text-sm text-ink-2">
              <PassageText text={point.text} />
            </p>
          </li>
        ))}
      </ol>
      {pages.hasNextPage && (
        <Button
          variant="secondary"
          size="sm"
          className="self-start"
          disabled={pages.isFetchingNextPage}
          onClick={() => void pages.fetchNextPage()}
        >
          {pages.isFetchingNextPage ? 'Loading…' : 'Load more'}
        </Button>
      )}
    </div>
  );
}

function AddDocumentForm({ kbId, onAdded }: { kbId: string; onAdded: () => void }) {
  const uploadRules = useDocumentUploadRules();
  const { toast } = useToast();
  const [form, setForm] = useState(EMPTY_DOC);
  const [preview, setPreview] = useState<DocumentPreview | null>(null);
  const [picks, setPicks] = useState<Record<string, FieldPick>>({});
  const [extensionConfig, setExtensionConfig] = useState<ExtensionConfigValue>({
    config: {},
    credentials: {},
  });
  // Landed here, right after creating the base, with no way to actually put a
  // file into it (the wizard's own Dropzone doesn't cover this page) — see
  // issues-manual #3. Mirrors the wizard's staged-files-then-batch-create path.
  const [files, setFiles] = useState<StagedFile[]>([]);
  const pendingFiles = files.filter((entry) => entry.status === 'pending');

  // P7.1 (D-K8): the source registers only where an operator allowed a folder,
  // so its presence in the inventory *is* the capability check — there is no
  // second flag to keep in step, and a deployment that adds a root gets the
  // option without a release. A failed query reads as "not offered", which is
  // the safe way round: an option that 422s is worse than one that is absent.
  const sources = useQuery({
    queryKey: ['extensions', 'knowledge_sources'],
    queryFn: () => listExtensions('knowledge_sources'),
  });
  const serverFolderEnabled = (sources.data?.items ?? []).some(
    (item) => item.name === 'local_volume',
  );
  // P7.2 (D-K9): every source that is neither built in nor a folder — a
  // declarative API source, or a plugin's. Listed from the inventory and
  // configured from its own manifest, so installing one adds an option here
  // with no frontend change at all. That is the whole payoff of the two-tier
  // model, and it is why this is a filter rather than a list of names.
  const extensionSources = (sources.data?.items ?? []).filter(
    (item) => !BUILTIN_SOURCE_KINDS.includes(item.name),
  );
  const selectedSource = extensionSources.find((item) => item.name === form.sourceKind) ?? null;
  // 4.8: one source at a time, chosen by tab. The form used to stack every
  // source and pick one by precedence, so a link typed and then forgotten
  // could quietly win over the text pasted under it.
  const [tab, setTab] = useState<SourceTab>('upload');
  const tabs = SOURCE_TABS.filter(
    (entry) =>
      (entry.key !== 'service' || extensionSources.length > 0) &&
      (entry.key !== 'folder' || serverFolderEnabled),
  );

  const payload = (): DocumentCreate => {
    if (tab === 'service' && selectedSource !== null) {
      return {
        source_kind: selectedSource.name,
        config: extensionConfig.config,
        // One credential per source today, which is what the manifest's
        // `credentials` list means in practice; the first bound one is the one
        // the operation's `auth` block resolves.
        ...(Object.values(extensionConfig.credentials)[0]
          ? { credential_id: Object.values(extensionConfig.credentials)[0] }
          : {}),
      };
    }
    const path = form.path.trim();
    // First, because it is the most specific thing the form can hold: a person
    // who typed a server path has said what they want more precisely than the
    // empty link box says anything.
    if (tab === 'folder' && serverFolderEnabled && path !== '') {
      const glob = form.glob.trim();
      return { source_kind: 'local_volume', path, ...(glob !== '' ? { glob } : {}) };
    }
    const url = form.url.trim();
    if (tab === 'link' && url !== '') {
      const selector = form.contentSelector.trim();
      const excludes = splitSelectors(form.excludeSelectors);
      // Omitted when blank, never sent as '' or []: the server hashes this
      // config into the fingerprint, and "no selector" is a different claim
      // from "an empty selector".
      const scoping = {
        ...(selector !== '' ? { content_selector: selector } : {}),
        ...(excludes.length > 0 ? { exclude_selectors: excludes } : {}),
      };
      if (!form.crawl) return { source_kind: 'url', url, ...scoping };
      const pages = Number(form.maxPages);
      return {
        source_kind: 'crawl',
        url,
        ...scoping,
        max_pages: Number.isFinite(pages)
          ? Math.max(1, Math.min(MAX_CRAWL_PAGES, Math.trunc(pages)))
          : DEFAULT_CRAWL_PAGES,
        use_sitemap: form.useSitemap,
      };
    }
    const filename = form.filename.trim() || defaultPasteFilename(form.text);
    return {
      source_kind: 'upload',
      text: form.text,
      filename,
      // text/plain unless the name is markdown: the server reads the *name*
      // when the mime type is this generic, so `products.csv` still routes as
      // records. It does not do that for markdown, hence `pasteMimeType`.
      mime_type: pasteMimeType(filename),
    };
  };

  // Any edit to what is being added invalidates a preview taken of something
  // else — mapping field names from the previous file onto this one would
  // silently index the wrong columns.
  const edit = (patch: Partial<typeof EMPTY_DOC>) => {
    setForm({ ...form, ...patch });
    setPreview(null);
    setPicks({});
  };

  // A crawl indexes pages, never rows — offering the field picker because the
  // seed URL happens to end in .json would be a dead end. A server folder is
  // the same case for the same reason: its members are not known until the walk
  // runs, and the server refuses the preview outright.
  const format =
    tab === 'link' && !form.crawl
      ? structuredFormat(form.url.trim())
      : tab === 'paste'
        ? structuredFormat(form.filename.trim())
        : null;

  const loadPreview = useMutation({
    mutationFn: () => previewDocument(kbId, payload()),
    onSuccess: (data) => {
      setPreview(data);
      setPicks(defaultPicks(data.fields));
    },
  });

  const chosen = (kind: keyof FieldPick) =>
    (preview?.fields ?? []).filter((field) => picks[field.name]?.[kind]).map((f) => f.name);
  const embedKeys = chosen('embed');

  const addDoc = useMutation({
    mutationFn: async () => {
      // Uploaded files take a batch path — each staged file is its own
      // document, same as the create-knowledge-base wizard — while every
      // other source still resolves to the single document `payload()` builds.
      if (tab === 'upload') {
        // 1.6: each file settles on its own and says why, so one unreadable
        // file in a batch of twenty is named rather than counted, and a file
        // already in the base is a question rather than a failure.
        // H4: through Assets › knowledge, so Re-ingest can read them again.
        const settled = await Promise.allSettled(
          pendingFiles.map(async (entry) => {
            const document = await uploadToKnowledge(entry.file);
            try {
              await createDocument(kbId, document);
              return { name: entry.file.name, document, duplicate: false };
            } catch (error) {
              if (error instanceof ApiError && error.code === 'duplicate') {
                return { name: entry.file.name, document, duplicate: true };
              }
              throw error;
            }
          }),
        );
        const failures = settled.flatMap((outcome, index) =>
          outcome.status === 'rejected'
            ? [
                {
                  name: pendingFiles[index].file.name,
                  reason:
                    outcome.reason instanceof ApiError
                      ? outcome.reason.message
                      : 'Couldn’t upload it.',
                },
              ]
            : [],
        );
        const added = settled.filter(
          (outcome) => outcome.status === 'fulfilled' && !outcome.value.duplicate,
        ).length;
        const duplicates = settled.flatMap((outcome) =>
          outcome.status === 'fulfilled' && outcome.value.duplicate
            ? [{ name: outcome.value.name, document: outcome.value.document }]
            : [],
        );
        return { queued: added, failed: failures.length, failures, duplicates };
      }
      const body = payload();
      await createDocument(
        kbId,
        embedKeys.length > 0
          ? { ...body, field_map: { embed: embedKeys, metadata: chosen('metadata') } }
          : body,
      );
      return { queued: 1, failed: 0, failures: [], duplicates: [] };
    },
    onSuccess: ({ queued, failed, failures, duplicates }) => {
      setForm(EMPTY_DOC);
      setPreview(null);
      setPicks({});
      setExtensionConfig({ config: {}, credentials: {} });
      setFiles([]);
      if (failed > 0) {
        const named = failures.map((f) => `${f.name}: ${f.reason}`).join(' ');
        toast(
          `Added ${queued} document${queued === 1 ? '' : 's'}; ${failed} couldn’t be added. ${named}`,
          'error',
        );
      }
      if (duplicates.length > 0) {
        setDuplicates(duplicates);
        return;
      }
      onAdded();
    },
  });

  // 1.6: files the base already holds, waiting for Replace or Keep both.
  const [duplicates, setDuplicates] = useState<{ name: string; document: DocumentCreate }[]>([]);
  const [duplicateChoice, setDuplicateChoice] = useState<'replace' | 'keep_both'>('replace');
  const resolveDuplicates = useMutation({
    mutationFn: async (choice: 'replace' | 'keep_both') => {
      await Promise.allSettled(
        duplicates.map(({ document }) =>
          createDocument(kbId, { ...document, on_duplicate: choice }),
        ),
      );
    },
    onSettled: () => {
      setDuplicates([]);
      onAdded();
    },
  });

  const canAdd =
    tab === 'upload'
      ? pendingFiles.length > 0
      : tab === 'service'
        ? selectedSource !== null
        : tab === 'link'
          ? form.url.trim() !== ''
          : tab === 'folder'
            ? serverFolderEnabled && form.path.trim() !== ''
            : form.text.trim() !== '';
  // Once the picker is open, adding with nothing to search on would quietly
  // fall back to prose and look like the picker did nothing.
  const mappingIncomplete = preview !== null && embedKeys.length === 0;

  return (
    <>
    <form
      // `minmax(0, 1fr)`: an `auto` track sized itself to the tab row's
      // min-content and pushed the whole form past its section into the rail.
      // No border of its own: the section is already the box around it.
      className="grid grid-cols-[minmax(0,1fr)] gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        addDoc.mutate();
      }}
    >
      <Tabs
        value={tab}
        onValueChange={(next) => {
          setTab(next as SourceTab);
          setPreview(null);
          setPicks({});
        }}
      >
        <TabsList aria-label="Where the documents come from">
          {tabs.map((entry) => (
            <TabsTrigger key={entry.key} value={entry.key} className="min-w-0 justify-center">
              {entry.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {tab === 'upload' && (
      <div className="flex flex-col gap-1.5">
        <Label>Upload files</Label>
        <Dropzone
          staged={files}
          onAdd={(next) => setFiles((prev) => [...prev, ...next])}
          accept={uploadRules.accept}
          maxBytes={uploadRules.maxBytes}
          hint={uploadRules.hint}
          label="Choose documents"
        />
        <p className="text-xs text-ink-3">
          Each file is kept with its document, so re-indexing never needs it again. A copy also
          waits in <Link to="/assets?folder=knowledge" className="underline">Assets › knowledge</Link>{' '}
          for 24 hours.
        </p>
      </div>
      )}

      {tab === 'service' && extensionSources.length > 0 && (
        // P7.2 (D-K9): the declarative tier's payoff, visible. The picker lists
        // whatever is installed and the form below is rendered from that
        // source's own manifest — there is no per-source React here, and adding
        // a source ships none.
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="doc-source-kind">Service</Label>
          <Select
            value={form.sourceKind || 'none'}
            onValueChange={(value) => {
              edit({ sourceKind: value === 'none' ? '' : value });
              setExtensionConfig({ config: {}, credentials: {} });
            }}
          >
            <SelectTrigger id="doc-source-kind" aria-label="Add from a service">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">None</SelectItem>
              {extensionSources.map((item) => (
                <SelectItem key={item.name} value={item.name}>
                  {item.manifest.display_name || item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {selectedSource !== null && (
            <div className="mt-1 rounded border border-line-2 bg-surface p-3">
              <ExtensionConfigForm
                extension={selectedSource}
                value={extensionConfig}
                onChange={setExtensionConfig}
              />
            </div>
          )}
        </div>
      )}

      {tab === 'link' && (
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-url">Page or site address</Label>
        <Input
          id="doc-url"
          placeholder="https://example.com/handbook.md"
          value={form.url}
          onChange={(event) => edit({ url: event.target.value })}
        />
      </div>
      )}

      {tab === 'link' && form.url.trim() !== '' && (
        // P6.2: only once there is a link to apply them to. Shown inline rather
        // than behind the disclosure because "one page or the whole site" is the
        // choice that changes what gets created, and it is not an advanced one.
        <div className="flex flex-col gap-2 rounded border border-line-2 bg-surface p-3">
          <label className="flex items-center gap-2 text-sm text-ink">
            <input
              type="checkbox"
              checked={form.crawl}
              onChange={(event) => edit({ crawl: event.target.checked })}
              aria-label="Index the whole site"
            />
            Index the whole site, not just this page
          </label>
          {form.crawl && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="doc-max-pages">Most pages to index</Label>
                <Input
                  id="doc-max-pages"
                  type="number"
                  min={1}
                  max={MAX_CRAWL_PAGES}
                  value={form.maxPages}
                  onChange={(event) => edit({ maxPages: event.target.value })}
                />
                <p className="text-xs text-ink-3">
                  Each page becomes its own document, so you can see which ones worked.
                </p>
              </div>
              <label className="flex items-start gap-2 text-sm text-ink">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={form.useSitemap}
                  onChange={(event) => edit({ useSitemap: event.target.checked })}
                  aria-label="Use the site’s sitemap"
                />
                <span>
                  Use the site’s sitemap
                  <span className="block text-xs text-ink-3">
                    Falls back to following links when there isn’t one.
                  </span>
                </span>
              </label>
            </div>
          )}
          <details className="text-sm">
            <summary className="cursor-pointer text-ink-2">Advanced</summary>
            <div className="mt-2 grid gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="doc-content-selector">Only read content inside</Label>
                <Input
                  id="doc-content-selector"
                  placeholder="main"
                  value={form.contentSelector}
                  onChange={(event) => edit({ contentSelector: event.target.value })}
                />
                <p className="text-xs text-ink-3">
                  A CSS selector, e.g. <code>main</code> or <code>#docs-content</code>. Leave
                  blank to read the whole page.
                </p>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="doc-exclude-selectors">Ignore these parts</Label>
                <Input
                  id="doc-exclude-selectors"
                  placeholder="nav, .sidebar, footer"
                  value={form.excludeSelectors}
                  onChange={(event) => edit({ excludeSelectors: event.target.value })}
                />
                <p className="text-xs text-ink-3">
                  Keeps navigation and footers out of every chunk. Separate with commas.
                </p>
              </div>
            </div>
          </details>
        </div>
      )}

      {tab === 'folder' && serverFolderEnabled && (
        // P7.1: shown only where the source registered. An operator who never
        // set TAMTREE_KB_VOLUME_ROOTS has no folder source, so there is nothing
        // here to explain or to disable.
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="doc-path">A folder on this server</Label>
          <Input
            id="doc-path"
            placeholder="/srv/knowledge/handbook"
            value={form.path}
            onChange={(event) => edit({ path: event.target.value })}
          />
          <p className="text-xs text-ink-3">
            Every file in the folder becomes its own document, so you can see which ones worked.
          </p>
          {form.path.trim() !== '' && (
            <div className="mt-1 flex flex-col gap-1.5">
              <Label htmlFor="doc-glob">Files to include (optional)</Label>
              <Input
                id="doc-glob"
                placeholder="**/*.md"
                value={form.glob}
                onChange={(event) => edit({ glob: event.target.value })}
              />
              <p className="text-xs text-ink-3">
                Leave blank to index every text and PDF file in the folder.
              </p>
            </div>
          )}
        </div>
      )}

      {tab === 'paste' && (
      <>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-text">Text to index</Label>
        <textarea
          id="doc-text"
          rows={4}
          placeholder="Paste content to index…"
          value={form.text}
          onChange={(event) => edit({ text: event.target.value })}
          className={cn(
            'w-full rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-sm text-ink',
            'placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand',
          )}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-filename">File name (optional)</Label>
        <Input
          id="doc-filename"
          placeholder={defaultPasteFilename(form.text)}
          value={form.filename}
          onChange={(event) => edit({ filename: event.target.value })}
        />
        <p className="text-xs text-ink-3">
          Ending it <code>.csv</code> or <code>.json</code> lets you choose which fields to search
          on.
        </p>
      </div>
      </>
      )}

      {format !== null && preview === null && (
        <div className="rounded border border-line-2 bg-surface p-3">
          <p className="text-xs text-ink-2">
            This looks like a {STRUCTURED_FORMAT_LABEL[format] ?? format} file. Choose which fields
            to search on, or add it as-is to index the whole file as text.
          </p>
          <div className="mt-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={!canAdd || loadPreview.isPending}
              onClick={() => loadPreview.mutate()}
            >
              {loadPreview.isPending ? 'Reading…' : 'Choose fields'}
            </Button>
          </div>
          {loadPreview.isError && (
            <p className="mt-2 text-xs text-danger-ink">
              {loadPreview.error instanceof Error
                ? loadPreview.error.message
                : 'Could not read that file.'}
            </p>
          )}
        </div>
      )}

      {preview !== null && <FieldPicker preview={preview} picks={picks} onChange={setPicks} />}

      {addDoc.isError && (
        <p className="text-sm text-danger-ink">
          {addDoc.error instanceof Error ? addDoc.error.message : 'Something went wrong.'}
        </p>
      )}
      <div className="flex justify-end">
        <Button type="submit" size="sm" disabled={!canAdd || mappingIncomplete || addDoc.isPending}>
          {tab === 'upload' && files.length > 1 ? `Add ${files.length} documents` : 'Add document'}
        </Button>
      </div>
    </form>
    <ConfirmDialog
      isOpen={duplicates.length > 0}
      title={
        duplicates.length === 1
          ? `“${duplicates[0].name}” is already in this knowledge base`
          : `${duplicates.length} files are already in this knowledge base`
      }
      description="The same file is there under its existing document. Replace keeps that document and indexes it again with this name and tags; Keep both adds a second copy."
      confirmLabel={duplicateChoice === 'replace' ? 'Replace' : 'Keep both'}
      cancelLabel="Skip"
      isConfirming={resolveDuplicates.isPending}
      onClose={() => {
        setDuplicates([]);
        onAdded();
      }}
      onConfirm={() => resolveDuplicates.mutate(duplicateChoice)}
    >
      <fieldset className="mt-3 flex flex-col gap-2 text-sm">
        <legend className="sr-only">What to do with the duplicates</legend>
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="duplicate-choice"
            checked={duplicateChoice === 'replace'}
            onChange={() => setDuplicateChoice('replace')}
          />
          Replace the existing document
        </label>
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="duplicate-choice"
            checked={duplicateChoice === 'keep_both'}
            onChange={() => setDuplicateChoice('keep_both')}
          />
          Keep both
        </label>
      </fieldset>
    </ConfirmDialog>
    </>
  );
}

interface FieldPick {
  embed: boolean;
  metadata: boolean;
}

/**
 * A first guess at what each field is for. Text is what a question is asked
 * against; numbers and flags are what a result is narrowed by. Wrong often
 * enough to be worth changing, right often enough to beat an empty form —
 * and every box is one click either way.
 */
function defaultPicks(fields: PreviewField[]): Record<string, FieldPick> {
  const picks: Record<string, FieldPick> = {};
  for (const field of fields) {
    const scalar = field.type_guess === 'number' || field.type_guess === 'boolean';
    picks[field.name] = { embed: field.type_guess === 'string', metadata: scalar };
  }
  return picks;
}

function FieldPicker({
  preview,
  picks,
  onChange,
}: {
  preview: DocumentPreview;
  picks: Record<string, FieldPick>;
  onChange: (picks: Record<string, FieldPick>) => void;
}) {
  const toggle = (name: string, kind: keyof FieldPick) =>
    onChange({
      ...picks,
      [name]: {
        embed: picks[name]?.embed ?? false,
        metadata: picks[name]?.metadata ?? false,
        [kind]: !picks[name]?.[kind],
      },
    });
  const searchable = preview.fields.filter((field) => picks[field.name]?.embed).length;

  return (
    <div className="rounded border border-line-2 bg-surface p-3">
      <p className="text-sm font-semibold text-ink">Fields</p>
      <p className="mt-0.5 text-xs text-ink-3">
        About {preview.record_count_estimate.toLocaleString()} records. “Search on” fields are what
        questions are matched against; “Filter by” fields are kept so results can be narrowed.
      </p>
      <Table>
        <thead>
          <Tr>
            <Th className="py-1.5 pr-3">Field</Th>
            <Th className="py-1.5 pr-3">Search on</Th>
            <Th className="py-1.5">Filter by</Th>
          </Tr>
        </thead>
        <tbody>
          {preview.fields.map((field) => (
            <Tr key={field.name}>
              <Td className="max-w-[14rem] pr-3">
                <span className="block truncate text-ink">{field.name}</span>
                {field.sample_values.length > 0 && (
                  <span className="block truncate text-xs text-ink-3">
                    {field.sample_values.join(' · ')}
                  </span>
                )}
              </Td>
              <Td className="pr-3">
                <input
                  type="checkbox"
                  aria-label={`Search on ${field.name}`}
                  checked={picks[field.name]?.embed ?? false}
                  onChange={() => toggle(field.name, 'embed')}
                />
              </Td>
              <Td>
                <input
                  type="checkbox"
                  aria-label={`Filter by ${field.name}`}
                  checked={picks[field.name]?.metadata ?? false}
                  onChange={() => toggle(field.name, 'metadata')}
                />
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {searchable === 0 && (
        <p className="mt-2 text-xs text-danger-ink">
          Choose at least one field to search on.
        </p>
      )}
    </div>
  );
}

/**
 * What this knowledge base can be filtered on (P4.3).
 *
 * Named here rather than left to be discovered by opening the field dropdown,
 * because the useful moment is *before* anyone tries: chunk metadata is
 * assembled from three unrelated places — a document's structure, its row, and
 * a P4.1 field map — so "what can I filter on" has no answer a user could
 * reason their way to. Silent when there is nothing yet, which for a KB with no
 * documents is the honest answer rather than an empty label.
 */
function FilterableFields({ kbId }: { kbId: string }) {
  const keys = useQuery({
    queryKey: ['kb-metadata-keys', kbId],
    queryFn: () => listMetadataKeys(kbId),
    staleTime: 60_000,
  });
  const names = (keys.data?.keys ?? []).map((key) => key.name);
  if (names.length === 0) return null;
  return (
    <p className="text-xs text-ink-3">
      Fields in this knowledge base: {names.join(', ')}
    </p>
  );
}

/**
 * P3.3 tags cell, on P4.2's tag-input primitive.
 *
 * The comma-separated box this replaces worked right up until a tag contained a
 * comma, and it never showed what the parser had made of what was typed. What
 * carries over is the commit boundary — tags are saved on blur or on Enter,
 * never per keystroke, so typing a three-letter tag is one PATCH not three —
 * and the rule that a list which normalises to the same thing is not an edit.
 */
function TagsCell({
  tags,
  disabled,
  onChange,
}: {
  tags: string[];
  disabled: boolean;
  onChange: (tags: string[]) => void;
}) {
  return (
    <TagInput
      aria-label="Tags"
      placeholder="Add tags…"
      disabled={disabled}
      value={tags}
      // The server normalises too (trim, drop blanks, dedupe), so comparing the
      // committed list against what came back is what tells us whether anything
      // changed — "billing," and "billing" must not count as an edit.
      onChange={(next) => {
        if (next.join("\u0000") !== tags.join("\u0000")) onChange(next);
      }}
    />
  );
}

/**
 * P5.1 — which model this knowledge base embeds with, and what it is currently
 * indexed with.
 *
 * Two facts on one card because they are the same question asked at two times.
 * The picker is the setting; the "Currently indexed with" line is what the
 * vectors on disk were actually produced by (P3.4), and the gap between them is
 * exactly what the drift guard refuses at the next ingest. Saying both here
 * turns that refusal from a surprise into something the page already told you.
 */
function EmbeddingSettings({
  kb,
  draft,
  onChange,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  onChange: (patch: Partial<SettingsDraft>) => void;
}) {
  const changed = draft.embed_profile !== kb.embed_profile;
  return (
    <div className="flex flex-col gap-4 p-5">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`kb-embed-${kb.id}`}>Model</Label>
        <EmbeddingProfileSelect
          id={`kb-embed-${kb.id}`}
          value={draft.embed_profile}
          onChange={(value) =>
            onChange({ embed_profile: value === WORKSPACE_DEFAULT ? '' : value })
          }
        />
        {kb.embed_model ? (
          <p className="text-xs text-ink-3">
            Currently indexed with {kb.embed_model}
            {kb.embed_dim > 0 && ` · ${kb.embed_dim} dimensions`}
          </p>
        ) : (
          // `embed_dim` is 0 and `embed_model` empty until the first successful
          // ingest — which means "never indexed", not "misconfigured".
          <p className="text-xs text-ink-3">Nothing indexed yet.</p>
        )}
        {changed && kb.chunk_count > 0 && (
          <p className="text-xs text-ink-2">
            Saving rebuilds the index with the new model beside the current one. Search keeps
            using the current index until the new one is complete.
          </p>
        )}
      </div>

      <div className="flex flex-col gap-1.5" id="kb-storage">
        <Label>Where these vectors live</Label>
        <StoragePicker
          value={draft.storage}
          onChange={(storage) => onChange({ storage })}
          idPrefix={`kb-${kb.id}`}
        />
        {(draft.storage.vector_store !== kb.vector_store ||
          draft.storage.vector_store_connection_id !== kb.vector_store_connection_id) &&
          kb.chunk_count > 0 && (
            <p className="text-xs text-ink-2">
              Saving rebuilds the index in the new store. Search keeps using the old one until
              the new one is complete; then the old store’s copy is deleted.
            </p>
          )}
      </div>
    </div>
  );
}

/**
 * P6.4: the status, plus the full story behind it on demand.
 *
 * Error and warning text was truncated into the cell with the rest in a
 * `title` attribute, which is invisible on touch and unreadable at length —
 * and an ingest failure is exactly the message someone needs in full, because
 * it usually names the fix. A disclosure rather than a floating popover: it
 * needs no positioning, it works on a phone, and it survives the 2s poll
 * re-rendering the row underneath it.
 *
 * Both can be present at once — a document that failed *this* run can still
 * carry a warning from the last one — so neither hides the other.
 */
function DocumentStatusCell({ doc, progress = '' }: { doc: KbDocument; progress?: string }) {
  const [open, setOpen] = useState(false);
  const failure = doc.status === 'error' ? doc.error : '';
  const detail = [failure, doc.warning].filter(Boolean).join('\n\n');
  // The stage refines the status rather than replacing it: it is best-effort by
  // contract, so a document with no stage recorded still reads as "Processing".
  const label = ingestStageLabel(doc) || queuedForLabel(doc) || documentStatusLabel(doc.status);

  // 4.2: how far it has got, whether it has gone quiet, and when — each a
  // line under the status, only when it has something to say.
  const passagesLine = documentProgressLabel(doc);
  const stuck = isStuck(doc);
  const startedAt = doc.status === 'ingesting' ? doc.progress?.started_at : null;
  const finishedAt = doc.status === 'ready' ? doc.progress?.finished_at : null;
  // 2.3: added while the index is being rebuilt, so only in the new one.
  const afterRebuild = Boolean(doc.searchable_after_rebuild);
  const lines = (
    <>
      {afterRebuild && (
        <span className="text-xs font-normal text-ink-3">Searchable after the rebuild</span>
      )}
      {passagesLine && (
        <span className="text-xs font-normal text-ink-3 tabular-nums">{passagesLine}</span>
      )}
      {progress && <span className="text-xs font-normal text-ink-3">{progress}</span>}
      {stuck && (
        <span className="text-xs font-normal text-warn-ink">
          No progress for 15 min — it may be stuck.
        </span>
      )}
      {startedAt && !stuck && (
        <span className="text-xs font-normal text-ink-3">
          Started <Timestamp iso={startedAt} />
        </span>
      )}
      {finishedAt && (
        <span className="text-xs font-normal text-ink-3">
          Indexed <Timestamp iso={finishedAt} />
        </span>
      )}
    </>
  );

  if (!detail) {
    if (!passagesLine && !progress && !stuck && !startedAt && !finishedAt && !afterRebuild)
      return <>{label}</>;
    return (
      <div className="flex flex-col items-start gap-0.5">
        <span>{label}</span>
        {lines}
      </div>
    );
  }

  return (
    <div className="flex flex-col items-start gap-0.5">
      <button
        type="button"
        className="text-left underline decoration-dotted underline-offset-2"
        aria-expanded={open}
        aria-label={`${label} — why?`}
        onClick={() => setOpen(!open)}
      >
        {label}
      </button>
      {!open && (
        <span
          className={cn(
            'block max-w-[14rem] truncate text-xs font-normal',
            failure ? 'text-ink-3' : 'text-warn-ink',
          )}
        >
          {failure || doc.warning}
        </span>
      )}
      {open && (
        <div className="mt-1 w-full rounded border border-line-2 bg-surface p-2">
          {failure && (
            <p className="whitespace-pre-wrap text-xs font-normal text-danger-ink">{failure}</p>
          )}
          {/* P6.2: not an error — the document is ready and searchable, it just
              is not scoped the way it was set up. */}
          {doc.warning && (
            <p
              className={cn(
                'whitespace-pre-wrap text-xs font-normal text-warn-ink',
                failure && 'mt-1.5',
              )}
            >
              {doc.warning}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * P6.1 (D-K7) sync settings — its own card for the same reason splitting got
 * one: it takes effect at a different time from everything above it. Retrieval
 * settings apply to the next search and splitting applies on the next
 * re-ingest; this applies on the next sweep tick, which is something the user
 * neither triggers nor watches, so the card says when that is.
 *
 * Uploaded files are deliberately called out. They are the one source the
 * sweep skips — their bytes came from the user and have no origin to re-read —
 * and a KB of nothing but uploads would otherwise show a frequency that
 * silently does nothing.
 */
function SyncSettings({
  kb,
  draft,
  onChange,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  onChange: (patch: Partial<SettingsDraft>) => void;
}) {
  return (
    <div className="flex flex-col gap-4 p-5">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`sync-frequency-${kb.id}`}>Check for changes</Label>
        <Select
          value={draft.sync_frequency}
          onValueChange={(value) => onChange({ sync_frequency: value as SyncFrequency })}
        >
          <SelectTrigger id={`sync-frequency-${kb.id}`} aria-label="Check for changes">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SYNC_FREQUENCIES.map((value) => (
              <SelectItem key={value} value={value}>
                {SYNC_FREQUENCY_LABEL[value]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-ink-3">
          {draft.sync_frequency === 'manual'
            ? 'Documents are only re-read when you ask for it.'
            : 'Unchanged documents are left as they are, so a check costs nothing.'}
        </p>
        <p className="text-xs text-ink-3">{lastSyncedLabel(kb.last_synced_at)}</p>
      </div>
    </div>
  );
}

/**
 * P8.2: the store's name as *it* calls itself, read from the inventory.
 *
 * A component rather than a helper because the answer needs a query — which is
 * the honest shape: the frontend cannot know what a store is called without
 * asking, and the alternative was the two-entry vendor map this replaced.
 */
function StorageName({ kb }: { kb: KnowledgeBase }) {
  const stores = useQuery({
    queryKey: ['extensions', 'vector_stores'],
    queryFn: () => listExtensions('vector_stores'),
  });
  const connections = useQuery({
    queryKey: ['vector-store-connections'],
    queryFn: listVectorStoreConnections,
  });
  const extension = (stores.data?.items ?? []).find((item) => item.name === kb.vector_store);
  const connection = (connections.data?.items ?? []).find(
    (row) => row.id === kb.vector_store_connection_id,
  );
  // The connection's own name wins where there is one: "Team store" is what the
  // user called it, and it is the thing they would go and change.
  return <>{connection?.name ?? storeLabel(extension, kb.vector_store)}</>;
}

/**
 * P7.3 (D-K14/D-K16) "Prepare content": what happens to a document between
 * reading it and splitting it.
 *
 * Redaction is a switch of its own rather than a mode, because it is orthogonal
 * to the rest and because it is the one setting here with a security meaning —
 * burying it in a dropdown beside "Summarize" would make the safe choice the
 * one you have to find.
 */
function PrepSettings({
  kb,
  draft,
  onChange,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  onChange: (patch: Partial<SettingsDraft>) => void;
}) {
  const prep = draft.prep;
  const edit = (patch: Partial<PrepConfig>) => onChange({ prep: { ...prep, ...patch } });

  return (
    <div className="flex flex-col gap-4 p-5">
      <label className="flex items-start gap-2 text-sm text-ink">
        <input
          type="checkbox"
          className="mt-1"
          checked={prep.redact ?? false}
          onChange={(event) => edit({ redact: event.target.checked })}
          aria-label="Redact sensitive data"
        />
        <span>
          Redact sensitive data
          <span className="block text-xs text-ink-3">
            Removes emails, phone numbers, card numbers, keys and passwords before content is
            stored or sent to models.
          </span>
        </span>
      </label>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`prep-mode-${kb.id}`}>Rewrite the content</Label>
        <Select
          value={prep.mode ?? 'none'}
          onValueChange={(value) => edit({ mode: value as PrepConfig['mode'] })}
        >
          <SelectTrigger id={`prep-mode-${kb.id}`} aria-label="Rewrite the content">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="none">Index it as it is</SelectItem>
            <SelectItem value="summarize">Summarize with a model</SelectItem>
            <SelectItem value="code">Custom code</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {prep.mode === 'summarize' && (
        <div className="grid gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`prep-prompt-${kb.id}`}>What to keep</Label>
            <textarea
              id={`prep-prompt-${kb.id}`}
              rows={3}
              placeholder="Condense this document, preserving key facts, names, and numbers."
              value={prep.prompt ?? ''}
              onChange={(event) => edit({ prompt: event.target.value })}
              className={cn(
                'w-full rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-sm text-ink',
                'placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand',
              )}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`prep-output-${kb.id}`}>What gets searched</Label>
            <Select
              value={prep.output ?? 'replace'}
              onValueChange={(value) => edit({ output: value as PrepConfig['output'] })}
            >
              <SelectTrigger id={`prep-output-${kb.id}`} aria-label="What gets searched">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="replace">The summary, instead of the document</SelectItem>
                <SelectItem value="abstract">The whole document, with the summary attached</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
      )}

      {prep.mode === 'code' && (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`prep-script-${kb.id}`}>Your code</Label>
          <textarea
            id={`prep-script-${kb.id}`}
            rows={5}
            spellCheck={false}
            placeholder="items = [{'json': {'text': items[0]['json']['text'], 'metadata': {}}}]"
            value={prep.script ?? ''}
            onChange={(event) => edit({ script: event.target.value })}
            className={cn(
              'w-full rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] font-mono text-sm text-ink',
              'placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand',
            )}
          />
          <p className="text-xs text-ink-3">
            Runs in the same sandbox as the Code node, so it needs a dedicated instance on hosted
            plans. Your code gets one item with <code>text</code>, <code>metadata</code> and{' '}
            <code>mime</code>, and leaves one behind.
          </p>
        </div>
      )}

    </div>
  );
}

/** Open every folded section around `element`, then scroll it into view.
 *  Settings folds Preparation, Storage and Advanced (journey review #4), and
 *  a link into one of them must not land on a closed fold. */
function revealControl(element: HTMLElement) {
  for (let fold = element.closest('details'); fold; fold = fold.parentElement?.closest('details') ?? null) {
    fold.open = true;
  }
  element.scrollIntoView({ block: 'center' });
}

/** One line for the folded Preparation section: how documents are split and
 *  what runs on them (journey review #4). */
export function preparationSummary(draft: SettingsDraft): string {
  const sized = draft.chunk_strategy !== 'whole';
  const split = `${chunkStrategyLabel(draft.chunk_strategy).replace(' (recommended)', '')} split${
    sized && draft.chunk_target_tokens ? `, ${draft.chunk_target_tokens} tokens` : ''
  }`;
  const parser = draft.pipeline.parser ? `parsed by ${draft.pipeline.parser.name}` : null;
  const enrichers = draft.pipeline.enrichers.length;
  const enrich = enrichers === 0 ? 'no enrichment' : `${enrichers} enricher${enrichers === 1 ? '' : 's'}`;
  return [split, parser, enrich].filter(Boolean).join(' · ');
}

/** One line for the folded Storage & embedding section (journey review #4). */
export function storageSummary(kb: KnowledgeBase, draft: SettingsDraft): string {
  if (kb.backing === null) return 'Not chosen yet: choose where this knowledge base lives.';
  // Where the vectors live is named by <StorageName>, as the hero names it.
  return draft.embed_profile || 'The workspace default model';
}

/**
 * The relevance floor, on its own (journey review #4). It sat beside search
 * mode and results, the two settings people actually change, while being the
 * one that needs the scale explained: a hybrid score blends ranks and is tiny.
 * It lives under Advanced settings now.
 */
function RelevanceFloorSetting({
  kb,
  draft,
  onChange,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  onChange: (patch: Partial<SettingsDraft>) => void;
}) {
  const mode = kb.mode === 'attached' ? 'dense' : draft.retriever_mode;
  const problem = problemFor(draft, 'retriever_min_score');
  return (
    <div className="flex max-w-sm flex-col gap-1.5">
      <Label htmlFor={`ret-min-${kb.id}`}>Relevance floor</Label>
      <Input
        id={`ret-min-${kb.id}`}
        type="number"
        min={0}
        step={0.01}
        placeholder="none"
        value={draft.retriever_min_score}
        onChange={(event) => onChange({ retriever_min_score: event.target.value })}
      />
      <p className="text-xs text-ink-3">
        {mode === 'hybrid'
          ? 'Drops results below this score. A hybrid search blends ranks, so its scores are tiny (about 0 to 0.03): leave it blank unless you know the scale.'
          : 'Drops results scoring below this. Leave blank for no floor.'}
      </p>
      {problem && <p className="text-xs text-danger-ink">{problem}</p>}
    </div>
  );
}

/**
 * P6.7 retrieval settings: how this KB searches by default — mode, how many
 * chunks to return, and an optional relevance floor. Agents can still override
 * per call; these are the defaults.
 *
 * P4.2 makes the metadata filters editable here. They were shown read-only from
 * P6.7 until P3 gave chunk metadata something to hold, at which point a
 * summary line describing filters nobody could set was the last thing standing
 * between the filter machinery and anyone using it.
 */
function RetrievalSettings({
  kb,
  draft,
  onChange,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  onChange: (patch: Partial<SettingsDraft>) => void;
}) {
  const metricChanged = draft.distance_metric !== kb.distance_metric;
  const k = Number(draft.retriever_top_k);
  const kValid = Number.isInteger(k) && k >= 1 && k <= 50;
  // ADR D3: an attached collection is searched by meaning only, has no passage
  // order to pull neighbours along, and its metric is the collection's own.
  // Offering those settings here promised searches that never ran.
  const attached = kb.mode === 'attached';
  const mode = attached ? 'dense' : draft.retriever_mode;

  return (
    <div className="flex flex-col gap-4 p-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`ret-mode-${kb.id}`}>Search mode</Label>
          {attached ? (
            <p id={`ret-mode-${kb.id}`} className="py-2 text-sm text-ink">
              {RETRIEVER_MODE_LABEL.dense}
              <span className="block text-xs text-ink-3">
                An attached collection is searched by meaning only.
              </span>
            </p>
          ) : (
          <Select
            value={draft.retriever_mode}
            onValueChange={(value) => onChange({ retriever_mode: value as RetrieverMode })}
          >
            <SelectTrigger id={`ret-mode-${kb.id}`} aria-label="Search mode">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {RETRIEVER_MODES.map((value) => (
                <SelectItem key={value} value={value}>
                  {RETRIEVER_MODE_LABEL[value]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`ret-k-${kb.id}`}>Results per search</Label>
          <Input
            id={`ret-k-${kb.id}`}
            type="number"
            min={1}
            max={50}
            value={draft.retriever_top_k}
            onChange={(event) => onChange({ retriever_top_k: event.target.value })}
          />
          {!kValid && <p className="text-xs text-danger-ink">Between 1 and 50.</p>}
        </div>
      </div>

      {mode === 'hybrid' && (
        <div className="flex flex-col gap-1">
          <Label htmlFor={`ret-alpha-${kb.id}`}>Keywords ↔ Meaning</Label>
          <Slider
            id={`ret-alpha-${kb.id}`}
            aria-label="Keywords to Meaning"
            min={0}
            max={1}
            step={0.05}
            value={[draft.retriever_hybrid_alpha ?? 0.5]}
            onValueChange={([next]) => onChange({ retriever_hybrid_alpha: next })}
          />
          <div className="flex justify-between text-xs text-ink-3">
            <span>Keywords</span>
            <span>
              {draft.retriever_hybrid_alpha === null
                ? 'Balanced (default)'
                : `${Math.round(draft.retriever_hybrid_alpha * 100)}% meaning`}
            </span>
            <span>Meaning</span>
          </div>
        </div>
      )}

      {!attached && (
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`ret-neighbors-${kb.id}`}>Include surrounding text</Label>
        <Select
          value={String(draft.retriever_neighbor_radius)}
          onValueChange={(value) => onChange({ retriever_neighbor_radius: Number(value) })}
        >
          <SelectTrigger id={`ret-neighbors-${kb.id}`} aria-label="Include surrounding text">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {NEIGHBOR_RADII.map((value) => (
              <SelectItem key={value} value={String(value)}>
                {NEIGHBOR_RADIUS_LABEL[value]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-ink-3">
          Sends the pieces next to each match along with it, so an answer split across a boundary
          still reads whole.
        </p>
      </div>
      )}

      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`ret-rerank-${kb.id}`}>Re-ranking</Label>
        <RerankProfileSelect
          id={`ret-rerank-${kb.id}`}
          value={draft.rerank_profile}
          onChange={(value) => onChange({ rerank_profile: value })}
        />
        <p className="text-xs text-ink-3">
          A second pass that reads each result against the question and reorders them. More
          accurate, and one extra model call per search.
        </p>
      </div>
      {draft.rerank_profile !== '' && (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`ret-rerank-n-${kb.id}`}>Results to keep after re-ranking</Label>
          <Input
            id={`ret-rerank-n-${kb.id}`}
            type="number"
            min={1}
            max={50}
            placeholder="same as results per search"
            value={draft.rerank_top_n}
            onChange={(event) => onChange({ rerank_top_n: event.target.value })}
          />
          {problemFor(draft, 'rerank_top_n') && (
            <p className="text-xs text-danger-ink">{problemFor(draft, 'rerank_top_n')}</p>
          )}
        </div>
      )}

      {!attached && (
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`ret-metric-${kb.id}`}>How closeness is measured</Label>
        <Select
          value={draft.distance_metric}
          onValueChange={(value) => onChange({ distance_metric: value })}
        >
          <SelectTrigger id={`ret-metric-${kb.id}`} aria-label="How closeness is measured">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {DISTANCE_METRICS.map((value) => (
              <SelectItem key={value} value={value}>
                {distanceMetricLabel(value)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {metricChanged && kb.chunk_count > 0 && (
          <p className="text-xs text-ink-3">
            The store fixes this when it builds the index, so saving rebuilds it with the new
            metric. Search keeps using the current index until then.
          </p>
        )}
      </div>
      )}

      <div className="flex flex-col gap-1.5">
        <Label>Only search documents where…</Label>
        <FilterBuilder
          value={draft.retriever_filters}
          onChange={(retriever_filters) => onChange({ retriever_filters })}
          kbId={kb.id}
          idPrefix={`kb-${kb.id}`}
        />
        <FilterableFields kbId={kb.id} />
      </div>
    </div>
  );
}

/** 3.4: the header's word on the store. Not answering links to where the
 *  connection can be checked and fixed. */
function StoreHealthChip({ health }: { health: StoreHealthCheck }) {
  const down = health.ok === false || health.breaker === 'open';
  const shaky = !down && health.breaker === 'degraded';
  // `ok: null` is a store that does not report its health: say so rather
  // than claim it is answering.
  if (!down && !shaky && health.ok === null)
    return <StatusDot tone="neutral" label="Store health not reported" />;
  if (!down && !shaky) return <StatusDot tone="good" label="Store answering" />;
  return (
    <Link to="/settings/vector-stores" className="hover:underline" title={health.detail || undefined}>
      <StatusDot
        tone={down ? 'danger' : 'warn'}
        label={down ? 'Store not answering' : 'Store had recent errors'}
      />
    </Link>
  );
}
