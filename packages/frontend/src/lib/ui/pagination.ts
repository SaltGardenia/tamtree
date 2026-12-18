/**
 * Numbered-pagination maths, kept out of the component so it can be tested
 * without mounting anything.
 *
 * `Pager` (keyset, `‹ Prev  Next ›`) deliberately has no page numbers: its
 * consumers page a server-side set with no honest total. This is the other
 * case — a set already held in memory, where the total is a fact rather than a
 * `COUNT(*)` nobody wants to run. See `components/ui/pagination.tsx`.
 */

/** Marks an elision in the page window. */
export const ELLIPSIS = null;

/**
 * The page numbers to render, with `null` where numbers were elided.
 *
 * Always shows the first and last page, plus `span` neighbours either side of
 * the current one. The width is **stable** — a window that grows and shrinks as
 * you page through it makes the Next button move under the cursor, so the ends
 * borrow whatever the other side doesn't need.
 */
export function pageWindow(page: number, pageCount: number, span = 1): (number | null)[] {
  if (pageCount <= 0) return [];

  const current = clampPage(page, pageCount);
  // first + last + current + span either side + two possible ellipses
  const slots = span * 2 + 5;
  if (pageCount <= slots) return range(1, pageCount);

  // Borrow from the side that isn't elided, so the row keeps one width.
  const nearStart = current <= span + 3;
  const nearEnd = current >= pageCount - (span + 2);

  if (nearStart) return [...range(1, span * 2 + 3), ELLIPSIS, pageCount];
  if (nearEnd) return [1, ELLIPSIS, ...range(pageCount - (span * 2 + 2), pageCount)];
  return [1, ELLIPSIS, ...range(current - span, current + span), ELLIPSIS, pageCount];
}

/**
 * The 1-based inclusive record range on the current page — the `41–60` in
 * "Showing 41–60 of 237". `to` is clamped to `total`, because the last page is
 * usually short and claiming otherwise is a lie about data the user can count.
 */
export function pageRange(
  page: number,
  pageSize: number,
  total: number,
): { from: number; to: number } {
  if (total <= 0 || pageSize <= 0) return { from: 0, to: 0 };
  const current = clampPage(page, pageCountOf(total, pageSize));
  const from = (current - 1) * pageSize + 1;
  return { from, to: Math.min(current * pageSize, total) };
}

/** Total pages for a set — at least 1, so an empty list still has a page 1. */
export function pageCountOf(total: number, pageSize: number): number {
  if (pageSize <= 0) return 1;
  return Math.max(1, Math.ceil(total / pageSize));
}

/** The slice on the current page. Out-of-range pages clamp rather than blank. */
export function pageSlice<T>(items: readonly T[], page: number, pageSize: number): T[] {
  if (pageSize <= 0) return [...items];
  const current = clampPage(page, pageCountOf(items.length, pageSize));
  const start = (current - 1) * pageSize;
  return items.slice(start, start + pageSize);
}

/**
 * Keeps a page number inside the set. Filtering a list shrinks `pageCount`
 * under a page the user is already on; clamping is what stops that showing an
 * empty results panel over a non-empty list.
 */
export function clampPage(page: number, pageCount: number): number {
  if (!Number.isFinite(page)) return 1;
  return Math.min(Math.max(Math.trunc(page), 1), Math.max(pageCount, 1));
}

function range(from: number, to: number): number[] {
  return Array.from({ length: to - from + 1 }, (_, i) => from + i);
}
