import { useCallback, useState, type MutableRefObject } from 'react';

import { lockFromRefusal } from '../../editor/publish/useEditLock';
import { ApiError } from '../../lib/api/api';

/** A save was refused because someone else wrote the draft since. */
export interface StaleDraft {
  revisionId: string | null;
  changedBy: string | null;
  changedAt: string | null;
  source: string | null;
}

/** What the editor page hands its write-refusal handling. */
export interface WriteRefusalInput {
  autosaveTimer: MutableRefObject<ReturnType<typeof setTimeout> | null>;
  setStaleDraft: (value: StaleDraft) => void;
  /** The edit lock's "another tab holds it now". */
  markLockLost: (lock: NonNullable<ReturnType<typeof lockFromRefusal>>) => void;
}

/** How a refused draft write lands: a stale draft, a lost edit lock, or the
 *  server's refusal shown in the banner. */
export function useWriteRefusal({ autosaveTimer, setStaleDraft, markLockLost }: WriteRefusalInput) {
  /* The server's own refusal of a save or publish. Held in state rather
     than read off `save.error` so dismissing it sticks — and so a *successful*
     retry clears it, which is the only other way it should ever go away. */
  const [refusal, setRefusal] = useState<unknown>(null);
  /* A draft write refused with 423 means another tab holds the lock now —
     the canvas goes read-only and names them, instead of showing an error. */
  const onWriteError = useCallback(
    (error: unknown) => {
      if (error instanceof ApiError && error.status === 409 && error.code === 'stale_draft') {
        if (autosaveTimer.current) {
          clearTimeout(autosaveTimer.current);
          autosaveTimer.current = null;
        }
        const detail = (error.detail ?? {}) as Record<string, string | null | undefined>;
        setStaleDraft({
          revisionId: detail.revision_id ?? null,
          changedBy: detail.changed_by ?? null,
          changedAt: detail.changed_at ?? null,
          source: detail.source ?? null,
        });
        return;
      }
      const lock = lockFromRefusal(error);
      if (lock) {
        if (autosaveTimer.current) {
          clearTimeout(autosaveTimer.current);
          autosaveTimer.current = null;
        }
        markLockLost(lock);
        return;
      }
      setRefusal(error);
    },
    [autosaveTimer, setStaleDraft, markLockLost],
  );

  return { refusal, setRefusal, onWriteError };
}
