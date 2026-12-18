import { useCallback, useMemo, useState } from 'react';
import type { Edge, useReactFlow } from '@xyflow/react';

import { overlayChangeCount, proposalOverlay } from '../composer/proposal';
import { flowToGraph, graphToConnections, type CanvasNode } from '../convert';
import type { FlowDefinition, NodeManifest } from '../types';
import { FOCUS_VIEW_OPTIONS } from './CanvasFurniture';
import { TILE_SIZE } from './tiles';

const EMPTY_IDS: ReadonlySet<string> = new Set<string>();

/** What the canvas hands the Composer's proposal. */
export interface ComposerProposalInput {
  nodes: CanvasNode[];
  edges: Edge[];
  definition: FlowDefinition;
  manifests: Map<string, NodeManifest>;
  /** Applies a definition as one history entry. */
  onComposerApply: (definition: FlowDefinition) => void;
  selectNodeById: (nodeId: string) => void;
  fitView: ReturnType<typeof useReactFlow>['fitView'];
}

/** A Composer turn's proposal, held instead of applied: the proposal itself,
 *  the steps the last approved one added, the steps a hovered change row names,
 *  the overlay it makes on the graph as it stands now and its ghost nodes and
 *  edges, and the panel's propose / discard / apply / highlight / go-to verbs. */
export function useComposerProposal({
  nodes,
  edges,
  definition,
  manifests,
  onComposerApply,
  selectNodeById,
  fitView,
}: ComposerProposalInput) {
  /* The turn's product, held instead of applied. Only ever one: a second turn
     supersedes the first (the panel marks the old card discarded), because two
     proposals drawn over one graph is two futures on one canvas. */
  const [proposal, setProposal] = useState<FlowDefinition | null>(null);
  /* The steps the proposal the user *just approved* added — carried for the
     rest of the turn as a `✦ Added` tag and a green ring, so the thing you
     approved and the thing that landed can be seen to be the same thing. */
  const [appliedNodes, setAppliedNodes] = useState<ReadonlySet<string>>(EMPTY_IDS);
  /* The steps a hovered change row names. Declared up here rather than
     beside the run-scope dim it shares an effect with, because `displayNodes`
     reads it and hook order is call order. */
  const [changeScope, setChangeScope] = useState<ReadonlySet<string> | null>(null);

  const onComposerPropose = useCallback((definition: FlowDefinition) => {
    // The previous turn's applause stops when the next turn speaks.
    setAppliedNodes(EMPTY_IDS);
    setProposal(definition);
  }, []);

  const onComposerDiscardProposal = useCallback(() => {
    setProposal(null);
    setChangeScope(null);
  }, []);

  /* Apply is the *first* moment the document changes. It goes through the same
     `onComposerApply` a turn used to reach directly, so the whole proposal is
     still exactly one history entry and ⌘Z is still the way back. */
  const onComposerApplyProposal = useCallback(
    (definition: FlowDefinition) => {
      const existing = new Set(nodes.map((node) => node.id));
      setAppliedNodes(
        new Set(definition.nodes.filter((node) => !existing.has(node.id)).map((node) => node.id)),
      );
      setProposal(null);
      setChangeScope(null);
      onComposerApply(definition);
    },
    [nodes, onComposerApply],
  );

  const onComposerHighlight = useCallback((nodeIds: readonly string[] | null) => {
    setChangeScope(nodeIds && nodeIds.length > 0 ? new Set(nodeIds) : null);
  }, []);

  /* A change row was clicked. A row about a step that exists selects it — the
     inspector is where the user finishes the job, and the before/after card is
     waiting there. A row about a ghost has no inspector to open (the document
     has never heard of that step), so it frames it instead: seeing where the
     new step would sit is the whole of what can be said about it yet. */
  const onComposerGoToChange = useCallback(
    (nodeIds: readonly string[], ghost: boolean) => {
      const frame = () => {
        if (nodeIds.length === 0) return;
        void fitView({ nodes: nodeIds.map((id) => ({ id })), ...FOCUS_VIEW_OPTIONS });
      };
      if (ghost) {
        frame();
        return;
      }
      const target = nodeIds.find((id) => nodes.some((node) => node.id === id));
      if (!target) {
        frame();
        return;
      }
      selectNodeById(target);
      void fitView({ nodes: [{ id: target }], ...FOCUS_VIEW_OPTIONS });
    },
    [nodes, selectNodeById, fitView],
  );

  /* What the proposal does to the graph *as it stands now* — recomputed on
     every edit under it, so a ghost never outlives the step it was about. */
  const proposalView = useMemo(
    () =>
      proposal
        ? proposalOverlay(
            nodes.map((node) => node.data.instance),
            graphToConnections(edges),
            proposal,
            /* Flow settings and variables are not on the canvas, so they come
               from the definition rather than from the graph — but they still
               count, or the bar and the card disagree. */
            { settings: definition.settings, variables: definition.variables },
          )
        : null,
    [proposal, nodes, edges, definition.settings, definition.variables],
  );

  /* The number in the bar, and the number in the card, from one overlay — a
     canvas claiming "2 changes" beside a list of three is the exact failure
     `compareGraphs` exists to prevent. */
  const proposalChangeCount = proposalView ? overlayChangeCount(proposalView) : 0;

  /* The ghosts as React Flow sees them. Built by the same `flowToGraph` the
     real canvas is built by — a second converter is how the ghost and the tile
     it becomes on Apply would drift — then locked down: out of `nodes` state
     entirely, so `graphToFlow` never sees one and a proposal can never be
     saved by accident, and undraggable/unselectable/undeletable, so none of
     the canvas's verbs can reach a step that is not there. */
  const ghostGraph = useMemo(() => {
    if (!proposalView || proposalView.ghostNodes.length === 0) {
      return { nodes: [] as CanvasNode[], edges: [] as Edge[] };
    }
    const graph = flowToGraph(
      {
        ...(proposal as FlowDefinition),
        nodes: proposalView.ghostNodes,
        connections: proposalView.ghostEdges,
      },
      manifests,
    );
    return {
      nodes: graph.nodes.map((node) => ({
        ...node,
        draggable: false,
        selectable: false,
        deletable: false,
        focusable: false,
        /* React Flow keeps no measurement for a node that is not in its own
           state — the crew-member projection feeds one back from a
           ResizeObserver for exactly this reason, and a node with no size
           renders `visibility: hidden` forever. A tile does not need
           observing: `TILE_SIZE` is its geometry in every state, by
           construction (`tiles.ts`). */
        measured: { width: TILE_SIZE, height: TILE_SIZE },
        data: { ...node.data, proposed: 'added' as const },
      })),
      edges: graph.edges.map((edge) => ({
        ...edge,
        selectable: false,
        deletable: false,
        // A ghost is a proposal, not a connection. It becomes editable by being
        // applied.
        reconnectable: false,
        data: { ...edge.data, proposed: 'added' as const },
      })),
    };
  }, [proposalView, proposal, manifests]);

  return {
    proposal,
    appliedNodes,
    changeScope,
    onComposerPropose,
    onComposerDiscardProposal,
    onComposerApplyProposal,
    onComposerHighlight,
    onComposerGoToChange,
    proposalView,
    proposalChangeCount,
    ghostGraph,
  };
}
