/**
 * CardGrid — the responsive card layout every listing page needs.
 * `auto-fill` + `minmax`, not hard breakpoints: `AssetsPage.tsx` already
 * used this pattern and it's the better one — cards fill the row at whatever
 * width the shell gives them, no `sm:`/`lg:` column-count guessing.
 */

import type { CSSProperties, ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export interface CardGridProps {
  /** Minimum card width before the grid wraps to fewer columns. */
  minWidth?: string;
  className?: string;
  children: ReactNode;
}

export function CardGrid({ minWidth = '19rem', className, children }: CardGridProps) {
  return (
    <div
      className={cn('grid grid-cols-[repeat(auto-fill,minmax(var(--min),1fr))] gap-4', className)}
      style={{ '--min': minWidth } as CSSProperties}
    >
      {children}
    </div>
  );
}
