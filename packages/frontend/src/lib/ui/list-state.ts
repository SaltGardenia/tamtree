/**
 * A listing's state, kept in the URL: search, sort, filters, tab and page.
 *
 * A filtered, sorted list is a link you can send someone, and it survives a
 * reload and the Back button. Values at their default are left out, so a bare
 * URL stays bare:
 *
 *     /flows?q=invoice&status=draft&sort=-runs&page=2
 *
 * What stays out of the URL: the cards/table choice (`useListView`) and pins
 * (`usePinned`). Those are how *you* read the list, not what a link shows.
 *
 * Sort has one more layer. With no `sort` in the URL, the list opens in the
 * order you last chose for it (per workspace, in `localStorage`), then the
 * page default. An explicit `sort` in the URL always wins, so a shared link
 * still opens the way its sender saw it.
 *
 * Writes: typing in search replaces the history entry (no Back-button entry
 * per keystroke); every other change pushes one. Any change to search, a
 * filter or the sort returns to page 1. Unknown or invalid values in the URL
 * are ignored, so a stale link can't break a page.
 */

import { useCallback, useMemo } from 'react';
import { useSearchParams } from 'react-router';

import { decodeSort, encodeSort, nextSort, type SortDirection, type SortState } from './compare';
import { useSession } from '../session';

export interface FilterSpec {
  /** The resting value: "not filtered". Omitted from the URL. */
  default: string;
  /** When given, any other value in the URL reads as the default. */
  values?: readonly string[];
}

export interface ListStateSchema<K extends string, F extends string> {
  sort: {
    /** Every sortable key, with the direction a first click on it uses. */
    keys: Record<K, SortDirection>;
    default: SortState<K>;
  };
  /** URL param name → spec. Must not use `q`, `sort` or `page`. */
  filters: Record<F, FilterSpec>;
}

export interface ListState<K extends string, F extends string> {
  search: string;
  setSearch: (value: string) => void;
  sort: SortState<K>;
  /** Whether `sort` is the page default, so the Sort chip can rest unlit. */
  sortIsDefault: boolean;
  setSort: (sort: SortState<K>) => void;
  /** A header click: natural direction for a new key, flip for the active one. */
  toggleSort: (key: K) => void;
  filters: Record<F, string>;
  setFilter: (name: F, value: string) => void;
  /** Several filters in one history entry, e.g. a project that clears its folder. */
  setFilters: (patch: Partial<Record<F, string>>) => void;
  /** How many filters (not search, not sort) are off their default. */
  activeFilterCount: number;
  /** Search or any filter is active. Sort never counts: it can't empty a list. */
  filtersActive: boolean;
  /** Clears search and filters, leaves sort and view alone. */
  clearFilters: () => void;
  /** The same, keeping the named filters (e.g. a tier tab that can't empty
   *  the list by itself). One history entry: two separate writes in one
   *  handler would lose the first. */
  clearFiltersExcept: (keep: readonly F[]) => void;
  /** 1-based. Clamping to the page count is `listPipeline`'s job. */
  page: number;
  setPage: (page: number) => void;
}

const RESERVED = new Set(['q', 'sort', 'page']);

function sortStorageKey(workspaceId: string, kind: string): string {
  return `tamtree:list-sort:${workspaceId}:${kind}`;
}

function readStoredSort(key: string | null): string | null {
  if (!key) return null;
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStoredSort(key: string | null, value: string): void {
  if (!key) return;
  try {
    localStorage.setItem(key, value);
  } catch {
    // Storage unavailable: the URL still carries the sort for this visit.
  }
}

function readFilter(raw: string | null, spec: FilterSpec): string {
  if (raw === null || raw === '') return spec.default;
  if (spec.values && !spec.values.includes(raw)) return spec.default;
  return raw;
}

function readPage(raw: string | null): number {
  const n = raw === null ? NaN : Number(raw);
  return Number.isInteger(n) && n >= 1 ? n : 1;
}

export function useListState<K extends string, F extends string>(
  kind: string,
  schema: ListStateSchema<K, F>,
): ListState<K, F> {
  const [params, setParams] = useSearchParams();
  const { data: user } = useSession();
  const storageKey = user ? sortStorageKey(user.workspace_id, kind) : null;

  const sortKeys = useMemo(() => Object.keys(schema.sort.keys) as K[], [schema.sort.keys]);
  const filterNames = useMemo(() => Object.keys(schema.filters) as F[], [schema.filters]);

  if (import.meta.env.DEV) {
    for (const name of filterNames) {
      if (RESERVED.has(name)) throw new Error(`useListState: filter param "${name}" is reserved`);
    }
  }

  const search = params.get('q') ?? '';
  const urlSort = decodeSort(params.get('sort'), sortKeys);
  const sort =
    urlSort ?? decodeSort(readStoredSort(storageKey), sortKeys) ?? schema.sort.default;
  const sortIsDefault =
    sort.key === schema.sort.default.key && sort.direction === schema.sort.default.direction;
  const page = readPage(params.get('page'));

  const filters = useMemo(() => {
    const out = {} as Record<F, string>;
    for (const name of filterNames) out[name] = readFilter(params.get(name), schema.filters[name]);
    return out;
  }, [params, filterNames, schema.filters]);

  const activeFilterCount = filterNames.filter(
    (name) => filters[name] !== schema.filters[name].default,
  ).length;

  /** One write per user action: build the next params from the current ones. */
  const update = useCallback(
    (patch: Record<string, string | null>, { replace = false, resetPage = true } = {}) => {
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          for (const [name, value] of Object.entries(patch)) {
            if (value === null) next.delete(name);
            else next.set(name, value);
          }
          if (resetPage) next.delete('page');
          return next;
        },
        { replace },
      );
    },
    [setParams],
  );

  const setSearch = useCallback(
    (value: string) => update({ q: value === '' ? null : value }, { replace: true }),
    [update],
  );

  const setSort = useCallback(
    (next: SortState<K>) => {
      const encoded = encodeSort(next);
      writeStoredSort(storageKey, encoded);
      const isDefault =
        next.key === schema.sort.default.key && next.direction === schema.sort.default.direction;
      update({ sort: isDefault ? null : encoded });
    },
    [storageKey, schema.sort.default, update],
  );

  const toggleSort = useCallback(
    (key: K) => setSort(nextSort(sort, key, schema.sort.keys[key])),
    [setSort, sort, schema.sort.keys],
  );

  const setFilters = useCallback(
    (patch: Partial<Record<F, string>>) => {
      const out: Record<string, string | null> = {};
      for (const [name, value] of Object.entries(patch) as [F, string | undefined][]) {
        if (value === undefined) continue;
        out[name] = value === schema.filters[name].default ? null : value;
      }
      update(out);
    },
    [update, schema.filters],
  );

  const setFilter = useCallback(
    (name: F, value: string) => setFilters({ [name]: value } as Partial<Record<F, string>>),
    [setFilters],
  );

  const clearFiltersExcept = useCallback(
    (keep: readonly F[]) => {
      const patch: Record<string, null> = { q: null };
      for (const name of filterNames) if (!keep.includes(name)) patch[name] = null;
      update(patch);
    },
    [update, filterNames],
  );

  const clearFilters = useCallback(() => clearFiltersExcept([]), [clearFiltersExcept]);

  const setPage = useCallback(
    (next: number) => update({ page: next <= 1 ? null : String(next) }, { resetPage: false }),
    [update],
  );

  return {
    search,
    setSearch,
    sort,
    sortIsDefault,
    setSort,
    toggleSort,
    filters,
    setFilter,
    setFilters,
    activeFilterCount,
    filtersActive: search !== '' || activeFilterCount > 0,
    clearFilters,
    clearFiltersExcept,
    page,
    setPage,
  };
}
