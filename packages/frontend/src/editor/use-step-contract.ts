/**
 * The editor's read of a step's resolved output contract.
 *
 * One hook for the selected step, one for a set of upstream steps (what the
 * pill menu needs). Both share a query key, so opening the menu after
 * the panel has already asked costs nothing.
 *
 * **Lazy on purpose.** `enabled` is honoured all the way down, so a popover
 * that has never been opened issues no request — the same rule
 * `insertpicker/InsertPicker` already follows for run output, and the reason it
 * exists: this route is per *step*, and a canvas with twenty nodes would otherwise
 * fetch twenty contracts nobody is looking at.
 *
 * The contract changes when the draft is saved (a new declaration, an edited
 * schema) or when a run finishes (new samples, possibly new drift), so callers
 * that do either invalidate `['step-contract', flowId]` rather than this hook
 * refetching on a timer.
 */

import { useQueries, useQuery } from '@tanstack/react-query';

import { getStepContract, type StepContract } from '../lib/api/flows';

export interface StepContractQuery {
  flowId: string | undefined;
  nodeId: string | undefined;
  /** Which output port to describe. Defaults to `main`. */
  port?: string;
  /** Pin the samples to one run; otherwise the server takes the latest. */
  runId?: string;
  enabled?: boolean;
}

/** The shared key. Prefix-invalidate with `['step-contract', flowId]`. */
export function stepContractKey(
  flowId: string | undefined,
  nodeId: string | undefined,
  port = 'main',
  runId?: string,
) {
  return ['step-contract', flowId, nodeId, port, runId] as const;
}

function contractQuery({ flowId, nodeId, port = 'main', runId, enabled = true }: StepContractQuery) {
  return {
    queryKey: stepContractKey(flowId, nodeId, port, runId),
    queryFn: () =>
      getStepContract(flowId as string, nodeId as string, { port, runId }),
    enabled: enabled && !!flowId && !!nodeId,
  };
}

/** The selected step's contract. */
export function useStepContract(options: StepContractQuery) {
  return useQuery(contractQuery(options));
}

/** Several steps' contracts at once — the pill menu's whole upstream set. */
export function useStepContracts(steps: StepContractQuery[]) {
  return useQueries({ queries: steps.map(contractQuery) });
}

/** Whether a contract says anything at all. An empty one is the honest state
 *  of a step nobody has described and nothing has run — worth a different
 *  message from "loading", which is why it is a named check and not `!data`. */
export function hasFields(contract: StepContract | undefined): boolean {
  return !!contract && contract.fields.length > 0;
}
