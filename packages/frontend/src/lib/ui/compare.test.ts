import { describe, expect, it } from 'vitest';

import {
  byKey,
  byNameThenId,
  compareValues,
  decodeSort,
  encodeSort,
  nextSort,
  timeValue,
} from './compare';

type Row = { id: string; name: string; runs: number | null };

const rows: Row[] = [
  { id: 'a', name: 'Flow 10', runs: 5 },
  { id: 'b', name: 'flow 9', runs: null },
  { id: 'c', name: 'Alpha', runs: 5 },
  { id: 'd', name: 'Beta', runs: 12 },
];

const ids = (list: Row[]) => list.map((row) => row.id);

describe('compareValues', () => {
  it('puts empty values last in both directions', () => {
    const values = [3, null, 1, undefined, Number.NaN, 2];
    expect([...values].sort((a, b) => compareValues(a, b, 'asc')).slice(0, 3)).toEqual([1, 2, 3]);
    expect([...values].sort((a, b) => compareValues(a, b, 'desc')).slice(0, 3)).toEqual([3, 2, 1]);
  });

  it('treats an empty string as empty', () => {
    expect(compareValues('', 'a', 'asc')).toBeGreaterThan(0);
    expect(compareValues('', 'a', 'desc')).toBeGreaterThan(0);
  });

  it('compares text case-insensitively with numeric runs as numbers', () => {
    const names = ['Flow 10', 'flow 9', 'Flow 1'];
    expect([...names].sort((a, b) => compareValues(a, b, 'asc'))).toEqual(['Flow 1', 'flow 9', 'Flow 10']);
  });
});

describe('byKey', () => {
  it('sorts by the accessor, empty last, with a stable tiebreak', () => {
    const desc = [...rows].sort(byKey((row) => row.runs, 'desc', byNameThenId));
    // d (12), then the two 5s by name (Alpha before Flow 10), then the empty one.
    expect(ids(desc)).toEqual(['d', 'c', 'a', 'b']);
    const asc = [...rows].sort(byKey((row) => row.runs, 'asc', byNameThenId));
    // The tiebreak stays ascending whichever way the key runs.
    expect(ids(asc)).toEqual(['c', 'a', 'd', 'b']);
  });

  it('breaks equal names by id', () => {
    const twins = [
      { id: 'z', name: 'Same' },
      { id: 'y', name: 'same' },
    ];
    expect([...twins].sort(byNameThenId).map((t) => t.id)).toEqual(['y', 'z']);
  });
});

describe('timeValue', () => {
  it('parses ISO and reads missing or bad input as empty', () => {
    expect(timeValue('2026-01-02T00:00:00Z')).toBe(Date.UTC(2026, 0, 2));
    expect(timeValue(null)).toBeNull();
    expect(timeValue('not a date')).toBeNull();
  });
});

describe('sort URL form', () => {
  const keys = ['name', 'updated'] as const;

  it('round-trips both directions', () => {
    expect(encodeSort({ key: 'name', direction: 'asc' })).toBe('name');
    expect(encodeSort({ key: 'updated', direction: 'desc' })).toBe('-updated');
    expect(decodeSort('-updated', keys)).toEqual({ key: 'updated', direction: 'desc' });
    expect(decodeSort('name', keys)).toEqual({ key: 'name', direction: 'asc' });
  });

  it('rejects unknown keys and empty input', () => {
    expect(decodeSort('-cost', keys)).toBeNull();
    expect(decodeSort('', keys)).toBeNull();
    expect(decodeSort(null, keys)).toBeNull();
    expect(decodeSort('-', keys)).toBeNull();
  });
});

describe('nextSort', () => {
  it('starts a new key in its natural direction, then flips, never clears', () => {
    let sort = nextSort({ key: 'updated' as string, direction: 'desc' }, 'name', 'asc');
    expect(sort).toEqual({ key: 'name', direction: 'asc' });
    sort = nextSort(sort, 'name', 'asc');
    expect(sort).toEqual({ key: 'name', direction: 'desc' });
    sort = nextSort(sort, 'name', 'asc');
    expect(sort).toEqual({ key: 'name', direction: 'asc' });
  });
});
