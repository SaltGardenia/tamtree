import { useCallback, useMemo, useState } from 'react';
import type { Edge } from '@xyflow/react';

import type { CanvasNode } from '../convert';
import { upstreamIds } from '../params/upstream-steps';
import { stepsRunFirst } from '../run/run-from-preflight';
import type { RunProgress } from '../run/run';
import { cannotDryRun, sendingSteps, type SendPlanSteps } from '../run/send-plan';
import { stepOrder } from '../steppanel/step-order';
import type { NodeManifest, PinnedData } from '../types';
import type { SelectedChildContext } from './canvas-docs';
import { handleName } from './display-graph';
import { downstreamOf } from './edge-insert';

/** What the canvas hands the step-graph reads. */
export interface StepGraphInput {
  nodes: CanvasNode[];
  edges: Edge[];
  manifests: Map<string, NodeManifest>;
  selected: CanvasNode | null;
  selectedChild: SelectedChildContext | null;
  selectedId: string | null;
  run: RunProgress | null | undefined;
  pinnedData: PinnedData;
}

/** The selected step's place in the graph, as the step panel and the Composer
 *  read it: what feeds it (by port, and every ancestor), the execution order,
 *  what a "Run from here" would run first and after, what the graph can send,
 *  and the Run-from-here hover scope. Pure reads of the graph; the one piece of
 *  state is the hover scope. */
export function useStepGraph({
  nodes,
  edges,
  manifests,
  selected,
  selectedChild,
  selectedId,
  run,
  pinnedData,
}: StepGraphInput) {
  /* What is wired into each of the selected step's *inputs*, port and all.
     `upstreamSteps` below cannot answer this — it is every ancestor, flattened,
     with the port thrown away — and "which branch is on `secondary`" is the
     first question asked of a Merge that produced half what was expected. */
  const inboundSources = useMemo(() => {
    if (!selected) return [];
    return edges
      .filter((edge) => edge.target === selected.id)
      .map((edge) => ({ port: handleName(edge.targetHandle, 'in-'), from: edge.source }));
  }, [selected, edges]);

  /* Steps feeding the selected node — the "Insert data" source and the
     expression hints. `upstreamNames` stays derived from it for the code hint.
     Every ancestor, nearest first, not just the direct input: see
     `upstream-steps.ts` for why the walk matches the runtime's reach. */
  // `nodes` gets a new array identity on every keystroke in any param field —
  // editing the selected step's own code is exactly this, and it does not
  // touch any ancestor's id, kind, category or display name. `upstreamSteps`
  // only reads those four fields, so keying its memo on this string rather
  // than on `nodes` itself keeps its *value* identity stable while typing.
  // Downstream, `useCodeData` depends on `upstreamSteps` identity to decide
  // when to rebuild the `@` completion source (`CodeEditor`'s completion
  // `Compartment`); without this, every keystroke reconfigured that
  // compartment mid-query and could discard a completion result CodeMirror
  // was about to show (found live). Later, category/kind/
  // display_name to the signature alongside id/kind when `upstreamSteps`
  // grew a `manifest` field (below) for the insert picker's step tiles —
  // still one string, still stable across a keystroke that touches none of
  // them. The `outputs` that field also carries now need no entry of their
  // own: a manifest arrives whole, so a step whose ports could have changed
  // is a step whose kind/category/display_name changed with them.
  const upstreamNodeSignature = useMemo(
    () =>
      nodes
        .map(
          (node) =>
            `${node.id}:${node.data.manifest?.kind}:${node.data.manifest?.category}:${node.data.manifest?.display_name}`,
        )
        .join('|'),
    [nodes],
  );
  const upstreamSteps = useMemo(() => {
    if (!selected) return [];
    /* Inside a frame the walk has to happen in the *child's* graph. The parent's
       edges do not mention a child's steps at all, so walking them would return
       an empty list and the Insert-data menu would quietly offer nothing — the
       same silent wrongness as the variables above, one surface along. */
    if (selectedChild) {
      const childNodes = selectedChild.definition.nodes ?? [];
      const byChildId = new Map(childNodes.map((instance) => [instance.id, instance]));
      const childEdges = (selectedChild.definition.connections ?? []).map((connection) => ({
        source: connection.from_node,
        target: connection.to_node,
      }));
      return upstreamIds(selectedChild.childNodeId, childEdges).flatMap((id) => {
        const instance = byChildId.get(id);
        if (!instance) return [];
        const manifest = manifests.get(instance.type);
        return [
          {
            id,
            name: id,
            isTrigger: manifest?.kind === 'trigger',
            /* The same three fields the parent branch below hands the insert
               picker's step tiles. A child's step has to arrive in the picker
               looking like every other step, or the tile inside a frame is the
               one that renders blank. */
            manifest: manifest
              ? {
                  category: manifest.category,
                  kind: manifest.kind,
                  display_name: manifest.display_name,
                  // The declared ports, so the picker can offer a branch of an
                  // upstream If rather than only its (nonexistent) `main`.
                  outputs: manifest.outputs,
                }
              : undefined,
          },
        ];
      });
    }
    const byId = new Map(nodes.map((node) => [node.id, node]));
    return upstreamIds(selected.id, edges).flatMap((id) => {
      const node = byId.get(id);
      if (!node) return [];
      return [
        {
          id: node.id,
          // The id, because it is what everything else calls this step: the
          // tile caption (`TamtreeNode`) and the `$node("id")` a pick writes.
          // The manifest's display name here made the menu list a step the
          // canvas doesn't show ("Set Fields" for a tile captioned "refund").
          name: node.id,
          // Only the empty-state wording depends on this now: since the
          // server resolves a trigger's declared schema and last real fire into
          // the same contract every other step gets.
          isTrigger: node.data.manifest?.kind === 'trigger',
          // The insert picker's own step tiles (`code-adapter.ts`'s
          // `toCatalogStep`) — a documented deviation, fixed now that
          // this file could be touched. `node.data`
          // already carries the full manifest; only the three fields the
          // tile actually reads travel here.
          manifest: node.data.manifest
            ? {
                category: node.data.manifest.category,
                kind: node.data.manifest.kind,
                display_name: node.data.manifest.display_name,
                // As in the child branch above: which outputs this step
                // declares is what lets the picker offer one of them.
                outputs: node.data.manifest.outputs,
              }
            : undefined,
        },
      ];
    });
    /* `nodes` is deliberately not a dep here — see `upstreamNodeSignature`
       above. `selectedChild` and `manifests` are: the child branch walks a
       different graph entirely, and neither of them is covered by a signature
       built from the *parent's* nodes. */
  }, [selected, selectedChild, edges, manifests, upstreamNodeSignature]);
  const upstreamNames = useMemo(() => upstreamSteps.map((step) => step.name), [upstreamSteps]);
  /** The names already taken, so the rename box can refuse a clash in the
   *  panel rather than at save time. */
  const nodeIdList = useMemo(() => nodes.map((node) => node.id), [nodes]);

  /* The inspector's `◂` / `▸` walk the flow in **execution** order, not
     the order tiles were dropped on the canvas. `stepOrder` is a topological
     sort that degrades to the given order on a cycle; see `step-order.ts`. */
  const stepOrderIds = useMemo(() => stepOrder(nodeIdList, edges), [nodeIdList, edges]);

  /* The same walk, named, for the Composer's context chips.

     **A step's name in this editor is its id.** Renaming rewrites the id and
     every reference to it (`onRenameNode`), and `params.name` is not declared
     by most manifests at all — so a chip built from the type's display name
     would put three chips reading "HTTP Request" on a flow with three of them.
     The chips therefore say what the `◂ parity` nav and the tile say, with
     the type underneath in the picker, where it is what tells two steps
     somebody called `check_1` and `check_2` apart.

     (`proposal.ts` labels a change row by `params.name` falling back to the
     type instead. That is the right rule *there*: a change row is often about
     a step the canvas does not have yet, whose id means nothing yet.) */
  const contextSteps = useMemo(() => {
    const byId = new Map(nodes.map((node) => [node.id, node]));
    return stepOrderIds.flatMap((id) => {
      const type = byId.get(id)?.data.instance.type;
      if (!type) return [];
      return [{ id, label: id, typeLabel: manifests.get(type)?.display_name ?? type }];
    });
  }, [stepOrderIds, nodes, manifests]);

  /* The step a run is executing, when it is *not* the selected one. This
     is the banner nobody plans for and everybody hits: you select a step, press
     Run, and nothing happens because something else is already running. */
  const otherRunningStep = useMemo(() => {
    if (!run || run.status !== 'running') return null;
    const running = Object.entries(run.nodes).find(([, state]) => state.status === 'running');
    if (!running) return null;
    return running[0] === selectedId ? null : running[0];
  }, [run, selectedId]);

  /* How many steps a "Run from here" would re-run after this one.
     `downstreamOf` includes the root, and the count is about what follows, so
     the root comes back off. Reused rather than re-walked: the splice logic
     already owns "everything after this node, cycles terminating". */
  const downstreamCount = useMemo(() => {
    if (!selectedId) return undefined;
    return Math.max(0, downstreamOf(selectedId, edges, new Set<string>()).size - 1);
  }, [selectedId, edges]);

  /* The earlier steps a "Run from here" runs first, because they have no data
     to give it (`upstream_to_run`). They may send or call something, so the
     footer names them before the press and the hover dim includes them. */
  const nodeTypes = useMemo(
    () => new Map(nodes.map((node) => [node.id, node.data.instance.type])),
    [nodes],
  );
  const nodeParams = useMemo(
    () => new Map(nodes.map((node) => [node.id, node.data.instance.params])),
    [nodes],
  );
  const runFirst = useMemo(
    () =>
      selectedId
        ? stepsRunFirst(selectedId, nodeTypes, manifests, edges, pinnedData, nodeParams)
        : [],
    [selectedId, nodeTypes, manifests, edges, pinnedData, nodeParams],
  );
  /* What the step panel's Test step needs from the graph: whether the step can
     send, and whether it can preview. */
  const sendPlanSteps = useMemo((): SendPlanSteps => {
    const instances = nodes.map((node) => node.data.instance);
    return { sending: sendingSteps(instances, manifests), blocked: cannotDryRun(instances, manifests) };
  }, [nodes, manifests]);

  /* Hovering Run from here dims everything the run would not touch. The
     set is computed on hover rather than kept live: it is only ever read while
     a pointer rests on one button, and recomputing a graph walk on every edge
     change to serve a hover nobody is performing is work for nothing. */
  const [runScope, setRunScope] = useState<ReadonlySet<string> | null>(null);
  const onRunScopeHover = useCallback(
    (active: boolean) => {
      if (!active || !selectedId) {
        setRunScope(null);
        return;
      }
      setRunScope(new Set([...downstreamOf(selectedId, edges, new Set<string>()), ...runFirst]));
    },
    [selectedId, edges, runFirst],
  );

  return {
    inboundSources,
    upstreamSteps,
    upstreamNames,
    nodeIdList,
    stepOrderIds,
    contextSteps,
    otherRunningStep,
    downstreamCount,
    nodeTypes,
    nodeParams,
    sendPlanSteps,
    runScope,
    onRunScopeHover,
  };
}
