/**
 * /knowledge/:id — a single knowledge base. Manage its documents
 * (add a link or pasted text, watch ingestion, re-ingest/remove), tune the
 * default retrieval settings, and re-index after an embedding change. Promoted
 * out of the /knowledge master-detail split so a KB is deep-linkable and its
 * own editing surface can grow.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { BookOpen, Database, FileText, MoreHorizontal, Plus, RefreshCw, Upload, Scissors, Search, Trash2, Wand2, Workflow } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link, Navigate, useNavigate, useParams } from 'react-router';

import { SearchPlayground } from '../../components/knowledge/SearchPlayground';
import { FilterBuilder, type FilterMap } from '../../components/knowledge/FilterBuilder';
import {
  EmbeddingProfileSelect,
  WORKSPACE_DEFAULT,
} from '../../components/knowledge/EmbeddingProfileSelect';
import { RerankProfileSelect } from '../../components/knowledge/RerankProfileSelect';
import { Button, ConfirmDialog, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, Disclosure, EmptyState, IdentityTile, Input, Label, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, MetaBar, noticeBox, noticeInk, PageHeader, Section, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Skeleton, Slider, StickyActionBar, Table, TagInput, Td, Th, Timestamp, Tooltip, Tr, useToast } from '../../components/ui';
import { usePageHeader, useLeaveGuard } from '../../layouts/AppShell';
import { KnowledgeIndexedWith } from './KnowledgeRail';
import { ExtensionConfigForm, type ExtensionConfigValue } from '../../components/knowledge/ExtensionConfigForm';
import { TemplateOriginChip } from '../../components/TemplateOriginChip';
import { listExtensions } from '../../lib/api/extensions';
import { listVectorStoreConnections, storeLabel } from '../../lib/api/vector-stores';
import { PipelineSettings } from '../../components/knowledge/PipelineSettings';
import { StoragePicker, type StorageChoice } from '../../components/knowledge/StoragePicker';
import {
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
  documentsRefetchInterval,
  ingestActivityLabel,
  ingestStageLabel,
  lastSyncedLabel,
  listMetadataKeys,
  previewDocument,
  reindexKnowledgeBase,
  reingestDocument,
  syncKnowledgeBase,
  structuredFormat,
  updateDocument,
  updateKnowledgeBase,
  CHUNK_STRATEGIES,
  CHUNK_STRATEGY_HINT,
  CHUNK_STRATEGY_LABEL,
  DISTANCE_METRICS,
  DOCUMENT_UPLOAD_ACCEPT,
  DOCUMENT_UPLOAD_ACCEPT_HINT,
  MAX_DOCUMENT_UPLOAD_BYTES,
  NEIGHBOR_RADII,
  NEIGHBOR_RADIUS_LABEL,
  RETRIEVER_MODES,
  RETRIEVER_MODE_LABEL,
  DEFAULT_CRAWL_PAGES,
  MAX_CRAWL_PAGES,
  STRATEGIES_WITH_SIZE,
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
} from '../../lib/api/knowledge';
import { formatDuration } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';
import { Dropzone, type StagedFile } from '../../components/upload/Dropzone';

const EMPTY_DOC = {
  url: '',
  text: '',
  filename: '',
  // Crawl and its DOM scoping. Kept as form strings rather than parsed
  // values so a half-typed selector or page count round-trips unchanged — the
  // same reason the FilterBuilder owns its rows.
  crawl: false,
  contentSelector: '',
  excludeSelectors: '',
  maxPages: String(DEFAULT_CRAWL_PAGES),
  useSitemap: true,
  // A folder on the server. Only reachable where the deployment
  // configured volume roots — see `serverFolderEnabled` below.
  path: '',
  glob: '',
  // The extension source chosen, by kind. Empty means none — the built-in
  // link/paste/folder inputs then behave exactly as they did.
  sourceKind: '',
};

/** The kinds this page builds a form for itself. Everything else in the
 *  inventory is an extension source and renders from its own manifest. */
const BUILTIN_SOURCE_KINDS = ['upload', 'url', 'crawl', 'local_volume'];

/**
 * Crawled pages under the crawl that found them, everything else in the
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

/** Comma-separated selectors as the API's list, blanks dropped. */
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
  if (status === 'needs_reupload') return 'text-warn-ink';
  return 'text-ink-3';
}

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
  const kbs = useQuery({ queryKey: ['knowledge-bases'], queryFn: listKnowledgeBases });
  const kb = kbs.data?.items.find((entry) => entry.id === id) ?? null;
  usePageHeader({ title: kb?.name || 'Knowledge Base', icon: BookOpen, back: '/knowledge' });

  if (kbs.isLoading) {
    // Shaped like the real layout, so the page's proportions do not jump when
    // content swaps in.
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <Skeleton className="h-9 w-64" />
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

  // A draft has no page of its own yet — it is finished in its wizard,
  // which flags it as a draft and picks up where it was left.
  if (kb.status === 'draft') {
    return <Navigate to={`/knowledge/new?draft=${kb.id}`} replace />;
  }

  return <KnowledgeBaseDetail kb={kb} />;
}

function KnowledgeBaseDetail({ kb }: { kb: KnowledgeBase }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const documents = useQuery({
    queryKey: ['kb-documents', kb.id],
    queryFn: () => listDocuments(kb.id),
    // Poll only while something is actually running, and stop the
    // moment it settles. An always-on interval would keep a settled KB talking
    // to the server forever for a list that cannot change on its own.
    refetchInterval: (query) => documentsRefetchInterval(query.state.data?.items),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['kb-documents', kb.id] });
    void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
  };

  const [adding, setAdding] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [confirmingDoc, setConfirmingDoc] = useState<KbDocument | null>(null);
  const { toast } = useToast();

  // One draft for every setting on the page, replacing six independent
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
  const retag = useMutation({
    mutationFn: ({ docId, tags }: { docId: string; tags: string[] }) =>
      updateDocument(kb.id, docId, { tags }),
    onSuccess: invalidate,
  });
  const removeDoc = useMutation({
    mutationFn: (docId: string) => deleteDocument(kb.id, docId),
    onSuccess: invalidate,
  });
  // An uploaded document whose original was deleted after indexing
  // cannot be re-read after a model or pipeline change. Re-uploading adds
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
  const reindex = useMutation({
    mutationFn: () => reindexKnowledgeBase(kb.id),
    onSuccess: invalidate,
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
  // Only ask when something in this base actually came from a pipeline.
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

  const draftDirty = dirtySections(kb, draft);
  const dirty = draftDirty.length > 0;
  const valid = draftIsValid(draft);

  const save = useMutation({
    mutationFn: () => updateKnowledgeBase(kb.id, patchFromDraft(kb, draft)),
    onSuccess: () => {
      invalidate();
      toast('Saved.', 'success');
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
                  `${docs.length} ${docs.length === 1 ? 'document' : 'documents'} · ${kb.chunk_count} indexed`,
                  <span key="storage">
                    Storage: <StorageName kb={kb} />
                  </span>,
                  lastSyncedLabel(kb.last_synced_at),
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
          lede={kb.description || undefined}
          actions={
            <>
              {/* Ordered by how often they are wanted and how much they
                  cost. Sync is the everyday one and is nearly free when nothing
                  changed; re-index rebuilds every vector, so it sits in the
                  overflow beside the destructive one. */}
              <Button
                variant="ghost"
                disabled={syncNow.isPending || docs.length === 0}
                onClick={() => syncNow.mutate()}
                icon={<RefreshCw className="h-4 w-4" aria-hidden />}
              >
                {syncNow.isPending ? 'Checking…' : 'Sync now'}
              </Button>
              <Button
                variant="ghost"
                onClick={() => setAdding((open) => !open)}
                icon={<Plus className="h-4 w-4" aria-hidden />}
              >
                Add documents
              </Button>
              <Menu>
                <Tooltip content={`More actions for ${kb.name}`}>
                  <MenuTrigger aria-label={`More actions for ${kb.name}`}>
                    <MoreHorizontal size={15} aria-hidden />
                  </MenuTrigger>
                </Tooltip>
                <MenuContent>
                  <MenuItem
                    icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                    disabled={reindex.isPending || docs.length === 0}
                    onSelect={() => reindex.mutate()}
                  >
                    Re-index everything
                  </MenuItem>
                  <MenuSeparator />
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
              <Button disabled={!dirty || save.isPending || !valid} onClick={() => save.mutate()}>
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

        {kb.backing === null && (
          // A knowledge base from a template never decides where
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
            <a href="#kb-storage" className="mt-2 inline-block text-sm text-brand-ink hover:underline">
              Choose storage
            </a>
          </div>
        )}

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {/* Content first: the documents are what this page is about, and
                they used to sit below the playground in a half-width column. */}
            <Section
              density="page"
              icon={FileText}
              title="Documents"
              description="What this knowledge base can answer from. Each one is split into pieces and indexed."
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
                <div className="overflow-x-auto">
                  <Table>
                    <thead>
                      <Tr>
                        <Th>Document</Th>
                        <Th>Tags</Th>
                        <Th fit>Status</Th>
                        <Th fit>Chunks</Th>
                        <Th fit />
                      </Tr>
                    </thead>
                    <tbody>
                      {orderDocuments(docs).map(({ doc, isChild }) => (
                        <Tr key={doc.id}>
                          <Td
                            className={cn('max-w-[16rem] text-ink', isChild && 'pl-9')}
                            title={doc.uri}
                          >
                            <span className="block truncate">
                              {/* A crawled page sits under the crawl that found
                                  it. Indented rather than in a collapsible
                                  group: 25 rows is a list worth reading, and a
                                  group that has to be opened hides exactly the
                                  per-page status the crawl exists to give. */}
                              {isChild && <span className="text-ink-3">↳ </span>}
                              {documentLabel(doc)}
                            </span>
                            {/* The uri stays visible under a real title: the
                                title says what the document is, the uri says
                                which file it came from. */}
                            {doc.title && doc.uri && doc.title !== doc.uri && (
                              <span className="block truncate text-xs text-ink-3">
                                {doc.uri}
                              </span>
                            )}
                            <DocumentProvenance
                              doc={doc}
                              run={doc.run_id ? runById.get(doc.run_id) : undefined}
                            />
                          </Td>
                          <Td className="max-w-[12rem]">
                            <TagsCell
                              tags={doc.tags}
                              disabled={retag.isPending}
                              onChange={(tags) => retag.mutate({ docId: doc.id, tags })}
                            />
                          </Td>
                          <Td fit className={cn('font-medium', statusClass(doc.status))}>
                            <DocumentStatusCell doc={doc} />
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
                                {/* An upload with its file still in Assets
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
                </div>
              )}
            </Section>

            <Section
              density="page"
              icon={Workflow}
              title="Pipeline"
              description="What happens to each document on its way in, and to each question before it is searched. Ingest changes apply the next time a document is read — use Re-index for everything already here."
            >
              <div className="p-5">
                <PipelineSettings
                  kb={kb}
                  value={{
                    pipeline: draft.pipeline,
                    query: draft.query_pipeline,
                    restricted: draft.restricted,
                  }}
                  onChange={(next) =>
                    edit({
                      pipeline: next.pipeline,
                      query_pipeline: next.query,
                      restricted: Boolean(next.restricted),
                    })
                  }
                />
              </div>
            </Section>

            <Section
              density="page"
              icon={Search}
              title="Retrieval"
              description="How agents search this knowledge base by default. Takes effect on the next search — they can still override it per call."
            >
              <RetrievalSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            <Section
              density="page"
              icon={Scissors}
              title="Splitting"
              description="How documents are cut into pieces before indexing. Applies the next time each document is re-read — use Re-index to apply it to everything already here."
            >
              <SplitSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            <Section
              density="page"
              icon={Database}
              title="Storage & embedding"
              description="What turns text into vectors, and where those vectors live. Both are identity: changing either means the existing vectors no longer match, so re-index after saving."
            >
              <EmbeddingSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            <Section
              density="page"
              icon={RefreshCw}
              title="Sync"
              description="Documents that came from a web page or another system can be fetched again on a schedule. Uploaded files are left alone — there is nowhere to re-read them from."
            >
              <SyncSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            {/* Advanced last and collapsed: preparation rewrites content before
                it is indexed, which most bases never need, and it must not
                compete for attention with the settings that do. */}
            <Disclosure
              icon={Wand2}
              title="Advanced settings"
              description="You usually don’t need to touch these."
            >
              <Section
                density="compact"
                icon={Wand2}
                title="Prepare content"
                description="Applied when a document is read, before it is split. Takes effect the next time each document is re-read."
              >
                <PrepSettings kb={kb} draft={draft} onChange={edit} />
              </Section>
            </Disclosure>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <SearchPlayground kb={kb} />

            {/* Lives in `KnowledgeRail` beside the empty state `/knowledge/new`
                renders in its place, so the two cannot drift. */}
            <KnowledgeIndexedWith kb={kb} />

            {fedByWorkflow && <IndexingRunsPanel runs={runs} loading={indexingRuns.isLoading} />}
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          save.isError ? (
            <span className="text-danger-ink">Couldn’t save these settings.</span>
          ) : (
            <span>Unsaved changes in {draftDirty.join(', ')}.</span>
          )
        }
        actions={
          <Button
            variant="ghost"
            disabled={save.isPending}
            onClick={() => setDraft(draftFromKb(kb))}
          >
            Discard
          </Button>
        }
      />

      <ConfirmDialog
        isOpen={confirming}
        title={`Delete “${kb.name}”?`}
        description="Its documents and everything indexed from them are removed. Agents attached to it lose access immediately."
        confirmLabel="Delete"
        danger
        isConfirming={removeKb.isPending}
        onClose={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          removeKb.mutate();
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
 * "Fed by workflow" — which pipelines write into this base, and what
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
              <Th fit className="py-1.5">Chunks</Th>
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

/** Where a workflow-written document came from, under its title.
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
 * Add a document — a link or pasted text, plus the field picker for the
 * ones that are records rather than prose.
 *
 * The picker is offered rather than imposed: a CSV *can* be indexed as prose
 * (that is what happened before, and still happens if the user just
 * presses Add), but doing so buries every row in a wall of commas and gives the
 * filter machinery nothing to filter on. Naming which fields are searched and
 * which are kept as filters is the whole difference.
 */
function AddDocumentForm({ kbId, onAdded }: { kbId: string; onAdded: () => void }) {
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

  // The source registers only where an operator allowed a folder,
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
  // Every source that is neither built in nor a folder — a
  // declarative API source, or a plugin's. Listed from the inventory and
  // configured from its own manifest, so installing one adds an option here
  // with no frontend change at all. That is the whole payoff of the two-tier
  // model, and it is why this is a filter rather than a list of names.
  const extensionSources = (sources.data?.items ?? []).filter(
    (item) => !BUILTIN_SOURCE_KINDS.includes(item.name),
  );
  const selectedSource = extensionSources.find((item) => item.name === form.sourceKind) ?? null;

  const payload = (): DocumentCreate => {
    if (selectedSource !== null) {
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
    if (serverFolderEnabled && path !== '') {
      const glob = form.glob.trim();
      return { source_kind: 'local_volume', path, ...(glob !== '' ? { glob } : {}) };
    }
    const url = form.url.trim();
    if (url !== '') {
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
    return {
      source_kind: 'upload',
      text: form.text,
      filename: form.filename.trim() || 'pasted.txt',
      // Left as text/plain: the server reads the *name* when the mime type is
      // this generic, so `products.csv` still routes as records without the
      // client having to keep its own mime table in step with the server's.
      mime_type: 'text/plain',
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
    form.crawl || form.path.trim() !== ''
      ? null
      : structuredFormat(form.url.trim() || form.filename.trim());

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
      if (pendingFiles.length > 0) {
        // Through Assets › knowledge, so Re-ingest can read them again.
        const docs = await Promise.all(pendingFiles.map((entry) => uploadToKnowledge(entry.file)));
        let failed = 0;
        for (const document of docs) {
          try {
            await createDocument(kbId, document);
          } catch {
            failed += 1;
          }
        }
        return { queued: docs.length - failed, failed };
      }
      const body = payload();
      await createDocument(
        kbId,
        embedKeys.length > 0
          ? { ...body, field_map: { embed: embedKeys, metadata: chosen('metadata') } }
          : body,
      );
      return { queued: 1, failed: 0 };
    },
    onSuccess: ({ queued, failed }) => {
      setForm(EMPTY_DOC);
      setPreview(null);
      setPicks({});
      setExtensionConfig({ config: {}, credentials: {} });
      setFiles([]);
      if (failed > 0) {
        toast(`Added ${queued} document${queued === 1 ? '' : 's'}, but ${failed} failed.`, 'error');
      }
      onAdded();
    },
  });

  const canAdd =
    pendingFiles.length > 0 ||
    selectedSource !== null ||
    form.url.trim() !== '' ||
    form.text.trim() !== '' ||
    (serverFolderEnabled && form.path.trim() !== '');
  // Once the picker is open, adding with nothing to search on would quietly
  // fall back to prose and look like the picker did nothing.
  const mappingIncomplete = preview !== null && embedKeys.length === 0;

  return (
    <form
      className="mt-5 grid gap-3 rounded border border-line-2 bg-nested p-4"
      onSubmit={(event) => {
        event.preventDefault();
        addDoc.mutate();
      }}
    >
      <div className="flex flex-col gap-1.5">
        <Label>Upload files</Label>
        <Dropzone
          staged={files}
          onAdd={(next) => setFiles((prev) => [...prev, ...next])}
          accept={DOCUMENT_UPLOAD_ACCEPT}
          maxBytes={MAX_DOCUMENT_UPLOAD_BYTES}
          hint={DOCUMENT_UPLOAD_ACCEPT_HINT}
          label="Choose documents"
        />
        <p className="text-xs text-ink-3">
          Files go to <Link to="/assets?folder=knowledge" className="underline">Assets › knowledge</Link>{' '}
          and are deleted 24 hours after upload. Until then, Re-ingest reads them from there; after
          that, re-upload the file.
        </p>
      </div>

      {extensionSources.length > 0 && (
        // The declarative tier's payoff, visible. The picker lists
        // whatever is installed and the form below is rendered from that
        // source's own manifest — there is no per-source React here, and adding
        // a source ships none.
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="doc-source-kind">Add from a service</Label>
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

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-url">Add from a link</Label>
        <Input
          id="doc-url"
          placeholder="https://example.com/handbook.md"
          value={form.url}
          onChange={(event) => edit({ url: event.target.value })}
        />
      </div>

      {form.url.trim() !== '' && (
        // Only once there is a link to apply them to. Shown inline rather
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

      {serverFolderEnabled && (
        // Shown only where the source registered. An operator who never
        // set TAMTREE_KB_VOLUME_ROOTS has no folder source, so there is nothing
        // here to explain or to disable.
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="doc-path">…or a folder on this server</Label>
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

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-text">…or paste text</Label>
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
          placeholder="pasted.txt"
          value={form.filename}
          onChange={(event) => edit({ filename: event.target.value })}
        />
        <p className="text-xs text-ink-3">
          Ending it <code>.csv</code> or <code>.json</code> lets you choose which fields to search
          on.
        </p>
      </div>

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
          Add document
        </Button>
      </div>
    </form>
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
 * What this knowledge base can be filtered on.
 *
 * Named here rather than left to be discovered by opening the field dropdown,
 * because the useful moment is *before* anyone tries: chunk metadata is
 * assembled from three unrelated places — a document's structure, its row, and
 * a field map — so "what can I filter on" has no answer a user could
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
 * Tags cell, on the tag-input primitive.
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
 * Which model this knowledge base embeds with, and what it is currently
 * indexed with.
 *
 * Two facts on one card because they are the same question asked at two times.
 * The picker is the setting; the "Currently indexed with" line is what the
 * vectors on disk were actually produced by, and the gap between them is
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
            Saving clears what is indexed. Use Re-index afterwards, or documents added before the
            change will not be findable.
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
              The existing vectors stay in the old store. Re-index after saving to move them.
            </p>
          )}
      </div>
    </div>
  );
}

/**
 * Splitting settings — its own card rather than three more rows in
 * Retrieval settings, because the two answer different questions and, more to
 * the point, take effect at different times. Everything in Retrieval settings
 * applies to the very next search; nothing here applies until a document is
 * re-ingested, and a card that mixed them could not say so once for all of it.
 */
function SplitSettings({
  kb,
  draft,
  onChange,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  onChange: (patch: Partial<SettingsDraft>) => void;
}) {
  const sizes = STRATEGIES_WITH_SIZE.includes(draft.chunk_strategy);
  return (
    <div className="flex flex-col gap-4 p-5">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`split-strategy-${kb.id}`}>Split by</Label>
        <Select
          value={draft.chunk_strategy}
          onValueChange={(value) => onChange({ chunk_strategy: value as ChunkStrategy })}
        >
          <SelectTrigger id={`split-strategy-${kb.id}`} aria-label="Split by">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {CHUNK_STRATEGIES.map((value) => (
              <SelectItem key={value} value={value}>
                {CHUNK_STRATEGY_LABEL[value]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-ink-3">{CHUNK_STRATEGY_HINT[draft.chunk_strategy]}</p>
      </div>
      {sizes && (
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`split-target-${kb.id}`}>Words per piece</Label>
            <Input
              id={`split-target-${kb.id}`}
              type="number"
              min={64}
              max={4000}
              value={draft.chunk_target_tokens}
              onChange={(event) => onChange({ chunk_target_tokens: event.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`split-overlap-${kb.id}`}>Overlap (%)</Label>
            <Input
              id={`split-overlap-${kb.id}`}
              type="number"
              min={0}
              max={50}
              value={draft.chunk_overlap_pct}
              onChange={(event) => onChange({ chunk_overlap_pct: event.target.value })}
            />
            <p className="text-xs text-ink-3">
              Repeats a little text between neighbouring pieces so an idea split down the middle
              is still findable from either side.
            </p>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * The status, plus the full story behind it on demand.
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
function DocumentStatusCell({ doc }: { doc: KbDocument }) {
  const [open, setOpen] = useState(false);
  const failure = doc.status === 'error' ? doc.error : '';
  const detail = [failure, doc.warning].filter(Boolean).join('\n\n');
  // The stage refines the status rather than replacing it: it is best-effort by
  // contract, so a document with no stage recorded still reads as "Processing".
  const label = ingestStageLabel(doc) || documentStatusLabel(doc.status);

  if (!detail) return <>{label}</>;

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
          {/* Not an error — the document is ready and searchable, it just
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
 * Sync settings — its own card for the same reason splitting got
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
 * The store's name as *it* calls itself, read from the inventory.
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
 * "Prepare content": what happens to a document between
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

/**
 * Retrieval settings: how this KB searches by default — mode, how many
 * chunks to return, and an optional relevance floor. Agents can still override
 * per call; these are the defaults.
 *
 * The metadata filters are editable here. They were shown read-only
 *  until chunk metadata had something to hold, at which point a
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
  const scoreValid =
    draft.retriever_min_score.trim() === '' || Number(draft.retriever_min_score) >= 0;

  return (
    <div className="flex flex-col gap-4 p-5">
      <div className="grid gap-4 sm:grid-cols-3">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`ret-mode-${kb.id}`}>Search mode</Label>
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
        <div className="flex flex-col gap-1.5">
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
            {draft.retriever_mode === 'hybrid'
              ? 'Blends ranks — scores are tiny (~0–0.03). Leave blank unless you know the scale.'
              : 'Drops results scoring below this. Leave blank for no floor.'}
          </p>
          {!scoreValid && <p className="text-xs text-danger-ink">Zero or more.</p>}
        </div>
      </div>

      {draft.retriever_mode === 'hybrid' && (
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
        </div>
      )}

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
            Some storage fixes this when the knowledge base is created. If saving is refused,
            re-index to change it.
          </p>
        )}
      </div>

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
