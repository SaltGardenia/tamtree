/**
 * P1.3 "Test a question" — the KB playground (demo v2.1 `knowledge-detail.html`
 * right column).
 *
 * The point of the card is stated in its own subtitle: *see exactly what agents
 * would find*. Retrieval is otherwise invisible until an agent answers badly,
 * at which point there is no way to tell a bad KB from a bad prompt. So this
 * runs the same `KnowledgeRetrievalService` an agent's `knowledge.search` goes
 * through (P1.2), and echoes back the config it actually used — because the
 * surprising result is usually a KB default the user forgot rather than the
 * ranking itself.
 *
 * Two vocabulary rules this file exists to honour:
 *
 * - The alpha control is labelled **Keywords <-> Meaning**, never "alpha". Its
 *   value is a retrieval-theory term; its meaning is a plain-language question
 *   about how the user wants to search.
 * - The per-result percentage is a **match**, never a "confidence". RRF scores
 *   are reciprocal ranks: meaningful *relative to each other* within one result
 *   set and meaningless as an absolute. Calling 60% "confidence" would invite
 *   exactly the reading the number cannot support.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import {
  kbReadiness,
  listKnowledgeBases,
  searchKnowledgeBase,
  NEIGHBOR_RADII,
  NEIGHBOR_RADIUS_LABEL,
  RETRIEVER_MODES,
  RETRIEVER_MODE_LABEL,
  type KnowledgeBase,
  type MatchVerdict,
  type RetrieverMode,
  type SearchChunk,
  type KnowledgeSearchRequest,
} from '../../lib/knowledge';
import { ApiError } from '../../lib/api';
import { safeHref } from '../../lib/safe-href';
import { cn } from '../../lib/utils';
import { AnswerPreview } from './AnswerPreview';
import { CompareResults } from './CompareResults';
import { PassageText } from './PassageText';
import { UsedSummary } from './SearchUsed';
import { FilterBuilder, type FilterMap } from './FilterBuilder';
import {
  Badge,
  Button,
  Disclosure,
  Input,
  Label,
  Notice,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Slider,
} from '../ui';

/** 4.8: what the second search changes. */
type CompareChoice = 'off' | RetrieverMode | 'rerank_on' | 'rerank_off';
const COMPARE_CHOICES: CompareChoice[] = ['off', ...RETRIEVER_MODES, 'rerank_on', 'rerank_off'];
/** Past this many other bases, "Also search" gets a box to narrow them. */
const ALSO_SEARCH_FILTER_AT = 8;

const COMPARE_LABEL: Record<CompareChoice, string> = {
  off: 'Nothing',
  ...(Object.fromEntries(RETRIEVER_MODES.map((mode) => [mode, RETRIEVER_MODE_LABEL[mode]])) as Record<
    RetrieverMode,
    string
  >),
  rerank_on: 'Re-ranked',
  rerank_off: 'Not re-ranked',
};

/** "Meaning rank #2 · Keyword rank #7", with an absent rank spelled out rather
 *  than hidden — "not matched by keywords" is the most informative thing the
 *  explain view can say, and it is exactly what a missing value would swallow. */
function ExplainBars({ chunk }: { chunk: SearchChunk }) {
  const rows: [string, number | null, string][] = [
    ['Meaning', chunk.dense_rank, 'not matched by meaning'],
    ['Keyword', chunk.keyword_rank, 'not matched by keywords'],
  ];
  return (
    <div className="mt-2 grid gap-1.5">
      {rows.map(([label, rank, absent]) => (
        <div key={label} className="flex items-center gap-2 text-xs">
          <span className="w-16 shrink-0 text-ink-3">{label}</span>
          {rank === null ? (
            <span className="text-ink-3 italic">{absent}</span>
          ) : (
            <>
              <span
                className="h-1.5 rounded-full bg-brand"
                // Rank 1 is a full bar and later ranks shrink hyperbolically,
                // mirroring RRF's own 1/(k+rank) shape rather than implying a
                // linear score the ranks do not carry.
                style={{ width: `${Math.max(6, 100 / rank)}%` }}
                data-testid={`rank-bar-${label.toLowerCase()}`}
              />
              <span className="text-ink-3">#{rank}</span>
            </>
          )}
        </div>
      ))}
    </div>
  );
}

/**
 * Keys that describe the *plumbing* rather than the content (P4.3). Every chunk
 * of every document carries `source_kind` and `mime`, and `title` is already the
 * result's own heading — rendering them as chips costs three rows of noise per
 * result and tells the reader nothing they did not already know.
 */
const HIDDEN_META_KEYS = new Set(['source_kind', 'mime', 'title', 'filename']);
/** Keys rendered as a citation rather than as a `key: value` chip. */
const CITATION_META_KEYS = new Set(['headings_path', 'page', 'url']);

const META_TEXT_MAX = 80;

/** A metadata value as chip text. Nested objects (an attached collection's
 *  `metadata` payload, say) read as `key: value` pairs; `String()` on them
 *  printed `[object Object]`. */
function metaText(value: unknown): string {
  let text: string;
  if (Array.isArray(value)) text = value.map((entry) => metaText(entry)).join(' \u203a ');
  else if (value !== null && typeof value === 'object')
    text = Object.entries(value as Record<string, unknown>)
      .map(([key, entry]) =>
        entry !== null && typeof entry === 'object' ? `${key}: ${JSON.stringify(entry)}` : `${key}: ${String(entry)}`,
      )
      .join(', ');
  else text = String(value);
  return text.length > META_TEXT_MAX ? `${text.slice(0, META_TEXT_MAX - 1)}\u2026` : text;
}

function isEmptyMeta(value: unknown): boolean {
  if (value === null || value === '') return true;
  if (Array.isArray(value)) return value.length === 0;
  return typeof value === 'object' && Object.keys(value as object).length === 0;
}

/**
 * What a chunk is *about*, as chips (P4.3).
 *
 * The three keys that answer "where did this come from" get their own shapes: a
 * heading path reads as a breadcrumb, a page as a page number, a URL as a link
 * out. That is the difference between metadata as debugging output and metadata
 * as a citation — and a citation is the point of surfacing it, because deciding
 * whether a result is trustworthy usually means checking where it came from
 * rather than reading it more carefully.
 */
function ChunkMeta({ metadata }: { metadata: Record<string, unknown> }) {
  const entries = Object.entries(metadata ?? {}).filter(
    ([key, value]) =>
      !HIDDEN_META_KEYS.has(key) && !CITATION_META_KEYS.has(key) && !isEmptyMeta(value),
  );
  const section = metadata?.headings_path;
  const page = metadata?.page;
  const url = typeof metadata?.url === 'string' ? safeHref(metadata.url) : null;
  const chip = 'rounded-full bg-nested px-2 py-0.5 text-xs text-ink-3';

  if (entries.length === 0 && !section && page === undefined && !url) return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1">
      {Array.isArray(section) && section.length > 0 && (
        <span className={chip}>Section: {metaText(section)}</span>
      )}
      {page !== undefined && page !== null && <span className={chip}>p. {String(page)}</span>}
      {url && (
        <a
          href={url}
          target="_blank"
          rel="noreferrer noopener"
          className="rounded-full bg-nested px-2 py-0.5 text-xs text-brand-ink hover:underline"
        >
          Open source ↗
        </a>
      )}
      {entries.map(([key, value]) => (
        <span key={key} className={chip}>
          {key}: {metaText(value)}
        </span>
      ))}
    </div>
  );
}

/** F3: how many matches each knowledge base contributed to a combined search. */
function Contributions({
  matches,
  nameOf,
}: {
  matches: SearchChunk[];
  nameOf: (kbId: string) => string;
}) {
  const counts = new Map<string, number>();
  for (const chunk of matches) {
    if (chunk.kb_id) counts.set(chunk.kb_id, (counts.get(chunk.kb_id) ?? 0) + 1);
  }
  if (counts.size < 2) return null;
  return (
    <p className="mb-2 text-xs text-ink-3" data-testid="contributions">
      {[...counts].map(([kbId, count]) => `${nameOf(kbId)}: ${count}`).join(' · ')}
    </p>
  );
}

/**
 * 4.5: what the tuning sidebar changes for this test. Absent means "the
 * knowledge base's own setting", which is what an agent searches with, so an
 * untouched playground sends nothing and searches exactly as an agent would.
 * `threshold: null` is "no floor at all"; `filters` replaces the base's own.
 */
export interface PlaygroundTuning {
  mode?: RetrieverMode;
  k?: number;
  threshold?: number | null;
  alpha?: number;
  radius?: number;
  filters?: FilterMap;
  rerank?: boolean;
}

export function SearchPlayground({
  kb,
  canManage = false,
  onApply,
  onShowDocuments,
  onOpenDocument,
}: {
  kb: KnowledgeBase;
  /** Whether the viewer may change this knowledge base. Shedding its filters
   *  or floor, searching as someone, and Apply all take that right; the
   *  server checks it again. */
  canManage?: boolean;
  /** Copy the tuning into the base's unsaved Settings. */
  onApply?: (tuning: PlaygroundTuning) => void;
  /** Open the documents, from an empty result that is explained by them. */
  onShowDocuments?: () => void;
  /** 4.3: open a result's document, scrolled to that passage. */
  onOpenDocument?: (documentId: string, chunkId: string) => void;
}) {
  const [query, setQuery] = useState('');
  // 4.5: the inherited values are read from `kb` on every render, so they
  // re-seed by themselves when the stored base changes; only the override
  // layer is state.
  const [tuning, setTuning] = useState<PlaygroundTuning>({});
  // ADR D3: an attached collection is searched by meaning only and has no
  // passage order for surrounding text, whatever the stored settings say.
  const attached = kb.mode === 'attached';
  const inherited = {
    mode: (attached ? 'dense' : kb.retriever_mode) as RetrieverMode,
    k: kb.retriever_top_k,
    threshold: kb.retriever_min_score,
    // `null` on the base means unweighted, which the slider shows as the
    // midpoint without claiming anyone chose it.
    alpha: kb.retriever_hybrid_alpha ?? 0.5,
    radius: kb.retriever_neighbor_radius,
    filters: kb.retriever_filters ?? {},
    rerank: kb.rerank_profile !== '',
  };
  const mode = tuning.mode ?? inherited.mode;
  const topK = tuning.k ?? inherited.k;
  const threshold = tuning.threshold !== undefined ? tuning.threshold : inherited.threshold;
  const alpha = tuning.alpha ?? inherited.alpha;
  const radius = tuning.radius ?? inherited.radius;
  const filters = tuning.filters ?? inherited.filters;
  const rerank = tuning.rerank ?? inherited.rerank;
  const tuned = Object.keys(tuning).length > 0;
  const change = <K extends keyof PlaygroundTuning>(key: K, value: PlaygroundTuning[K]) =>
    setTuning((current) => ({ ...current, [key]: value }));
  const undo = (key: keyof PlaygroundTuning) =>
    setTuning((current) => {
      const next = { ...current };
      delete next[key];
      return next;
    });
  const [explain, setExplain] = useState(false);
  // 4.6: what agents' searches can also do — rewrite the question first, go
  // round more than once, pack the results for a context — tried here.
  const [rewrites, setRewrites] = useState<'configured' | 'off'>('configured');
  const [rounds, setRounds] = useState(1);
  const [budget, setBudget] = useState('');
  // 4.7: the questions asked here lately, per knowledge base, on this device.
  const [recent, setRecent] = useState<string[]>(() => readRecent(kb.id));
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  // F3: other knowledge bases to search with this one, as one ranked list —
  // what an agent with several attached bases sees.
  const [alsoSearch, setAlsoSearch] = useState<string[]>([]);
  // How many of the folded "More tuning" controls this test has changed. The
  // fold's title shows it, so folding never hides a change from the person
  // reading the results.
  const foldedChanged = [
    tuning.threshold !== undefined,
    tuning.alpha !== undefined,
    tuning.radius !== undefined,
    tuning.filters !== undefined,
    tuning.rerank !== undefined,
    alsoSearch.length > 0,
    rewrites !== 'configured',
    rounds !== 1,
    budget !== '',
    explain,
  ].filter(Boolean).length;
  // G2: a restricted base answers only for a known user, so the playground
  // asks who to search as rather than failing every search. Editors only.
  const [principal, setPrincipal] = useState('');
  const others = useQuery({
    queryKey: ['knowledge-bases'],
    queryFn: listKnowledgeBases,
  });
  const names = new Map((others.data?.items ?? []).map((base) => [base.id, base.name]));
  names.set(kb.id, kb.name);
  const nameOf = (kbId: string) => names.get(kbId) ?? 'Another knowledge base';
  const searchable = (others.data?.items ?? []).filter(
    (base) => base.id !== kb.id && kbReadiness(base).usable,
  );
  const [alsoFilter, setAlsoFilter] = useState('');
  const alsoNeedle = alsoFilter.trim().toLowerCase();
  const alsoShown = searchable.filter(
    (base) =>
      alsoNeedle === '' ||
      alsoSearch.includes(base.id) ||
      base.name.toLowerCase().includes(alsoNeedle),
  );

  // 4.5: only what was changed is sent. Everything else is the base's own
  // setting, resolved by the server exactly as for an agent — including the
  // query pipeline, which a request that names every knob would bypass.
  const request = (): KnowledgeSearchRequest => ({
    query: query.trim(),
    ...(tuning.mode !== undefined && { mode: tuning.mode }),
    ...(tuning.k !== undefined && { k: tuning.k }),
    ...(tuning.threshold !== undefined &&
      (tuning.threshold === null ? { no_floor: true } : { threshold: tuning.threshold })),
    // Only hybrid fuses two lists, so a balance in any other mode would be
    // a setting with nowhere to apply.
    ...(tuning.alpha !== undefined && mode === 'hybrid' && { alpha: tuning.alpha }),
    ...(tuning.radius !== undefined && { neighbor_radius: tuning.radius }),
    // Replace, not merge: the sidebar shows the whole filter set, so that
    // set is what runs. Merging would put back a key just removed.
    ...(tuning.filters !== undefined && {
      filters: tuning.filters,
      filters_mode: 'replace' as const,
    }),
    ...(tuning.rerank !== undefined && { rerank: tuning.rerank }),
    ...(rewrites === 'off' && { transforms: [] }),
    ...(rounds > 1 && { max_rounds: rounds }),
    ...(Number(budget) > 0 && { token_budget: Math.round(Number(budget)) }),
    explain,
    also_search: alsoSearch.length > 0 ? alsoSearch : undefined,
    principal: principal.trim() || undefined,
  });
  const search = useMutation({
    mutationFn: () => searchKnowledgeBase(kb.id, request()),
    onSuccess: () => setRecent(rememberRecent(kb.id, query.trim())),
  });
  // 4.8: the same question a second way, beside the first.
  const [chosenCompare, setCompare] = useState<CompareChoice>('off');
  // Only a second way that differs from the first: comparing hybrid with
  // hybrid gave two identical columns. An attached collection searches by
  // meaning only, so no other mode can run against it.
  const compareChoices = COMPARE_CHOICES.filter((choice) => {
    if (choice === 'off') return true;
    if (choice === 'rerank_on') return !rerank;
    if (choice === 'rerank_off') return rerank;
    return !attached && choice !== mode;
  });
  const compare = compareChoices.includes(chosenCompare) ? chosenCompare : 'off';
  const compareRequest = (): KnowledgeSearchRequest => {
    const base = request();
    if (compare === 'rerank_on') return { ...base, rerank: true };
    if (compare === 'rerank_off') return { ...base, rerank: false };
    // A balance only applies to hybrid, so another mode is sent without one.
    const next: KnowledgeSearchRequest = { ...base, mode: compare as RetrieverMode };
    if (compare !== 'hybrid') delete next.alpha;
    return next;
  };
  const compared = useMutation({
    mutationFn: () => searchKnowledgeBase(kb.id, compareRequest()),
  });
  const federated = alsoSearch.length > 0;

  const chunks = search.data?.chunks ?? [];
  // The ranked results; context chunks ride along under the match they belong to.
  const matches = chunks.filter((chunk) => !chunk.is_context);
  // Result numbering counts matches only, so context chunks slot in under
  // the match they belong to without shifting the numbers around them.
  const position = new Map(matches.map((chunk, index) => [chunk.id, index + 1]));
  // A managed base with no documents has nothing to search: say so once, up
  // front, rather than run a search that stacks four ways of saying "nothing".
  // An attached base keeps its documents elsewhere, so its count is always 0.
  const nothingToSearch = kb.mode !== 'attached' && kb.document_count === 0;
  const canSearch =
    query.trim() !== '' &&
    !search.isPending &&
    !nothingToSearch &&
    (!kb.restricted || principal.trim() !== '');
  // 4.5: what the relevance floor took, from the stage that applied it.
  const floorStage = search.data?.used.stages?.find((stage) => stage.name === 'threshold');
  const floorRemoved = floorStage ? floorStage.input_count - floorStage.output_count : 0;

  const submit = () => {
    if (!canSearch) return;
    search.mutate();
    if (compare !== 'off') compared.mutate();
    else compared.reset();
  };

  // 4.1: a full-width tab of its own, no longer a 320px rail widget. The
  // results get the width; tuning is a sidebar beside them, always open, and
  // stacks under them when the tab is narrow (a container query on the tab,
  // not the window, like the detail grid).
  return (
    <div className="@container/test">
      <div className="grid grid-cols-1 gap-6 @[880px]/test:grid-cols-[minmax(0,1fr)_320px]">
        <section className="flex min-w-0 flex-col rounded border border-line-2 bg-surface p-5">
          <h2 className="text-lg font-semibold text-ink">Test a question</h2>
          <p className="mt-0.5 text-sm text-ink-2">See exactly what agents would find.</p>

          <div className="mt-3 flex gap-2">
            <Input
              aria-label="Question"
              placeholder="What does the policy say about refunds?"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault();
                  submit();
                }
              }}
            />
            <Button disabled={!canSearch} onClick={submit}>
              {search.isPending ? 'Searching…' : 'Search'}
            </Button>
          </div>
          <div className="mt-2 flex items-center gap-2">
            <span className="text-xs text-ink-3">Compare with</span>
            <Select value={compare} onValueChange={(next) => setCompare(next as CompareChoice)}>
              <SelectTrigger aria-label="Compare with" className="h-7 w-48 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {compareChoices.map((choice) => (
                  <SelectItem key={choice} value={choice}>
                    {COMPARE_LABEL[choice]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          {recent.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5" aria-label="Recent questions">
              <span className="text-xs text-ink-3">Recent:</span>
              {recent.map((asked) => (
                <button
                  key={asked}
                  type="button"
                  className="max-w-[16rem] truncate rounded-full border border-line-2 px-2 py-0.5 text-xs text-ink-2 hover:border-line-strong"
                  title={asked}
                  onClick={() => setQuery(asked)}
                >
                  {asked}
                </button>
              ))}
            </div>
          )}

          {kb.restricted && !canManage && (
            <p className="mt-2 text-xs text-ink-3">
              This knowledge base is restricted: each person sees only what they are allowed to. Only
              someone who can change it can test it as a particular person.
            </p>
          )}
          {kb.restricted && canManage && (
            <div className="mt-2 flex flex-col gap-1">
              <Input
                aria-label="Search as"
                placeholder="Search as (a user id)"
                value={principal}
                onChange={(event) => setPrincipal(event.target.value)}
              />
              <p className="text-xs text-ink-3">
                This knowledge base is restricted: each person sees only what they are allowed to.
              </p>
            </div>
          )}

          {nothingToSearch && (
            <p className="mt-3 text-sm text-ink-2" data-testid="search-empty">
              This knowledge base has no documents yet.{' '}
              {onShowDocuments && (
                <button type="button" className="text-brand-ink hover:underline" onClick={onShowDocuments}>
                  Add some
                </button>
              )}
            </p>
          )}

          {search.isError && (
            <p className="mt-3 text-sm text-danger-ink" role="alert">
              {searchErrorCopy(search.error)}
            </p>
          )}

          {search.isSuccess && search.data && (
            <div className="mt-3">
              {matches.length === 0 ? (
                <EmptyReason
                  kb={kb}
                  floorRemoved={floorRemoved}
                  threshold={threshold}
                  filters={filters}
                  canManage={canManage}
                  onShowDocuments={onShowDocuments}
                  onDropFloor={() => change('threshold', null)}
                  onDropFilters={() => change('filters', {})}
                />
              ) : (
                <>
                {federated && <Contributions matches={matches} nameOf={nameOf} />}
                {search.data.match && <MatchHeadline match={search.data.match} />}
                <ol className="grid gap-3">
                  {chunks.map((chunk) => {
                    const isOpen = expanded[chunk.id] ?? false;
                    // Context chunks are not results: no number and no match
                    // percentage, because they were never ranked — and a 0%
                    // beside real text reads as "a bad match" rather than "not
                    // a match at all".
                    return (
                      <li
                        key={chunk.id}
                        className={cn(
                          'rounded border p-3',
                          chunk.is_context
                            ? 'ml-4 border-dashed border-line-2 bg-nested'
                            : 'border-line bg-surface',
                        )}
                      >
                        <div className="flex items-baseline justify-between gap-3">
                          <span className="truncate text-sm font-medium text-ink">
                            {chunk.is_context
                              ? 'Surrounding text'
                              : `${position.get(chunk.id)}. ${chunk.document_title || 'Untitled document'}`}
                          </span>
                          {chunk.is_context ? (
                            <span className="shrink-0 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-semibold tracking-wide text-ink-3 uppercase">
                              Context
                            </span>
                          ) : explain ? (
                            // Journey review #1: "% of top" scored every first
                            // result as perfect, a passage that answered nothing
                            // included. The verdict above the list says whether
                            // anything matched; the raw score stays here, in the
                            // view that explains how each result ranked.
                            <span className="shrink-0 text-xs text-ink-3 tabular-nums">
                              score {chunk.score.toFixed(3)}
                            </span>
                          ) : null}
                        </div>
                        <p
                          className={cn(
                            'mt-1.5 whitespace-pre-wrap text-sm text-ink-2',
                            !isOpen && 'line-clamp-6',
                          )}
                        >
                          <PassageText text={chunk.text} query={query} />
                        </p>
                        <button
                          type="button"
                          className="mt-1 text-xs text-brand-ink hover:underline"
                          onClick={() =>
                            setExpanded((current) => ({ ...current, [chunk.id]: !isOpen }))
                          }
                        >
                          {isOpen ? 'Show less' : 'Show more'}
                        </button>
                        {/* 4.3: the passage in its document, among its neighbours. */}
                        {onOpenDocument && !chunk.is_context && !federated && (
                          <button
                            type="button"
                            className="mt-1 ml-3 text-xs text-brand-ink hover:underline"
                            onClick={() => onOpenDocument(chunk.document_id, chunk.id)}
                          >
                            Open in document
                          </button>
                        )}
                        {federated && chunk.kb_id && !chunk.is_context && (
                          <p className="mt-1 text-xs text-ink-3">From {nameOf(chunk.kb_id)}</p>
                        )}
                        <ChunkMeta metadata={chunk.metadata ?? {}} />
                        {explain && !chunk.is_context && <ExplainBars chunk={chunk} />}
                      </li>
                    );
                  })}
                </ol>
                </>
              )}
              {matches.length > 0 && floorRemoved > 0 && (
                <p className="mt-2 text-xs text-ink-3">
                  The relevance floor removed {floorRemoved} more.
                </p>
              )}
              <UsedSummary used={search.data.used} nameOf={nameOf} />
              {compare !== 'off' && compared.isError && (
                <p className="mt-2 text-sm text-danger-ink" role="alert">
                  The comparison search failed: {searchErrorCopy(compared.error)}
                </p>
              )}
              {compare !== 'off' && compared.data && (
                <CompareResults
                  a={chunks}
                  b={compared.data.chunks}
                  labelA="As set"
                  labelB={COMPARE_LABEL[compare]}
                />
              )}
              {canManage && matches.length > 0 && !federated && (
                <AnswerPreview kbId={kb.id} request={request} />
              )}
            </div>
          )}
        </section>

        <aside
          aria-label="Tuning"
          className="flex flex-col gap-3 self-start rounded border border-line-2 bg-surface p-4"
        >
          <div>
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-ink">Tuning</h3>
              {tuned && <Badge tone="warn">Testing unsaved settings</Badge>}
            </div>
            <p className="mt-0.5 text-xs text-ink-3">
              {tuned
                ? 'These searches use the changes below, not what agents use.'
                : 'Searches use this knowledge base’s own settings, as an agent would.'}
            </p>
            {tuned && (
              <div className="mt-2 flex flex-wrap gap-2">
                <Button variant="ghost" onClick={() => setTuning({})}>
                  Reset
                </Button>
                {canManage && onApply && (
                  <Button variant="secondary" onClick={() => onApply(tuning)}>
                    Apply to knowledge base
                  </Button>
                )}
              </div>
            )}
          </div>
          <div className="grid gap-3">
            {!attached && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`pg-mode-${kb.id}`}>Search mode</Label>
              <Select value={mode} onValueChange={(value) => change('mode', value as RetrieverMode)}>
                <SelectTrigger id={`pg-mode-${kb.id}`} aria-label="Search mode">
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
              <Origin changed={tuning.mode !== undefined} onUndo={() => undo('mode')} />
            </div>
            )}
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`pg-k-${kb.id}`}>Results</Label>
              <Input
                id={`pg-k-${kb.id}`}
                type="number"
                min={1}
                max={50}
                value={String(topK)}
                onChange={(event) =>
                  event.target.value === ''
                    ? undo('k')
                    : change('k', Number(event.target.value))
                }
              />
              <Origin changed={tuning.k !== undefined} onUndo={() => undo('k')} />
            </div>
          </div>

          {/* Journey review (2026-12-13): the panel opened with about fourteen
              controls beside the one box a person came to type in. Mode and
              results stay in view; the rest folds, and its title counts what this
              test has changed there, so a changed setting is never out of sight. */}
          <Disclosure
            dense
            title="More tuning"
            aside={
              foldedChanged > 0 ? (
                <span className="text-xs font-medium text-warn-ink" data-testid="more-tuning-changed">
                  {foldedChanged} changed
                </span>
              ) : undefined
            }
            defaultOpen={foldedChanged > 0}
          >
            <div className="flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`pg-threshold-${kb.id}`}>Relevance floor</Label>
                <Input
                  id={`pg-threshold-${kb.id}`}
                  type="number"
                  min={0}
                  step={0.01}
                  placeholder="none"
                  value={threshold === null ? '' : String(threshold)}
                  onChange={(event) => {
                    const value = event.target.value;
                    // Clearing it means "no floor" — which, over a base that has
                    // one, is a change only an editor may test.
                    if (value !== '') change('threshold', Number(value));
                    else if (inherited.threshold !== null && canManage) change('threshold', null);
                    else undo('threshold');
                  }}
                />
                <Origin changed={tuning.threshold !== undefined} onUndo={() => undo('threshold')} />
              </div>

              {mode === 'hybrid' && (
                <div className="flex flex-col gap-1">
                  <Label htmlFor={`pg-alpha-${kb.id}`}>Keywords ↔ Meaning</Label>
                  <Slider
                    id={`pg-alpha-${kb.id}`}
                    aria-label="Keywords to Meaning"
                    min={0}
                    max={1}
                    step={0.05}
                    value={[alpha]}
                    onValueChange={([next]) => change('alpha', next)}
                  />
                  <div className="flex justify-between text-xs text-ink-3">
                    <span>Keywords</span>
                    <span>{Math.round(alpha * 100)}% meaning</span>
                    <span>Meaning</span>
                  </div>
                  <Origin changed={tuning.alpha !== undefined} onUndo={() => undo('alpha')} />
                </div>
              )}

              {!attached && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`pg-neighbors-${kb.id}`}>Include surrounding text</Label>
                <Select value={String(radius)} onValueChange={(value) => change('radius', Number(value))}>
                  <SelectTrigger id={`pg-neighbors-${kb.id}`} aria-label="Include surrounding text">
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
                  Adds the pieces next to each match. Useful when an answer straddles a boundary.
                </p>
                <Origin changed={tuning.radius !== undefined} onUndo={() => undo('radius')} />
              </div>
              )}

              <div className="flex flex-col gap-1.5">
                <Label>Only search documents where…</Label>
                {canManage ? (
                  <FilterBuilder
                    value={filters}
                    onChange={(next) => change('filters', next)}
                    kbId={kb.id}
                    idPrefix={`pg-${kb.id}`}
                  />
                ) : (
                  // A base's filters scope what it answers; only an editor may
                  // test without them.
                  <p className="text-xs text-ink-2">
                    {Object.keys(filters).length > 0
                      ? Object.entries(filters)
                          .map(([key, value]) => `${key} = ${String(value)}`)
                          .join(', ')
                      : 'No filters'}
                  </p>
                )}
                <Origin changed={tuning.filters !== undefined} onUndo={() => undo('filters')} />
              </div>

              {searchable.length > 0 && (
                <fieldset className="flex flex-col gap-1.5">
                  <legend className="mb-1">
                    <Label as="span">Also search</Label>
                  </legend>
                  {/* A workspace can hold dozens of bases: past a handful, a box to
                      narrow them, and the list scrolls rather than running the
                      panel down the page. Ticked ones always stay in view. */}
                  {searchable.length > ALSO_SEARCH_FILTER_AT && (
                    <Input
                      aria-label="Find a knowledge base to also search"
                      placeholder="Find a knowledge base…"
                      value={alsoFilter}
                      onChange={(event) => setAlsoFilter(event.target.value)}
                    />
                  )}
                  <div className="flex max-h-48 flex-col gap-1.5 overflow-y-auto">
                  {alsoShown.map((base) => (
                    <label key={base.id} className="flex items-center gap-2 text-xs text-ink-2">
                      <input
                        type="checkbox"
                        checked={alsoSearch.includes(base.id)}
                        onChange={(event) =>
                          setAlsoSearch((current) =>
                            event.target.checked
                              ? [...current, base.id]
                              : current.filter((id) => id !== base.id),
                          )
                        }
                      />
                      {base.name}
                    </label>
                  ))}
                  {alsoShown.length === 0 && (
                    <p className="text-xs text-ink-3">No knowledge base matches “{alsoFilter}”.</p>
                  )}
                  </div>
                  <p className="text-xs text-ink-3">
                    Searches these with this one and merges the matches, as an agent with several
                    knowledge bases attached would.
                  </p>
                </fieldset>
              )}

              <label className="flex items-center gap-2 text-xs text-ink-2">
                <input
                  type="checkbox"
                  checked={rerank}
                  onChange={(event) => change('rerank', event.target.checked)}
                />
                Re-rank the results
              </label>

              {/* 4.6: what agents' searches can do beyond the ranking itself. */}
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`pg-rewrites-${kb.id}`}>Question rewrites</Label>
                <Select value={rewrites} onValueChange={(value) => setRewrites(value as 'configured' | 'off')}>
                  <SelectTrigger id={`pg-rewrites-${kb.id}`} aria-label="Question rewrites">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="configured">As configured</SelectItem>
                    <SelectItem value="off">Off: search the question as asked</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`pg-rounds-${kb.id}`}>Deep search</Label>
                <Select value={String(rounds)} onValueChange={(value) => setRounds(Number(value))}>
                  <SelectTrigger id={`pg-rounds-${kb.id}`} aria-label="Deep search">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="1">One search</SelectItem>
                    {[2, 3, 4, 5].map((n) => (
                      <SelectItem key={n} value={String(n)}>
                        Up to {n} rounds
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`pg-budget-${kb.id}`}>Pack for a context of</Label>
                <Input
                  id={`pg-budget-${kb.id}`}
                  aria-label="Token budget"
                  inputMode="numeric"
                  placeholder="No limit (tokens)"
                  value={budget}
                  onChange={(event) => setBudget(event.target.value.replace(/[^0-9]/g, ''))}
                />
                <p className="text-xs text-ink-3">
                  Keeps what fits, in the order an agent would read it.
                </p>
              </div>

              <label className="flex items-center gap-2 text-xs text-ink-2">
                <input
                  type="checkbox"
                  checked={explain}
                  onChange={(event) => setExplain(event.target.checked)}
                />
                Show why each result matched
              </label>
            </div>
          </Disclosure>
        </aside>
      </div>
    </div>
  );
}

/**
 * Journey review #1: whether anything here answers the question, above the
 * results. A weak match is the one worth stopping on: the results still come
 * back, ranked, and nothing about them says "none of these answers it".
 */
function MatchHeadline({ match }: { match: MatchVerdict }) {
  if (match.strength === 'weak') {
    return (
      <div className="mb-3" data-testid="match-weak">
      <Notice tone="warn" title="No strong match">
        Nothing here clearly answers this question. The closest passages are below; an agent given
        only these would likely say it doesn’t know, or guess.
        {match.reason === 'no_shared_words'
          ? ' None of them uses the question’s words.'
          : match.meaning !== null && match.floor !== null
            ? ` The closest is ${match.meaning.toFixed(2)} in meaning, under the ${match.floor.toFixed(2)} this embedding model needs.`
            : ''}
      </Notice>
      </div>
    );
  }
  if (match.strength === 'strong') {
    return (
      <p className="mb-3 text-sm text-good-ink" data-testid="match-strong">
        Strong match:{' '}
        {match.reason === 'close_in_meaning'
          ? 'the top passage is close in meaning to the question.'
          : 'the top passage uses most of the question’s words.'}
      </p>
    );
  }
  if (match.reason === 'unclear') {
    return (
      <p className="mb-3 text-sm text-ink-3" data-testid="match-unknown">
        Can’t tell how well these answer it: this embedding model has no measured threshold, and the
        top passage shares only some of the question’s words.
      </p>
    );
  }
  return null;
}

/** 4.5: where a tuning value comes from, under its control. An inherited row
 *  says so in grey; a changed one says it is for this test and offers Undo. */
function Origin({ changed, onUndo }: { changed: boolean; onUndo: () => void }) {
  // Unchanged says nothing: the panel's header already says searches use the
  // base's own settings, and repeating it under every field was noise.
  if (!changed) return null;
  return (
    <span className="text-xs text-warn-ink">
      Changed for this test ·{' '}
      <button type="button" className="underline underline-offset-2" onClick={onUndo}>
        Undo
      </button>
    </span>
  );
}

/** 4.5: what a failed search means for the person testing, by its code. */
function searchErrorCopy(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case 'needs_storage':
        return 'Choose where this knowledge lives (Settings › Storage) before searching it.';
      case 'draft':
        return 'Finish setting up this knowledge base before searching it.';
      case 'store_unavailable':
        return 'Couldn’t reach the vector store. Check its connection in Settings, then try again.';
      case 'provider_error':
        return `The knowledge provider returned an error: ${error.message}`;
      default:
        return error.message || 'The search failed.';
    }
  }
  return error instanceof Error ? error.message : 'The search failed.';
}

/** 4.5: why a search found nothing, most specific cause first. It used to
 *  say "try lowering the relevance floor" whatever the cause. */
function EmptyReason({
  kb,
  floorRemoved,
  threshold,
  filters,
  canManage,
  onShowDocuments,
  onDropFloor,
  onDropFilters,
}: {
  kb: KnowledgeBase;
  floorRemoved: number;
  threshold: number | null;
  filters: FilterMap;
  canManage: boolean;
  onShowDocuments?: () => void;
  onDropFloor: () => void;
  onDropFilters: () => void;
}) {
  const link = (label: string, onClick: () => void) => (
    <button type="button" className="text-brand-ink hover:underline" onClick={onClick}>
      {label}
    </button>
  );
  const filterCount = Object.keys(filters).length;
  let reason: React.ReactNode;
  if (kb.document_count === 0 && kb.mode !== 'attached') {
    reason = (
      <>
        This knowledge base has no documents yet.{' '}
        {onShowDocuments && link('Add some', onShowDocuments)}
      </>
    );
  } else if (kb.active_document_count > 0) {
    reason = (
      <>
        Nothing matched, but {kb.active_document_count} document
        {kb.active_document_count === 1 ? ' is' : 's are'} still being indexed and can’t be found
        yet. {onShowDocuments && link('See the documents', onShowDocuments)}
      </>
    );
  } else if (floorRemoved > 0 && threshold !== null) {
    reason = (
      <>
        The relevance floor of {threshold} removed {floorRemoved} result
        {floorRemoved === 1 ? '' : 's'}. {canManage && link('Search without the floor', onDropFloor)}
      </>
    );
  } else if (filterCount > 0) {
    reason = (
      <>
        Nothing matched the filter{filterCount === 1 ? '' : 's'}{' '}
        {Object.entries(filters)
          .map(([key, value]) => `${key} = ${String(value)}`)
          .join(', ')}
        . {canManage && link('Search without filters', onDropFilters)}
      </>
    );
  } else {
    reason = 'Nothing in this knowledge base matched. Try other words.';
  }
  return (
    <p className="text-sm text-ink-3" data-testid="search-empty">
      {reason}
    </p>
  );
}

const RECENT_MAX = 8;

function recentKey(kbId: string): string {
  return `tamtree.kb.${kbId}.recent-questions`;
}

/** 4.7: recent questions, newest first. A corrupt or missing entry is none. */
export function readRecent(kbId: string): string[] {
  try {
    const raw = JSON.parse(window.localStorage.getItem(recentKey(kbId)) ?? '[]') as unknown;
    return Array.isArray(raw) ? raw.filter((entry) => typeof entry === 'string').slice(0, RECENT_MAX) : [];
  } catch {
    return [];
  }
}

export function rememberRecent(kbId: string, question: string): string[] {
  const next = [question, ...readRecent(kbId).filter((entry) => entry !== question)].slice(
    0,
    RECENT_MAX,
  );
  try {
    window.localStorage.setItem(recentKey(kbId), JSON.stringify(next));
  } catch {
    // A full or blocked store only means no history on this device.
  }
  return next;
}
