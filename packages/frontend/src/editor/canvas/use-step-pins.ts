import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from 'react';
import { useQuery } from '@tanstack/react-query';

import { flowSuitesKey, getFlowSuites } from '../../lib/api/evals';
import type { CanvasNode } from '../convert';
import { useTestWith } from '../test-data/use-test-with';
import type { PinnedData, PinnedItem } from '../types';

const NO_CHANGES: ReadonlySet<string> = new Set<string>();

/** What the canvas hands the step pins. */
export interface StepPinsInput {
  flowId: string;
  nodes: CanvasNode[];
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  pinnedData: PinnedData;
  setPinnedData: Dispatch<SetStateAction<PinnedData>>;
  /** Set when an edit should land as one history entry after the render. */
  pendingCommit: MutableRefObject<boolean>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
  onMigratePins?: (body: {
    pins: Record<string, PinnedItem[]>;
    ports: Record<string, string>;
    triggers: string[];
  }) => Promise<unknown>;
}

/** Which steps read as pinned (a pin in the draft, or a mock in the picked
 *  test case), the once-per-mount move of old step pins into the "Default"
 *  case, and the trigger panel's typed values, which are the trigger's pin. */
export function useStepPins({
  flowId,
  nodes,
  setNodes,
  pinnedData,
  setPinnedData,
  pendingCommit,
  frozen,
  onMigratePins,
}: StepPinsInput) {
  /* 6.2: the steps the picked test case mocks. */
  const { selection: testWithSelection } = useTestWith();
  const caseSuites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId!),
    enabled: Boolean(flowId),
  });
  const caseMocked = useMemo(() => {
    if (testWithSelection.kind !== 'case') return NO_CHANGES;
    const caseId = testWithSelection.caseId;
    const testCase = caseSuites.data?.own?.cases.find((candidate) => candidate.id === caseId);
    return new Set(Object.keys(testCase?.fixture?.mocks ?? {}));
  }, [testWithSelection, caseSuites.data]);

  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        // 6.2: a step mocked by the case in use is pinned too.
        const pinned = Boolean(pinnedData[node.id]?.length) || caseMocked.has(node.id);
        if (Boolean(node.data.pinned) === pinned) return node;
        return { ...node, data: { ...node.data, pinned } };
      }),
    );
  }, [pinnedData, caseMocked, setNodes]);

  /* A step's pin is case data now. On the
     first load of a flow that still has step pins, they move into its test
     case named "Default" as mocks (they still read as Pinned) and leave the
     draft as one undo entry. Evals-only test data keeps this move for old
     drafts: that case is an ordinary one now, run only when picked, and a pin
     left in the draft would ride along on every plain run (the engine still
     reads `pinned_data`). A trigger's pin is the exception and stays (see
     below). Once per mount. */
  const migratedPins = useRef(false);
  useEffect(() => {
    if (migratedPins.current || !onMigratePins || frozen) return;
    /* A trigger's pin stays: it is the values typed on its panel for runs with
       no test case picked, and a picked case always
       wins over it on the server. */
    const stepPins = Object.fromEntries(
      Object.entries(pinnedData).filter(([nodeId, items]) => {
        const node = nodes.find((candidate) => candidate.id === nodeId);
        return items.length > 0 && node && node.data.manifest?.kind !== 'trigger';
      }),
    );
    if (Object.keys(stepPins).length === 0) return;
    migratedPins.current = true;
    const ports = Object.fromEntries(
      Object.keys(stepPins).map((nodeId) => {
        const node = nodes.find((candidate) => candidate.id === nodeId);
        return [nodeId, node?.data.instance.type === 'tamtree.if' ? 'true' : 'main'];
      }),
    );
    void onMigratePins({ pins: stepPins, ports, triggers: [] })
      .then(() => {
        setPinnedData((current) =>
          Object.fromEntries(Object.entries(current).filter(([id]) => !(id in stepPins))),
        );
        pendingCommit.current = true;
      })
      .catch(() => {
        // Left in the draft, where the engine still reads them; next load retries.
        migratedPins.current = false;
      });
  }, [pinnedData, nodes, onMigratePins, frozen]);

  /* The values typed on a trigger's panel are its pin,
     for runs with no test case picked. One undo entry per committed value. */
  const onTriggerDataChange = useCallback(
    (nodeId: string, items: PinnedItem[] | null) => {
      if (frozen) return;
      setPinnedData((current) => {
        if (items && items.length > 0) return { ...current, [nodeId]: items };
        if (!(nodeId in current)) return current;
        return Object.fromEntries(Object.entries(current).filter(([id]) => id !== nodeId));
      });
      pendingCommit.current = true;
    },
    [frozen],
  );

  return { caseMocked, onTriggerDataChange };
}
