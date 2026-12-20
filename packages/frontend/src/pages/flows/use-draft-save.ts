import { useCallback, useEffect, useState, type MutableRefObject } from 'react';
import { useMutation, type UseQueryResult } from '@tanstack/react-query';

import type { FlowDefinition, FlowSettings, VariableSpec } from '../../editor/types';
import { updateFlow, type StudioFlow } from '../../lib/api/flows';

/** What the editor page hands its draft save. */
export interface DraftSaveInput {
  flowId: string;
  /** The canvas's latest definition, the one saved. */
  draft: MutableRefObject<FlowDefinition | null>;
  flowQuery: Pick<UseQueryResult<StudioFlow>, 'data'>;
  isManagedByCode: boolean;
  /** A viewed run or version has nothing to save. */
  readOnlyView: boolean;
  baseFor: () => { base_revision_id?: string | null };
  adoptBase: (flow: StudioFlow) => void;
  saveChildren: () => Promise<string[]>;
  markPersisted: (sent: FlowDefinition | null) => void;
  onFlowChanged: (flow: StudioFlow) => void;
  onWriteError: (error: unknown) => void;
  setRefusal: (value: null) => void;
  setStaleDraft: (value: null) => void;
  setSavedAt: (value: number) => void;
  setSettingsOpen: (open: boolean) => void;
  /** Autosave's view of the save, synced every render (see `onDefinitionChange`). */
  saveMutateRef: MutableRefObject<(override: boolean) => void>;
  savePendingRef: MutableRefObject<boolean>;
}

/** Saving the draft: the save itself (children after the parent), the Save
 *  button with its code-managed confirm, ⌘S, and the two edits that save
 *  through it — Flow settings and declaring a variable from a step. */
export function useDraftSave({
  flowId,
  draft,
  flowQuery,
  isManagedByCode,
  readOnlyView,
  baseFor,
  adoptBase,
  saveChildren,
  markPersisted,
  onFlowChanged,
  onWriteError,
  setRefusal,
  setStaleDraft,
  setSavedAt,
  setSettingsOpen,
  saveMutateRef,
  savePendingRef,
}: DraftSaveInput) {
  // Saving a hand-edit to a code-managed flow needs an explicit override. The
  // Save button routes through a confirm dialog; other deliberate persistence
  // paths (publish/run/settings) pass the override directly, with the banner
  // already visible.
  const [confirmSaveOpen, setConfirmSaveOpen] = useState(false);

  const save = useMutation({
    mutationFn: async (override: boolean) => {
      const definition = draft.current ?? flowQuery.data?.definition ?? undefined;
      const flow = await updateFlow(
        flowId,
        definition ? { definition, override_managed: override, ...baseFor() } : {},
      );
      adoptBase(flow);
      // Only once the parent is durable — see `saveChildren`.
      await saveChildren();
      return { flow, definition: definition ?? null };
    },
    onSuccess: ({ flow, definition }) => {
      setRefusal(null);
      setStaleDraft(null);
      setSavedAt(Date.now());
      markPersisted(definition);
      onFlowChanged(flow);
    },
    onError: onWriteError,
  });
  saveMutateRef.current = save.mutate;
  savePendingRef.current = save.isPending;

  const onSave = useCallback(() => {
    if (isManagedByCode) setConfirmSaveOpen(true);
    else save.mutate(false);
  }, [isManagedByCode, save]);

  /* ⌘S: save now, from anywhere in the editor — a text field included, since
     the habit does not check where the caret is. The browser's own "save page"
     is never what is meant here. A viewed run has nothing to save. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.shiftKey || event.altKey) return;
      if (event.key.toLowerCase() !== 's') return;
      event.preventDefault();
      if (!readOnlyView && !save.isPending) onSave();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [onSave, readOnlyView, save.isPending]);

  const onSaveSettings = useCallback(
    (settings: FlowSettings, variables: VariableSpec[]) => {
      const base = draft.current ?? flowQuery.data?.definition;
      if (base) draft.current = { ...base, settings, variables };
      setSettingsOpen(false);
      save.mutate(flowQuery.data?.managed_by === 'code');
    },
    [draft, flowQuery.data, setSettingsOpen, save],
  );

  /* Declaring a variable from the step that writes it. Deliberately
     *the same edit* the settings dialog makes rather than a path of its own:
     appending a `VariableSpec` to the draft and saving is all Flow settings
     ever did, and a second route that wrote the draft differently is how the
     two would come to disagree about what a declaration is. Settings keeps the
     managing — retype, default, remove; it stops being the only door in.

     Re-declaring an existing name is a no-op rather than a duplicate:
     `validate_flow` refuses a flow that declares one twice, and the notice
     that calls this only ever names something undeclared, so an arriving
     duplicate is a double click. */
  const onDeclareVariable = useCallback(
    (spec: VariableSpec) => {
      const base = draft.current ?? flowQuery.data?.definition;
      if (!base) return;
      const existing = base.variables ?? [];
      if (existing.some((row) => row.name === spec.name)) return;
      onSaveSettings(base.settings ?? {}, [...existing, spec]);
    },
    [draft, flowQuery.data, onSaveSettings],
  );

  return { save, onSave, onSaveSettings, onDeclareVariable, confirmSaveOpen, setConfirmSaveOpen };
}
