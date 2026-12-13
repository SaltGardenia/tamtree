/**
 * knowledge-plugins F2: a knowledge base's pipeline, stage by stage.
 *
 * Parse → Prepare → Chunk → Enrich → Embed → Store, and before a search, the
 * question rewrites. Each plugin-filled stage is a picker over what this
 * instance has installed (ADR D2), with the plugin's own settings and what it
 * costs. The stages the page already edits elsewhere — Prepare content,
 * Splitting, Storage & embedding — are named here and edited where they were,
 * so one setting never has two controls.
 *
 * A provider-backed knowledge base owns its own pipeline: the page says
 * "Managed by …" and what the provider does, and offers only what still runs
 * on Tamtree's side (question rewrites, fusion weight).
 */

import { useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, X } from 'lucide-react';
import type { ReactNode } from 'react';

import { listExtensions, type Extension, type ExtensionFamily } from '../../lib/extensions';
import { listModelProfiles } from '../../lib/models';
import type {
  KnowledgeBase,
  KnowledgePipeline,
  KnowledgePipelineStage,
  KnowledgeQueryPipeline,
} from '../../lib/knowledge';
import { cn } from '../../lib/utils';
import { ProfileSelect } from '../models/ProfileSelect';
import { ExtensionConfigForm } from './ExtensionConfigForm';
import {
  Checkbox,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Timestamp,
} from '../ui';

export interface PipelineDraft {
  pipeline: KnowledgePipeline;
  query: KnowledgeQueryPipeline;
  /** G2: answer only for people allowed to see each passage. */
  restricted?: boolean;
}

/** The Select value meaning "no plugin: the built-in behaviour". */
const BUILT_IN = '__built_in__';

const COST_HINT: Record<string, string> = {
  llm_per_chunk: 'One model call per piece',
  llm_per_query: 'One model call per search',
  paid_api: 'Paid service',
};

function useFamily(family: ExtensionFamily) {
  return useQuery({
    queryKey: ['extensions', family],
    queryFn: () => listExtensions(family),
  });
}

function label(extension: Extension | undefined, name: string): string {
  return extension?.manifest.display_name || name;
}

function CostHint({ extension }: { extension: Extension | undefined }) {
  const hint = extension?.manifest.cost_hint;
  if (!hint || !COST_HINT[hint]) return null;
  return (
    <span className="rounded-full border border-line-2 px-2 py-0.5 text-xs text-ink-3">
      {COST_HINT[hint]}
    </span>
  );
}

/** A stage's own settings, from its manifest — nothing when it declares none. */
function StageParams({
  extension,
  stage,
  onChange,
}: {
  extension: Extension | undefined;
  stage: KnowledgePipelineStage;
  onChange: (params: Record<string, unknown>) => void;
}) {
  if (!extension || extension.manifest.params.length === 0) return null;
  return (
    <div className="mt-2 rounded border border-line bg-nested p-3">
      <ExtensionConfigForm
        extension={extension}
        value={{ config: stage.params ?? {}, credentials: {} }}
        onChange={(next) => onChange(next.config)}
      />
    </div>
  );
}

/** One plugin-or-built-in stage: a picker, and the chosen plugin's settings. */
function StagePicker({
  id,
  title,
  builtInLabel,
  extensions,
  stage,
  onChange,
}: {
  id: string;
  title: string;
  builtInLabel: string;
  extensions: Extension[];
  stage: KnowledgePipelineStage | null;
  onChange: (stage: KnowledgePipelineStage | null) => void;
}) {
  const chosen = stage ? extensions.find((e) => e.name === stage.name) : undefined;
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{title}</Label>
      <div className="flex flex-wrap items-center gap-2">
        <Select
          value={stage?.name ?? BUILT_IN}
          onValueChange={(name) => onChange(name === BUILT_IN ? null : { name, params: {} })}
        >
          <SelectTrigger id={id} aria-label={title} className="max-w-sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={BUILT_IN}>{builtInLabel}</SelectItem>
            {extensions.map((extension) => (
              <SelectItem key={extension.name} value={extension.name}>
                {label(extension, extension.name)}
              </SelectItem>
            ))}
            {/* A stored stage this instance no longer has: shown, not
                silently replaced — the save would otherwise drop it. */}
            {stage && !chosen && (
              <SelectItem value={stage.name}>{stage.name} (not installed)</SelectItem>
            )}
          </SelectContent>
        </Select>
        <CostHint extension={chosen} />
      </div>
      {chosen?.manifest.description && (
        <p className="text-xs text-ink-3">{chosen.manifest.description}</p>
      )}
      {stage && (
        <StageParams
          extension={chosen}
          stage={stage}
          onChange={(params) => onChange({ ...stage, params })}
        />
      )}
    </div>
  );
}

/** The ordered enrichers: each runs on the pieces the one before produced. */
function EnricherList({
  id,
  extensions,
  stages,
  onChange,
}: {
  id: string;
  extensions: Extension[];
  stages: KnowledgePipelineStage[];
  onChange: (stages: KnowledgePipelineStage[]) => void;
}) {
  const move = (from: number, to: number) => {
    const next = stages.slice();
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    onChange(next);
  };
  const available = extensions.filter((e) => !stages.some((s) => s.name === e.name));
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>Enrich</Label>
      {stages.length === 0 && (
        <p className="text-xs text-ink-3">
          Nothing is added to the pieces. An enricher can give each one context about its
          document, or add summaries and questions that help it be found.
        </p>
      )}
      <ol className="flex flex-col gap-2" data-testid="enricher-list">
        {stages.map((stage, index) => {
          const extension = extensions.find((e) => e.name === stage.name);
          return (
            <li key={stage.name} className="rounded border border-line-2 bg-surface p-2.5">
              <div className="flex items-center gap-2">
                <span className="text-xs text-ink-3 tabular-nums">{index + 1}.</span>
                <span className="text-sm text-ink">
                  {label(extension, stage.name)}
                  {!extension && ' (not installed)'}
                </span>
                <CostHint extension={extension} />
                <span className="ml-auto flex gap-1">
                  <button
                    type="button"
                    aria-label={`Move ${stage.name} up`}
                    disabled={index === 0}
                    onClick={() => move(index, index - 1)}
                    className="rounded-btn p-1 text-ink-3 hover:bg-hover disabled:opacity-40"
                  >
                    <ArrowUp size={14} aria-hidden />
                  </button>
                  <button
                    type="button"
                    aria-label={`Move ${stage.name} down`}
                    disabled={index === stages.length - 1}
                    onClick={() => move(index, index + 1)}
                    className="rounded-btn p-1 text-ink-3 hover:bg-hover disabled:opacity-40"
                  >
                    <ArrowDown size={14} aria-hidden />
                  </button>
                  <button
                    type="button"
                    aria-label={`Remove ${stage.name}`}
                    onClick={() => onChange(stages.filter((_, i) => i !== index))}
                    className="rounded-btn p-1 text-ink-3 hover:bg-hover"
                  >
                    <X size={14} aria-hidden />
                  </button>
                </span>
              </div>
              <StageParams
                extension={extension}
                stage={stage}
                onChange={(params) =>
                  onChange(stages.map((s, i) => (i === index ? { ...s, params } : s)))
                }
              />
            </li>
          );
        })}
      </ol>
      {available.length > 0 && (
        <Select
          value=""
          onValueChange={(name) => onChange([...stages, { name, params: {} }])}
        >
          <SelectTrigger id={id} aria-label="Add an enricher" className="max-w-sm">
            <SelectValue placeholder="Add an enricher" />
          </SelectTrigger>
          <SelectContent>
            {available.map((extension) => (
              <SelectItem key={extension.name} value={extension.name}>
                {label(extension, extension.name)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </div>
  );
}

/** "Before searching": the question rewrites, in order, and fusion weight. */
function QueryStages({
  idPrefix,
  transforms,
  query,
  onChange,
}: {
  idPrefix: string;
  transforms: Extension[];
  query: KnowledgeQueryPipeline;
  onChange: (query: KnowledgeQueryPipeline) => void;
}) {
  const on = new Set(query.transforms.map((t) => t.name));
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  // `condense` rewrites the question the others then vary, so it runs first
  // whatever order it was ticked in.
  const ordered = (names: string[]) =>
    [...names].sort((a, b) => Number(b === 'condense') - Number(a === 'condense'));
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm font-medium text-ink">Before searching</p>
      {transforms.length === 0 ? (
        <p className="text-xs text-ink-3">No question rewrites are installed.</p>
      ) : (
        <div className="flex flex-col gap-1.5">
          {transforms.map((extension) => (
            <Checkbox
              key={extension.name}
              label={label(extension, extension.name)}
              description={
                [
                  extension.manifest.description,
                  extension.manifest.cost_hint && COST_HINT[extension.manifest.cost_hint],
                ]
                  .filter(Boolean)
                  .join(' · ') || undefined
              }
              checked={on.has(extension.name)}
              onChange={(event) => {
                const names = event.target.checked
                  ? [...on, extension.name]
                  : [...on].filter((n) => n !== extension.name);
                const kept = new Map(query.transforms.map((t) => [t.name, t]));
                onChange({
                  ...query,
                  transforms: ordered(names).map((n) => kept.get(n) ?? { name: n, params: {} }),
                });
              }}
            />
          ))}
        </div>
      )}
      {query.transforms.length > 0 && (
        // 4.6: the chat model the rewrites call, which was stored and used
        // but could not be chosen here.
        <div className="flex max-w-xs flex-col gap-1.5">
          <Label htmlFor={`${idPrefix}-rewrite-model`}>Model for question rewrites</Label>
          <ProfileSelect
            id={`${idPrefix}-rewrite-model`}
            value={query.profile}
            onChange={(profile) => onChange({ ...query, profile })}
            profiles={models.data?.items}
            modality="chat"
            empty={{ label: 'Workspace default', isWorkspaceDefault: true }}
          />
          <p className="text-xs text-ink-3">
            Each rewrite is a call to this model, billed as this knowledge base’s searches.
          </p>
        </div>
      )}
      <div className="flex max-w-xs flex-col gap-1.5">
        <Label htmlFor={`${idPrefix}-weight`}>Weight in combined searches</Label>
        <Input
          id={`${idPrefix}-weight`}
          type="number"
          min={0.1}
          max={10}
          step={0.1}
          value={String(query.weight)}
          onChange={(event) => {
            const weight = Number(event.target.value);
            if (weight > 0 && weight <= 10) onChange({ ...query, weight });
          }}
        />
        <p className="text-xs text-ink-3">
          When an agent searches several knowledge bases at once, matches from one with a higher
          weight rank higher. 1 is even.
        </p>
      </div>
    </div>
  );
}

/** What the store can and cannot do, so a missing setting is explained. */
function StoreFeatures({ store }: { store: Extension | undefined }) {
  if (!store) return null;
  const caps = store.capabilities ?? {};
  const features: [string, boolean][] = [
    ['keyword search', Boolean(caps.native_keyword)],
    ['surrounding text', Boolean(caps.neighbors)],
    ['sending the whole knowledge base', Boolean(caps.full_context)],
  ];
  const has = features.filter(([, ok]) => ok).map(([name]) => name);
  const lacks = features.filter(([, ok]) => !ok).map(([name]) => name);
  return (
    <p className="text-xs text-ink-3" data-testid="store-features">
      {has.length > 0 && <>Supports {has.join(', ')}. </>}
      {lacks.length > 0 && <>Not available with this store: {lacks.join(', ')}.</>}
    </p>
  );
}

export function PipelineSettings({
  kb,
  value,
  onChange,
  context = 'settings',
  splitting,
  parts = 'all',
}: {
  kb: KnowledgeBase;
  value: PipelineDraft;
  onChange: (next: PipelineDraft) => void;
  /** 4.8: where it is shown, so the copy points at sections that exist there:
   *  the wizard has no Prepare content section of its own. */
  context?: 'settings' | 'wizard';
  /** Journey review 5b: the built-in splitter's own controls, shown under
   *  "Split into passages" while it is the one in use. The wizard passes them;
   *  Settings has its own Splitting section. */
  splitting?: ReactNode;
  /** Journey review #4: Settings shows what happens to a question under
   *  "Search" and what happens to a document under "Preparation", so it asks
   *  for one half at a time. `all` is both, as the wizard and older callers
   *  had it. */
  parts?: 'all' | 'ingest' | 'query';
}) {
  const showIngest = parts !== 'query';
  const showQuery = parts !== 'ingest';
  const where = {
    prepare:
      context === 'wizard'
        ? 'Redaction and summaries — on the Settings tab once it is created.'
        : 'Redaction and summaries — under Prepare content, below.',
    chunk: splitting ? 'Built-in' : 'Built-in — set under Splitting',
    embed: context === 'wizard' ? 'chosen in step 3.' : 'set under Storage & embedding.',
  };
  const parsers = useFamily('document_parsers');
  const chunkers = useFamily('chunkers');
  const enrichers = useFamily('chunk_enrichers');
  const transforms = useFamily('query_transforms');
  const stores = useFamily('vector_stores');
  const providers = useFamily('knowledge_providers');
  const idPrefix = `kb-${kb.id}-pipeline`;
  const pipeline = value.pipeline;
  const setPipeline = (patch: Partial<KnowledgePipeline>) =>
    onChange({ ...value, pipeline: { ...pipeline, ...patch } });
  const queryStages = (
    <QueryStages
      idPrefix={idPrefix}
      transforms={transforms.data?.items ?? []}
      query={value.query}
      onChange={(query) => onChange({ ...value, query })}
    />
  );

  // 5.8: restriction needs a source that knows who may see each passage — a
  // provider declaring `acl`. Until a store-side source records that, the
  // toggle is offered only there, or where it is already on (to turn off).
  const aclProvider =
    kb.backing === 'provider' &&
    Boolean(
      (providers.data?.items ?? []).find((p) => p.name === kb.provider)?.capabilities?.acl,
    );
  const restrictedToggle = value.restricted !== undefined && (value.restricted || aclProvider) && (
    <Checkbox
      label="Only answer for people allowed to see each passage"
      description="Agents search this knowledge base on behalf of the person they are talking to, and see only passages that person may see. Without someone to search for, it answers nothing."
      checked={value.restricted}
      onChange={(event) => onChange({ ...value, restricted: event.target.checked })}
    />
  );

  // ADR D3: an attached collection is filled elsewhere, so there is no way in
  // to configure. What happens to a question before it is searched still
  // applies.
  if (kb.mode === 'attached') {
    if (!showQuery) return null;
    return (
      <div className="flex flex-col gap-4">
        {showIngest && (
        <div className="rounded border border-line-2 bg-nested p-3" data-testid="filled-elsewhere">
          <p className="text-sm font-medium text-ink">Filled elsewhere</p>
          <p className="mt-1 text-xs text-ink-3">
            Tamtree only searches this collection. Whatever fills it parses, splits and embeds its
            documents, so there is nothing to set for the way in.
          </p>
        </div>
        )}
        {queryStages}
        {restrictedToggle}
      </div>
    );
  }

  if (kb.backing === 'provider') {
    const provider = (providers.data?.items ?? []).find((p) => p.name === kb.provider);
    const caps = provider?.capabilities ?? {};
    const does = [
      caps.ingest && 'takes documents from Tamtree',
      caps.sync && 'syncs from its own sources',
      caps.rerank && 're-ranks its own results',
      caps.acl && 'filters by who is asking',
    ].filter(Boolean);
    return (
      <div className="flex flex-col gap-4">
        {showIngest && (
        <div className="rounded border border-line-2 bg-nested p-3" data-testid="managed-by">
          <p className="text-sm font-medium text-ink">
            Managed by {label(provider, kb.provider ?? 'a provider')}
          </p>
          <p className="mt-1 text-xs text-ink-3">
            The provider parses, splits and stores this knowledge itself
            {does.length > 0 ? `, and ${does.join(', ')}` : ''}.
            {kb.last_synced_at && (
              <>
                {' '}Last synced <Timestamp iso={kb.last_synced_at} format="datetime" />.
              </>
            )}
          </p>
        </div>
        )}
        {showQuery && queryStages}
        {showQuery && restrictedToggle}
      </div>
    );
  }

  if (!showIngest) {
    return (
      <div className="flex flex-col gap-4">
        {queryStages}
        {restrictedToggle}
      </div>
    );
  }

  const store = (stores.data?.items ?? []).find((s) => s.name === kb.vector_store);
  return (
    <div className="flex flex-col gap-4">
      <ol className="flex flex-col gap-4">
        <li>
          <StagePicker
            id={`${idPrefix}-parser`}
            title="Parse"
            builtInLabel="Automatic, by file type"
            extensions={parsers.data?.items ?? []}
            stage={pipeline.parser}
            onChange={(parser) => setPipeline({ parser })}
          />
        </li>
        <li className="text-sm">
          <p className="font-medium text-ink">Prepare</p>
          <p className="text-xs text-ink-3">{where.prepare}</p>
        </li>
        <li>
          <StagePicker
            id={`${idPrefix}-chunker`}
            title="Split into passages"
            builtInLabel={where.chunk}
            extensions={chunkers.data?.items ?? []}
            stage={pipeline.chunker}
            onChange={(chunker) => setPipeline({ chunker })}
          />
          {splitting && pipeline.chunker === null && (
            <div className="mt-3 rounded border border-line-2 p-3" data-testid="inline-splitting">
              {splitting}
            </div>
          )}
        </li>
        <li>
          <EnricherList
            id={`${idPrefix}-enrichers`}
            extensions={enrichers.data?.items ?? []}
            stages={pipeline.enrichers}
            onChange={(next) => setPipeline({ enrichers: next })}
          />
        </li>
        <li className="text-sm">
          <p className="font-medium text-ink">Embed</p>
          <p className="text-xs text-ink-3">
            With {kb.embed_profile || 'the workspace default model'} — {where.embed}
          </p>
        </li>
        <li className="flex flex-col gap-1 text-sm">
          <p className="font-medium text-ink">Store</p>
          <p className={cn('text-xs', store ? 'text-ink-3' : 'text-warn-ink')}>
            {store ? `In ${label(store, kb.vector_store)}.` : 'No store chosen yet.'}
          </p>
          <StoreFeatures store={store} />
        </li>
      </ol>

      <div className="flex max-w-sm flex-col gap-1.5">
        <Label htmlFor={`${idPrefix}-on-error`}>If a plugin stage fails</Label>
        <Select
          value={pipeline.on_error}
          onValueChange={(on_error) =>
            setPipeline({ on_error: on_error as KnowledgePipeline['on_error'] })
          }
        >
          <SelectTrigger id={`${idPrefix}-on-error`} aria-label="If a plugin stage fails">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="fallback">Use the built-in and note it on the document</SelectItem>
            <SelectItem value="fail">Fail the document</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {/* Journey review 5b: the wizard prepares documents; what happens to a
          question before it is searched is set later, under Settings, once
          there is something to search. A card's rewrites still apply. */}
      {context === 'settings' && showQuery && queryStages}
      {showQuery && restrictedToggle}
    </div>
  );
}
