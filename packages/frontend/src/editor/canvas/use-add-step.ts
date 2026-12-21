import type { XYPosition } from '@xyflow/react';
import {
  type Dispatch,
  type MutableRefObject,
  type RefObject,
  type SetStateAction,
  useCallback,
} from 'react';
import {
  childPositionFor,
  parseSubflowNodeId,
  type FrameOrigin,
} from '../subflow/subflow-projection';
import { offsetOf, toDisplay } from '../subflow/subflow-reflow';
import { NODE_SLOT_W, TILE_SIZE } from './tiles';
import type { CanvasNode } from '../convert';
import { addStepToChild, connectInChild } from '../subflow/subflow-edit';
import type { useConnections } from './use-connections';
import type { useStepInserts } from './use-step-inserts';
import type { useSubflowProjection } from './use-subflow-projection';
import type { NodeManifest } from '../types';

/** Half a tile, so a click or drop lands the step *centred* on the pointer.
 *  Was `{95, 24}` — half the old 190px card. */
const DROP_OFFSET = { x: TILE_SIZE / 2, y: TILE_SIZE / 2 };

type Inserts = ReturnType<typeof useStepInserts>;
type Projection = ReturnType<typeof useSubflowProjection>;

/** Adding a step from the catalogue: after the selected step (in its own
 *  document, a frame's child included), after the step whose `+` was pressed,
 *  or into a free slot near the middle of the view. Moved out of `FlowCanvas`. */
export function useAddStep({
  frozen,
  nodes,
  selectedId,
  manifests,
  nodeOffsets,
  subflowGraph,
  frameOrigins,
  editChildDoc,
  addNode,
  appendAfter,
  wrapper,
  clickDrops,
  screenToFlowPosition,
  setAddAfterId,
}: {
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
  nodes: CanvasNode[];
  selectedId: string | null;
  manifests: Map<string, NodeManifest>;
  nodeOffsets: Projection['nodeOffsets'];
  subflowGraph: Projection['subflowGraph'];
  /** Each open frame's child id and pinned origin. */
  frameOrigins: MutableRefObject<Map<string, { childId: string; origin: FrameOrigin }>>;
  editChildDoc: ReturnType<typeof useConnections>['editChildDoc'];
  addNode: Inserts['addNode'];
  appendAfter: Inserts['appendAfter'];
  wrapper: RefObject<HTMLDivElement | null>;
  /** How many steps a click has placed, for the next free slot. */
  clickDrops: MutableRefObject<number>;
  screenToFlowPosition: (position: XYPosition) => XYPosition;
  setAddAfterId: Dispatch<SetStateAction<string | null>>;
}) {
  /** Add a step to the child `stepId`'s frame, at a point in flow coordinates,
   *  optionally wired after one of that child's own steps. */
  const addStepInFrame = useCallback(
    (
      stepId: string,
      manifest: NodeManifest,
      point: { x: number; y: number },
      after?: string,
    ) => {
      const held = frameOrigins.current.get(stepId);
      const node = nodes.find((candidate) => candidate.id === stepId);
      if (!held || !node) return;
      /* Flow coordinates → the frame's own space → the child's stored space.
         Three subtractions rather than one: the reflow's offset and the frame's
         position are both the parent's business, the origin is the child's.
         `point` is where the frame is *drawn*, because both callers work from
         what is on screen — a pointer for the drop, a projected node's own box
         for the `+`. */
      const frameOrigin = toDisplay(node.position, offsetOf(nodeOffsets, stepId));
      const relative = { x: point.x - frameOrigin.x, y: point.y - frameOrigin.y };
      const position = childPositionFor(relative, held.origin);
      editChildDoc(stepId, (child) => {
        const { definition, instance } = addStepToChild(child, manifest, position);
        if (!after) return definition;
        /* Wired onto the anchor's `main`, and only when both ends have one —
           the same rule the parent's own append follows. */
        const anchorInstance = (child.nodes ?? []).find((candidate) => candidate.id === after);
        const anchorManifest = anchorInstance ? manifests.get(anchorInstance.type) : undefined;
        const canChain =
          (anchorManifest?.outputs ?? []).some((port) => port.name === 'main') &&
          manifest.inputs.some((port) => port.name === 'main');
        if (!canChain) return definition;
        return connectInChild(definition, {
          fromNode: after,
          fromHandle: 'out-main',
          toNode: instance.id,
          toHandle: 'in-main',
        });
      });
    },
    [nodes, nodeOffsets, manifests, editChildDoc],
  );

  /* The three ways a step is added. All three now have to answer *which
     document*, so they sit below the frame hit-test rather than above it. */
  const onPaletteAdd = useCallback(
    (manifest: NodeManifest) => {
      if (frozen) return;
      /* A selection inside a frame anchors there: "add a step" while a child's
         step is selected means add it to that child, next to what you are
         looking at. */
      if (selectedId) {
        const projected = parseSubflowNodeId(selectedId);
        if (projected) {
          addAfterStep(selectedId, manifest);
          return;
        }
      }
      const anchor = nodes.find((node) => node.id === selectedId);
      if (anchor) {
        appendAfter(anchor, manifest);
        return;
      }
      const bounds = wrapper.current?.getBoundingClientRect();
      const screen = bounds
        ? { x: bounds.x + bounds.width / 2, y: bounds.y + bounds.height / 2 }
        : { x: 480, y: 360 };
      const slot = (clickDrops.current = (clickDrops.current + 1) % 8);
      const center = screenToFlowPosition(screen);
      addNode(manifest, {
        x: center.x - DROP_OFFSET.x + (slot % 4) * NODE_SLOT_W,
        // 80 is the mock's own row pitch (its last gap is 170, others
        // 180-230) — cosmetic, moves with the tile shrink rather than fighting it.
        y: center.y - DROP_OFFSET.y + Math.floor(slot / 4) * (TILE_SIZE + 80),
      });
    },
    [addNode, appendAfter, frozen, nodes, screenToFlowPosition, selectedId],
  );

  const addAfterStep = useCallback(
    (nodeId: string, manifest: NodeManifest) => {
      if (frozen) return;
      /* The `+` on a step inside a frame appends into *that child*, beside the
         step it was pressed on — the anchor's document decides, never the
         canvas's. */
      const projected = parseSubflowNodeId(nodeId);
      if (projected) {
        /* The projected node carries the step's frame-relative position — the
           projection is where that lives, not the parent's node array. */
        const node = subflowGraph.nodes.find((candidate) => candidate.id === nodeId);
        const frameNode = nodes.find((candidate) => candidate.id === projected.stepId);
        if (node && frameNode) {
          addStepInFrame(
            projected.stepId,
            manifest,
            /* The frame where it is drawn, plus the child step's frame-relative
               box — `addStepInFrame` takes a point on screen and undoes both. */
            (() => {
              const origin = toDisplay(
                frameNode.position,
                offsetOf(nodeOffsets, projected.stepId),
              );
              return {
                x: origin.x + node.position.x + NODE_SLOT_W,
                y: origin.y + node.position.y,
              };
            })(),
            projected.childNodeId,
          );
        }
        setAddAfterId(null);
        return;
      }
      const anchor = nodes.find((node) => node.id === nodeId);
      if (anchor) appendAfter(anchor, manifest);
      setAddAfterId(null);
    },
    [appendAfter, frozen, nodes, nodeOffsets, subflowGraph, addStepInFrame],
  );

  return { onPaletteAdd, addAfterStep };
}
