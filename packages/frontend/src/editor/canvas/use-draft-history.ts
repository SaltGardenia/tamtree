import {
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from 'react';
import type { Edge } from '@xyflow/react';

import type { useToast } from '../../components/ui';
import { crewMemberGraph, flowToGraph, graphToFlow, type CanvasNode } from '../convert';
import { removalNotice } from '../history/draft-summary';
import { canRedo, canUndo, docSnapshot, historyReducer, initHistory } from '../history/history';
import type { StepHistoryControls } from '../steppanel/StepPanelHeader';
import type { FlowDefinition, NodeManifest, PinnedData, TestDataSource } from '../types';
import { docsSnapshot, withDocEdit, type DocRegistry } from './canvas-docs';

/** What the canvas hands the draft history. */
export interface DraftHistoryInput {
  flowId: string;
  definition: FlowDefinition;
  manifests: Map<string, NodeManifest>;
  nodes: CanvasNode[];
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  edges: Edge[];
  setEdges: Dispatch<SetStateAction<Edge[]>>;
  pinnedData: PinnedData;
  setPinnedData: Dispatch<SetStateAction<PinnedData>>;
  testDataSources: Record<string, TestDataSource>;
  setTestDataSources: Dispatch<SetStateAction<Record<string, TestDataSource>>>;
  setSelectedId: Dispatch<SetStateAction<string | null>>;
  setSelectedIds: Dispatch<SetStateAction<string[]>>;
  /** The open documents; a snapshot holds the parent and every open child. */
  docRegistryRef: MutableRefObject<DocRegistry>;
  setDocRegistry: Dispatch<SetStateAction<DocRegistry>>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
  onDefinitionChange?: (definition: FlowDefinition) => void;
  restoredDraft?: { definition: FlowDefinition; nonce: number };
  toast: ReturnType<typeof useToast>['toast'];
}

/** The canvas's draft and its undo stack: the bounded snapshot history, the
 *  removal toast with its Undo, the draft reported upward after every edit
 *  (once per drag, and coalesced into one entry when an edit flags
 *  `pendingCommit`), restoring a snapshot, a Composer turn or a restored draft
 *  as one entry, and undo/redo for the toolbar, the keys and the step panel. */
export function useDraftHistory({
  flowId,
  definition,
  manifests,
  nodes,
  setNodes,
  edges,
  setEdges,
  pinnedData,
  setPinnedData,
  testDataSources,
  setTestDataSources,
  setSelectedId,
  setSelectedIds,
  docRegistryRef,
  setDocRegistry,
  frozen,
  onDefinitionChange,
  restoredDraft,
  toast,
}: DraftHistoryInput) {
  /* Undo/redo: a bounded, FE-only stack of draft snapshots, initialized
     from the mount definition (so it resets whenever the canvas is re-mounted
     for a fresh flow load — the only outside-the-editor draft replacement in
     this architecture, since the canvas otherwise owns the live graph).

      widened a snapshot to a *map* of open documents, so one stack spans the
     parent and every child whose frame is open. Today only the parent is in
     it — nothing inside a frame is editable yet — but the shape is the final
     one, so phase 5 adds documents to the map rather than changing the stack.
     `historySnapshot` below is the single place that map is built. */
  const [history, dispatchHistory] = useReducer(
    historyReducer,
    docSnapshot(flowId, definition),
    initHistory,
  );
  /* (draft history): an edit that removes something — a step, or fields
     from one — says so, with Undo. Read off the stack rather than hooked into
     each of the places that commit: a new present that is not an undo/redo
     replay (`replaying`) is a commit. The toast's Undo only acts while that
     commit is still the newest entry — undoing whatever came after it instead
     would be worse than nothing. Server-side draft history covers everything
     after these few seconds. */
  const historyRef = useRef(history);
  historyRef.current = history;
  const replaying = useRef(false);
  const undoRef = useRef<() => void>(() => {});
  /* What the next commit's toast should say instead of the generic removal
     notice. A replace removes a step by design, and "Deleted step b" beside
     "Replaced b with …" reads as two things having happened. Set by
     `replaceStep`, read once by the effect below. */
  const commitNotice = useRef<string | null>(null);
  const previousPresent = useRef(history.present);
  useEffect(() => {
    const before = previousPresent.current;
    previousPresent.current = history.present;
    if (replaying.current) {
      replaying.current = false;
      return;
    }
    if (before === history.present) return;
    const notice = commitNotice.current ?? removalNotice(before[flowId], history.present[flowId]);
    commitNotice.current = null;
    if (!notice) return;
    const committed = history.present;
    toast(notice, 'info', {
      action: {
        label: 'Undo',
        onClick: () => {
          if (historyRef.current.present === committed) undoRef.current();
        },
      },
    });
  }, [history.present, flowId, toast]);
  /* Every document the undo stack should hold right now: the parent's live
     draft plus each open child's. One helper, because a commit dispatched from
     six places must not be able to disagree with the others about which
     documents exist — and because a snapshot missing a child would make ⌘Z
     restore a canvas the child is not part of. */
  const historySnapshot = useCallback(
    (draft: FlowDefinition) => ({ ...docsSnapshot(docRegistryRef.current), [flowId]: draft }),
    [flowId],
  );
  /* The most recently emitted draft (final drag position included) — drag-end
     commits this directly rather than waiting on a further render. */
  const latestDraft = useRef<FlowDefinition>(definition);
  /* Set by a discrete structural edit (add/connect/param/delete) so the next
     emitted draft is pushed as one history entry; never set during a drag or
     on selection/viewport changes. */
  const pendingCommit = useRef(false);
  /* While a step is being dragged React Flow updates `nodes` on every pointer
     move. Serializing the whole flow and reporting it upward each frame (where
     the page stringifies it to compare with the saved copy) made dragging on a
     large flow stutter, and nothing needs the in-between positions: the drag
     is reported once, when it ends (`onNodeDragStop`). */
  const dragging = useRef(false);
  const [dragEnded, setDragEnded] = useState(0);

  /* Report the serializable draft upward after every graph edit. Mid-edit
     graphs can be cyclic through main ports — skip those reports (the last
     acyclic draft stands until the cycle is broken). A discrete edit flagged
     `pendingCommit` is coalesced into exactly one undo entry here, after the
     new graph state has rendered. */
  useEffect(() => {
    if (!onDefinitionChange || dragging.current) return;
    let draft: FlowDefinition;
    try {
      /* Provenance travels in the definition's settings, so the emitted draft
         carries the canvas's copy rather than the one the flow was loaded
         with — otherwise a source recorded here would be dropped by the next
         node drag. */
      const previous: FlowDefinition = {
        ...definition,
        settings: { ...definition.settings, test_data_sources: testDataSources },
      };
      draft = graphToFlow(nodes, edges, previous, pinnedData, (dropped) => {
        // Belt-and-braces: a connection referencing a node that
        // isn't on the canvas would otherwise fail Save server-side with no
        // way to recover short of reloading. Drop it here and say so, rather
        // than losing it silently.
        const count = dropped.length;
        toast(
          `Removed ${count} broken connection${count === 1 ? '' : 's'} that pointed at a step no longer on the canvas.`,
          'error',
        );
      });
    } catch {
      /* Cycle in progress: this transient graph is never emitted. Abandon any
         pending commit rather than carrying the stale flag forward — the edit
         that breaks the cycle will flag its own. Leaving it set would fire a
         spurious commit (wiping redo) on the next unrelated successful pass. */
      pendingCommit.current = false;
      return;
    }
    onDefinitionChange(draft);
    latestDraft.current = draft;
    if (pendingCommit.current) {
      pendingCommit.current = false;
      dispatchHistory({ type: 'commit', snapshot: historySnapshot(draft) });
    }
    // `dragEnded` re-runs this once a drag ends, with the final positions.
  }, [nodes, edges, definition, pinnedData, testDataSources, onDefinitionChange, toast, dragEnded]);

  /* Restore a snapshot onto the canvas. Runs through the same state as a live
     edit (which re-emits it via onDefinitionChange → the normal save path), and
     never sets `pendingCommit`, so applying an undo never pushes a new entry. */
  const applyDraft = useCallback(
    (snapshot: FlowDefinition) => {
      const graph = flowToGraph(snapshot, manifests);
      /* Carry the selection across. `flowToGraph` builds nodes with no
         `selected` flag, and React Flow reports that as an empty selection on
         the next tick — which cleared `selectedId` and closed the step panel
         on every ⌘Z (and on the removal toast's Undo), even when the step was
         still there. A step that survives the restore stays selected. */
      setNodes((current) => {
        const selected = new Set(current.filter((node) => node.selected).map((node) => node.id));
        return selected.size
          ? graph.nodes.map((node) => (selected.has(node.id) ? { ...node, selected: true } : node))
          : graph.nodes;
      });
      setEdges(graph.edges);
      setPinnedData(snapshot.pinned_data ?? {});
      setTestDataSources(snapshot.settings?.test_data_sources ?? {});
      /* Reconcile the inspector: if the restored graph no longer contains the
         selected node (undo of an add, redo of a delete), drop the selection so
         the panel never points at a node that isn't on the canvas. Synthetic
         member ids count too — a member survives undo of its own rename. */
      const memberIds = crewMemberGraph(snapshot.flow_type, graph.nodes).nodes;
      const validIds = new Set([...graph.nodes, ...memberIds].map((node) => node.id));
      setSelectedId((current) => (current && validIds.has(current) ? current : null));
      /* Same reconciliation for the multi-selection: drop the ids the
         restored graph no longer has (the survivors keep their flag above). */
      setSelectedIds((current) => current.filter((id) => validIds.has(id)));
    },
    [manifests, setNodes, setEdges, setPinnedData],
  );

  /* The whole product of a composer turn lands here, in one shot. The
     explicit commit is the point — it makes the turn exactly one history entry,
     so ⌘Z restores the pre-turn canvas rather than unwinding the agent's edits
     one at a time. `applyDraft` re-emits through `onDefinitionChange`, so the
     ordinary autosave path carries it to the server. Node positions come from
     the worker's auto-layout and are applied as-is. */
  const onComposerApply = useCallback(
    (definition: FlowDefinition) => {
      applyDraft(definition);
      latestDraft.current = definition;
      dispatchHistory({ type: 'commit', snapshot: historySnapshot(definition) });
    },
    [applyDraft],
  );

  /* Soft freeze covers undo/redo too, and for a sharper reason than the
     other edits: the agent is composing against the snapshot it was sent, so an
     undo landed mid-turn is overwritten seconds later by `onComposerApply` —
     the user would watch their own ⌘Z evaporate. Guarded in the callback rather
     than at the key handler so the toolbar buttons are covered by the same
     line. */
  /* Restoring a snapshot means restoring *every* document in it, not just the
     parent — that is the whole point of one stack spanning the canvas. The
     parent goes back through `applyDraft` (which re-emits it and carries it to
     the server the ordinary way); each child goes back into the registry, which
     the projection reads, so the frame repaints with it.

     A restored child stays **dirty**: undo moves the draft, it does not un-make
     the fact that this canvas has changes the server has not got. */
  const applySnapshot = useCallback(
    (snapshot: Readonly<Record<string, FlowDefinition>>) => {
      const parentDraft = snapshot[flowId];
      if (parentDraft) applyDraft(parentDraft);
      setDocRegistry((registry) => {
        let next = registry;
        for (const [docId, docDraft] of Object.entries(snapshot)) {
          if (docId === flowId) continue;
          if (next.get(docId)?.definition === docDraft) continue;
          next = withDocEdit(next, docId, docDraft);
        }
        return next;
      });
    },
    [flowId, applyDraft],
  );

  const undo = useCallback(() => {
    if (frozen || !canUndo(history)) return;
    applySnapshot(history.past[history.past.length - 1]!);
    replaying.current = true;
    dispatchHistory({ type: 'undo' });
  }, [history, applySnapshot, frozen]);
  undoRef.current = undo;

  /* Draft history: a restore the page wrote lands as one undo entry, exactly
     like a composer turn. */
  const lastRestored = useRef(restoredDraft?.nonce ?? 0);
  useEffect(() => {
    if (!restoredDraft || restoredDraft.nonce === lastRestored.current) return;
    lastRestored.current = restoredDraft.nonce;
    onComposerApply(restoredDraft.definition);
  }, [restoredDraft, onComposerApply]);

  const redo = useCallback(() => {
    if (frozen || !canRedo(history)) return;
    applySnapshot(history.future[0]!);
    replaying.current = true;
    dispatchHistory({ type: 'redo' });
  }, [history, applySnapshot, frozen]);
  /* The same stack, offered again in the step panel header: the panel can
     cover the toolbar's ↶ ↷, and ⌘Z in a text field is the field's own. */
  const stepHistory = useMemo<StepHistoryControls>(
    () => ({
      canUndo: !frozen && canUndo(history),
      canRedo: !frozen && canRedo(history),
      onUndo: undo,
      onRedo: redo,
    }),
    [frozen, history, undo, redo],
  );

  return {
    history,
    dispatchHistory,
    historySnapshot,
    commitNotice,
    latestDraft,
    pendingCommit,
    dragging,
    setDragEnded,
    onComposerApply,
    undo,
    redo,
    stepHistory,
  };
}
