/**
 * StatStrip — the responsive row of stat tiles every dashboard-shaped page
 * needs. `DashboardPage.tsx`'s hand-rolled grid class,
 * lifted so it stops being copied.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { Button } from './button';
import { StatTileInStripContext } from './stat-tile';

export interface StatStripProps {
  items?: ReactNode[];
  className?: string;
  children?: ReactNode;
  /**
   * The query behind the tiles failed. The tiles still render (each shows
   * `—`, never a fabricated `0`) and one line under the row says so,
   * with a single Retry: four tiles fed by one fetch fail together, so they
   * get one recovery action, not four.
   */
  error?: { onRetry: () => void; retrying?: boolean };
}

export function StatStrip({ items, className, children, error }: StatStripProps) {
  /* One bordered row with hairline dividers, not four
     floating cards. The dividers are the `bg-line` showing through a 1px
     gap, which draws them correctly in every column count. Below `lg` the
     tiles sit 2×2 (four stacked tiles filled a phone's first screen before
     any record); an odd last tile spans the row so no empty cell shows the
     line colour. From `lg` every tile shares one row, whatever the count. */
  const grid = (
    <div
      className={cn(
        'grid grid-cols-2 gap-px overflow-hidden rounded border border-line bg-line',
        '[&>*:last-child:nth-child(odd)]:col-span-2',
        'lg:auto-cols-fr lg:grid-flow-col lg:grid-cols-none lg:[&>*:last-child:nth-child(odd)]:col-span-1',
        !error && className,
      )}
    >
      <StatTileInStripContext.Provider value>{items ?? children}</StatTileInStripContext.Provider>
    </div>
  );
  if (!error) return grid;
  return (
    <div className={className}>
      {grid}
      <p role="alert" className="mt-2 flex items-center gap-2 text-sm text-ink-3">
        Couldn’t load these numbers.
        <Button variant="ghost" size="sm" loading={error.retrying} onClick={error.onRetry}>
          Retry
        </Button>
      </p>
    </div>
  );
}
