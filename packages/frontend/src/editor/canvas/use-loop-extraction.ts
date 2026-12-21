import type { Edge } from '@xyflow/react';
import {
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
  useCallback,
  useMemo,
  useState,
} from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { useToast } from '../../components/ui';
import { createFlow, publishFlow, type StudioFlow } from '../../lib/api/flows';
import { parseSubflowNodeId } from '../subflow/subflow-projection';
import { inheritMembership, type ReflowMembership } from '../subflow/subflow-reflow';
import type { CanvasNode } from '../convert';
import {
  extractionEligibility,
  loopBodyDefinition,
  loopStepInstance,
  replaceChainWithLoop,
  LOOP_TYPE,
} from '../subflow/extract-loop';
import type { FlowDefinition, NodeManifest } from '../types';
import type { useDraftHistory } from './use-draft-history';

type DraftHistory = ReturnType<typeof useDraftHistory>;

/**
 * "Move into a loop": turn the selected run of steps into a published body
 * flow plus one Loop step that runs it once per item. The ramp from the
 * implicit item loop (invisible, all-or-nothing) to the explicit Loop node
 * (per-item failure isolation, per-pass retries, visible progress) — see
 * https://docs.tamtree.io/user-guide/workflows/pipelines-and-crews/. The rule and the rewrite are pure (`extract-loop.ts`);
 * everything React or server-side lives here.
 * Moved out of `FlowCanvas`.
 */
export function useLoopExtraction({
  flowType,
  nodes,
  edges,
  setNodes,
  setEdges,
  selectedId,
  selectedIds,
  setSelectedId,
  setSelectedIds,
  setMenuAt,
  frozen,
  manifests,
  flowName,
  toast,
  frameMembers,
  pendingCommit,
}: Pick<DraftHistory, 'pendingCommit'> & {
  flowType: FlowDefinition['flow_type'];
  nodes: CanvasNode[];
  edges: Edge[];
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  setEdges: Dispatch<SetStateAction<Edge[]>>;
  selectedId: string | null;
  selectedIds: string[];
  setSelectedId: Dispatch<SetStateAction<string | null>>;
  setSelectedIds: Dispatch<SetStateAction<string[]>>;
  setMenuAt: Dispatch<SetStateAction<{ x: number; y: number } | null>>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
  manifests: Map<string, NodeManifest>;
  flowName?: string;
  toast: ReturnType<typeof useToast>['toast'];
  frameMembers: MutableRefObject<Map<string, ReflowMembership>>;
}) {
  const queryClient = useQueryClient();
  /* True while the body flow is being created and published — the action is two
     server round trips, and a second click mid-flight would make two bodies. */
  const [extracting, setExtracting] = useState(false);
  const extraction = useMemo(() => {
    if (flowType !== 'pipeline') {
      return { ok: false, reason: 'Loops are a pipeline step.' } as const;
    }
    /* A marquee or a ⌘-click can now span two documents, because a child's
       steps are selectable in place. The selection itself is allowed — refusing
       to *highlight* things would be a strange rule — but anything that acts on
       it has to be single-document, and this is the one such action today.
       Extracting a run of steps that lives in two flows has no meaning: the new
       loop body would have to be assembled out of two definitions and wired
       back into both. */
    /* `selectedId` as well as the list: a projected node's selection reaches the
       canvas through the change router (`member-dims`) before React Flow
       reports it back, so for one render the child's step is selected and the
       list does not know yet. */
    if ([selectedId, ...selectedIds].some((id) => id && parseSubflowNodeId(id))) {
      return {
        ok: false,
        reason: 'This selection spans two workflows. Select steps from one workflow.',
      } as const;
    }
    return extractionEligibility(nodes, edges, selectedIds);
  }, [flowType, nodes, edges, selectedId, selectedIds]);

  const moveIntoLoop = useCallback(async () => {
    if (frozen || extracting || !extraction.ok) return;
    setMenuAt(null);
    const loopManifest = manifests.get(LOOP_TYPE);
    const body = loopBodyDefinition(nodes, extraction.chain, manifests);
    if (!loopManifest || !body) {
      toast('Step types are still loading — try again in a moment.', 'error');
      return;
    }
    const head = nodes.find((node) => node.id === extraction.chain[0])!;
    const bodyName = `${flowName ?? 'Workflow'} — loop body`;

    setExtracting(true);
    let created: StudioFlow;
    try {
      created = await createFlow(bodyName, body, 'pipeline');
    } catch (error) {
      setExtracting(false);
      toast(
        `Couldn’t create the loop body: ${error instanceof Error ? error.message : 'the workflow was not created.'}`,
        'error',
      );
      return; // nothing was changed — the canvas is exactly as the author left it
    }
    /* A Loop resolves its body's *published* version at plan time, so the body
       is published here rather than left as a draft the author must remember
       to publish. A gate can legitimately refuse; the canvas rewrite still
       happens (the body exists and is referenced either way) and the toast says
       what is left to do rather than pretending the step is ready to run. */
    let publishFailure: string | null = null;
    try {
      await publishFlow(created.id);
    } catch (error) {
      publishFailure = error instanceof Error ? error.message : 'publishing was refused.';
    }
    queryClient.invalidateQueries({ queryKey: ['flows'] }); // the body-picker's list

    const loop = loopStepInstance(
      loopManifest,
      created.id,
      { x: head.position.x, y: head.position.y },
      new Set(nodes.map((node) => node.id)),
    );
    /* The loop stands exactly where the chain's head stood, so it takes the
       head's place in any open frame's reflow too. */
    inheritMembership(frameMembers.current, head.id, loop.id);
    const next = replaceChainWithLoop(nodes, edges, extraction.chain, loop, loopManifest);
    setNodes(next.nodes);
    setEdges(next.edges);
    setSelectedId(loop.id);
    setSelectedIds([loop.id]);
    /* One flagged commit for the whole rewrite: ⌘Z puts the steps back on this
       canvas in one go. The body flow it created is a separate workflow and
       stays — undo is a canvas history, not a server one, and the toast says so
       rather than letting the author discover the leftover later. */
    pendingCommit.current = true;
    setExtracting(false);

    const count = extraction.chain.length;
    const moved = `Moved ${count} step${count === 1 ? '' : 's'} into “${created.name}”`;
    toast(
      publishFailure === null
        ? `${moved}, which now runs once per item. Undo puts them back here — the new workflow stays.`
        : `${moved}, but it isn’t published: ${publishFailure} Publish it before this loop can run.`,
      publishFailure === null ? 'success' : 'error',
    );
  }, [
    frozen,
    extracting,
    extraction,
    manifests,
    nodes,
    edges,
    flowName,
    queryClient,
    setNodes,
    setEdges,
    toast,
  ]);

  return { extraction, extracting, moveIntoLoop };
}
