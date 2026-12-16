import { ChevronRight } from 'lucide-react';
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { HTMLAttributes, ReactNode, TdHTMLAttributes, ThHTMLAttributes } from 'react';

import { cn } from '../../lib/ui/utils';
import { Button, type ButtonProps } from './button';
import { statusEdge, type EdgeTone } from './status-edge';
import { Timestamp } from './timestamp';
import { Tooltip } from './tooltip';

/* Meridian's `.table` as composable parts.
 *
 * Seventeen pages hand-rolled this markup with their own padding and their own
 * header size, which is how a "fixed" scale ends up with four header sizes in
 * one product. The parts are deliberately thin — a generic column-config table
 * would fight every listing that needs one bespoke cell, and every listing has
 * one.
 *
 * Status belongs on the row edge, not in a per-row badge (rule 05). The edge
 * is drawn by the row's *first cell*, not by the `<tr>`: a `::before` on a
 * `display: table-row` box is laid out as an anonymous table-cell, which shunts
 * every real cell one column to the right of its header. So `tone` goes on
 * `Td`/`TdTitle`, which are `display: table-cell` and position it correctly.
 */

/**
 * The panel a table sits in — owns the border, radius and horizontal scroll.
 *
 * And now says so. `overflow-x-auto` was correct and completely silent: under
 * macOS overlay scrollbars a table 324px wider than its panel showed no cue at
 * all, and four columns — including the row's actions menu — were unreachable
 * until someone happened to swipe sideways over it. Meridian's `.scroll-x` is
 * only `overflow-x: auto`; the affordance was never drawn.
 *
 * Two cues, because there are two kinds of person here. A fade on whichever
 * edge still has content behind it, which is what a mouse user reads; and
 * `tabIndex={0}` on the scroll container when — and only when — it actually
 * scrolls, which is what makes the hidden columns reachable from the keyboard
 * at all. Adding the tab stop unconditionally would put an empty stop in front
 * of every table in the product, so it tracks the measurement.
 */
export function TableFrame({
  className,
  children,
  label,
}: {
  className?: string;
  children: ReactNode;
  /** Names the scrollable region for screen readers. */
  label?: string;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState({ start: false, end: false });

  const measure = useCallback(() => {
    const el = scroller.current;
    if (!el) return;
    // 1px of slack: sub-pixel layout leaves scrollLeft a hair short of the end
    // on zoomed or fractional-DPI displays, and a fade that never quite goes
    // away is worse than no fade.
    const max = el.scrollWidth - el.clientWidth;
    setEdges({ start: el.scrollLeft > 1, end: max > 1 && el.scrollLeft < max - 1 });
  }, []);

  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    measure();
    el.addEventListener('scroll', measure, { passive: true });
    // Both boxes matter: the panel resizing, and the table inside it changing
    // width when rows filter down to a narrower set.
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    if (el.firstElementChild) observer.observe(el.firstElementChild);
    return () => {
      el.removeEventListener('scroll', measure);
      observer.disconnect();
    };
  }, [measure]);

  const scrollable = edges.start || edges.end;

  return (
    <div className={cn('relative rounded border border-line bg-surface', className)}>
      <div
        ref={scroller}
        className="overflow-x-auto rounded-[inherit]"
        tabIndex={scrollable ? 0 : undefined}
        role={scrollable && label ? 'region' : undefined}
        aria-label={scrollable && label ? label : undefined}
      >
        {children}
      </div>
      {edges.start && <ScrollFade side="start" />}
      {edges.end && <ScrollFade side="end" />}
    </div>
  );
}

/** The edge cue. `--surface` because that is what the fade resolves onto in
 *  both themes; the header row's `--nested` is 28px of the panel's height and
 *  not worth a second gradient. */
function ScrollFade({ side }: { side: 'start' | 'end' }) {
  return (
    <span
      aria-hidden
      className={cn(
        'pointer-events-none absolute inset-y-px w-8 rounded-[inherit]',
        side === 'end'
          ? 'right-px bg-gradient-to-l from-surface to-transparent'
          : 'left-px bg-gradient-to-r from-surface to-transparent',
      )}
    />
  );
}

/**
 * Density, as one decision the table makes for every cell in it.
 *
 * A table is not always on a page. The editor's run drawer is 300px of vertical
 * room shared with a canvas, and it already has a scale of its own — the
 * execution tree beside it runs 12px type on 26px rows. A page-scale table
 * dropped into that surface is not merely tall; it is a second type scale in a
 * panel you can see both halves of at once, which is what "the list and the run
 * look like different products" actually is.
 *
 * A context rather than a prop on each part, because `Th` and `Td` are written
 * by the call site and threading `dense` through forty cells is forty chances
 * to miss one — and one page-scale cell in a dense row is worse than no dense
 * mode at all. `<Table dense>` is the only place it is set.
 */
const TableDensity = createContext(false);

/** For the parts of a listing that sit outside `<Table>` — a toolbar, a pager —
 *  and want to match whatever density the table beside them is running. */
export function useTableDense() {
  return useContext(TableDensity);
}

export function Table({
  className,
  dense,
  ...props
}: HTMLAttributes<HTMLTableElement> & { dense?: boolean }) {
  return (
    <TableDensity.Provider value={Boolean(dense)}>
      <table
        className={cn('w-full border-collapse text-left', dense ? 'text-xs' : 'text-sm', className)}
        {...props}
      />
    </TableDensity.Provider>
  );
}

/** Header cell — the micro-label, same as every other label in the system. */
/** `numeric` right-aligns — the honest name, because a number column wants
 *  the alignment *and* the tabular figures, and never one without the other.
 *
 *  `fit` shrinks the column to its content and keeps it on one line. Put it on
 *  every short, bounded column — status, version, source, a count, a date, the
 *  actions — so the spare width goes to Name and Description, the two columns
 *  that can use it. Without it an auto-layout table hands every column a share:
 *  "Written here" sat in 440px while a date beside it wrapped to two lines and
 *  pushed the table past its frame. Set it on the `Th` *and* the column's `Td`s
 *  (the width is the header's; the no-wrap has to be the cells'). */
export function Th({
  className,
  numeric,
  fit,
  ...props
}: ThHTMLAttributes<HTMLTableCellElement> & { numeric?: boolean; fit?: boolean }) {
  const dense = useContext(TableDensity);
  return (
    <th
      className={cn(
        'border-b border-line bg-nested text-xs whitespace-nowrap text-ink-3 uppercase',
        // Dense borrows the run tree's own column head — 26px, 12px, bold at
        // 0.05em — so a table under that tree reads as the same surface.
        dense
          ? 'h-[26px] px-3 py-0 font-bold tracking-[0.05em]'
          : 'px-4 py-2.5 font-semibold tracking-[0.06em]',
        numeric ? 'text-right' : 'text-left',
        fit && 'w-px',
        className,
      )}
      {...props}
    />
  );
}

export function Tr({
  className,
  interactive,
  ...props
}: HTMLAttributes<HTMLTableRowElement> & { interactive?: boolean }) {
  return (
    <tr
      className={cn(
        'transition-colors last:[&>td]:border-b-0',
        interactive && 'cursor-pointer hover:bg-nested',
        className,
      )}
      {...props}
    />
  );
}

export function Td({
  className,
  numeric,
  fit,
  tone,
  ...props
}: TdHTMLAttributes<HTMLTableCellElement> & {
  numeric?: boolean;
  /** See `Th`'s `fit`. */
  fit?: boolean;
  tone?: EdgeTone;
}) {
  const dense = useContext(TableDensity);
  return (
    <td
      className={cn(
        'border-b border-line align-middle',
        // Dense lands a badge-bearing row at ~30px — the height the run tree
        // gives its own rows in expanded mode, so the drawer keeps one rhythm
        // whichever of its two views is up.
        dense ? 'py-1' : 'py-3',
        // `tone` also buys the 3px the edge occupies, so the text still starts
        // a full gutter from the cell's inside face and stays on the header's
        // grid — 16px at page scale, 12px dense.
        tone
          ? cn(dense ? 'pr-3 pl-[15px]' : 'pr-4 pl-[19px]', statusEdge(tone))
          : dense
            ? 'px-3'
            : 'px-4',
        numeric && 'text-right tabular-nums',
        fit && 'w-px whitespace-nowrap',
        className,
      )}
      {...props}
    />
  );
}

/**
 * A date column's cell — the one way a listing shows when something happened.
 *
 * Relative ("just now", "5 min ago", "3 h ago", then the locale's short date),
 * with the exact moment in the `<time>`'s tooltip. Tables used to pick their own:
 * half read "11/16/2026 10:22 AM", which wrapped in its column, and half "2 h
 * ago", so the same moment read two ways one page apart. `fit`, so it never
 * wraps; `—` (or `empty`) when there is no moment yet. Pair it with `<Th fit>`.
 */
export function TdDate({
  iso,
  now,
  empty = '—',
  className,
  ...props
}: Omit<TdHTMLAttributes<HTMLTableCellElement>, 'children'> & {
  iso: string | number | null | undefined;
  /** The reference moment (epoch ms), so a list re-renders on one clock. */
  now?: number;
  /** What an absent moment reads as. */
  empty?: ReactNode;
}) {
  return (
    <Td fit className={cn('text-ink-2', className)} {...props}>
      {iso == null || iso === '' ? empty : <Timestamp iso={iso} format="age" now={now} />}
    </Td>
  );
}

/** The emphasised first cell — the thing the row is about, and where the row's
 *  status edge is drawn. */
export function TdTitle({
  className,
  ...props
}: TdHTMLAttributes<HTMLTableCellElement> & { tone?: EdgeTone }) {
  return <Td className={cn('font-[560] text-ink', className)} {...props} />;
}

/**
 * The actions cell at the end of an interactive row.
 *
 * It exists for one line — `event.stopPropagation()`. Without it, opening the
 * row's overflow menu also fires the `<Tr interactive>`'s `onClick` and
 * navigates away from the row you were trying to act on. Twenty listing pages
 * are about to write this cell; this is the one that already remembers.
 */
export function RowActions({ children }: { children: ReactNode }) {
  return (
    <Td fit numeric onClick={(event) => event.stopPropagation()}>
      <div className="flex items-center justify-end gap-0.5">{children}</div>
    </Td>
  );
}

/**
 * The chevron that opens a row's children (a parent workflow's sub-workflows,
 * a chat's turns). It sits **inside the name cell, after the name**, never in
 * a column of its own. A leading Expand column was 32px of blank on every row
 * with nothing to expand, so /flows and /runs began their names a gutter to the
 * right of every other table in the product.
 *
 * Always visible and ≥44px on a coarse pointer: it is the only way to reach a
 * child row. It stops the click so the `<Tr interactive>` does not navigate.
 */
export function RowExpander({
  expanded,
  label,
  onToggle,
  className,
}: {
  expanded: boolean;
  /** The accessible name: say what opens ("Show the 3 turns of this chat"). */
  label: string;
  onToggle: () => void;
  className?: string;
}) {
  return (
    <button
      type="button"
      aria-expanded={expanded}
      aria-label={label}
      onClick={(event) => {
        event.stopPropagation();
        onToggle();
      }}
      className={cn(
        'group/expander flex shrink-0 items-center justify-center rounded-full p-0.5 pointer-coarse:size-11',
        className,
      )}
    >
      {/* The same 16px soft disc as the D / P status marks it sits beside,
          so the name's trailing icons read as one set. */}
      <span
        aria-hidden
        className={cn(
          'inline-grid h-4 w-4 place-items-center rounded-full bg-neutral-soft text-neutral-ink',
          '[box-shadow:inset_0_0_0_1px_color-mix(in_srgb,currentColor_32%,transparent)]',
          'transition-colors group-hover/expander:bg-hover group-hover/expander:text-ink',
        )}
      >
        <ChevronRight
          strokeWidth={3}
          className={cn(
            'h-2.5 w-2.5 transition-transform duration-short ease-standard',
            expanded && 'rotate-90',
          )}
        />
      </span>
    </button>
  );
}

/**
 * One action inside a `RowActions` cell, drawn as an icon.
 *
 * Row actions were written as ghost buttons carrying their label in text —
 * "Edit", "Remove", "Test", "Edit & embed" — so the last column was as wide as
 * its longest word, four of them in a row read as a sentence, and Remove sat
 * at the same weight as Edit with nothing but the word to tell them apart. The
 * icon says it in a fixed 28px square, which is also what lets the same cell
 * hold one action or four without the column moving.
 *
 * **`label` is required.** An icon with no accessible name is a button a
 * screen reader announces as "button", and a pointer user has to click to
 * identify. It becomes the accessible name *and* the `Tooltip` text, so the
 * word is still there for anyone who wants it — it just isn't taking up a
 * column any more.
 *
 * The tooltip is the real `Tooltip`, not the native `title` this shipped with:
 * `title` waits about a second, renders in the OS chrome rather than the
 * product's, and cannot be styled or read by a design review. It is portalled,
 * which is what lets it escape `TableFrame`'s `overflow-x: auto`.
 */
export function RowActionButton({
  label,
  icon,
  danger,
  className,
  ...props
}: Omit<ButtonProps, 'variant' | 'size' | 'children' | 'aria-label' | 'title'> & {
  label: string;
  icon: ReactNode;
  /** Destructive tint. The icon alone shouldn't be the only signal — these all
   *  open a `ConfirmDialog` that names what is about to go. */
  danger?: boolean;
}) {
  return (
    <Tooltip content={label}>
      <Button
        variant="icon"
        size="sm"
        aria-label={label}
        icon={icon}
        className={cn(
          danger && 'text-danger-ink hover:bg-danger-soft hover:text-danger-ink',
          className,
        )}
        {...props}
      />
    </Tooltip>
  );
}

/**
 * A table-shaped loading state, for the listings whose result is a table.
 *
 * Nine pages rendered `<p>Loading…</p>` here — a single grey line where a table
 * is about to be, so the page reflows the moment it arrives and, until then,
 * says nothing about what is coming. `EntityCardSkeleton` already covers the
 * card listings; this is its table half, and lives beside the table it stands
 * in for so the two cannot drift.
 *
 * `aria-hidden`: a screen reader gets the busy state from the live region the
 * page already has, and a grid of empty boxes read aloud is noise.
 */
export function TableSkeleton({
  rows = 5,
  columns = 4,
  dense,
  className,
}: {
  rows?: number;
  columns?: number;
  /** Match a `<Table dense>` — otherwise the placeholder is a taller table than
   *  the one that replaces it, and the surface jumps when the data lands. */
  dense?: boolean;
  className?: string;
}) {
  return (
    <div
      aria-hidden
      className={cn('overflow-hidden rounded border border-line bg-surface', className)}
    >
      <div
        className={cn(
          'flex border-b border-line',
          dense ? 'gap-3 px-3 py-1.5' : 'gap-4 px-4 py-2.5',
        )}
      >
        {Array.from({ length: columns }, (_, column) => (
          <div key={column} className="h-3 flex-1 animate-pulse rounded-sm bg-surface-2" />
        ))}
      </div>
      {Array.from({ length: rows }, (_, row) => (
        <div
          key={row}
          className={cn(
            'flex border-b border-line last:border-b-0',
            dense ? 'gap-3 px-3 py-2' : 'gap-4 px-4 py-3.5',
          )}
        >
          {Array.from({ length: columns }, (_, column) => (
            <div
              key={column}
              // The first cell is the one the row is about, so it reads wider —
              // a grid of identical bars looks like a loading spinner, not like
              // the table it is standing in for.
              className={cn(
                'h-3.5 animate-pulse rounded-sm bg-surface-2',
                column === 0 ? 'flex-[1.6]' : 'flex-1',
              )}
            />
          ))}
        </div>
      ))}
    </div>
  );
}
