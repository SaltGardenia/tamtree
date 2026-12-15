import { beforeEach, describe, expect, it, vi } from 'vitest';

import { readView, writeView } from './list-view';

describe('list-view', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('round-trips a view under a kind-scoped key', () => {
    writeView('agents', 'table');
    expect(localStorage.getItem('tamtree.agents.view')).toBe('table');
    expect(readView('agents')).toBe('table');
  });

  it('keeps kinds apart', () => {
    writeView('agents', 'table');
    expect(readView('skills')).toBe('cards');
  });

  it('defaults to cards, and honours an explicit fallback', () => {
    expect(readView('agents')).toBe('cards');
    expect(readView('agents', 'table')).toBe('table');
  });

  /* Garbage in localStorage must not crash a listing, and must not be trusted
     into the ViewMode union either. */
  it('falls back on an unrecognised stored value', () => {
    localStorage.setItem('tamtree.agents.view', 'grid');
    expect(readView('agents')).toBe('cards');
  });

  /* localStorage throws rather than returning null under blocked cookies and
     in private-mode Safari. A remembered preference is worth less than a page
     that renders. */
  it('survives a throwing localStorage on both read and write', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied');
    });
    expect(readView('agents')).toBe('cards');
    expect(() => writeView('agents', 'table')).not.toThrow();
  });
});
