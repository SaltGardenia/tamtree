/**
 * useEditLock — one editor at a time (the
 * n8n 2.x model).
 *
 * An editable canvas takes the flow's edit lock when it opens and renews it
 * every 20 s while the tab is visible and its author did something in the last
 * 2 minutes; it lets go on leaving (`pagehide`, unmount). While someone else
 * holds it the canvas is read-only, and the hook keeps asking: when the holder
 * leaves or goes stale (45 s without a renewal, the server's call), the next
 * ask takes it, and `onRegained` tells the page to reload the latest draft —
 * whatever the other editor saved last.
 *
 * Not taken at all when `enabled` is false: viewing a run (read-only), or a
 * viewer, who never edits.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError } from '../../lib/api/api';
import {
  acquireEditLock,
  releaseEditLock,
  takeOverEditLock,
  type EditLock,
} from '../../lib/api/flows';

export const RENEW_MS = 20_000;
/** One early re-ask when the first answer is "held elsewhere". A reload lets go
 *  of the old page's lock with a keepalive DELETE on `pagehide`, and on a fast
 *  connection the new page's first ask can reach the server before it lands —
 *  so the author was shut out of their own canvas, "You are editing ·
 *  read-only", until the next 20 s tick. The re-ask closes that race; a real
 *  second editor just answers "held" again. */
export const RECHECK_MS = 1_500;
export const IDLE_MS = 2 * 60_000;

export type EditLockState =
  /** Asking for the first time: the canvas stays editable meanwhile. */
  | { kind: 'pending' }
  | { kind: 'held'; lock: EditLock }
  | { kind: 'locked'; lock: EditLock };

/** The 423 a draft write gets when another tab holds the lock, as a lock. */
export function lockFromRefusal(error: unknown): EditLock | null {
  if (!(error instanceof ApiError) || error.status !== 423) return null;
  const detail = (error.detail ?? {}) as {
    locked_by?: { user_id: string; name: string | null };
    renewed_at?: string;
    stale?: boolean;
  };
  return {
    held: false,
    holder: detail.locked_by ?? null,
    acquired_at: null,
    renewed_at: detail.renewed_at ?? null,
    stale: Boolean(detail.stale),
  };
}

export function useEditLock(
  flowId: string,
  {
    enabled,
    onRegained,
  }: {
    enabled: boolean;
    /** The lock came back after someone else held it: reload the draft. */
    onRegained?: () => void;
  },
) {
  const [state, setState] = useState<EditLockState>({ kind: 'pending' });
  const stateRef = useRef(state);
  stateRef.current = state;
  const onRegainedRef = useRef(onRegained);
  onRegainedRef.current = onRegained;
  const lastActivity = useRef(Date.now());

  const apply = useCallback((lock: EditLock) => {
    const was = stateRef.current.kind;
    /* A malformed answer (no `held`) leaves the canvas editable: the server
       still refuses a write that isn't the holder's. */
    const next: EditLockState = lock.held === false ? { kind: 'locked', lock } : { kind: 'held', lock };
    stateRef.current = next;
    setState(next);
    if (was === 'locked' && next.kind === 'held') onRegainedRef.current?.();
  }, []);

  const ask = useCallback(async () => {
    try {
      apply(await acquireEditLock(flowId));
    } catch {
      /* A failed renewal is not a lost lock: the next one may land, and the
         server decides staleness. */
    }
  }, [apply, flowId]);

  useEffect(() => {
    if (!enabled) return;
    setState({ kind: 'pending' });
    let recheck: number | undefined;
    void ask().then(() => {
      if (stateRef.current.kind === 'locked') {
        recheck = window.setTimeout(() => void ask(), RECHECK_MS);
      }
    });
    const markActive = () => {
      lastActivity.current = Date.now();
    };
    const tick = () => {
      if (document.visibilityState !== 'visible') return;
      /* Holding: renew only while the author is active, so a forgotten tab
         lets go. Locked: keep asking, so the canvas frees up by itself. */
      if (stateRef.current.kind === 'held' && Date.now() - lastActivity.current > IDLE_MS) return;
      void ask();
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') {
        markActive();
        void ask();
      }
    };
    const onLeave = () => {
      if (stateRef.current.kind === 'held') void releaseEditLock(flowId);
    };
    const timer = setInterval(tick, RENEW_MS);
    window.addEventListener('pointerdown', markActive);
    window.addEventListener('keydown', markActive);
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('pagehide', onLeave);
    return () => {
      clearInterval(timer);
      window.clearTimeout(recheck);
      window.removeEventListener('pointerdown', markActive);
      window.removeEventListener('keydown', markActive);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('pagehide', onLeave);
      onLeave();
    };
  }, [enabled, ask, flowId]);

  /** A draft write came back 423: someone else holds the lock now. */
  const markLost = useCallback((lock: EditLock) => {
    setState({ kind: 'locked', lock });
  }, []);

  const [takingOver, setTakingOver] = useState(false);
  const [takeOverError, setTakeOverError] = useState<string | null>(null);
  const takeOver = useCallback(async () => {
    setTakingOver(true);
    setTakeOverError(null);
    try {
      apply(await takeOverEditLock(flowId));
    } catch (error) {
      setTakeOverError(
        error instanceof ApiError && error.status === 409
          ? 'They are still editing — you can take over once they stop.'
          : 'Couldn’t take over editing — try again.',
      );
    } finally {
      setTakingOver(false);
    }
  }, [apply, flowId]);

  return {
    state: enabled ? state : ({ kind: 'pending' } as EditLockState),
    readOnly: enabled && state.kind === 'locked',
    markLost,
    takeOver,
    takingOver,
    takeOverError,
  };
}
