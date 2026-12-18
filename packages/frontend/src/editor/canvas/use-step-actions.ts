import { useCallback, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import type { Edge } from '@xyflow/react';

import { newNodeInstance, type CanvasNode } from '../convert';
import { bridgeEdges } from '../delete-heal';
import { replaceNode } from '../replace-node';
import { inheritMembership, type ReflowMembership } from '../subflow/subflow-reflow';
import type { NodeManifest, PinnedData } from '../types';
import { nodeIdProblem, renameRefsInParams } from './node-rename';
import { NODE_SLOT_W } from './tiles';
import type { useDraftHistory } from './use-draft-history';

type DraftHistory = ReturnType<typeof useDraftHistory>;

/** What the canvas hands the step actions. */
export interface StepActionsInput extends Pick<DraftHistory, 'commitNotice' | 'pendingCommit'> {
  /** The step the panel is on: the one each action names. */
  panelId: string | null;
  nodes: CanvasNode[];
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  edges: Edge[];
  setEdges: Dispatch<SetStateAction<Edge[]>>;
  setPinnedData: Dispatch<SetStateAction<PinnedData>>;
  setSelectedId: Dispatch<SetStateAction<string | null>>;
  setSelectedIds: Dispatch<SetStateAction<string[]>>;
  /** Bumped to bring the panel back, on the replaced step. */
  setInspectorReopen: Dispatch<SetStateAction<number>>;
  /** Opens the catalogue on the step being replaced. */
  setReplaceId: Dispatch<SetStateAction<string | null>>;
  closePanelNow: () => void;
  /** Which nodes each open frame pushes aside; a duplicate joins its source's. */
  frameMembers: MutableRefObject<Map<string, ReflowMembership>>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
}

/** What the step panel's header does to its step: duplicate, replace, delete
 *  and rename, each as one undo entry. A rename is a refactor: references,
 *  edges, pinned output and the selection move with the id. */
export function useStepActions({
  panelId,
  nodes,
  setNodes,
  edges,
  setEdges,
  setPinnedData,
  setSelectedId,
  setSelectedIds,
  setInspectorReopen,
  setReplaceId,
  closePanelNow,
  frameMembers,
  frozen,
  commitNotice,
  pendingCommit,
}: StepActionsInput) {
  /* Duplicate: a copy of the step, offset so it doesn't land underneath the
     original, unconnected, and *selected* — the copy is what you want to edit,
     and leaving the original selected would have you editing the wrong one.
     `newNodeInstance` mints the id against the existing set, so the copy can
     never collide with a node an expression already references. */
  const onDuplicateNode = useCallback(() => {
    if (!panelId || frozen) return;
    setNodes((current) => {
      const source = current.find((node) => node.id === panelId);
      if (!source || !source.data.manifest) return current;
      const position = { x: source.position.x + NODE_SLOT_W, y: source.position.y + 24 };
      const existing = new Set(current.map((node) => node.id));
      const instance = {
        ...newNodeInstance(source.data.manifest, position, existing),
        // Everything the user configured comes along; only identity changes.
        params: structuredClone(source.data.instance.params),
        settings: { ...source.data.instance.settings },
        credentials: { ...source.data.instance.credentials },
      };
      /* The copy sits beside the original in stored space, so it moves with the
         original when a frame is open. Same reason as `appendAfter`. */
      inheritMembership(frameMembers.current, source.id, instance.id);
      return [
        ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position,
          selected: true,
          data: { instance, manifest: source.data.manifest, runStatus: 'idle' as const },
        },
      ];
    });
    pendingCommit.current = true;
  }, [panelId, setNodes, frozen]);

  /* Replace: swap the panel's step for one of another kind, as one undo entry.
     `replace-node.ts` owns every decision — the fresh id, which connections
     move, which config carries — and this owns the state, the way
     `insertIntoEdge` does for a splice. The selection follows onto the new
     step in the same render, as a rename's does, so the open panel shows it.
     Pinned output stays behind: it was the old step's shape, not the new one's.

     Whatever could not come across is said, not left to be discovered: a
     connection with nowhere to land, and the steps whose references now point
     at a step with a different output. */
  const onReplaceNode = useCallback(() => {
    if (!panelId || frozen) return;
    /* The panel steps aside while the picker asks its question. The catalogue
       is a canvas overlay and the workbench covers the canvas, so left open it
       would bury the picker it just asked for; closing it also lets you watch
       the tile swap. `replaceStep` opens the panel again, on the new step. */
    closePanelNow();
    setReplaceId(panelId);
  }, [panelId, frozen, closePanelNow]);

  const replaceStep = useCallback(
    (oldId: string, manifest: NodeManifest) => {
      if (frozen) return;
      const result = replaceNode(nodes, edges, oldId, manifest);
      if (!result) return;
      setNodes(result.nodes);
      setEdges(result.edges);
      setPinnedData((current) => {
        if (!(oldId in current)) return current;
        const rest = { ...current };
        delete rest[oldId];
        return rest;
      });
      /* Selected directly, as a rename does: `selectNodeById` checks the id
         against this render's `nodes`, where the new step is not yet. The
         reopen counter then brings the panel back, on the new step. */
      setSelectedId(result.newId);
      setSelectedIds([result.newId]);
      setInspectorReopen((n) => n + 1);
      pendingCommit.current = true;

      const notes: string[] = [];
      if (result.dropped.length > 0) {
        notes.push(
          `${result.dropped.length === 1 ? 'A connection' : `${result.dropped.length} connections`} couldn’t move across (${result.dropped.join(', ')}) — reconnect ${result.dropped.length === 1 ? 'it' : 'them'}.`,
        );
      }
      if (result.readers.length > 0) {
        notes.push(
          `${result.readers.join(', ')} ${result.readers.length === 1 ? 'reads' : 'read'} from it — check the fields still exist.`,
        );
      }
      // Said by the commit's own toast, which carries the Undo.
      commitNotice.current = `Replaced ${oldId} with ${result.newId}.${notes.length > 0 ? ` ${notes.join(' ')}` : ''}`;
    },
    [frozen, nodes, edges, setNodes, setEdges, setPinnedData, setSelectedIds],
  );

  /* Delete: the same thing Backspace does, said out loud. The keyboard route
     is undiscoverable and unavailable to anyone who can't reach that key.

     **The panel's step, not the canvas's selection.** They are the same thing
     until you click elsewhere with the panel open, and this button sits inside
     the panel naming one step — so it has to be that one. Backspace still acts
     on the selection, which is what a key pressed over the canvas should do. */
  const onDeleteNode = useCallback(() => {
    if (!panelId || frozen) return;
    setNodes((current) => current.filter((node) => node.id !== panelId));
    /* The chain through it stays joined (`delete-heal.ts`): the same rule the
       Backspace route applies in `onNodesDeleteHealed`. */
    setEdges((current) => [
      ...current.filter((edge) => edge.source !== panelId && edge.target !== panelId),
      ...bridgeEdges(current, new Set([panelId])),
    ]);
    pendingCommit.current = true;
  }, [panelId, setNodes, setEdges, frozen]);

  /* Rename: a step's id is its name — the tile's caption, the pill menu's
     section header, and what `$node("id")` means in every expression in the
     flow. So a rename is a refactor, not a label edit: the node, its edges, its
     pinned output and every reference to it in every other step's params move
     together. Missing one reference would leave a flow that saves cleanly and
     fails at run time with "unknown node", which is exactly the failure a
     rename must not be able to cause.

     Refused rather than silently corrected when the new name is taken or would
     break the `$node("…")` literal — `nodeIdProblem` holds that rule, and the
     panel shows the same sentence it returns.

     Takes an explicit id rather than reading `selectedId`. It had two callers
     — the panel, which renames the selection, and the tile's inline rename,
     which named the step it was drawn on — and only the panel is left now that
     edit mode has gone. The signature stays as it is because it is the honest
     one: a rename names a step, and a body that reads the selection instead
     would refactor whichever step won a race the caller cannot see. */
  const renameNodeById = useCallback(
    (fromId: string, nextId: string) => {
      if (!fromId || frozen) return;
      const name = nextId.trim();
      if (name === fromId) return;
      const existing = new Set(nodes.map((node) => node.id));
      if (nodeIdProblem(name, existing, fromId)) return;
      const selectedId = fromId;
      setNodes((current) =>
        current.map((node) => {
          const params = renameRefsInParams(node.data.instance.params, selectedId, name);
          if (node.id !== selectedId) {
            return params === node.data.instance.params
              ? node
              : { ...node, data: { ...node.data, instance: { ...node.data.instance, params } } };
          }
          return {
            ...node,
            id: name,
            data: { ...node.data, instance: { ...node.data.instance, id: name, params } },
          };
        }),
      );
      setEdges((current) =>
        current.map((edge) =>
          edge.source === selectedId || edge.target === selectedId
            ? {
                ...edge,
                source: edge.source === selectedId ? name : edge.source,
                target: edge.target === selectedId ? name : edge.target,
              }
            : edge,
        ),
      );
      // Pinned output is keyed by node id; leaving it behind would
      // strand a pinned sample under a step that no longer exists and quietly
      // un-pin the one being renamed.
      setPinnedData((current) => {
        if (!(selectedId in current)) return current;
        const { [selectedId]: pinned, ...rest } = current;
        return { ...rest, [name]: pinned };
      });
      // Follow the selection across the rename in the same render, rather than
      // waiting for React Flow's selection change: for one frame `selectedId`
      // would otherwise name a node that no longer exists, and the effect that
      // prunes stale selections would deselect the step being renamed.
      setSelectedId((current) => (current === selectedId ? name : current));
      setSelectedIds((current) => current.map((id) => (id === selectedId ? name : id)));
      pendingCommit.current = true;
    },
    [nodes, setNodes, setEdges, setPinnedData, setSelectedIds, frozen],
  );

  /** The panel's signature, unchanged: rename the selection. */
  const onRenameNode = useCallback(
    (nextId: string) => {
      if (!panelId) return;
      // `renameNodeById` moves the selection onto the new name in the same
      // render, so the panel follows for free.
      renameNodeById(panelId, nextId);
    },
    [panelId, renameNodeById],
  );

  return {
    onDuplicateNode,
    onReplaceNode,
    replaceStep,
    onDeleteNode,
    renameNodeById,
    onRenameNode,
  };
}
