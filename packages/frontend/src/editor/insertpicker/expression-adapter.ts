/**
 * The expression field's adapter onto the reusable picker — `code-adapter.ts`'s
 * sibling, and the one that makes the picker general.
 *
 * The Code node was the picker's first adopter; this is every *other* param in
 * the product, because `ExpressionModeField` is a single component that
 * `ParamPanel` reaches for every `string` param and `KeyValueEditor` reaches
 * for every row value. One adapter therefore serves Set's fields, an HTTP
 * request's headers and query, an If condition, an Agent prompt and the Code
 * node's own `input_data` rows.
 *
 * `catalog.ts` was written expecting this file: *"The picker has to serve a
 * Code step (whose groups are upstream steps), an expression field (whose
 * groups are also steps, spelled `{{ }}` instead)…"*. Nothing in `catalog.ts`
 * or `InsertPicker.tsx` learns that expressions exist; the difference is here
 * and in `expressionInsertStrategy`.
 *
 * **Three sources, not one.** The menu this replaces (`InsertDataMenu`) grew
 * two beyond upstream steps and both are carried over rather than quietly
 * dropped, since each closed a real gap:
 *
 * - **Variables** — `{{ $vars.NAME }}`. Read from the draft, so a flow
 *   that declares none renders differently from a caller that has no draft to
 *   read at all: `[]` says "this flow has none, here is where to declare one",
 *   `undefined` says nothing.
 * - **This trigger's payload** — `{{ $json[...] }}`, offered on a trigger
 *   step, which has no upstream at all and so had no source in the menu before
 *   it existed.
 */

import type { ContractField, StepContract } from '../../lib/api/flows';
import { refKey, stepSource } from '../params/pill-types';
import type { NodeManifest, VariableSpec } from '../types';
import type { UpstreamRef } from '../params/upstream-ref';
import type { Catalog, CatalogField, CatalogStep } from './catalog';

const KNOWN_TYPES = new Set<CatalogField['type']>([
  'string',
  'integer',
  'number',
  'boolean',
  'array',
  'object',
]);

/** A contract's `type` is free text (`"a | b"`, `"any"`, a widened union) — the
 *  picker's row glyph needs one of a fixed set, and "unknown" is the honest
 *  answer for anything the fixed set cannot say. Same normalization
 *  `code-adapter.ts` does, deliberately duplicated rather than shared: the two
 *  adapters read different source shapes (`ItemFieldRef` there, `ContractField`
 *  here) and a shared helper would be a module whose only job is a `Set`
 *  membership test. */
function normalizeType(type: string | undefined): CatalogField['type'] {
  return type && KNOWN_TYPES.has(type as CatalogField['type'])
    ? (type as CatalogField['type'])
    : 'unknown';
}

/**
 * A contract's nested tree, flattened depth-first into the picker's flat rows.
 *
 * `path` carries the field's **subscript expression** (`["customer"]["name"]`),
 * not its dotted display path — that is what `segmentFor` appends to a `$json`
 * or `$node(…).json` reference, and the expression language has no dot access. `label` is the
 * dotted one, because that is the form a person reads.
 *
 * Depth comes from the walk, not from counting separators in the path: a field
 * literally named `a.b` would otherwise draw itself as a child of a parent that
 * does not exist.
 */
function flattenContract(fields: readonly ContractField[]): CatalogField[] {
  const rows: CatalogField[] = [];
  const walk = (nodes: readonly ContractField[], depth: number) => {
    for (const node of nodes) {
      rows.push({
        id: node.expression,
        label: node.path,
        path: node.expression,
        type: normalizeType(node.type),
        sample: node.sample,
        depth,
        description: node.description ?? null,
      });
      walk(node.children ?? [], depth + 1);
    }
  };
  // `?? []` for the same reason `pill-types.ts`'s `flatten` has one: a contract
  // arrives over the network, and a response not shaped like one must degrade
  // to "no fields known" rather than throw inside a `useMemo` and take the
  // whole step panel down as a white box. That was a real bug, found once.
  walk(fields ?? [], 0);
  return rows;
}

/** A step group. Every one is `direct` — see `expressionInsertStrategy`'s note
 *  on why the split does not apply to expressions.
 *
 *  **One group per (step, port).** A step that declares several outputs
 *  arrives here once per port (`upstreamPorts`, `upstream-ref.ts`), and each
 *  of those is a group of its own: its own contract, its own rows, its own
 *  `$node("if_1", "true")`. `id` is therefore `refKey`, not the node id —
 *  favourites, the drag payload and keyboard focus are all keyed on it, and
 *  two groups sharing one id would mean a drag from `false` inserting the
 *  `true` reference. For a single-`main` step the key *is* the node id, so
 *  nothing an ordinary step has stored moves.
 *
 *  The branch is named the way `BranchesCard` names it — the port's own word,
 *  after the step's — so `true` means one thing across both surfaces. */
function toStepGroup(
  ref: UpstreamRef,
  contract: StepContract | undefined,
  manifest: Pick<NodeManifest, 'category' | 'kind' | 'display_name'> | undefined,
): CatalogStep {
  return {
    id: refKey(ref.id, ref.port),
    name: ref.port ? `${ref.name} · ${ref.port}` : ref.name,
    kindLabel: manifest?.display_name ?? (ref.isTrigger ? 'Trigger' : 'Step'),
    // A step this session never fetched a manifest for — a dead reference, a
    // plugin uninstalled since — still renders, falling back to `tileFor`'s own
    // default the same way `code-adapter.ts` does.
    manifest: { category: manifest?.category ?? '', kind: manifest?.kind ?? 'action' },
    direct: true,
    live: contract?.sample_source != null,
    fields: flattenContract(contract?.fields ?? []),
    source: stepSource(ref.id, ref.port),
  };
}

/** A variable is **whole** — there is no path into one this layer knows
 *  anything about — so its `path` is its own name, which is what
 *  `segmentFor({ kind: 'vars' }, …)` expects. */
function toVariablesGroup(variables: readonly VariableSpec[]): CatalogStep {
  return {
    id: VARIABLES_GROUP_ID,
    name: 'Variables',
    kindLabel: 'Flow',
    manifest: { category: 'Flow', kind: 'action' },
    direct: true,
    live: false,
    /* Stated here, not only where the Flow-settings action is added: this
       group is read from the draft and is never fetched, so it must never
       render the picker's loading skeleton. "Nothing yet" is a final answer
       for it the moment the panel mounts. */
    emptyState: { text: 'This flow declares no variables yet.' },
    fields: variables.map((spec) => ({
      id: spec.name,
      label: spec.name,
      path: spec.name,
      type: spec.type === 'json' ? 'object' : spec.type,
      sample: spec.default == null ? null : String(spec.default),
      depth: 0,
      description: spec.description ?? null,
    })),
    source: { kind: 'vars' },
  };
}

/** The trigger's own payload, for a trigger's fields — which have no
 *  upstream to offer. */
function toPayloadGroup(payload: StepContract): CatalogStep {
  return {
    id: PAYLOAD_GROUP_ID,
    name: 'This trigger’s payload',
    kindLabel: 'Trigger',
    manifest: { category: 'Triggers', kind: 'trigger' },
    direct: true,
    live: payload.sample_source != null,
    emptyState: { text: 'This trigger has no payload fields yet.' },
    fields: flattenContract(payload.fields ?? []),
    source: { kind: 'trigger-payload' },
  };
}

/** Stable ids for the two non-step groups. Exported because favourites and
 *  recents are keyed by `stepId::fieldId` (`field-prefs.ts`), so a starred
 *  variable has to keep the same key across renders — and because a caller
 *  wanting to say "the variables group is empty, here is Flow settings" needs
 *  to name it. Prefixed so they cannot collide with a real node id. */
export const VARIABLES_GROUP_ID = '$vars';
export const PAYLOAD_GROUP_ID = '$json';

export interface ExpressionCatalogInput {
  /** The steps feeding this one, nearest first — `FlowCanvas`'s own
   *  `upstreamSteps`, put through `upstreamPorts` so a step with several
   *  outputs appears once per output. A single-`main` step is one entry with
   *  no `port`, exactly as before. */
  upstreamSteps: readonly UpstreamRef[];
  /** Resolved contracts by `refKey` — the node id for a `main` read, and
   *  node-plus-port for a branch. A step still loading is simply a group
   *  with no rows yet, which the picker already renders as "nothing here yet"
   *  rather than hiding — warn, don't hide. */
  contracts: Record<string, StepContract | undefined>;
  /** Per-step manifests, for the group's colour and kind pill. Sourced from
   *  `UpstreamRef.manifest`, which `FlowCanvas` already threads. */
  manifests?: Record<string, Pick<NodeManifest, 'category' | 'kind' | 'display_name'> | undefined>;
  /** `undefined` = no draft in hand (a test, the crew inspector);
   *  `[]` = this flow declares none. The two are not the same and the picker
   *  shows them differently. */
  variables?: readonly VariableSpec[];
  /** This step's own payload contract, when it is a trigger. */
  payload?: StepContract;
}

/**
 * Every source an expression field can reach, as one `Catalog`.
 *
 * Order is deliberate and matches the menu it replaces: **nearest step first**
 * (the answer is almost always the step immediately upstream), then the rest of
 * the ancestry, then the trigger payload, then variables — the two that are
 * always available and therefore never the thing you are hunting for.
 *
 * A group with no fields is **kept**, not filtered out. That is the picker's
 * warn-don't-hide rule: a step that produced nothing this run is a fact worth
 * seeing, and a step whose contract is still in flight would otherwise appear
 * to not exist and then pop into being.
 */
export function buildExpressionCatalog({
  upstreamSteps,
  contracts,
  manifests = {},
  variables,
  payload,
}: ExpressionCatalogInput): Catalog {
  const steps: CatalogStep[] = upstreamSteps.map((ref) =>
    // `manifests` stays keyed by node id: the colour and the kind pill are
    // facts about the *step*, and every branch of one If is the same step.
    toStepGroup(ref, contracts[refKey(ref.id, ref.port)], manifests[ref.id] ?? ref.manifest),
  );
  if (payload) steps.push(toPayloadGroup(payload));
  if (variables !== undefined) steps.push(toVariablesGroup(variables));
  return { steps };
}
