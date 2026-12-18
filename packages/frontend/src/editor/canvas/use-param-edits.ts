import { useCallback, useRef, type Dispatch, type SetStateAction } from 'react';

import type { CanvasNode } from '../convert';
import type { NodeSettings } from '../types';
import type { useDraftHistory } from './use-draft-history';

type DraftHistory = ReturnType<typeof useDraftHistory>;

/** What the canvas hands the param edits. */
export interface ParamEditsInput
  extends Pick<DraftHistory, 'dispatchHistory' | 'historySnapshot' | 'latestDraft' | 'pendingCommit'> {
  /** The step the panel is on. */
  panelId: string | null;
  /** The canvas selection (the note and credentials edit this one). */
  selectedId: string | null;
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
}

/** The panel's edits to one step's params, note, settings and credentials, and
 *  where each becomes an undo entry: discrete controls at once, typed ones at
 *  their blur. */
export function useParamEdits({
  panelId,
  selectedId,
  setNodes,
  frozen,
  dispatchHistory,
  historySnapshot,
  latestDraft,
  pendingCommit,
}: ParamEditsInput) {
  /* Live draft update for a param — mutates the params of the step **the panel
     is on**, not of whatever the canvas has selected, and re-emits (autosave
     stays keystroke-responsive). Whether this becomes its own history entry is
     the caller's choice: discrete controls commit here, text/expression
     controls defer to blur (see below). */
  const setParam = useCallback(
    (name: string, value: unknown) => {
      if (!panelId) return;
      setNodes((current) =>
        current.map((node) =>
          node.id === panelId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: {
                    ...node.data.instance,
                    params: { ...node.data.instance.params, [name]: value },
                  },
                },
              }
            : node,
        ),
      );
    },
    [panelId, setNodes],
  );

  /* Discrete controls (select / switch / checkbox) fire once per user action:
     the change is its own undo entry, committed after the resulting render. */
  const onParamChange = useCallback(
    (name: string, value: unknown) => {
      setParam(name, value);
      if (panelId) pendingCommit.current = true;
    },
    [setParam, panelId],
  );

  /* Text/expression controls fire per keystroke: update the live draft only —
     no per-keystroke history entry (that would evict genuine structural history
     under HISTORY_CAP). `onParamCommit` (blur) records exactly one entry for the
     whole edit, mirroring how JsonControl already batches to its blur boundary. */
  /* Set by a keystroke (or a slider drag), cleared by the blur that records
     it. A blur with nothing typed records nothing: focus leaving a switch or
     an untouched field after an undo used to commit the re-emitted draft as a
     "new" edit, which wiped the redo stack (⌘Z, then ↷, did nothing). */
  const typedSinceCommit = useRef(false);
  const onParamInput = useCallback(
    (name: string, value: unknown) => {
      typedSinceCommit.current = true;
      setParam(name, value);
    },
    [setParam],
  );
  /* An attempt's whole config back on the step, in one
     render and so one undo entry ("Restore this config"). */
  const onRestoreConfig = useCallback(
    (params: Record<string, unknown>) => {
      if (!panelId) return;
      setNodes((current) =>
        current.map((node) =>
          node.id === panelId
            ? { ...node, data: { ...node.data, instance: { ...node.data.instance, params } } }
            : node,
        ),
      );
      pendingCommit.current = true;
    },
    [panelId, setNodes],
  );

  const onParamCommit = useCallback(() => {
    if (!typedSinceCommit.current) return;
    typedSinceCommit.current = false;
    dispatchHistory({ type: 'commit', snapshot: historySnapshot(latestDraft.current) });
  }, []);

  /* The note field. Free text, presentation-only (the engine never reads
     it — same contract as `position`), so it follows the identical
     input/commit split as a param's text control. */
  const onNoteInput = useCallback(
    (note: string | null) => {
      if (!selectedId) return;
      typedSinceCommit.current = true;
      setNodes((current) =>
        current.map((node) =>
          node.id === selectedId
            ? { ...node, data: { ...node.data, instance: { ...node.data.instance, note } } }
            : node,
        ),
      );
    },
    [selectedId, setNodes],
  );
  const onNoteCommit = onParamCommit;

  /* Node settings (retries / on_error / timeout). Same shape as a param
     edit — one discrete undo entry per change, since each is a single
     deliberate toggle rather than a stream of keystrokes. */
  const onSettingsChange = useCallback(
    (patch: Partial<NodeSettings>) => {
      if (!panelId || frozen) return;
      setNodes((current) =>
        current.map((node) =>
          node.id === panelId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: {
                    ...node.data.instance,
                    settings: { ...node.data.instance.settings, ...patch },
                  },
                },
              }
            : node,
        ),
      );
      pendingCommit.current = true;
    },
    [panelId, setNodes, frozen],
  );

  /* Manifest credential slots bind like params, but into the
   * `NodeInstance.credentials` map (slot type -> stored credential id). */
  const onCredentialChange = useCallback(
    (type: string, credentialId: string | null) => {
      if (!selectedId) return;
      const bind = (credentials: Record<string, string>) => {
        // `null` empties the slot: the key goes, rather than staying as a null
        // the step would then try to resolve.
        const next = { ...credentials };
        if (credentialId === null) delete next[type];
        else next[type] = credentialId;
        return next;
      };
      setNodes((current) =>
        current.map((node) =>
          node.id === selectedId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: {
                    ...node.data.instance,
                    credentials: bind(node.data.instance.credentials),
                  },
                },
              }
            : node,
        ),
      );
      pendingCommit.current = true;
    },
    [selectedId, setNodes],
  );

  return {
    onParamChange,
    onParamInput,
    onParamCommit,
    onRestoreConfig,
    onNoteInput,
    onNoteCommit,
    onSettingsChange,
    onCredentialChange,
  };
}
