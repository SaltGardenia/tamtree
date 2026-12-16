import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { adoptAccountTheme, currentChoice, currentTheme, setThemeChoice } from './theme';

function stubSystem(light: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn(() => ({ matches: light, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
  );
}

describe('theme', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-theme');
  });
  afterEach(() => vi.unstubAllGlobals());

  it('follows the OS with nothing stored', () => {
    stubSystem(true);
    expect(currentChoice()).toBe('system');
    expect(currentTheme()).toBe('light');
    stubSystem(false);
    expect(currentTheme()).toBe('dark');
  });

  it('ignores the old resolved-theme cache, so the first visit does not pin the OS', () => {
    stubSystem(false);
    localStorage.setItem('tamtree-theme', 'light');
    expect(currentChoice()).toBe('system');
    expect(currentTheme()).toBe('dark');
  });

  it('stores the choice the first-paint script reads', () => {
    stubSystem(true);
    setThemeChoice('system');
    expect(localStorage.getItem('tamtree-theme-choice')).toBe('system');
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
    setThemeChoice('dark');
    expect(localStorage.getItem('tamtree-theme-choice')).toBe('dark');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
  });

  it('the account’s theme wins; no account choice leaves the browser alone', () => {
    setThemeChoice('dark');
    adoptAccountTheme(null);
    expect(currentChoice()).toBe('dark');
    adoptAccountTheme('light');
    expect(currentChoice()).toBe('light');
    adoptAccountTheme('neon');
    expect(currentChoice()).toBe('light');
  });
});
