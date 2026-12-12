/**
 * How one knowledge search ran: the questions it searched as, the settings it
 * used, what ran short, and its stages. Shared by the playground, which runs a
 * search, and the run trace's retrieval card (5.6), which shows one an agent
 * ran, so the two describe a search in the same words.
 */

import {
  distanceMetricLabel,
  NEIGHBOR_RADIUS_LABEL,
  RETRIEVER_MODE_LABEL,
  type RetrieverMode,
  type SearchStageTrace,
  type SearchUsedConfig,
} from '../../lib/knowledge';
import { degradedNotice } from '../../lib/vectorStores';

/** Plain names for the stages a search runs through (D1), in the trace. */
export const STAGE_LABEL: Record<string, string> = {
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

/** F3: the questions actually searched — the one asked, plus any rewrites the
 *  knowledge base's query pipeline produced. Nothing when it searched as asked. */
export function SearchedAs({ stages }: { stages: SearchStageTrace[] }) {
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

/** F3: how the search ran, stage by stage — "why did I get these results" is
 *  usually answered by which stage dropped or reordered what. */
export function StageTrace({ stages }: { stages: SearchStageTrace[] }) {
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

export function UsedSummary({
  used,
  nameOf,
}: {
  used: SearchUsedConfig;
  nameOf: (kbId: string) => string;
}) {
  // P8.2 (D-K12) and B3/D2: what ran short, said out loud — a hybrid search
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
