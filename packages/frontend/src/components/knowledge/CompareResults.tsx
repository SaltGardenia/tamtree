/**
 * Knowledge indexing 4.8 (4.7's A/B columns, in the playground): the same
 * question searched two ways, side by side. Each column is a ranked list of
 * documents and scores; a passage's move between them is marked, and one
 * that only one search found says so. Scores are only compared within a
 * column, since two search modes score on different scales.
 */

import type { SearchChunk } from '../../lib/knowledge';
import { cn } from '../../lib/utils';

function Column({
  label,
  chunks,
  other,
}: {
  label: string;
  chunks: SearchChunk[];
  other: SearchChunk[];
}) {
  const rankIn = new Map(other.map((chunk, index) => [chunk.id, index + 1]));
  return (
    <section className="min-w-0 rounded border border-line-2 p-3" aria-label={label}>
      <h3 className="mb-2 text-sm font-semibold text-ink">{label}</h3>
      {chunks.length === 0 ? (
        <p className="text-sm text-ink-3">Found nothing.</p>
      ) : (
        <ol className="flex flex-col gap-1.5">
          {chunks.map((chunk, index) => {
            const rank = index + 1;
            const there = rankIn.get(chunk.id);
            const move =
              there === undefined
                ? 'Only here'
                : there === rank
                  ? null
                  : there > rank
                    ? `Up from ${there}`
                    : `Down from ${there}`;
            return (
              <li key={chunk.id} className="flex min-w-0 items-baseline gap-2 text-sm">
                <span className="w-5 shrink-0 text-right text-xs text-ink-3 tabular-nums">{rank}.</span>
                <span className="min-w-0 flex-1 truncate text-ink" title={chunk.text}>
                  {chunk.document_title || 'Untitled document'}
                </span>
                {move && (
                  <span
                    className={cn(
                      'shrink-0 text-xs',
                      there === undefined ? 'text-brand-ink' : 'text-ink-3',
                    )}
                  >
                    {move}
                  </span>
                )}
                <span className="shrink-0 text-xs text-ink-3 tabular-nums">
                  {chunk.score.toFixed(3)}
                </span>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

export function CompareResults({
  a,
  b,
  labelA,
  labelB,
}: {
  a: SearchChunk[];
  b: SearchChunk[];
  labelA: string;
  labelB: string;
}) {
  const matchesA = a.filter((chunk) => !chunk.is_context);
  const matchesB = b.filter((chunk) => !chunk.is_context);
  const shared = matchesA.filter((chunk) => matchesB.some((other) => other.id === chunk.id)).length;
  return (
    <div className="mt-4 flex flex-col gap-2" data-testid="compare-results">
      <p className="text-xs text-ink-3">
        {shared} of the passages are in both. Scores are compared only within a column.
      </p>
      <div className="grid grid-cols-1 gap-3 @[640px]/test:grid-cols-2">
        <Column label={labelA} chunks={matchesA} other={matchesB} />
        <Column label={labelB} chunks={matchesB} other={matchesA} />
      </div>
    </div>
  );
}
