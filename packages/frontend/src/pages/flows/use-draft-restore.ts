import { useCallback, useState, type MutableRefObject } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import type { FlowDefinition } from '../../editor/types';
import {
  restoreDraftRevision,
  restoreDraftStep,
  restoreFlowVersion,
  type StudioFlow,
} from '../../lib/api/flows';

/** What the editor page hands its draft restore. */
export interface DraftRestoreInput {
  flowId: string;
  /** The canvas's latest definition; a restore replaces it. */
  draft: MutableRefObject<FlowDefinition | null>;
  autosaveTimer: MutableRefObject<ReturnType<typeof setTimeout> | null>;
  dirty: boolean;
  isManagedByCode: boolean;
  /** The page's save, flushed before a restore. */
  save: { mutateAsync: (override: boolean) => Promise<unknown> };
  adoptBase: (flow: StudioFlow) => void;
  markPersisted: (sent: FlowDefinition | null) => void;
  onFlowChanged: (flow: StudioFlow) => void;
  setStaleDraft: (value: null) => void;
  setSavedAt: (value: number) => void;
  setHistoryOpen: (open: boolean) => void;
  setRestoreAsk: (value: null) => void;
}

/** Restoring into the draft, from a draft revision, a published version or a
 *  single step, all through one flush-write-⌘Z path. */
export function useDraftRestore({
  flowId,
  draft,
  autosaveTimer,
  dirty,
  isManagedByCode,
  save,
  adoptBase,
  markPersisted,
  onFlowChanged,
  setStaleDraft,
  setSavedAt,
  setHistoryOpen,
  setRestoreAsk,
}: DraftRestoreInput) {
  const queryClient = useQueryClient();
  /* Draft history: a restore is written by the server (which records it as its
     own checkpoint, so the draft it replaces stays in history) and then handed
     to the canvas as one ⌘Z entry (`restoredDraft`). Pending edits are saved
     first, so the server restores into the draft on screen rather than one a
     debounce behind it; a code-managed flow has no autosave to flush, and its
     unsaved edits stay one ⌘Z away. */
  const [restoredDraft, setRestoredDraft] = useState<{
    definition: FlowDefinition;
    nonce: number;
  } | null>(null);
  const applyRestore = useCallback(
    async (write: (override: boolean) => Promise<StudioFlow>) => {
      if (autosaveTimer.current) {
        clearTimeout(autosaveTimer.current);
        autosaveTimer.current = null;
      }
      if (dirty && !isManagedByCode) await save.mutateAsync(false);
      const flow = await write(isManagedByCode);
      adoptBase(flow);
      setStaleDraft(null);
      if (!flow.definition) return;
      draft.current = flow.definition;
      markPersisted(flow.definition);
      setSavedAt(Date.now());
      onFlowChanged(flow);
      void queryClient.invalidateQueries({ queryKey: ['draft-revisions', flowId] });
      setRestoredDraft((current) => ({
        definition: flow.definition as FlowDefinition,
        nonce: (current?.nonce ?? 0) + 1,
      }));
    },
    [
      autosaveTimer,
      dirty,
      isManagedByCode,
      save,
      adoptBase,
      setStaleDraft,
      draft,
      markPersisted,
      setSavedAt,
      onFlowChanged,
      queryClient,
      flowId,
    ],
  );
  const onRestoreDraft = useCallback(
    async (revisionId: string) => {
      await applyRestore((override) => restoreDraftRevision(flowId, revisionId, override));
      setHistoryOpen(false);
    },
    [applyRestore, flowId, setHistoryOpen],
  );
  /* A published version into the draft, publishing
     nothing — through the same flush-write-⌘Z path as a draft restore. */
  const onRestoreVersion = useCallback(
    (version: number) =>
      applyRestore((override) => restoreFlowVersion(flowId, version, override)),
    [applyRestore, flowId],
  );
  const restoreVersion = useMutation({
    mutationFn: onRestoreVersion,
    onSuccess: () => setRestoreAsk(null),
  });
  const onRestoreStep = useCallback(
    (revisionId: string, nodeId: string) =>
      applyRestore((override) => restoreDraftStep(flowId, revisionId, nodeId, override)),
    [applyRestore, flowId],
  );

  return { restoredDraft, onRestoreDraft, onRestoreVersion, restoreVersion, onRestoreStep };
}
