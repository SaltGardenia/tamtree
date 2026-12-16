/**
 * "Test a question" — the KB playground (demo v2.1 `knowledge-detail.html`
 * right column).
 *
 * The point of the card is stated in its own subtitle: *see exactly what agents
 * would find*. Retrieval is otherwise invisible until an agent answers badly,
 * at which point there is no way to tell a bad KB from a bad prompt. So this
 * runs the same `KnowledgeRetrievalService` an agent's `knowledge.search` goes
 * through, and echoes back the config it actually used — because the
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
import { Fragment, useState } from 'react';

import {
  distanceMetricLabel,
  isUsable,
  listKnowledgeBases,
  searchKnowledgeBase,
  NEIGHBOR_RADII,
  NEIGHBOR_RADIUS_LABEL,
  RETRIEVER_MODES,
  RETRIEVER_MODE_LABEL,
  type KnowledgeBase,
  type RetrieverMode,
  type SearchChunk,
  type SearchStageTrace,
  type SearchUsedConfig,
} from '../../lib/api/knowledge';
import { safeHref } from '../../lib/ui/safe-href';
import { cn } from '../../lib/ui/utils';
import { degradedNotice } from '../../lib/api/vector-stores';
import { FilterBuilder, type FilterMap } from './FilterBuilder';
import { Button, Input, Label, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Slider } from '../ui';

/** Escape a query term before it goes into a `RegExp` — a query is free text,
 *  and `c++` or `a(b` would otherwise throw rather than highlight. */
function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * Highlight the query's terms inside a chunk, client-side.
 *
 * Deliberately not asking the server for offsets: the backend match is
 * stemmed/tokenized (`plainto_tsquery`) and a dense hit may share no literal
 * term at all, so any highlight is an approximation. Doing it here keeps that
 * honest — it is a reading aid over text the user can see in full, not a claim
 * about why the chunk matched. That claim is what the explain bars are for.
 */
function Highlighted({ text, query }: { text: string; query: string }) {
  const terms = query
    .toLowerCase()
    .split(/\s+/)
    .filter((term) => term.length > 1)
    .map(escapeRegExp);
  if (terms.length === 0) return <>{text}</>;

  const pattern = new RegExp(`(${terms.join('|')})`, 'gi');
  return (
    <>
      {text.split(pattern).map((part, index) =>
        // Split with a capture group puts the delimiters at odd indices.
        index % 2 === 1 ? (
          <mark key={index} className="rounded-sm bg-brand-soft-2 px-0.5 text-ink">
            {part}
          </mark>
        ) : (
          <Fragment key={index}>{part}</Fragment>
        ),
      )}
    </>
  );
}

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
 * Keys that describe the *plumbing* rather than the content. Every chunk
 * of every document carries `source_kind` and `mime`, and `title` is already the
 * result's own heading — rendering them as chips costs three rows of noise per
 * result and tells the reader nothing they did not already know.
 */
const HIDDEN_META_KEYS = new Set(['source_kind', 'mime', 'title', 'filename']);
/** Keys rendered as a citation rather than as a `key: value` chip. */
const CITATION_META_KEYS = new Set(['headings_path', 'page', 'url']);

function metaText(value: unknown): string {
  if (Array.isArray(value)) return value.map((entry) => String(entry)).join(' \u203a ');
  return String(value);
}

/**
 * What a chunk is *about*, as chips.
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
      !HIDDEN_META_KEYS.has(key) && !CITATION_META_KEYS.has(key) && value !== null && value !== '',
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

/** Plain names for the stages a search runs through, in the trace. */
const STAGE_LABEL: Record<string, string> = {
  transform: 'Rewrote the question',
  retrieve: 'Searched',
  fuse: 'Merged the result lists',
  rerank: 'Re-ranked',
  threshold: 'Applied the relevance floor',
  expand: 'Added surrounding text',
  pack: 'Packed the results',
  full_context: 'Sent the whole knowledge base',
  round: 'Search round',
  cite: 'Attached sources',
};

/** The questions actually searched — the one asked, plus any rewrites the
 *  knowledge base's query pipeline produced. Nothing when it searched as asked. */
function SearchedAs({ stages }: { stages: SearchStageTrace[] }) {
  const transform = stages.find((stage) => stage.name === 'transform');
  const queries = Array.isArray(transform?.detail.queries)
    ? (transform.detail.queries as unknown[]).map(String)
    : [];
  if (queries.length < 2 && typeof transform?.detail.rewritten !== 'string') return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1 text-xs text-ink-3">
      <span>Searched as:</span>
      {queries.map((text, index) => (
        <span key={index} className="rounded-full bg-surface px-2 py-0.5 text-ink-2">
          {text}
        </span>
      ))}
    </div>
  );
}

/** How the search ran, stage by stage — "why did I get these results" is
 *  usually answered by which stage dropped or reordered what. */
function StageTrace({ stages }: { stages: SearchStageTrace[] }) {
  if (stages.length === 0) return null;
  return (
    <details className="mt-2 text-xs text-ink-3">
      <summary className="cursor-pointer">How this search ran</summary>
      <ol className="mt-1 grid gap-0.5 pl-4" data-testid="stage-trace">
        {stages.map((stage, index) => (
          <li key={index} className="list-decimal">
            {STAGE_LABEL[stage.name] ?? stage.name}
            {(stage.input_count > 0 || stage.output_count > 0) &&
              ` · ${stage.input_count} → ${stage.output_count}`}
            {stage.duration_ms > 0 && ` · ${Math.round(stage.duration_ms)} ms`}
          </li>
        ))}
      </ol>
    </details>
  );
}

function UsedSummary({
  used,
  nameOf,
}: {
  used: SearchUsedConfig;
  nameOf: (kbId: string) => string;
}) {
  // What ran short, said out loud — a hybrid search
  // that quietly ran as dense-only, or a base that did not answer, looks like
  // a ranking problem otherwise.
  const degraded = degradedNotice(used.degraded, nameOf);
  const stages = used.stages ?? [];
  return (
    <>
    {degraded !== '' && (
      <p className="mt-2 rounded border border-line-2 bg-surface px-2 py-1 text-xs text-ink-2">
        {degraded}
      </p>
    )}
    <SearchedAs stages={stages} />
    <p className="mt-2 text-xs text-ink-3">
      Searched with {RETRIEVER_MODE_LABEL[used.mode as RetrieverMode] ?? used.mode} · top {used.k} ·{' '}
      {distanceMetricLabel(used.distance_metric)}
      {used.alpha !== null && ` · balance ${Math.round(used.alpha * 100)}% meaning`}
      {used.neighbor_radius > 0 && ` · ${NEIGHBOR_RADIUS_LABEL[used.neighbor_radius]}`}
      {/* Only when it actually happened: "re-ranked" beside an unchanged
          ordering would be the one claim this echo must never make. */}
      {used.reranked && ' · re-ranked'}
      {used.embed_profile && ` · ${used.embed_profile}`}
    </p>
    <StageTrace stages={stages} />
    </>
  );
}

/** How many matches each knowledge base contributed to a combined search. */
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

export function SearchPlayground({ kb }: { kb: KnowledgeBase }) {
  const [query, setQuery] = useState('');
  const [tuningOpen, setTuningOpen] = useState(false);
  const [mode, setMode] = useState<RetrieverMode>(kb.retriever_mode as RetrieverMode);
  const [topK, setTopK] = useState(String(kb.retriever_top_k));
  const [threshold, setThreshold] = useState(
    kb.retriever_min_score === null ? '' : String(kb.retriever_min_score),
  );
  // Starts from the KB's own balance; `null` there means unweighted, which the
  // slider shows as the midpoint without claiming the user chose it.
  const [alpha, setAlpha] = useState(kb.retriever_hybrid_alpha ?? 0.5);
  const [radius, setRadius] = useState(kb.retriever_neighbor_radius);
  const [filters, setFilters] = useState<FilterMap>(kb.retriever_filters ?? {});
  // Starts from whether the KB has re-ranking configured, so the playground
  // shows what an agent would get before anything is touched.
  const [rerank, setRerank] = useState(kb.rerank_profile !== '');
  const [explain, setExplain] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  // Other knowledge bases to search with this one, as one ranked list —
  // what an agent with several attached bases sees.
  const [alsoSearch, setAlsoSearch] = useState<string[]>([]);
  // A restricted base answers only for a known user, so the playground
  // asks who to search as rather than failing every search.
  const [principal, setPrincipal] = useState('');
  const others = useQuery({
    queryKey: ['knowledge-bases'],
    queryFn: listKnowledgeBases,
    enabled: tuningOpen,
  });
  const names = new Map((others.data?.items ?? []).map((base) => [base.id, base.name]));
  names.set(kb.id, kb.name);
  const nameOf = (kbId: string) => names.get(kbId) ?? 'Another knowledge base';
  const searchable = (others.data?.items ?? []).filter(
    (base) => base.id !== kb.id && base.backing !== null && isUsable(base),
  );

  const search = useMutation({
    mutationFn: () =>
      searchKnowledgeBase(kb.id, {
        query: query.trim(),
        mode,
        k: Number(topK),
        threshold: threshold.trim() === '' ? null : Number(threshold),
        // Only hybrid fuses two lists, so sending a balance in any other mode
        // would be a setting with nowhere to apply.
        alpha: mode === 'hybrid' ? alpha : null,
        neighbor_radius: radius,
        // Sent as `undefined` rather than `{}` when empty: an empty object is a
        // filter that matches everything, which is the same result by luck, but
        // the `used` echo should say the search ran unfiltered.
        filters: Object.keys(filters).length > 0 ? filters : undefined,
        rerank,
        explain,
        also_search: alsoSearch.length > 0 ? alsoSearch : undefined,
        principal: principal.trim() || undefined,
      }),
  });
  const federated = alsoSearch.length > 0;

  const chunks = search.data?.chunks ?? [];
  // Match % is relative to the best hit in *this* result set — see the module
  // docstring on why it is a match and not a confidence.
  const matches = chunks.filter((chunk) => !chunk.is_context);
  // Result numbering counts matches only, so context chunks slot in under
  // the match they belong to without shifting the numbers around them.
  const position = new Map(matches.map((chunk, index) => [chunk.id, index + 1]));
  const maxScore = matches.length > 0 ? Math.max(...matches.map((c) => c.score)) : 0;
  const canSearch =
    query.trim() !== '' && !search.isPending && (!kb.restricted || principal.trim() !== '');

  const submit = () => {
    if (canSearch) search.mutate();
  };

  return (
    <section className="rounded border border-line-2 bg-nested p-4">
      <h3 className="text-sm font-semibold text-ink">Test a question</h3>
      <p className="mt-0.5 text-xs text-ink-3">See exactly what agents would find.</p>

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
        <Button size="sm" disabled={!canSearch} onClick={submit}>
          {search.isPending ? 'Searching…' : 'Search'}
        </Button>
      </div>

      {kb.restricted && (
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

      <button
        type="button"
        className="mt-2 text-xs text-brand-ink hover:underline"
        onClick={() => setTuningOpen((open) => !open)}
        aria-expanded={tuningOpen}
      >
        {tuningOpen ? 'Hide tuning' : 'Tuning'}
      </button>

      {tuningOpen && (
        <div className="mt-2 grid gap-3 rounded border border-line bg-nested p-3">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`pg-mode-${kb.id}`}>Search mode</Label>
              <Select value={mode} onValueChange={(value) => setMode(value as RetrieverMode)}>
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
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`pg-k-${kb.id}`}>Results</Label>
              <Input
                id={`pg-k-${kb.id}`}
                type="number"
                min={1}
                max={50}
                value={topK}
                onChange={(event) => setTopK(event.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`pg-threshold-${kb.id}`}>Relevance floor</Label>
              <Input
                id={`pg-threshold-${kb.id}`}
                type="number"
                min={0}
                step={0.01}
                placeholder="none"
                value={threshold}
                onChange={(event) => setThreshold(event.target.value)}
              />
            </div>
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
                onValueChange={([next]) => setAlpha(next)}
              />
              <div className="flex justify-between text-xs text-ink-3">
                <span>Keywords</span>
                <span>{Math.round(alpha * 100)}% meaning</span>
                <span>Meaning</span>
              </div>
            </div>
          )}

          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`pg-neighbors-${kb.id}`}>Include surrounding text</Label>
            <Select value={String(radius)} onValueChange={(value) => setRadius(Number(value))}>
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
          </div>

          <div className="flex flex-col gap-1.5">
            <Label>Only search documents where…</Label>
            <FilterBuilder
              value={filters}
              onChange={setFilters}
              kbId={kb.id}
              idPrefix={`pg-${kb.id}`}
            />
          </div>

          {searchable.length > 0 && (
            <fieldset className="flex flex-col gap-1.5">
              <legend className="mb-1 text-sm font-medium text-ink">Also search</legend>
              {searchable.map((base) => (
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
              onChange={(event) => setRerank(event.target.checked)}
            />
            Re-rank the results
          </label>

          <label className="flex items-center gap-2 text-xs text-ink-2">
            <input
              type="checkbox"
              checked={explain}
              onChange={(event) => setExplain(event.target.checked)}
            />
            Show why each result matched
          </label>
        </div>
      )}

      {search.isError && (
        <p className="mt-3 text-sm text-danger-ink">
          {search.error instanceof Error ? search.error.message : 'Something went wrong.'}
        </p>
      )}

      {search.isSuccess && search.data && (
        <div className="mt-3">
          {matches.length === 0 ? (
            <p className="text-sm text-ink-3">No matches — try lowering the relevance floor.</p>
          ) : (
            <>
            {federated && <Contributions matches={matches} nameOf={nameOf} />}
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
                      ) : (
                        <span className="shrink-0 text-xs text-ink-3">
                          {maxScore > 0 ? Math.round((chunk.score / maxScore) * 100) : 0}% match
                        </span>
                      )}
                    </div>
                    <p
                      className={cn(
                        'mt-1.5 whitespace-pre-wrap text-sm text-ink-2',
                        !isOpen && 'line-clamp-6',
                      )}
                    >
                      <Highlighted text={chunk.text} query={query} />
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
          <UsedSummary used={search.data.used} nameOf={nameOf} />
        </div>
      )}
    </section>
  );
}
