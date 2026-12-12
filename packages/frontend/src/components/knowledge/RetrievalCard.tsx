/**
 * Knowledge indexing 5.6: one search an agent ran, in the run trace.
 *
 * The trace used to show a knowledge search as 500 characters of raw JSON.
 * This reads the structured digest the `observe` event carries instead: what
 * was asked, of which bases, what came back (each passage's citation number,
 * document and score), and how the search ran, in the same words the
 * playground uses. It is there whatever the capture setting, because it holds
 * the search's shape and never passage text.
 */

import { Link } from 'react-router';

import type { RetrievalDigest } from '../../lib/retrieval';
import { UsedSummary } from './SearchUsed';

const score = new Intl.NumberFormat('en', { maximumFractionDigits: 3 });

export function RetrievalCard({ digest }: { digest: RetrievalDigest }) {
  const nameOf = (kbId: string) =>
    digest.kbs.find((kb) => kb.id === kbId)?.name || 'A knowledge base';
  const several = digest.kbs.length > 1;
  const onlyKb = digest.kbs.length === 1 ? digest.kbs[0].id : null;
  const found = digest.hits.filter((hit) => !hit.is_context).length;
  return (
    <div className="flex flex-col gap-1" data-testid="retrieval-card">
      <p className="text-xs text-ink-3">
        {found === 0
          ? 'Found nothing.'
          : `Found ${found} passage${found === 1 ? '' : 's'}.`}
      </p>
      {digest.hits.length > 0 && (
        <ol className="flex flex-col gap-0.5 text-sm" aria-label="Passages found">
          {digest.hits.map((hit, index) => {
            const kbId = hit.kb_id ?? onlyKb;
            const label = hit.title || 'Untitled document';
            return (
              <li key={hit.chunk_id ?? index} className="flex min-w-0 items-baseline gap-2">
                <span className="w-8 shrink-0 text-right font-mono text-xs text-ink-3 tabular-nums">
                  {hit.n !== undefined ? `[${hit.n}]` : ''}
                </span>
                {kbId ? (
                  <Link
                    to={`/knowledge/${kbId}`}
                    className="min-w-0 truncate text-ink hover:underline"
                    title={label}
                  >
                    {label}
                  </Link>
                ) : (
                  <span className="min-w-0 truncate text-ink">{label}</span>
                )}
                {hit.page !== undefined && <span className="shrink-0 text-xs text-ink-3">p. {hit.page}</span>}
                {several && kbId && (
                  <span className="shrink-0 truncate text-xs text-ink-3">{nameOf(kbId)}</span>
                )}
                {hit.is_context && <span className="shrink-0 text-xs text-ink-3">context</span>}
                {hit.score !== undefined && (
                  <span className="ml-auto shrink-0 text-xs text-ink-3 tabular-nums">
                    {score.format(hit.score)}
                  </span>
                )}
              </li>
            );
          })}
        </ol>
      )}
      <UsedSummary used={digest.used} nameOf={nameOf} />
    </div>
  );
}
