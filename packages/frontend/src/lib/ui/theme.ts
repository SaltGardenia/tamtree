/**
 * Light / dark / match-the-system theme.
 *
 * `tamtree-theme-choice` in localStorage is what the user picked (`light`,
 * `dark` or `system`); index.html reads it inline before first paint, so a
 * reload never flashes the wrong theme. It is a cache: the choice of record
 * lives on the account (`preferences.theme`), and `adoptAccountTheme` makes
 * the account's value win once the session loads, so the theme follows the
 * user to another browser.
 *
 * No stored choice = follow the OS, on the login pages
 * and in the app alike. It used to be dark. The old `tamtree-theme` key (the
 * resolved theme) is no longer read: with the OS as the default, a cached
 * resolved theme would pin whatever the OS said on the first visit.
 */

import { useCallback, useSyncExternalStore } from 'react';

const CHOICE_KEY = 'tamtree-theme-choice';

export type Theme = 'light' | 'dark';
export type ThemeChoice = Theme | 'system';

export const DEFAULT_CHOICE: ThemeChoice = 'system';

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // storage unavailable: the attribute still flips for this page view
  }
}

function systemTheme(): Theme {
  return typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: light)').matches
    ? 'light'
    : 'dark';
}

export function isThemeChoice(value: unknown): value is ThemeChoice {
  return value === 'light' || value === 'dark' || value === 'system';
}

export function currentChoice(): ThemeChoice {
  const choice = read(CHOICE_KEY);
  return isThemeChoice(choice) ? choice : DEFAULT_CHOICE;
}

export function resolveTheme(choice: ThemeChoice): Theme {
  return choice === 'system' ? systemTheme() : choice;
}

export function currentTheme(): Theme {
  return resolveTheme(currentChoice());
}

const listeners = new Set<() => void>();

function apply(choice: ThemeChoice) {
  const theme = resolveTheme(choice);
  document.documentElement.setAttribute('data-theme', theme);
  listeners.forEach((listener) => listener());
}

/** Pick a theme for this browser. Saving it to the account is the caller's
 *  job (`saveThemeChoice` in lib/api/account.ts). */
export function setThemeChoice(choice: ThemeChoice) {
  write(CHOICE_KEY, choice);
  apply(choice);
}

/** The account's stored theme wins over this browser's cached one. A null
 *  account value means the user never chose, so the browser keeps its own. */
export function adoptAccountTheme(accountTheme: unknown) {
  if (isThemeChoice(accountTheme) && accountTheme !== currentChoice()) {
    setThemeChoice(accountTheme);
  }
}

/** Apply the stored choice before first render (called from main.tsx), and
 *  follow the OS while the choice is `system`. */
export function initTheme() {
  apply(currentChoice());
  if (typeof window.matchMedia === 'function') {
    window
      .matchMedia('(prefers-color-scheme: light)')
      .addEventListener?.('change', () => {
        if (currentChoice() === 'system') apply('system');
      });
  }
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTheme(): {
  theme: Theme;
  choice: ThemeChoice;
  toggle: () => ThemeChoice;
  setChoice: (choice: ThemeChoice) => void;
} {
  // One snapshot string so every consumer re-renders together.
  const snapshot = useSyncExternalStore(
    subscribe,
    () => `${currentChoice()}:${currentTheme()}`,
  );
  const [choice, theme] = snapshot.split(':') as [ThemeChoice, Theme];

  /** Flip to the opposite of what is showing; returns the new choice so the
   *  caller can save it to the account. */
  const toggle = useCallback((): ThemeChoice => {
    const next: Theme = currentTheme() === 'dark' ? 'light' : 'dark';
    setThemeChoice(next);
    return next;
  }, []);

  return { theme, choice, toggle, setChoice: setThemeChoice };
}
