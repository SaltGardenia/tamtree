/* The listing pipeline: filter, float the pins, sort, then page.
 *
 * Every listing does these four steps in this order, and the order is the
 * whole point. Pinning reorders *within* the current sort rather than instead
 * of it — partition the filtered set, sort each half, concatenate — so a pin
 * never changes membership, only position. Filters still apply to pinned
 * records; a pinned record that does not match is hidden like any other.
 *
 * The step pages actually get wrong is the last one. Filtering can shrink the
 * set under the page you are standing on, and page 4 of a set that now has two
 * pages renders an empty panel over a non-empty list. `clampPage` is the fix
 * and this returns the clamped value, so a caller cannot forget to apply it.
 *
 * Deliberately not folded in:
 *   - **Tab counts.** They read the *unfiltered* array, so a tab's number does
 *     not move as you type in the search box. Different input, different rule.
 *   - **Where the sort comes from.** One sort per list (`useListState`), set
 *     by the Sort chip or a header click, passed in as `compare`
 *     (`lib/ui/compare.ts`). A header never re-sorts just the current page.
 *   - **The search predicate.** Every record kind searches different fields;
 *     that belongs in the caller's `match`, next to the fields it knows about.
 *
 * Folding those in produces a twelve-prop hook nobody reads.
 */

import { useMemo } from 'react';

import { clampPage, pageCountOf, pageSlice } from './pagination';

export interface ListPipelineOptions<T> {
  id: (item: T) => string;
  /** The caller closes over search, chips and tab. */
  match: (item: T) => boolean;
  /** The caller closes over the current sort. */
  compare: (a: T, b: T) => number;
  pinned: ReadonlySet<string>;
  page: number;
  pageSize: number;
}

export interface ListPipelineResult<T> {
  /** Everything matching, pins first, in sort order — what both views read. */
  visible: T[];
  /** Just the current page of `visible`. */
  pageRows: T[];
  /** The page actually shown, clamped into range. */
  page: number;
  pageCount: number;
  /** How many records matched, for `Pagination`'s summary. */
  total: number;
}

export function listPipeline<T>(
  items: readonly T[],
  { id, match, compare, pinned, page, pageSize }: ListPipelineOptions<T>,
): ListPipelineResult<T> {
  const filtered = items.filter(match);

  // Partition, sort each half, concatenate — pinning changes order, never
  // membership, and never the ordering *within* each half.
  const pins: T[] = [];
  const rest: T[] = [];
  for (const item of filtered) (pinned.has(id(item)) ? pins : rest).push(item);
  pins.sort(compare);
  rest.sort(compare);
  const visible = [...pins, ...rest];

  const total = visible.length;
  const pageCount = pageCountOf(total, pageSize);
  const current = clampPage(page, pageCount);

  return { visible, pageRows: pageSlice(visible, current, pageSize), page: current, pageCount, total };
}

/** `listPipeline` memoised. The caller controls identity through its callbacks. */
export function useListPipeline<T>(
  items: readonly T[],
  options: ListPipelineOptions<T>,
): ListPipelineResult<T> {
  const { id, match, compare, pinned, page, pageSize } = options;
  return useMemo(
    () => listPipeline(items, { id, match, compare, pinned, page, pageSize }),
    [items, id, match, compare, pinned, page, pageSize],
  );
}
