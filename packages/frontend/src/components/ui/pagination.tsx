/**
 * Numbered pagination — the second of two pagers, not a replacement for the first.
 *
 * `pager.tsx` records why it has no page numbers: its consumers are keyset-
 * paginated with no total, and an accurate `COUNT(*)` is exactly the query
 * `guardrail_events`'s month partitioning exists to avoid. That reasoning still
 * holds, and `Pager` is unchanged.
 *
 * This component is for the other case, which is the common one in this app: a
 * **known, finite** set the client already holds in memory. Every listing here
 * fetches the whole workspace and filters it client-side, so the total is a
 * fact about an array rather than a query nobody wants to run — and when the
 * total is honest, page numbers are the better control, because "go back to
 * where I was" is one click instead of six.
 *
 * The distinction is the API: `Pager` asks whether each direction goes
 * anywhere; this asks which page you are on out of how many. If you cannot
 * answer the second question truthfully, you want `Pager`.
 */

import { ChevronLeft, ChevronRight } from 'lucide-react';

import { cn } from '../../lib/ui/utils';
import { clampPage, pageRange, pageWindow } from '../../lib/ui/pagination';

export interface PaginationProps {
  /** 1-based. Out-of-range values clamp rather than blanking the list. */
  page: number;
  pageCount: number;
  onPageChange: (page: number) => void;
  /** Total records. Omit and the count line is omitted with it — never a guess. */
  total?: number;
  /** Page size, for the count line. Ignored unless `total` is given. */
  pageSize?: number;
  /** How many neighbours to show either side of the current page. */
  span?: number;
  loading?: boolean;
  className?: string;
}

const CELL =
  'grid h-7 min-w-7 place-items-center rounded-btn border px-1.5 text-sm tabular-nums transition-[background-color,border-color,color]';

// --line-2 rather than --line: these are controls you press, which WCAG 1.4.11
// holds to 3:1 against the surface behind them. Same call as FilterChip.
const REST = 'border-line-2 bg-surface text-ink-2 hover:border-line-strong hover:text-ink';
const CURRENT = 'border-brand bg-brand-soft text-brand-ink font-[620]';
const OFF = 'border-transparent text-ink-3 opacity-50';

export function Pagination({
  page,
  pageCount,
  onPageChange,
  total,
  pageSize,
  span = 1,
  loading,
  className,
}: PaginationProps) {
  const current = clampPage(page, pageCount);
  const pages = pageWindow(current, pageCount, span);

  const counted = total !== undefined && pageSize !== undefined && total > 0;
  const { from, to } = counted
    ? pageRange(current, pageSize, total)
    : { from: 0, to: 0 };

  // A single page is not pagination, and an empty set has nothing to count.
  // Rendering a lone disabled "1" is chrome that says nothing, so with neither
  // a count line nor a second page the whole control stands down.
  if (!counted && pageCount <= 1) return null;

  const go = (next: number) => {
    const target = clampPage(next, pageCount);
    if (target !== current) onPageChange(target);
  };

  return (
    <nav
      aria-label="Pagination"
      className={cn(
        'flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-line px-4 py-2.5',
        className,
      )}
    >
      {counted && (
        <p className="text-xs text-ink-3 tabular-nums">
          Showing {from}–{to} of {total}
        </p>
      )}

      {pageCount > 1 && (
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            aria-label="Previous page"
            disabled={current <= 1 || loading}
            onClick={() => go(current - 1)}
            className={cn(CELL, current <= 1 || loading ? OFF : REST)}
          >
            <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
          </button>

          {pages.map((entry, index) =>
            entry === null ? (
              // Not a button and not focusable — tabbing through an elision
              // that does nothing is a trap with no exit.
              <span
                key={`gap-${index}`}
                aria-hidden
                className="grid h-7 w-5 place-items-center text-sm text-ink-3"
              >
                …
              </span>
            ) : (
              <button
                key={entry}
                type="button"
                aria-label={`Page ${entry}`}
                aria-current={entry === current ? 'page' : undefined}
                disabled={loading}
                onClick={() => go(entry)}
                className={cn(CELL, entry === current ? CURRENT : REST)}
              >
                {entry}
              </button>
            ),
          )}

          <button
            type="button"
            aria-label="Next page"
            disabled={current >= pageCount || loading}
            onClick={() => go(current + 1)}
            className={cn(CELL, current >= pageCount || loading ? OFF : REST)}
          >
            <ChevronRight className="h-3.5 w-3.5" aria-hidden />
          </button>
        </div>
      )}
    </nav>
  );
}
