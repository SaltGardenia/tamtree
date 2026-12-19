import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react';
import { useQueries } from '@tanstack/react-query';

import { getFlow } from '../../lib/api/flows';
import type { TrailStep } from '../subflow/drill-in';
import { childFlowId, isChildFlowStep } from '../subflow/subflow-nodes';
import type { CanvasNode } from '../convert';
import type { FlowDefinition } from '../types';
import { buildRegistry, dirtyDocs, markSaved, type DocRegistry } from './canvas-docs';
import type { ChildDraft } from './EditorSidePanel';

/** What the canvas hands the child documents. */
export interface ChildDocsInput {
  flowId: string;
  definition: FlowDefinition;
  nodes: CanvasNode[];
  /** The flows walked through to get here, innermost last. */
  trail?: readonly TrailStep[];
  expandedSteps: ReadonlySet<string>;
  docRegistry: DocRegistry;
  setDocRegistry: Dispatch<SetStateAction<DocRegistry>>;
  onChildDraftsChange?: (drafts: readonly ChildDraft[]) => void;
  savedChildren?: { ids: readonly string[]; nonce: number };
}

/** The child flows behind the open frames: fetched on the editor's own query
 *  key, kept in the document registry beside the parent, their unsaved drafts
 *  reported up to the page and their dirty flags cleared once it saves them. */
export function useChildDocs({
  flowId,
  definition,
  nodes,
  trail,
  expandedSteps,
  docRegistry,
  setDocRegistry,
  onChildDraftsChange,
  savedChildren,
}: ChildDocsInput) {
  /* The flows already open above this one, so a child that reaches back to any
     of them is refused rather than recursing. The flow being expanded counts:
     a step that runs its own flow is the shortest cycle there is. */
  const ancestors = useMemo(
    () => new Set([flowId, ...(trail ?? []).map((step) => step.flowId)]),
    [flowId, trail],
  );

  /* One query per expanded child, on the *same* key the editor uses — so
     expanding warms the cache that drilling in then reads, and the child
     editor paints from it without a spinner. */
  const expandedChildren = useMemo(
    () =>
      nodes
        .filter((node) => expandedSteps.has(node.id) && isChildFlowStep(node.data.instance.type))
        .map((node) => ({
          stepId: node.id,
          childId: childFlowId(node.data.instance.type, node.data.instance.params),
        }))
        .filter((entry): entry is { stepId: string; childId: string } => Boolean(entry.childId)),
    [nodes, expandedSteps],
  );

  /* `combine` rather than the raw result array, and this is load-bearing:
     `useQueries` hands back a fresh array of fresh result objects on every
     render, so a memo depending on it never settles — the projection would be
     rebuilt each pass, every node would get a new identity, and React Flow
     would re-render forever. Combining down to just the data lets React
     Query's structural sharing keep the reference stable while nothing has
     actually changed. */
  const childFlows = useQueries({
    queries: expandedChildren.map((entry) => ({
      queryKey: ['flow', entry.childId],
      queryFn: () => getFlow(entry.childId),
      /* An open frame keeps up with who holds the child's edit lock — the
         renewal cadence. The registry keeps this canvas's draft regardless. */
      refetchInterval: 20_000,
    })),
    combine: (results) => results.map((result) => result.data),
  });

  /* Where a child's step is *right now*, while it is being dragged. The
     document is the source of truth and this is a lens over it for the length
     of one gesture — the same shape `memberDims` uses, and for the same reason:
     a value React Flow produces per frame that must not rebuild the projection
     to be seen. Empty except during a drag. */
  const [liveChildPositions, setLiveChildPositions] = useState<
    Record<string, { x: number; y: number }>
  >({});
  const docSources = useMemo(
    () => [
      { flowId, definition, open: true },
      ...expandedChildren.map((entry, index) => {
        const lock = childFlows[index]?.edit_lock;
        return {
          flowId: entry.childId,
          definition: childFlows[index]?.definition,
          open: true,
          /* Someone else's live lock: this frame is theirs to edit for now. */
          lockedBy:
            lock && !lock.held && !lock.stale && lock.holder ? lock.holder.name || 'Someone' : null,
        };
      }),
    ],
    [flowId, definition, expandedChildren, childFlows],
  );
  useEffect(() => {
    /* `buildRegistry` returns the *previous* registry unchanged when nothing
       moved, so this settles immediately rather than looping: React bails out
       of a state update that returns the same reference. That property is the
       reason the registry is built by a pure function rather than assembled
       here. */
    setDocRegistry((previous) => buildRegistry(docSources, previous));
  }, [docSources]);

  /* The outbound half: whatever the server does not have yet, reported up to
     the page that can save it. The parent is excluded — its draft travels the
     ordinary `onDefinitionChange` channel and always has.

     Fired from an effect on the registry rather than at each edit site, so the
     six mutation paths that can dirty a child do not each have to remember to
     announce it. */
  /* Names, remembered rather than looked up: a dirty child survives its frame
     collapsing, and once collapsed its query is gone. A refusal still has to be
     able to say which flow it was about. */
  const childNames = useRef(new Map<string, string>());
  for (const child of childFlows) {
    if (child?.id && child.name) childNames.current.set(child.id, child.name);
  }
  useEffect(() => {
    if (!onChildDraftsChange) return;
    onChildDraftsChange(
      dirtyDocs(docRegistry)
        .filter((doc) => doc.flowId !== flowId)
        .map((doc) => ({
          flowId: doc.flowId,
          name: childNames.current.get(doc.flowId) ?? 'this sub-workflow',
          definition: doc.definition,
        })),
    );
  }, [docRegistry, flowId, onChildDraftsChange]);

  /* And the inbound half: the page reports which children actually reached the
     server, and their dirty flags clear. Only those — a partial failure has to
     leave the rest marked, or the author is told work is safe that is not. */
  const lastSavedChildren = useRef(savedChildren?.nonce ?? 0);
  useEffect(() => {
    if (!savedChildren || savedChildren.nonce === lastSavedChildren.current) return;
    lastSavedChildren.current = savedChildren.nonce;
    setDocRegistry((registry) => markSaved(registry, savedChildren.ids));
  }, [savedChildren]);

  /** A child's live draft — the registry's copy, which carries edits made in
   *  this canvas, falling back to what the query returned while the registry is
   *  still catching up on the first render after a child loads. */
  const childDraft = useCallback(
    (childId: string, fetched: FlowDefinition | null | undefined) =>
      docRegistry.get(childId)?.definition ?? fetched ?? null,
    [docRegistry],
  );

  return {
    ancestors,
    expandedChildren,
    childFlows,
    liveChildPositions,
    setLiveChildPositions,
    childDraft,
  };
}
