import { useMemo } from 'react';

import type { PinnedData, PinnedItem } from '../types';
import type { UpstreamRef } from '../params/upstream-ref';
import type { TestWithSelection } from '../test-data/use-test-with';
import { useFlowData } from './flow-data';
import { useStepInput } from './InputCard';
import type { InboundSource } from './MergeInputsCard';
import { type Rail, useCarriedInput } from './step-rail';
import { useJoinInputs } from './WorkbenchInputPane';

/** What the step can read (`flowData`) and what arrives at it: the rail's
 *  carried attempt, else the direct step's data for the Test with source on
 *  screen, else its run output or pin; for a join, each input port's items.
 *  Moved out of `StepWorkbench`. */
export function useWorkbenchInput({
  flowId,
  nodeId,
  runId,
  pinnedData,
  upstreamSteps,
  inboundSources,
  rail,
  isTrigger,
  selection,
}: {
  flowId?: string;
  nodeId: string;
  runId?: string;
  pinnedData?: PinnedData;
  upstreamSteps: UpstreamRef[];
  inboundSources: InboundSource[];
  rail?: Rail;
  isTrigger: boolean;
  selection: TestWithSelection;
}) {
  // Everything this step can read, with values: each earlier step's data for
  // the Test with source on screen (and a trigger's own test data).
  const triggerId = isTrigger ? nodeId : upstreamSteps.find((step) => step.isTrigger)?.id;
  const stepIds = useMemo(
    () => [...(isTrigger ? [nodeId] : []), ...upstreamSteps.map((step) => step.id)],
    [isTrigger, nodeId, upstreamSteps],
  );
  const flowData = useFlowData({ flowId, selection, runId, pinnedData, stepIds, triggerId });

  const stepInput = useStepInput({ upstreamSteps, runId, pinnedData });
  const direct = upstreamSteps[0];
  const directPort = rail?.previous.find((step) => step.id === direct?.id)?.port ?? 'main';
  const directData = direct ? flowData[direct.id] : undefined;
  // 4.3: the previous step's attempt, carried here by the rail, is
  // this step's input until something else is chosen.
  const carried = useCarriedInput(flowId, nodeId);
  const input = carried
    ? {
        ...stepInput,
        items: carried.items as unknown as PinnedItem[],
        hasPin: false,
        isLoading: false,
        source: { ...(stepInput.source ?? { id: carried.from }), name: carried.from },
      }
    : directData
      ? {
          ...stepInput,
          items: (directData.ports[directPort] ?? []) as unknown as PinnedItem[],
          hasPin: directData.origin === 'pin',
          isLoading: false,
          origin: directData.origin,
        }
      : stepInput;
  const joinPorts = useJoinInputs(inboundSources, rail, runId, pinnedData);
  // What a Test step is tested on, by input port, kept with the attempt so
  // Save as test case can pin it on the steps feeding this one.
  const testedInputs: Record<string, Array<Record<string, unknown>>> | undefined = carried
    ? { main: carried.items }
    : joinPorts
      ? Object.fromEntries(
          Object.entries(joinPorts).map(([port, entry]) => [
            port,
            entry.items as unknown as Array<Record<string, unknown>>,
          ]),
        )
      : input.items.length > 0
        ? { main: input.items as unknown as Array<Record<string, unknown>> }
        : undefined;
  return { flowData, direct, carried, input, joinPorts, testedInputs };
}
