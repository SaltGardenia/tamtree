/**
 * FilterBar — a listing's filter chips, always in view, inline in the toolbar.
 *
 * It replaced a `Filters` disclosure (a button with an active-count badge that
 * revealed a second row of chips): a filter you have to open something to see
 * is one people forget is narrowing the list. See `FilterBar` below.
 */

import { X } from 'lucide-react';
import { useState, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { Button } from './button';
import { FilterChip } from './filter-chip';

export interface MoreFilter {
  /** Stable key — also what the `+ Filter` menu item selects. */
  id: string;
  /** The dimension, as the `+ Filter` menu lists it ("Checks"). */
  label: string;
  /** Whether it currently narrows the list. An active filter is always shown. */
  active: boolean;
  /** Puts the filter back to its resting value — the chip's ✕ calls it. */
  onRemove: () => void;
  /** The filter's own `FilterChip`. */
  chip: ReactNode;
}

export interface FilterBarProps {
  /** Renders `Clear filters` after the chips when given. Omit when nothing is active. */
  onClear?: () => void;
  /** The pinned `FilterChip`s — the page's one or two most-used dimensions,
   *  always shown. */
  children: ReactNode;
  /** Every other dimension. Each is a chip only while it is active or was just
   *  added; the rest wait in the `+ Filter` menu. */
  more?: MoreFilter[];
  /** The run drawer's scale — pass `dense` to its chips too. */
  dense?: boolean;
  className?: string;
}

/**
 * FilterBar — the always-visible filter chips of a listing page.
 *
 * Goes in `ListToolbar`'s `children` slot, so the chips sit in the run of
 * toolbar between the search box and the view/sort controls — space the row
 * already spends — rather than behind a disclosure button in a second row.
 *
 * It holds its width however many dimensions a page has: the pinned chips
 * (`children`) are always shown, the rest (`more`) are offered by a `+ Filter`
 * chip and join the row only once picked — with a ✕ to send them back. An
 * active filter is never in the menu, so nothing that narrows the list is out
 * of sight and no count is needed.
 */
export function FilterBar({ onClear, children, more = [], dense, className }: FilterBarProps) {
  const [added, setAdded] = useState<ReadonlySet<string>>(() => new Set());
  const shown = more.filter((filter) => filter.active || added.has(filter.id));
  const offered = more.filter((filter) => !filter.active && !added.has(filter.id));
  const drop = (id: string) =>
    setAdded((prev) => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  return (
    <div
      role="group"
      aria-label="Filters"
      className={cn('flex flex-wrap items-center', dense ? 'gap-1.5' : 'gap-2', className)}
    >
      {children}
      {shown.map((filter) => (
        <span key={filter.id} className="inline-flex items-center gap-0.5">
          {filter.chip}
          <button
            type="button"
            aria-label={`Remove ${filter.label} filter`}
            className={cn(
              'grid place-items-center rounded-full text-ink-3 transition-colors duration-[var(--fast)] hover:bg-surface-2 hover:text-ink',
              dense ? 'h-5 w-5' : 'h-6 w-6',
            )}
            onClick={() => {
              filter.onRemove();
              drop(filter.id);
            }}
          >
            <X className={dense ? 'h-3 w-3' : 'h-3.5 w-3.5'} aria-hidden />
          </button>
        </span>
      ))}
      {offered.length > 0 && (
        <FilterChip
          dense={dense}
          label="+ Filter"
          options={offered.map((filter) => ({ value: filter.id, label: filter.label }))}
          onSelect={(id) => setAdded((prev) => new Set(prev).add(id))}
        />
      )}
      {onClear && (
        <Button
          size="sm"
          variant="ghost"
          className={cn(dense && 'h-[22px] px-2 text-xs font-bold')}
          onClick={() => {
            onClear();
            setAdded(new Set());
          }}
        >
          Clear filters
        </Button>
      )}
    </div>
  );
}
