import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/* Meridian's empty state: a 44px icon tile, a title, at most 44ch of
   explanation, then the action.

   The four list states are deliberately *different* copy, not one component
   with a swapped string — "No agents yet" teaches what an agent is and offers
   to make one; "No agents match 'escalat'" names the search and the filters
   still narrowing it, and offers to clear them. Shipping only the happy state
   is the most common way a screen fails in production, and shipping one empty
   state for both cases is the second. */
export interface EmptyStateProps {
  /** Decoration only — the title carries the meaning. */
  icon?: LucideIcon;
  title: ReactNode;
  detail?: ReactNode;
  action?: ReactNode;
  /** Dashed border for a genuinely empty container; plain for "no results". */
  variant?: 'empty' | 'results';
  /** The run drawer's scale — see `Table`'s density note. 96px of vertical
   *  padding is a page's answer; in a 300px drawer it pushes the sentence that
   *  explains the emptiness out of sight. */
  dense?: boolean;
  className?: string;
}

export function EmptyState({
  icon: Icon,
  title,
  detail,
  action,
  variant = 'empty',
  dense,
  className,
}: EmptyStateProps) {
  return (
    <div
      className={cn(
        'flex flex-col items-center justify-center rounded border bg-surface text-center',
        dense ? 'px-4 py-6' : 'px-6 py-12',
        variant === 'empty' ? 'border-dashed border-line-2' : 'border-line',
        className,
      )}
    >
      {Icon && (
        <span
          aria-hidden
          className={cn(
            'grid place-items-center rounded-md bg-surface-2 text-ink-3',
            dense ? 'mb-2 size-8' : 'mb-4 size-11',
          )}
        >
          <Icon size={dense ? 16 : 20} strokeWidth={1.6} />
        </span>
      )}
      <p className={cn('font-[580] text-ink', dense ? 'text-sm' : 'text-base')}>{title}</p>
      {detail && (
        <p className={cn('mt-1 max-w-[44ch] text-ink-3', dense ? 'text-xs' : 'mt-1.5 text-sm')}>
          {detail}
        </p>
      )}
      {action && (
        <div className={cn('flex items-center gap-2.5', dense ? 'mt-2.5' : 'mt-4')}>{action}</div>
      )}
    </div>
  );
}
