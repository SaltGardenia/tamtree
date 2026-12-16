/**
 * What a data pill knows about itself: the field's type, whether the
 * step actually produces it, and whether it can feed the param it sits in.
 *
 * Pure, and separate from `PillInput` for the reason `expression-pills.ts` is:
 * the rendering is imperative DOM and the rules are not, so the rules get to
 * be tested as functions.
 *
 * **Everything here is a hint, never a block.** A contract is descriptive
 * and can be stale, wrong, or simply absent before the first
 * run — an editor that refused to save an expression on the strength of its
 * own guess would be worse than the untyped one it replaced. So an unknown
 * field is a warning on a pill the author can keep, and a type mismatch is a
 * line of text under the field.
 */

import type { ContractField, StepContract } from '../../lib/api/flows';
import {
  makeJsonRef,
  makePathRef,
  makeVarsRef,
  normalizePort,
  type Segment,
} from './expression-pills';
import type { VariableSpec } from '../types';

/**
 * **Where a reference's data comes from** — the one vocabulary the picker, the
 * pills and the lookup all speak (as amended /).
 *
 * It used to be a bare `nodeId: string`, which said "a reference always points
 * at an upstream step" everywhere it appeared. Two of the things an author
 * most needs to reference are not steps: **`$vars`**, the run's own state, and
 * **the trigger's payload**, which a trigger's own fields read (its "Only start
 * when" is a real expression field whose manifest example is
 * `$json['body']['status']`, and a trigger has no upstream at all).
 *
 * **Three members at once, not two then three.** Widening a signature that
 * eight call sites pass through costs the same whether it gains one member or
 * two, and paying it twice means every one of those sites is read, changed and
 * reviewed twice for one feature. The union arrives complete.
 *
 * **And it does not close over these three.** `$execution` — the run's id,
 * trigger kind and start time — is the obvious fourth (architect analysis
 * n8n's equivalent is its most-used context object). Nothing here
 * switches exhaustively on `kind` in a way that would have to be revisited to
 * add it; a new member should be a new case, not a refactor.
 */
export type RefSource =
  | { kind: 'step'; nodeId: string; port?: string }
  | { kind: 'vars' }
  | { kind: 'trigger-payload' };

/** The one source that carries an id, as a shorthand — this is most of them,
 *  and `{ kind: 'step', nodeId }` written out at forty call sites is noise.
 *
 *  **`port` is a narrower address of the same source, not a fourth member.**
 *  The header above argues a new *kind* of source should arrive as a new case
 *  rather than a refactor; a step's output port is not a new kind — it is
 *  which of that step's outputs is being read (`$node("if_1", "true")`). So it
 *  joins the member it belongs to, and every one of those forty call sites
 *  keeps compiling unchanged. Absent means `main`, normalized by
 *  `normalizePort` so one output never has two spellings. */
export const stepSource = (
  nodeId: string,
  port?: string,
): Extract<RefSource, { kind: 'step' }> => ({
  kind: 'step',
  nodeId,
  port: normalizePort(port),
});

/**
 * The one string that names a **(step, port) pair** — the key every map of
 * per-source data uses: the panel's fetched contracts, the picker's groups,
 * a favourite, a drag payload.
 *
 * `"` is the separator, and it is collision-free by an invariant the product
 * already enforces rather than by hope: `nodeIdProblem` refuses a quote or a
 * backslash in a step name precisely so `$node("…")` stays parseable, and a
 * port name lives inside the same string literal for the same reason. Nothing
 * either side of the separator can contain it.
 *
 * A `main` read keys on the **bare node id**, so every contract entry,
 * favourite and drag key an ordinary step already has is byte-identical —
 * this feature adds keys, it does not move any.
 */
export function refKey(nodeId: string, port?: string): string {
  const named = normalizePort(port);
  return named ? `${nodeId}"${named}` : nodeId;
}

/** The same, for a source that may not be a step at all — the two non-step
 *  sources answer from the draft, never from this index, so they need no key. */
function sourceKey(source: RefSource): string | undefined {
  return source.kind === 'step' ? refKey(source.nodeId, source.port) : undefined;
}

/** What one referenced path resolves to. `known: false` means the source has a
 *  contract that does not mention this path — a different thing from having no
 *  contract at all, which resolves to `undefined` and says nothing. */
export interface RefInfo {
  known: boolean;
  type?: string;
  path: string;
  /** A value off observed data, for the hover. */
  sample?: string | null;
}

/**
 * What a reference resolves to, given where it points and the path within it.
 *
 * "The path within it" is source-shaped too: a subscript chain for a step or
 * the trigger's payload (`["customer"]["name"]`), and for `vars` the variable's
 * **name**, because a variable is whole — there is no path into one that this
 * layer knows anything about.
 */
export type RefLookup = (source: RefSource, expression: string) => RefInfo | undefined;

/** The non-contract sources `fieldLookup` can also answer for. */
export interface LookupExtras {
  /** The flow's declared variables, from the draft (client-side, no
   *  endpoint; `step_contract.py` stays about step outputs). */
  variables?: readonly VariableSpec[];
  /** The trigger's own payload contract, for a trigger field reading `$json`. */
  payload?: StepContract;
}

/** One contract's fields, nested rows included, keyed by the subscript chain
 *  a pill carries. */
function flatten(contract: StepContract): Map<string, ContractField> {
  const fields = new Map<string, ContractField>();
  const walk = (rows: ContractField[]) => {
    for (const row of rows) {
      fields.set(row.expression, row);
      walk(row.children);
    }
  };
  // `?? []`: a contract is fetched over the network, and a response that is
  // not shaped like one — a proxy's error body, a rolled-back deploy, a stub —
  // must degrade to "no fields known" rather than throw inside a `useMemo` and
  // take the entire step panel down with it. Found by a test whose fetch stub
  // answered a contract request with `{items: []}`; the crash it produced was
  // a white panel, not a missing type hint.
  walk(contract.fields ?? []);
  return fields;
}

/** Flatten the contracts into `refKey → expression → field`, once — plus the
 *  two non-contract sources, which are answered from the draft rather than
 *  from a fetched contract.
 *
 *  Keyed by `refKey`, not by node id, so a step with several outputs has one
 *  entry per port: an If's `true` and `false` are two different reads of one
 *  step, and a single entry would answer both with whichever contract arrived
 *  last. For a step that declares only `main` the key *is* its node id, so
 *  every caller that has always passed a node-id-keyed record keeps working
 *  unchanged. */
export function fieldLookup(
  contracts: Record<string, StepContract | undefined>,
  extras: LookupExtras = {},
): RefLookup {
  const index = new Map<string, Map<string, ContractField>>();
  /* Sources whose contract came off real items (a run or a pin). Only those
     can say a field is *missing*: a contract inferred from a step's settings
     lists what it sets, not what it passes through, so "doesn't produce" on
     its word was wrong for every pass-through field (Set Fields, Code…). */
  const observed = new Set<string>();
  for (const [key, contract] of Object.entries(contracts)) {
    if (!contract) continue;
    index.set(key, flatten(contract));
    if (contract.sample_source != null) observed.add(key);
  }
  const declared = new Map((extras.variables ?? []).map((spec) => [spec.name, spec]));
  const payload = extras.payload ? flatten(extras.payload) : undefined;
  return (source, expression) => {
    if (source.kind === 'vars') {
      // Declared variables are the whole vocabulary — a flow cannot write one
      // it did not declare (refuses that at save), so an undeclared *read*
      // is genuinely a typo and worth the warning. Still a warning and not a
      // block: this file's header rule holds, and a lint that stopped a save
      // would make a flow unsaveable mid-edit.
      if (declared.size === 0) return undefined; // no declarations loaded — say nothing
      const spec = declared.get(expression);
      return spec
        ? { known: true, type: spec.type, path: spec.name }
        : { known: false, path: expression };
    }
    const key = sourceKey(source);
    const fields =
      source.kind === 'trigger-payload' ? payload : key === undefined ? undefined : index.get(key);
    if (!fields) return undefined; // nothing known about this source — say nothing
    const field = fields.get(expression);
    if (field) {
      return {
        known: true,
        type: field.type,
        path: field.path,
        ...(field.sample != null ? { sample: field.sample } : {}),
      };
    }
    if (source.kind !== 'trigger-payload' && key !== undefined && !observed.has(key)) return undefined;
    return { known: false, path: expression };
  };
}

/** Types a `number` param can take from a field, and the same for `boolean`.
 *  Missing from the table means "we don't check it": a `string` param takes
 *  anything, because interpolation stringifies. */
const ACCEPTS: Record<string, ReadonlySet<string>> = {
  number: new Set(['number', 'integer', 'any']),
  boolean: new Set(['boolean', 'any']),
};

/**
 * The line under a field when a reference cannot feed it, or `null`.
 *
 * Only fires for a value that is *exactly* one reference: `{{ a }} of {{ b }}`
 * is a string being built, and the parts are stringified on the way in. Which
 * is also the honest limit of this check — it catches the case a person
 * actually hits (drop a field into a number box, run, watch it fail) and stays
 * quiet everywhere it would be guessing.
 */
export function mismatchHint(
  segments: Segment[],
  lookup: RefLookup,
  paramType: string | undefined,
  nodeNames: Record<string, string>,
): string | null {
  if (segments.length !== 1 || segments[0].kind !== 'ref') return null;
  const ref = segments[0];
  const info = lookup(stepSource(ref.nodeId, ref.port), ref.expression);
  if (!info) return null;
  const step = nodeNames[ref.nodeId] ?? ref.nodeId;
  if (!info.known) {
    return `${step} doesn’t produce ${ref.field}. Check the name, or run the step to see what it does produce.`;
  }
  const accepts = paramType ? ACCEPTS[paramType] : undefined;
  if (!accepts || !info.type) return null;
  // A union (`integer | string`) passes if any of its arms can: the run may
  // well carry the arm that fits, and warning on a maybe is noise.
  const arms = info.type.split('|').map((name) => name.trim());
  if (arms.some((arm) => accepts.has(arm))) return null;
  return `${ref.field} is ${info.type}, and this field takes a ${paramType}.`;
}

/**
 * The written form of a picked source — the one place a `RefSource` becomes an
 * actual `{{ … }}` reference.
 *
 * Shared because there were two insert paths (`PillInput`'s handle and
 * `ExpressionModeField`'s textarea) each building the reference themselves, so
 * a source with no form had to be refused twice and would have to be taught
 * twice. Now the mapping is stated once.
 *
 * **The switch is exhaustive on purpose, and that is not the closing-over
 *  warns against.** Adding a member to `RefSource` should fail to compile
 * *here* — a source the picker can offer but nothing can write is a row that
 * does nothing when tapped, which is worse than a build error. Every other
 * consumer treats an unrecognized `kind` as "say nothing" and needs no change.
 */
export function segmentFor(
  source: RefSource,
  expression: string,
): Exclude<Segment, { kind: 'text' }> {
  switch (source.kind) {
    case 'step':
      return makePathRef(source.nodeId, expression, source.port);
    case 'vars':
      // A variable is named, not pathed — `expression` is its name.
      return makeVarsRef(expression);
    case 'trigger-payload':
      return makeJsonRef(expression);
  }
}
