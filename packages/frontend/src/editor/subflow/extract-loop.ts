/**
 * "Move into a loop" — the ramp from the implicit item loop to the
 * explicit Loop node.
 *
 * Every step already runs once per input item; that fan-out is invisible and
 * all-or-nothing. The Loop node is the durability upgrade — per-item failure
 * isolation, per-pass retries, visible progress — but reaching it by hand means
 * building a second flow, copying steps into it, publishing it and rewiring the
 * parent. This module is that transformation, done for the author: the diff
 * between the two showcase flows in `examples/packages/topic-to-video/` is
 * exactly what `loopBodyDefinition` + `replaceChainWithLoop` produce.
 *
 * Pure (React-free, no I/O) so the eligibility rule and the graph rewrite are
 * unit tested directly, exactly as `conversion.ts` is; the canvas wires
 * create/publish/toast/undo around it.
 *
 * The v1 rule is deliberately narrow: a **connected, linear, single-entry,
 * single-exit run of ordinary steps**. Anything else is refused with a plain
 * one-line reason rather than transformed on a guess — a silently wrong rewrite
 * of someone's flow is far worse than a button that says why it won't fire.
 */

import type { Edge } from '@xyflow/react';

import { edgeId, newNodeInstance, type CanvasNode } from '../convert';
import type { FlowDefinition, NodeInstance, NodeManifest, PortSpec } from '../types';

export const LOOP_TYPE = 'tamtree.loop';
export const SUBWORKFLOW_TRIGGER_TYPE = 'tamtree.subworkflow_trigger';
export const RETURN_TYPE = 'tamtree.return';

/** Steps that are themselves a child workflow. `tamtree.loop` is caught by the
 *  port rules too (main + failed), but Sub-workflow and Crew each have one data
 *  port either side and would otherwise look ordinary. Nesting them is not
 *  wrong in the engine — it is simply out of scope for v1, and the refusal says
 *  so rather than pretending it is illegal.
 *
 *  Exported because `subflow-nodes.ts` asks the same question for the opposite
 *  reason — extraction refuses these, the canvas card *describes* them — and a
 *  fourth child-flow type appearing in one list but not the other is exactly
 *  the drift a shared constant prevents. */
export const CHILD_FLOW_TYPES = new Set([LOOP_TYPE, 'tamtree.subworkflow', 'tamtree.crew']);

const DATA_PORT_TYPES = new Set(['main', 'error']);

/** Body layout: a plain left-to-right row. A linear chain has no meaningful
 *  2-D shape to preserve, and a deterministic row makes the created flow read
 *  the same way every time (and keeps the golden in the tests honest). */
const BODY_ORIGIN = { x: 40, y: 160 };
const BODY_STEP_X = 240;

export type ExtractionEligibility =
  | { ok: true; chain: string[] }
  | { ok: false; reason: string };

function dataPorts(ports: PortSpec[]): PortSpec[] {
  return ports.filter((port) => DATA_PORT_TYPES.has(port.type));
}

function clusterPorts(ports: PortSpec[]): PortSpec[] {
  return ports.filter((port) => !DATA_PORT_TYPES.has(port.type));
}

/** React Flow handle (`out-main` / `in-main`) → the port name. Same
 *  convention `convert.ts` writes and reads. */
function portName(handle: string | null | undefined, prefix: 'out-' | 'in-'): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

/** What the author sees on the node's header — the name a refusal should use. */
function label(node: CanvasNode): string {
  return node.data.manifest?.display_name ?? node.data.instance.type;
}

/** Name a node the way an expression does (`$node('id')`) plus the header name,
 *  so the author can find it whichever of the two they are looking at. */
function labelWithId(node: CanvasNode | undefined, id: string): string {
  return node ? `“${label(node)}” (${id})` : `“${id}”`;
}

/** Every `$node('…')` / `$node("…")` id mentioned anywhere in a param tree,
 *  paired with the top-level param it came from. Walks the whole value — a
 *  reference can sit inside an HTTP body object or a list of headers, not just
 *  in a top-level string. */
const NODE_REF_RE = /\$node\(\s*(['"])((?:[^'"\\]|\\.)*?)\1\s*\)/g;

export function nodeReferences(params: Record<string, unknown>): { param: string; id: string }[] {
  const found: { param: string; id: string }[] = [];
  const walk = (param: string, value: unknown): void => {
    if (typeof value === 'string') {
      for (const match of value.matchAll(NODE_REF_RE)) {
        found.push({ param, id: match[2].replace(/\\(.)/g, '$1') });
      }
    } else if (Array.isArray(value)) {
      for (const entry of value) walk(param, entry);
    } else if (value && typeof value === 'object') {
      for (const entry of Object.values(value)) walk(param, entry);
    }
  };
  for (const [param, value] of Object.entries(params)) walk(param, value);
  return found;
}

/** The data edges of the graph as `{ from, to }`, dropping cluster (`ai_*`)
 *  edges and edges whose endpoints are not both real nodes. */
function dataEdges(
  nodes: Map<string, CanvasNode>,
  edges: Edge[],
): { from: string; to: string }[] {
  const links: { from: string; to: string }[] = [];
  for (const edge of edges) {
    const source = nodes.get(edge.source);
    if (!source || !nodes.has(edge.target)) continue;
    const port = edge.sourceHandle?.startsWith('out-') ? edge.sourceHandle.slice(4) : 'main';
    const spec = source.data.manifest?.outputs.find((output) => output.name === port);
    // An unknown port is treated as data, matching `convert.ts::isDataEdge`.
    if (spec !== undefined && !DATA_PORT_TYPES.has(spec.type)) continue;
    links.push({ from: edge.source, to: edge.target });
  }
  return links;
}

/**
 * Can this selection become a loop body? Returns the chain in execution order
 * when it can, and a single sentence the disabled button can show when it
 * cannot. The order of the checks is the order an author would hit them.
 */
export function extractionEligibility(
  nodes: CanvasNode[],
  edges: Edge[],
  selectedIds: readonly string[],
): ExtractionEligibility {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const selected = [...new Set(selectedIds)].filter((id) => byId.has(id));
  if (selected.length === 0) {
    return { ok: false, reason: 'Select the steps that should run once per item.' };
  }
  const selectedSet = new Set(selected);

  // -- per-step admissibility ------------------------------------------------
  for (const id of selected) {
    const node = byId.get(id)!;
    const { manifest, instance } = node.data;
    if (!manifest) {
      return { ok: false, reason: 'Step types are still loading — try again in a moment.' };
    }
    if (manifest.kind === 'trigger' || dataPorts(manifest.inputs).length === 0) {
      return {
        ok: false,
        reason: `“${label(node)}” starts the flow — a loop body has a trigger of its own, so leave it out of the selection.`,
      };
    }
    if (CHILD_FLOW_TYPES.has(instance.type)) {
      return {
        ok: false,
        reason: `“${label(node)}” already runs a flow of its own — putting one inside a loop isn't supported yet.`,
      };
    }
    if (clusterPorts(manifest.inputs).length > 0 || clusterPorts(manifest.outputs).length > 0) {
      return {
        ok: false,
        reason: `“${label(node)}” has things attached to it — a step with attachments can't move into a loop yet.`,
      };
    }
    if (dataPorts(manifest.inputs).length > 1) {
      return {
        ok: false,
        reason: `“${label(node)}” joins two paths together — a loop body has one way in.`,
      };
    }
    if (dataPorts(manifest.outputs).length > 1) {
      return {
        ok: false,
        reason: `“${label(node)}” sends items down more than one path — put the loop around the branch, not inside it.`,
      };
    }
  }

  // -- one connected line, in order -----------------------------------------
  const links = dataEdges(byId, edges);
  const inside = links.filter((link) => selectedSet.has(link.from) && selectedSet.has(link.to));
  const next = new Map<string, string>();
  const previous = new Map<string, string>();
  for (const link of inside) {
    if (next.has(link.from)) {
      return {
        ok: false,
        reason: `“${label(byId.get(link.from)!)}” feeds two of the selected steps — select a single run of steps, one after another.`,
      };
    }
    if (previous.has(link.to)) {
      return {
        ok: false,
        reason: `“${label(byId.get(link.to)!)}” is fed by two of the selected steps — select a single run of steps, one after another.`,
      };
    }
    next.set(link.from, link.to);
    previous.set(link.to, link.from);
  }
  const heads = selected.filter((id) => !previous.has(id));
  if (heads.length !== 1) {
    return {
      ok: false,
      reason: "These steps aren't connected in one line — select steps that run one after another.",
    };
  }
  const chain: string[] = [];
  for (let id: string | undefined = heads[0]; id !== undefined; id = next.get(id)) {
    if (chain.includes(id)) break; // a cycle can't reach the canvas, but never spin
    chain.push(id);
  }
  if (chain.length !== selected.length) {
    return {
      ok: false,
      reason: "These steps aren't connected in one line — select steps that run one after another.",
    };
  }
  const head = chain[0];
  const tail = chain[chain.length - 1];

  // -- one way in, one way out ----------------------------------------------
  for (const link of links) {
    if (!selectedSet.has(link.from) && selectedSet.has(link.to) && link.to !== head) {
      return {
        ok: false,
        reason: `“${label(byId.get(link.to)!)}” is fed from outside the selection as well — a loop body has one way in.`,
      };
    }
    if (selectedSet.has(link.from) && !selectedSet.has(link.to) && link.from !== tail) {
      return {
        ok: false,
        reason: `“${label(byId.get(link.from)!)}” also feeds a step outside the selection — a loop body has one way out.`,
      };
    }
  }

  // -- expressions that would break across the new boundary ------------------
  // The one correctness trap. Node ids survive the move, so references *within*
  // the selection keep working; references that cross the new boundary do not,
  // in either direction, and a silent break is exactly what this action must
  // never produce.
  for (const id of chain) {
    const node = byId.get(id)!;
    for (const reference of nodeReferences(node.data.instance.params)) {
      if (selectedSet.has(reference.id) || !byId.has(reference.id)) continue;
      return {
        ok: false,
        reason: `“${label(node)}” reads ${labelWithId(byId.get(reference.id), reference.id)} in its ${reference.param}, and that step stays outside the loop — change it to read $json first.`,
      };
    }
  }
  for (const node of nodes) {
    if (selectedSet.has(node.id)) continue;
    for (const reference of nodeReferences(node.data.instance.params)) {
      if (!selectedSet.has(reference.id)) continue;
      return {
        ok: false,
        reason: `“${label(node)}” reads ${labelWithId(byId.get(reference.id), reference.id)} in its ${reference.param}, and that step is moving into the loop — point it at $json first.`,
      };
    }
  }

  return { ok: true, chain };
}

/**
 * The loop body: a Sub-workflow Trigger, deep copies of the chain in order, and
 * a Return step to close it. Node **ids are preserved** — that is what keeps
 * `$node('…')` references between the copied steps working, and it makes the
 * body diffable against the steps it came from.
 *
 * The Return is not decoration. Without one the caller reads back "whichever
 * node sorts last with a non-empty main", which is a guess: a chain ending in a
 * Slack post hands the loop the Slack API's reply. Appending it here means the
 * affordance teaches the shape, and the pass's outcome shows up on the loop's
 * `status` port from the first run rather than after someone reads the docs.
 *
 * Returns `null` when either manifest is not loaded yet.
 */
export function loopBodyDefinition(
  nodes: CanvasNode[],
  chain: readonly string[],
  manifests: Map<string, NodeManifest>,
): FlowDefinition | null {
  const triggerManifest = manifests.get(SUBWORKFLOW_TRIGGER_TYPE);
  if (!triggerManifest) return null;
  // The Return is an improvement, not a requirement: without the trigger there
  // is no body at all, but without the Return there is still a working one that
  // falls back to the old last-node rule. Degrading rather than refusing keeps
  // the action from becoming a silent no-op on an instance whose manifests have
  // not finished loading.
  const returnManifest = manifests.get(RETURN_TYPE);
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const steps = chain.map((id) => byId.get(id)).filter((node): node is CanvasNode => Boolean(node));
  if (steps.length !== chain.length) return null;

  const trigger = newNodeInstance(triggerManifest, BODY_ORIGIN, new Set(chain));
  const copies: NodeInstance[] = steps.map((node, index) => ({
    ...structuredClone(node.data.instance),
    position: [BODY_ORIGIN.x + BODY_STEP_X * (index + 1), BODY_ORIGIN.y],
  }));
  const ret = returnManifest
    ? newNodeInstance(
        returnManifest,
        { x: BODY_ORIGIN.x + BODY_STEP_X * (copies.length + 1), y: BODY_ORIGIN.y },
        new Set([...chain, trigger.id]),
      )
    : null;
  const ordered = ret ? [trigger, ...copies, ret] : [trigger, ...copies];

  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes: ordered,
    connections: ordered.slice(1).map((node, index) => ({
      from_node: ordered[index].id,
      from_port: 'main',
      to_node: node.id,
      to_port: 'main',
    })),
    nodes_in_order: ordered.map((node) => node.id),
  };
}

/**
 * A Loop step pointed at `bodyFlowId`, configured the way the extracted chain
 * behaved before the move plus the durability the move is *for*: one item per
 * pass, and a failed pass skipped rather than taking the whole run down. Those
 * two are the difference the author came for — `batch_size: 1` is what makes a
 * pass isolatable at all, and `on_item_error: skip` is what keeps ninety-nine
 * good items when one is bad.
 */
export function loopStepInstance(
  loopManifest: NodeManifest,
  bodyFlowId: string,
  position: { x: number; y: number },
  existingIds: ReadonlySet<string>,
): NodeInstance {
  const instance = newNodeInstance(loopManifest, position, existingIds);
  return {
    ...instance,
    params: {
      ...instance.params,
      flow_id: bodyFlowId,
      mode: 'for_each',
      batch_size: 1,
      on_item_error: 'skip',
    },
  };
}

/**
 * The parent rewrite: drop the chain, drop every edge that touched it, and put
 * the Loop step where the chain started — re-anchoring whatever fed the chain's
 * head onto the Loop's input, and whatever the chain's tail fed onto its
 * output. Eligibility has already established that those are the only two
 * crossings, so nothing else can be silently dropped here.
 */
export function replaceChainWithLoop(
  nodes: CanvasNode[],
  edges: Edge[],
  chain: readonly string[],
  loop: NodeInstance,
  loopManifest: NodeManifest,
): { nodes: CanvasNode[]; edges: Edge[] } {
  const inChain = new Set(chain);
  const head = chain[0];
  const tail = chain[chain.length - 1];

  const loopNode: CanvasNode = {
    id: loop.id,
    type: 'tamtree',
    position: { x: loop.position[0], y: loop.position[1] },
    // Land the author on the new step's params — the loop body is chosen, but
    // "how many items per pass" and "what happens when a pass fails" are now
    // theirs to change, and they are why the step exists.
    selected: true,
    data: { instance: loop, manifest: loopManifest, runStatus: 'idle' },
  };

  // The Loop takes the chain's place in the node list, not the end of it, so
  // `computeNodesInOrder`'s stable tie-break sees the same shape it did before.
  const kept: CanvasNode[] = [];
  for (const node of nodes) {
    if (node.id === head) kept.push(loopNode);
    if (inChain.has(node.id)) continue;
    kept.push(node.selected ? { ...node, selected: false } : node);
  }

  const rewired: Edge[] = [];
  const seen = new Set<string>();
  for (const edge of edges) {
    const fromInside = inChain.has(edge.source);
    const toInside = inChain.has(edge.target);
    let next: Edge | null = null;
    if (!fromInside && !toInside) {
      next = edge;
    } else if (!fromInside && edge.target === head) {
      next = { ...edge, target: loop.id, targetHandle: 'in-main' };
    } else if (!toInside && edge.source === tail) {
      next = { ...edge, source: loop.id, sourceHandle: 'out-main' };
    }
    if (!next) continue;
    const id = edgeId({
      from_node: next.source,
      from_port: portName(next.sourceHandle, 'out-'),
      to_node: next.target,
      to_port: portName(next.targetHandle, 'in-'),
    });
    if (seen.has(id)) continue; // two crossings can collapse onto one edge
    seen.add(id);
    rewired.push({ ...next, id });
  }

  return { nodes: kept, edges: rewired };
}
