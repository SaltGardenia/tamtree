/**
 * replace-node — swap a step for one of another kind, in place.
 *
 * Replacing a step used to be delete, add, then rewire by hand — and worse,
 * every `$node("old_id")` in a later step kept naming a step that no longer
 * existed, so the workflow saved cleanly and failed at run time with
 * "unknown node". This does the whole swap as one edit:
 *
 * - **Identity.** The new step gets a fresh id minted from its own type
 *   (`slack_1`, not a Slack step still called `http_request_2`), and every
 *   reference to the old id in every other step is rewritten to it — the same
 *   refactor a rename does (`node-rename.ts`).
 * - **Place.** Same position; it takes the selection.
 * - **Connections.** Each one moves across by port name when the new step has
 *   a port of that name *and the same type*; an `ai_*` attachment with no
 *   same-named port falls back to the new step's only port of that type. A
 *   connection with nowhere to go is dropped and reported — guessing which
 *   branch of an If a `main` output should become is exactly the guess
 *   `edge-insert.ts` already refuses to make.
 * - **Configuration.** A param carries over when the new step declares one of
 *   the same name and type (and, for a choice, the value is still one of its
 *   choices); credentials carry over by credential type; settings carry over
 *   whole. Everything else starts from the new step's defaults.
 *
 * Pure over the node and edge arrays, like `edge-insert.ts`.
 */

import type { Edge } from '@xyflow/react';

import { edgeId, newNodeInstance, type CanvasNode } from './convert';
import { renameRefsInParams } from './canvas/node-rename';
import { DATA_PORT_TYPES } from './canvas/ports';
import type { NodeManifest, ParamField, PortSpec } from './types';

export interface ReplaceResult {
  nodes: CanvasNode[];
  edges: Edge[];
  /** The new step's id. */
  newId: string;
  /** Connections that could not move across, as "out true → c" / "in main ← a". */
  dropped: string[];
  /** Steps whose params referenced the old id and now reference the new one. */
  readers: string[];
}

function carriesOver(
  field: ParamField,
  previous: ParamField | undefined,
  value: unknown,
): boolean {
  if (value === undefined) return false;
  if (previous && previous.type !== field.type) return false;
  if (field.type === 'options' && field.options && field.options.length > 0) {
    return field.options.some((option) => option.value === value);
  }
  return true;
}

/** Where a connection on `name` (of `type`) lands on the new step, or null. */
function remapPort(
  name: string,
  type: string | undefined,
  ports: readonly PortSpec[],
): PortSpec | null {
  const same = ports.find((port) => port.name === name);
  if (same && (type === undefined || same.type === type)) return same;
  if (type && !DATA_PORT_TYPES.has(type as PortSpec['type'])) {
    const ofType = ports.filter((port) => port.type === type);
    if (ofType.length === 1) return ofType[0];
  }
  return null;
}

const handlePort = (handle: string | null | undefined, prefix: 'in-' | 'out-') =>
  handle && handle.startsWith(prefix) ? handle.slice(prefix.length) : 'main';

/** Replace `oldId` with a fresh step of `manifest`'s kind. Null when there is
 *  no such step. */
export function replaceNode(
  nodes: readonly CanvasNode[],
  edges: readonly Edge[],
  oldId: string,
  manifest: NodeManifest,
): ReplaceResult | null {
  const old = nodes.find((node) => node.id === oldId);
  if (!old) return null;
  const oldInstance = old.data.instance;
  const oldManifest = old.data.manifest;

  const minted = newNodeInstance(manifest, old.position, new Set(nodes.map((node) => node.id)));
  const newId = minted.id;

  const params: Record<string, unknown> = { ...minted.params };
  for (const field of manifest.params) {
    const previous = oldManifest?.params.find((candidate) => candidate.name === field.name);
    const value = oldInstance.params[field.name];
    if (carriesOver(field, previous, value)) params[field.name] = structuredClone(value);
  }
  const wanted = new Set((manifest.credentials ?? []).map((slot) => slot.type));
  const credentials = Object.fromEntries(
    Object.entries(oldInstance.credentials ?? {}).filter(([type]) => wanted.has(type)),
  );

  const replacement: CanvasNode = {
    id: newId,
    type: 'tamtree',
    position: old.position,
    selected: true,
    data: {
      instance: {
        ...minted,
        params,
        credentials,
        settings: { ...oldInstance.settings },
        ...(oldInstance.note ? { note: oldInstance.note } : {}),
      },
      manifest,
      runStatus: 'idle',
      entering: true,
    },
  };

  const readers: string[] = [];
  const nextNodes = nodes.map((node) => {
    if (node.id === oldId) return replacement;
    const rewritten = renameRefsInParams(node.data.instance.params, oldId, newId);
    const base = node.selected ? { ...node, selected: false } : node;
    // The rewrite always builds a new object; only a changed one is a reader.
    if (JSON.stringify(rewritten) === JSON.stringify(node.data.instance.params)) return base;
    readers.push(node.id);
    return { ...base, data: { ...base.data, instance: { ...base.data.instance, params: rewritten } } };
  });

  const dropped: string[] = [];
  const seen = new Set<string>();
  const nextEdges: Edge[] = [];
  for (const edge of edges) {
    if (edge.source !== oldId && edge.target !== oldId) {
      seen.add(edge.id);
      nextEdges.push(edge);
      continue;
    }
    if (edge.source === oldId && edge.target === oldId) {
      dropped.push(`loop on ${oldId}`);
      continue;
    }
    let { source, target, sourceHandle, targetHandle } = edge;
    if (edge.target === oldId) {
      const name = handlePort(edge.targetHandle, 'in-');
      const type = oldManifest?.inputs.find((port) => port.name === name)?.type;
      const port = remapPort(name, type, manifest.inputs);
      if (!port) {
        dropped.push(`in ${name} ← ${edge.source}`);
        continue;
      }
      target = newId;
      targetHandle = `in-${port.name}`;
    } else {
      const name = handlePort(edge.sourceHandle, 'out-');
      const type = oldManifest?.outputs.find((port) => port.name === name)?.type;
      const port = remapPort(name, type, manifest.outputs);
      if (!port) {
        dropped.push(`out ${name} → ${edge.target}`);
        continue;
      }
      source = newId;
      sourceHandle = `out-${port.name}`;
    }
    const id = edgeId({
      from_node: source,
      from_port: handlePort(sourceHandle, 'out-'),
      to_node: target,
      to_port: handlePort(targetHandle, 'in-'),
    });
    if (seen.has(id)) continue;
    seen.add(id);
    const moved: Edge = { ...edge, id, source, target, sourceHandle, targetHandle };
    delete moved.selected;
    nextEdges.push(moved);
  }

  return { nodes: nextNodes, edges: nextEdges, newId, dropped, readers };
}

/**
 * Why `manifest` can't stand in for this step, or `null` when it can. The one
 * structural rule: a step that has a connection coming in needs an input to
 * receive it — a trigger in the middle of a chain receives nothing.
 */
export function replaceEligibility(
  edges: readonly Edge[],
  oldId: string,
): (manifest: NodeManifest) => string | null {
  const fedFromMain = edges.some(
    (edge) => edge.target === oldId && handlePort(edge.targetHandle, 'in-') === 'main',
  );
  return (manifest) =>
    fedFromMain && !manifest.inputs.some((port) => port.name === 'main')
      ? `${oldId} has a connection coming in, and this step can’t take input.`
      : null;
}
