import { useCallback, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import type { ChildDraft } from '../../editor/canvas/FlowCanvas';
import { lockFromRefusal } from '../../editor/publish/useEditLock';
import { ApiError } from '../../lib/api/api';
import { updateFlow } from '../../lib/api/flows';

/** The drafts of child flows edited inside the parent's canvas, and their
 *  save, which runs after the parent's own. */
export function useChildDrafts() {
  const queryClient = useQueryClient();
  /** Which *child* flow a refused save was about, when it was not the parent. */
  const [refusedChild, setRefusedChild] = useState<string | null>(null);
  /* The drafts of every child flow edited inside this canvas that the
     server does not have yet. A ref for the same reason `draft` is one — it
     changes per edit and nothing here re-renders on it — plus a count in state,
     because the save status *does* need to say how many documents are waiting. */
  const childDrafts = useRef<readonly ChildDraft[]>([]);
  const [childDraftCount, setChildDraftCount] = useState(0);
  const onChildDraftsChange = useCallback((drafts: readonly ChildDraft[]) => {
    childDrafts.current = drafts;
    setChildDraftCount(drafts.length);
  }, []);
  /* Which children reached the server, handed back to the canvas so it can clear
     their dirty flags. A nonce because the same set can save twice. */
  const [savedChildren, setSavedChildren] = useState<{ ids: readonly string[]; nonce: number }>({
    ids: [],
    nonce: 0,
  });

  /**
   * Persist every dirty child, after the parent.
   *
   * **The parent goes first, and its refusal stops everything.** A save that
   * wrote three children and then hit a code-managed parent would leave the
   * author with changes half on the server and no way to reason about which —
   * the worst outcome available here. So this only ever runs once the parent's
   * own `PUT` has resolved.
   *
   * `override_managed` is per document: a child can be code-managed while its
   * parent is not, and that child refuses on its own terms. A refusal names the
   * flow, because with several documents in flight "save failed" is
   * unactionable.
   *
   * Children are saved in sequence rather than in parallel. It is a handful of
   * requests, and a sequence means the first refusal is reported against the
   * right flow with the earlier ones already durable.
   */
  const saveChildren = useCallback(async (): Promise<string[]> => {
    const pending = childDrafts.current;
    setRefusedChild(null);
    if (pending.length === 0) return [];
    const saved: string[] = [];
    for (const child of pending) {
      try {
        await updateFlow(child.flowId, { definition: child.definition });
        saved.push(child.flowId);
        /* The key the canvas's own `useQueries` reads and the one a drill-in
           would read, so a stale child cannot survive its own save. */
        void queryClient.invalidateQueries({ queryKey: ['flow', child.flowId] });
      } catch (error) {
        setSavedChildren((current) => ({ ids: saved, nonce: current.nonce + 1 }));
        /* The original error is rethrown untouched, so the existing refusal
           banner still finds its structured issues; which flow it was about
           travels alongside rather than wrapped around it. */
        setRefusedChild(child.name);
        /* A child someone else is editing refuses this tab (423). That is
           the child's lock, not this canvas's — say so as a refusal rather
           than turning the whole parent read-only. */
        const childLock = lockFromRefusal(error);
        if (childLock) {
          throw new ApiError(409, {
            code: 'child_locked',
            message: `${childLock.holder?.name || 'Someone'} is editing “${child.name}” — its changes here weren’t saved.`,
          });
        }
        throw error;
      }
    }
    setSavedChildren((current) => ({ ids: saved, nonce: current.nonce + 1 }));
    void queryClient.invalidateQueries({ queryKey: ['flows'] });
    return saved;
  }, [queryClient]);

  return { childDraftCount, onChildDraftsChange, savedChildren, saveChildren, refusedChild };
}
