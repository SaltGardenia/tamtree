/* The listing view choice — cards or table — and where it is remembered.
 *
 * Five listing pages each declared this same triple: a `tamtree.{kind}.view`
 * key, a guarded read, a guarded write. They agreed, which is the only reason
 * nobody noticed; a sixth page written from memory is how they stop agreeing.
 *
 * Both halves are guarded because `localStorage` throws rather than returning
 * null under a blocked-cookies setting and in private-mode Safari. A corrupt or
 * unreadable value falls back to the default — a remembered preference is worth
 * less than a page that renders.
 */

import { useCallback, useState } from 'react';

export type ViewMode = 'cards' | 'table';

function keyFor(kind: string): string {
  return `tamtree.${kind}.view`;
}

/** Reads the remembered view. Never throws; anything unrecognised is `fallback`. */
export function readView(kind: string, fallback: ViewMode = 'cards'): ViewMode {
  try {
    const value = localStorage.getItem(keyFor(kind));
    return value === 'cards' || value === 'table' ? value : fallback;
  } catch {
    return fallback;
  }
}

/** Remembers the view. Never throws; the choice still applies for this page view. */
export function writeView(kind: string, view: ViewMode): void {
  try {
    localStorage.setItem(keyFor(kind), view);
  } catch {
    // storage unavailable: the choice still applies for this page view
  }
}

/**
 * The remembered view as state. `kind` is the record kind (`agents`, `skills`),
 * not the full key — the `tamtree.` prefix and the `.view` suffix are this
 * module's business.
 */
export function useListView(
  kind: string,
  fallback: ViewMode = 'cards',
): [ViewMode, (view: ViewMode) => void] {
  const [view, setViewState] = useState<ViewMode>(() => readView(kind, fallback));

  const setView = useCallback(
    (next: ViewMode) => {
      setViewState(next);
      writeView(kind, next);
    },
    [kind],
  );

  return [view, setView];
}
