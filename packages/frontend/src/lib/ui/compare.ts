/**
 * Sort state and the comparator rules every listing shares.
 *
 * One active sort per list, `{ key, direction }`. The table's headers and the
 * Sort chip are two controls over the same value, so the card and table views
 * can never disagree about order.
 *
 * The rules here are the ones that drift when each page writes its own
 * `switch (sort)`:
 *   - **Empty values go last in both directions.** A flow that has never run
 *     has no "last run"; flipping to ascending must not float every never-run
 *     flow to the top.
 *   - **Text compares the way people read it**: case-insensitive, and with
 *     numeric runs compared as numbers, so "Flow 10" follows "Flow 9".
 *   - **A stable tiebreak** (by the caller's `tiebreak`, usually name then id),
 *     so rows with equal values don't swap places between renders.
 *
 * The URL form is JSON:API's: `name` is ascending, `-updated` descending.
 */

export type SortDirection = 'asc' | 'desc';

export interface SortState<K extends string> {
  key: K;
  direction: SortDirection;
}

/** What an accessor may return. `null`/`undefined`/`NaN`/`''` read as empty. */
export type SortValue = string | number | null | undefined;

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

function isEmpty(value: SortValue): value is null | undefined | '' {
  return value === null || value === undefined || value === '' || Number.isNaN(value);
}

/** Compare two values in `direction`, empty values last either way. */
export function compareValues(a: SortValue, b: SortValue, direction: SortDirection): number {
  const aEmpty = isEmpty(a);
  const bEmpty = isEmpty(b);
  if (aEmpty || bEmpty) return aEmpty === bEmpty ? 0 : aEmpty ? 1 : -1;
  const factor = direction === 'asc' ? 1 : -1;
  if (typeof a === 'string' && typeof b === 'string') return factor * collator.compare(a, b);
  if (typeof a === 'number' && typeof b === 'number') return factor * (a - b);
  // Mixed types: a page bug, but never throw from a sort. Compare as text.
  return factor * collator.compare(String(a), String(b));
}

/** Plain text comparison with the shared collator: the usual tiebreak base. */
export function compareText(a: string, b: string): number {
  return collator.compare(a, b);
}

/**
 * A comparator on one accessor, falling back to `tiebreak` (always ascending,
 * whatever `direction` is) when the values are equal or both empty.
 */
export function byKey<T>(
  accessor: (item: T) => SortValue,
  direction: SortDirection,
  tiebreak?: (a: T, b: T) => number,
): (a: T, b: T) => number {
  return (a, b) => compareValues(accessor(a), accessor(b), direction) || (tiebreak ? tiebreak(a, b) : 0);
}

/** The usual tiebreak: name, then id, so equal names still order stably. */
export function byNameThenId<T extends { name: string; id: string }>(a: T, b: T): number {
  return compareText(a.name, b.name) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

/** Epoch millis for an ISO timestamp, `null` when absent or unparsable. */
export function timeValue(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? null : ms;
}

export function encodeSort<K extends string>(sort: SortState<K>): string {
  return sort.direction === 'desc' ? `-${sort.key}` : sort.key;
}

/** `null` for anything that is not one of `keys`, so a stale link can't break a page. */
export function decodeSort<K extends string>(
  raw: string | null | undefined,
  keys: readonly K[],
): SortState<K> | null {
  if (!raw) return null;
  const direction: SortDirection = raw.startsWith('-') ? 'desc' : 'asc';
  const key = (direction === 'desc' ? raw.slice(1) : raw) as K;
  return keys.includes(key) ? { key, direction } : null;
}

/**
 * A header click. A new column starts in its natural direction (text A→Z,
 * dates and figures largest first); clicking the active column flips it.
 * There is no cleared state: an order you can't see named anywhere is worse
 * than either direction. The default is picked from the Sort chip, where it is
 * named.
 */
export function nextSort<K extends string>(
  current: SortState<K>,
  key: K,
  natural: SortDirection,
): SortState<K> {
  if (current.key !== key) return { key, direction: natural };
  return { key, direction: current.direction === 'asc' ? 'desc' : 'asc' };
}
