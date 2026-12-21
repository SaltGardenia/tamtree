/** The knowledge base's settings sections: embedding, splitting, sync,
 *  storage, preparation and retrieval. Moved out of `KnowledgeDetailPage`. */

import { useQuery } from '@tanstack/react-query';
import { Database, RefreshCw, Scissors, Search, Wand2, Workflow } from 'lucide-react';
import { FilterBuilder } from '../../components/knowledge/FilterBuilder';
import {
  EmbeddingProfileSelect,
  WORKSPACE_DEFAULT,
} from '../../components/knowledge/EmbeddingProfileSelect';
import { PipelineSettings } from '../../components/knowledge/PipelineSettings';
import { RerankProfileSelect } from '../../components/knowledge/RerankProfileSelect';
import {
  Disclosure,
  Input,
  Label,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Slider,
} from '../../components/ui';
import { listExtensions } from '../../lib/api/extensions';
import { listVectorStoreConnections, storeLabel } from '../../lib/api/vector-stores';
import { StoragePicker } from '../../components/knowledge/StoragePicker';
import {
  CHUNK_STRATEGIES,
  CHUNK_STRATEGY_HINT,
  CHUNK_STRATEGY_LABEL,
  type ChunkStrategy,
  DISTANCE_METRICS,
  distanceMetricLabel,
  type KnowledgeBase,
  lastSyncedLabel,
  listMetadataKeys,
  NEIGHBOR_RADII,
  NEIGHBOR_RADIUS_LABEL,
  type PrepConfig,
  RETRIEVER_MODE_LABEL,
  RETRIEVER_MODES,
  type RetrieverMode,
  STRATEGIES_WITH_SIZE,
  SYNC_FREQUENCIES,
  SYNC_FREQUENCY_LABEL,
  type SyncFrequency,
} from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import { type SettingsDraft } from './knowledge-draft';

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
 * Which model this knowledge base embeds with, and what it is currently
 * indexed with.
 *
 * Two facts on one card because they are the same question asked at two times.
 * The picker is the setting; the "Currently indexed with" line is what the
 * vectors on disk were actually produced by, and the gap between them is
 * exactly what the drift guard refuses at the next ingest. Saying both here
 * turns that refusal from a surprise into something the page already told you.
 */
export function EmbeddingSettings({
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
export function SplitSettings({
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
export function SyncSettings({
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
export function StorageName({ kb }: { kb: KnowledgeBase }) {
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
export function PrepSettings({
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
export function RetrievalSettings({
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

/** The page's settings, one section each, editing the one draft: pipeline,
 *  retrieval, splitting, storage and embedding, sync, and preparation under
 *  Advanced. Moved out of `KnowledgeDetailPage`. */
export function KnowledgeSettingsSections({
  kb,
  draft,
  edit,
}: {
  kb: KnowledgeBase;
  draft: SettingsDraft;
  edit: (patch: Partial<SettingsDraft>) => void;
}) {
  return (
    <>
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
    </>
  );
}
