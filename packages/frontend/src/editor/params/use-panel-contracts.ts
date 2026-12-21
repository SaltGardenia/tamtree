import { useMemo, useState } from 'react';

import type { StepContract } from '../../lib/api/flows';
import type { NodeInstance } from '../types';
import { useStepContracts } from '../use-step-contract';
import { refKey } from './pill-types';
import { upstreamPorts, type UpstreamRef } from './upstream-ref';

/** What the step panel knows about the data reaching this step: the resolved
 *  contract of every upstream read, and a trigger's own payload contract.
 *  Moved out of `ParamPanel` unchanged. */
export function usePanelContracts({
  flowId,
  instance,
  isTrigger,
  upstreamSteps,
  runId,
}: {
  flowId?: string;
  instance: NodeInstance | null;
  isTrigger: boolean;
  upstreamSteps: UpstreamRef[];
  runId?: string;
}) {
  // The resolved contract of every upstream step, fetched once per
  // panel rather than once per field — a node with eight string params would
  // otherwise ask eight times for the same answer. Deferred until the author
  // reaches for data (`Insert data` opening, or a pill already needing a type
  // to validate against), so merely selecting a node costs nothing.
  const [wantsContracts, setWantsContracts] = useState(false);
  const needsValidation = useMemo(
    () =>
      Object.values(instance?.params ?? {}).some(
        (value) => typeof value === 'string' && value.includes('$node('),
      ),
    [instance?.params],
  );
  /* A trigger's own contract, asked for alongside the upstream set.
     A trigger has no upstream — which is why its fields had no source in the
     picker at all — and its own contract describes the payload `$json` reads,
     built from the very `pinned_data` `DataStrip` supplies. Appended rather
     than fetched separately so it shares the one `useStepContracts` call and
     the same laziness: nothing is requested until the author reaches for data. */
  const wantsPayload = isTrigger;
  /* Multi-output step references: the ancestry walk answers "which steps",
     and this answers "which of each step's outputs" — an If contributes its
     `true` and its `false`, a Switch one row per case, everything else the
     single `main` it always did. Both the contract fetch below and the
     picker's groups are per *port*, because `$node("if_1", "true")` and
     `$node("if_1", "false")` are two reads with two contracts. */
  const upstreamReads = useMemo(() => upstreamPorts(upstreamSteps), [upstreamSteps]);
  const contractQueries = useStepContracts([
    ...upstreamReads.map((step) => ({
      flowId,
      nodeId: step.id,
      port: step.port,
      runId,
      enabled: wantsContracts || needsValidation,
    })),
    {
      flowId,
      nodeId: instance?.id,
      runId,
      enabled: wantsPayload && (wantsContracts || needsValidation),
    },
  ]);
  /* Keyed by `refKey` (`pill-types.ts`), which is the bare node id for a
     `main` read — so every consumer that has always looked a contract up by
     node id, `code-adapter.ts` included, finds exactly what it used to. */
  const contracts = useMemo(() => {
    const byRead: Record<string, StepContract | undefined> = {};
    upstreamReads.forEach((step, index) => {
      byRead[refKey(step.id, step.port)] = contractQueries[index]?.data;
    });
    return byRead;
  }, [upstreamReads, contractQueries]);
  /** The trigger's payload contract — the last query, and only when this step
   *  is one. Not "the first step": a non-trigger with nothing upstream is still
   *  not what starts the flow, and reads its input through `$node("upstream")`
   *  like any other step, which the step groups already offer. */
  const payloadContract = wantsPayload
    ? contractQueries[upstreamReads.length]?.data
    : undefined;
  /* `isFetching && !isError`: a query that has already failed keeps *fetching*
     while it retries, so `some(isFetching)` alone reports "still loading"
     forever for a step whose contract 404s — and a step that has been deleted,
     or one not yet in the saved draft, does exactly that. The picker then spins
     a skeleton over a group that will never fill, instead of saying the true
     thing ("nothing is known about this step's output yet"). Seen in the
     browser; no unit test has a retrying query in it. */
  const contractsLoading = contractQueries.some((query) => query.isFetching && !query.isError);
  return { setWantsContracts, upstreamReads, contracts, payloadContract, contractsLoading };
}
