/**
 * What a Code step's sandbox can see, as one answer.
 *
 * Three surfaces need this and they must not compute it three ways: the `@`
 * popup, the editor's data picker, and (next phase) the workspace's Input pane.
 * `InputCard` already learned this lesson once — `useStepInput` was extracted
 * the moment a second component needed "what arrives here", because two
 * components asking two ways would be two answers to one question, disagreeing
 * exactly when it mattered. This is the same extraction one level up.
 *
 * **Incoming fields have two sources and one shape.** Real sampled items when a
 * run or a pin exists; the upstream step's `ContractField[]` when neither does.
 * The contract is the better source in one important respect — it exists
 * *before the first run*, which is when an author is writing the code — and the
 * worse one in another: it has no values on it. So live data wins where it
 * exists, the declaration fills in where it does not, and both normalise to the
 * same `ItemFieldRef` so the text inserted is identical either way. A step that
 * goes from never-run to run-once must not start teaching a different string.
 */

import { useMemo } from 'react';

import type { ContractField, StepContract } from '../../lib/api/flows';
import type { UpstreamRef } from '../params/upstream-ref';
import type { PinnedData, PinnedItem, VariableSpec } from '../types';
import { subscriptPath } from './code-accessors';
import { inputArgs, type InputArg } from './code-input-rows';
import type { ItemFieldRef } from './variable-completion';
import { flattenItem, sampleText, useStepInput } from './InputCard';

/** How many incoming fields any surface will offer.
 *
 *  A 500-column item is rare and a 500-row popup is useless; the cap keeps the
 *  picker a thing you scan rather than a thing you scroll. Deliberately generous
 *  — this is a guard against pathological data, not a curation decision. */
const FIELD_LIMIT = 200;

/** Re-exported so the Code surfaces keep one import for "what this step can
 *  see". The readers themselves live in `code-input-rows.ts`, which is pure and
 *  React-free — `flow-lint.ts` needs `inputArgs` and must not pull a component
 *  module in to get it. */
export { inputArgs, inputNames, type InputArg } from './code-input-rows';

/** Everything the sandbox can read, ready for a picker or a completion source. */
export interface CodeDataSources {
  /** Fields of the incoming items. Empty when nothing upstream is known yet. */
  itemFields: ItemFieldRef[];
  /** True when `itemFields` came off real data rather than a declaration —
   *  which is the difference between "here is what it held" and "here is what
   *  it promises", and the picker says which. */
  live: boolean;
  /** The step whose items arrive here, when there is one. */
  sourceName?: string;
  /** The Input Data rows' keys, in the author's order. */
  inputs: string[];
  /** The same rows, with the configured value, for the argument chips under
   *  the editor. Omitted by a caller that only has names. */
  args?: readonly InputArg[];
  variables: readonly VariableSpec[];
}

/** Sampled item → the fields a picker offers. `flattenItem`'s dotted paths,
 *  turned into the subscript chain the sandbox actually needs. */
export function itemFieldsFromSample(item: PinnedItem | undefined): ItemFieldRef[] {
  if (!item) return [];
  return flattenItem(item.json)
    .slice(0, FIELD_LIMIT)
    .map((field) => ({
      path: field.path,
      chain: subscriptPath(field.path),
      type: typeName(field.value),
      sample: sampleText(field.value),
    }));
}

/** A value's type as the picker names it — the same words the contract uses, so
 *  a field described by a declaration and the same field seen in a run do not
 *  read as two different types. */
function typeName(value: unknown): string {
  if (value === null || value === undefined) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value === 'object' ? 'object' : typeof value;
}

/** Contract → the same fields, before anything has run.
 *
 *  The tree is flattened depth-first with parents kept: a field with children is
 *  itself readable (`items[0]["customer"]` is a dict), and the data picker
 *  makes the same call for the same reason — a parent you cannot insert is a
 *  path you cannot take. */
export function itemFieldsFromContract(contract: StepContract | undefined): ItemFieldRef[] {
  const out: ItemFieldRef[] = [];
  const walk = (fields: ContractField[]) => {
    for (const field of fields) {
      if (out.length >= FIELD_LIMIT) return;
      out.push({
        path: field.path,
        chain: field.expression,
        type: field.type,
        sample: field.sample,
      });
      walk(field.children);
    }
  };
  walk(contract?.fields ?? []);
  return out;
}

export interface CodeDataQuery {
  upstreamSteps: UpstreamRef[];
  runId?: string;
  pinnedData?: PinnedData;
  /** The nearest upstream step's contract, when the panel has fetched one.
   *  Optional: the fetch is lazy on purpose (`use-step-contract.ts`), so this
   *  is `undefined` until something asks for data. */
  contract?: StepContract;
  /** The raw `input_data` param value. */
  inputData?: unknown;
  variables?: readonly VariableSpec[];
}

/** The hook the Code surfaces use. Reads through `useStepInput`, so it shares
 *  that query and agrees with the Input card by construction. */
export function useCodeData({
  upstreamSteps,
  runId,
  pinnedData,
  contract,
  inputData,
  variables,
}: CodeDataQuery): CodeDataSources {
  const input = useStepInput({ upstreamSteps, runId, pinnedData });
  const first = input.items[0];
  return useMemo(() => {
    const sampled = itemFieldsFromSample(first);
    const args = inputArgs(inputData);
    return {
      itemFields: sampled.length > 0 ? sampled : itemFieldsFromContract(contract),
      live: sampled.length > 0,
      sourceName: input.source?.name,
      inputs: args.map((row) => row.name),
      args,
      variables: variables ?? [],
    };
  }, [first, contract, input.source?.name, inputData, variables]);
}
