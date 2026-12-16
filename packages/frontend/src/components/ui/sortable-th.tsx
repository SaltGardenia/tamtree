/**
 * A `<th>` that doubles as a sort toggle. It only reports the click: the
 * caller owns the click cycle (`useListState`'s `toggleSort`).
 *
 * Built on `Th` rather than hand-rolling the header markup: it arrived from a
 * parallel branch written against the `<th className="px-6 py-2.5">` that
 * every listing used to hand-roll, and the Meridian migration replaced those
 * with the `DataTable` parts. One header treatment, so a sortable column and a
 * plain one cannot drift apart.
 */

import { ChevronDown, ChevronUp, ChevronsUpDown } from 'lucide-react';

import type { SortState } from '../../lib/ui/compare';
import { cn } from '../../lib/ui/utils';
import { Th } from './data-table';

export function SortableTh<K extends string>({
  label,
  sortKey,
  sort,
  onSort,
  numeric = false,
  fit = false,
}: {
  label: string;
  sortKey: K;
  sort: SortState<K> | null;
  onSort: (key: K) => void;
  /** Matches `Th`/`Td` — right-aligned, for a column of figures. */
  numeric?: boolean;
  /** Matches `Th`/`Td` — shrinks the column to its content. */
  fit?: boolean;
}) {
  const active = sort?.key === sortKey;
  const Icon = active ? (sort.direction === 'asc' ? ChevronUp : ChevronDown) : ChevronsUpDown;
  return (
    // `aria-sort` belongs on the header cell, not on the button inside it —
    // it is only meaningful on an element with the columnheader role.
    <Th
      numeric={numeric}
      fit={fit}
      aria-sort={active ? (sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}
    >
      <button
        type="button"
        aria-label={`Sort by ${label}`}
        onClick={() => onSort(sortKey)}
        className={cn(
          'inline-flex items-center gap-1 uppercase transition-colors hover:text-ink',
          active ? 'text-ink' : 'text-ink-3',
          numeric && 'flex-row-reverse',
        )}
      >
        {label}
        <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden />
      </button>
    </Th>
  );
}
