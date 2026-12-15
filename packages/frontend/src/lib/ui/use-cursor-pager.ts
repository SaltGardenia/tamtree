import { useCallback, useState } from 'react';

interface PagerState {
  stack: (string | undefined)[];
  index: number;
}

const INITIAL_STATE: PagerState = { stack: [undefined], index: 0 };

/**
 * Client-side cursor history for `‹ Prev  Next ›` pagination (decision
 * 0c: cursor pager, not numbered pages — both `/api/guardrail-events` and
 * `/api/audit` are keyset-paginated with no total). The server only ever
 * hands back the cursor for the *next* page, so going back one page replays
 * a cursor this hook already saw rather than asking the server for one.
 * `undefined` stands for "no cursor" (the first page).
 *
 * `next`/`prev`/`reset` are `useCallback`-stable (empty deps — they only
 * close over the `setState` updater, which React guarantees is stable) so a
 * caller can put `pager.reset` straight into an effect's dependency array
 * without it re-firing on every render.
 */
export function useCursorPager() {
  const [{ stack, index }, setState] = useState<PagerState>(INITIAL_STATE);

  const next = useCallback((nextCursor: string | null | undefined) => {
    if (!nextCursor) return;
    setState((state) => ({
      stack: state.index + 1 < state.stack.length ? state.stack : [...state.stack, nextCursor],
      index: state.index + 1,
    }));
  }, []);

  const prev = useCallback(() => {
    setState((state) => ({ ...state, index: Math.max(0, state.index - 1) }));
  }, []);

  const reset = useCallback(() => setState(INITIAL_STATE), []);

  return { cursor: stack[index], hasPrev: index > 0, next, prev, reset };
}
