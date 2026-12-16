/**
 * Shared pager, replacing "Load more" (mockup's `.pager`, decision 0c:
 * `‹ Prev  Next ›`, not numbered pages — both consumers are keyset-paginated
 * with no total, and an accurate `COUNT(*)` is exactly the query
 * `guardrail_events`'s month partitioning exists to avoid). Dumb and
 * stateless: the caller owns the cursor (`lib/ui/use-cursor-pager.ts`) and just
 * tells this component whether each direction currently goes anywhere.
 */

import { ChevronLeft, ChevronRight } from 'lucide-react';

import { cn } from '../../lib/ui/utils';
import { Button } from './button';

export interface PagerProps {
  onPrev: () => void;
  onNext: () => void;
  hasPrev: boolean;
  hasNext: boolean;
  loading?: boolean;
  /** The run drawer's scale — see `Table`'s density note. The drawer pays for
   *  this bar out of the same 300px the run itself is read in. */
  dense?: boolean;
  /** Drops the top border, for a foot that already has one of its own. */
  bare?: boolean;
}

export function Pager({ onPrev, onNext, hasPrev, hasNext, loading, dense, bare }: PagerProps) {
  const size = dense ? 'h-[22px] px-2 text-xs font-bold' : undefined;
  return (
    <div
      className={cn(
        'flex items-center justify-end',
        bare ? '' : 'border-t border-line',
        dense ? 'gap-1 px-2.5 py-1' : 'gap-1.5 px-4 py-2.5',
      )}
    >
      <Button
        variant="ghost"
        size="sm"
        className={size}
        onClick={onPrev}
        disabled={!hasPrev || loading}
      >
        <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
        Prev
      </Button>
      <Button
        variant="ghost"
        size="sm"
        className={size}
        onClick={onNext}
        disabled={!hasNext || loading}
      >
        Next
        <ChevronRight className="h-3.5 w-3.5" aria-hidden />
      </Button>
    </div>
  );
}
