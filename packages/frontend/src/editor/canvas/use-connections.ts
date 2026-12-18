import { useCallback, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import {
  addEdge,
  type Connection as RFConnection,
  type Edge,
  type IsValidConnection,
  type XYPosition,
} from '@xyflow/react';

import type { useToast } from '../../components/ui';
import { edgeId, type CanvasNode } from '../convert';
import { parseSubflowEdgeId, parseSubflowNodeId, type FrameOrigin } from '../subflow/subflow-projection';
import { connectInChild, reconnectInChild } from '../subflow/subflow-edit';
import type { FlowDefinition, PortType } from '../types';
import { docsSnapshot, withDocEdit, type DocRegistry } from './canvas-docs';
import { handleName } from './display-graph';
import { portDrop, type ConnectEndState, type PortDrop } from './drop-connect';
import { reconnectEdges } from './edge-reconnect';
import { arePortsCompatible } from './ports';
import type { useDraftHistory } from './use-draft-history';

type DraftHistory = ReturnType<typeof useDraftHistory>;

/** What the canvas hands the connection handlers. */
export interface ConnectionsInput
  extends Pick<DraftHistory, 'dispatchHistory' | 'latestDraft' | 'pendingCommit'> {
  flowId: string;
  nodes: CanvasNode[];
  setEdges: Dispatch<SetStateAction<Edge[]>>;
  /** The projected child nodes of the open frames. */
  subflowNodesRef: MutableRefObject<CanvasNode[]>;
  /** Each open frame's child id and pinned origin. */
  frameOrigins: MutableRefObject<Map<string, { childId: string; origin: FrameOrigin }>>;
  docRegistryRef: MutableRefObject<DocRegistry>;
  setDocRegistry: Dispatch<SetStateAction<DocRegistry>>;
  isCrew: boolean;
  screenToFlowPosition: (position: XYPosition) => XYPosition;
  /** Opens the picker for a port let go over blank canvas. */
  setPortDropTarget: Dispatch<SetStateAction<PortDrop | null>>;
  toast: ReturnType<typeof useToast>['toast'];
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
}

/** Drawing and re-aiming connections: the port-type check React Flow asks
 *  before a drop, the reason given when it refuses, and the edit itself, made
 *  on the parent or, inside an open frame, on the child (`editChildDoc`). */
export function useConnections({
  flowId,
  nodes,
  setEdges,
  subflowNodesRef,
  frameOrigins,
  docRegistryRef,
  setDocRegistry,
  isCrew,
  screenToFlowPosition,
  setPortDropTarget,
  toast,
  frozen,
  dispatchHistory,
  latestDraft,
  pendingCommit,
}: ConnectionsInput) {
  const portType = useCallback(
    (nodeId: string, handle: string | null | undefined, side: 'inputs' | 'outputs') => {
      /* A step inside an open frame is not in the parent's array, so it
         has to be looked up in the projection. Without this every connection
         inside a child was refused as *incompatible* — `portType` returned
         undefined, `isValidConnection` read that as "no such port", and the
         drag snapped back with no reason given. Found in a browser; the flags
         were on and the handles were live, which is what made it look like a
         gesture problem rather than a lookup one. */
      const node =
        nodes.find((candidate) => candidate.id === nodeId) ??
        subflowNodesRef.current.find((candidate) => candidate.id === nodeId);
      const name = handleName(handle, side === 'inputs' ? 'in-' : 'out-');
      const spec = node?.data.manifest?.[side].find((port) => port.name === name);
      return spec?.type as PortType | undefined;
    },
    [nodes],
  );

  const isValidConnection: IsValidConnection = useCallback(
    (connection) => {
      if (!connection.source || !connection.target) return false;
      /* Both ends must belong to the same document. One comparison covers
         all three illegal cases — parent→child, child→parent and child A→child
         B — because `undefined === undefined` is the parent-to-parent case and
         two different step ids are two different children.

         Armed now, ahead of phase 6 turning `connectable` on: a cross-document
         edge cannot be *drawn* today, and a rule that arrives in the same
         change as the ability to break it is a rule nobody can test in
         isolation. An edge between two flows has nowhere to be stored — the
         parent's definition cannot name a step it does not contain — so
         the way across is the sub-workflow step's own ports, which is exactly
         what they are for. */
      const sourceDoc = parseSubflowNodeId(connection.source)?.stepId;
      const targetDoc = parseSubflowNodeId(connection.target)?.stepId;
      if (sourceDoc !== targetDoc) return false;
      const fromType = portType(connection.source, connection.sourceHandle, 'outputs');
      const toType = portType(connection.target, connection.targetHandle, 'inputs');
      if (!fromType || !toType) return false;
      return arePortsCompatible(fromType, toType);
    },
    [portType],
  );

  /**
   * Apply an edit to the child whose frame `stepId` names, and commit it.
   *
   * The front door every structural handler goes through: it resolves the step
   * to its document, hands the editor the child's current draft, and stores
   * whatever comes back. Returning the same definition means "nothing to do"
   * and costs neither a dirty flag nor a history entry.
   *
   * The soft freeze is enforced here rather than at each caller. A
   * composer turn hands back a whole parent definition, and a child edit landing
   * mid-turn would sit between the pre-turn canvas and the turn's commit — which
   * is exactly the single-⌘Z guarantee the freeze exists to protect. One gate
   * means a seventh mutation path cannot forget it.
   */
  const editChildDoc = useCallback(
    (stepId: string, edit: (child: FlowDefinition) => FlowDefinition): boolean => {
      if (frozen) return false;
      const held = frameOrigins.current.get(stepId);
      if (!held) return false;
      const doc = docRegistryRef.current.get(held.childId);
      if (!doc) return false;
      const next = edit(doc.definition);
      if (next === doc.definition) return false;
      setDocRegistry((registry) => withDocEdit(registry, held.childId, next));
      /* Committed against the parent's last emitted draft: the snapshot is the
         whole canvas, so a child's structural edit is one entry in the same
         stack, in the order it happened. */
      dispatchHistory({
        type: 'commit',
        snapshot: { ...docsSnapshot(docRegistryRef.current), [flowId]: latestDraft.current, [held.childId]: next },
      });
      return true;
    },
    [frozen, flowId],
  );

  /**
   * The reason, delivered.
   *
   * React Flow has no "this connection was rejected" callback — `isValidConnection`
   * returns a boolean and the drag simply snaps back — so the *why* has to ride
   * on connect-end, where the handle the drag finished over is still known.
   *
   * The wording teaches the model rather than denying the action. An edge
   * between two workflows has nowhere to live: the parent's definition cannot
   * name a step it does not contain, and the child's cannot name one
   * outside itself. The way across is the sub-workflow step's own input and
   * output ports, which is exactly what they are for — and a user told that has
   * a next move, where one told "not allowed" has none.
   */
  const onConnectEnd = useCallback(
    (event: MouseEvent | TouchEvent, state: ConnectEndState) => {
      if (state.isValid) return;
      const from = state.fromHandle?.nodeId;
      const to = state.toHandle?.nodeId;
      if (from && !to) {
        /* Let go over blank canvas: offer the picker, wired from that port
           (canvas-replace-step item 4). Not on a crew canvas, whose tiles are
           members, and not inside a frame, whose steps live in the child. */
        if (frozen || isCrew || parseSubflowNodeId(from)) return;
        const pointer = 'changedTouches' in event ? event.changedTouches[0] : event;
        if (!pointer) return;
        const point = screenToFlowPosition({ x: pointer.clientX, y: pointer.clientY });
        const sourceManifest = nodes.find((node) => node.id === from)?.data.manifest;
        const drop = portDrop(state, point, sourceManifest);
        if (drop) setPortDropTarget(drop);
        return;
      }
      if (!from || !to) return;
      if (parseSubflowNodeId(from)?.stepId === parseSubflowNodeId(to)?.stepId) return;
      toast(
        'Steps in different workflows connect through the sub-workflow step’s own inputs and outputs.',
        'error',
      );
    },
    [toast, frozen, isCrew, nodes, screenToFlowPosition],
  );

  const onConnect = useCallback(
    (connection: RFConnection) => {
      if (frozen) return; // soft freeze
      /* Inside a frame the edge belongs to the child, not to this canvas.
         `isValidConnection` has already refused anything crossing documents, so
         by here both endpoints are in the same one. */
      const source = parseSubflowNodeId(connection.source);
      const target = parseSubflowNodeId(connection.target);
      if (source && target) {
        editChildDoc(source.stepId, (child) =>
          connectInChild(child, {
            fromNode: source.childNodeId,
            fromHandle: connection.sourceHandle,
            toNode: target.childNodeId,
            toHandle: connection.targetHandle,
          }),
        );
        return;
      }
      const id = edgeId({
        from_node: connection.source,
        from_port: handleName(connection.sourceHandle, 'out-'),
        to_node: connection.target,
        to_port: handleName(connection.targetHandle, 'in-'),
      });
      // `type: 'data'` — same renderer as every edge from `flowToGraph`.
      setEdges((current) => addEdge({ ...connection, id, type: 'data' }, current));
      pendingCommit.current = true;
    },
    [setEdges, frozen, editChildDoc],
  );

  /**
   * Re-aiming a connection you already drew.
   *
   * Until now an edge was final once released: `onConnect` existed and nothing
   * answered for either of its ends, so React Flow drew no reconnect anchors at
   * all and grabbing an arrow did nothing. Rewiring a step meant deleting the
   * connection and drawing it again — two gestures and a moment where the graph
   * says something nobody meant, on what is the single most common structural
   * edit anyone makes to a workflow.
   *
   * Both ends move: drag the head onto another step's input, or the tail onto
   * another output port. `isValidConnection` gates it exactly as it gates a
   * fresh connection, so a reconnect cannot make a link the port types refuse.
   * Dropped on empty canvas the edge snaps back — a connection is not deleted
   * by letting go in the wrong place.
   *
   * The rule itself is in `edge-reconnect.ts` — pure over the edge array, so
   * what the graph becomes can be tested without a canvas to drag on.
   */
  const onReconnect = useCallback(
    (oldEdge: Edge, connection: RFConnection) => {
      if (frozen) return; // soft freeze
      const projected = parseSubflowEdgeId(oldEdge.id);
      const source = parseSubflowNodeId(connection.source);
      const target = parseSubflowNodeId(connection.target);
      if (projected) {
        /* Re-aiming an edge *out* of its own document is the same refusal a
           fresh cross-document connection gets, and `isValidConnection`
           gates a reconnect exactly as it gates a connect — so both endpoints
           are already known to be in this child. The guard stays because the
           edit would otherwise write a dangling node id into the child. */
        if (source?.stepId !== projected.stepId || target?.stepId !== projected.stepId) return;
        editChildDoc(projected.stepId, (child) =>
          reconnectInChild(child, projected.childEdgeId, {
            fromNode: source.childNodeId,
            fromHandle: connection.sourceHandle,
            toNode: target.childNodeId,
            toHandle: connection.targetHandle,
          }),
        );
        return;
      }
      setEdges((current) => reconnectEdges(current, oldEdge.id, connection));
      pendingCommit.current = true;
    },
    [setEdges, frozen, editChildDoc],
  );

  return {
    isValidConnection,
    editChildDoc,
    onConnectEnd,
    onConnect,
    onReconnect,
  };
}
