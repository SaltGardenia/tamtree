import { useCallback, useEffect } from 'react';

import type { Attempt } from './attempts';
import { carryInput, type Rail, type RailStep, railDirection } from './step-rail';

/** Stepping along the rail, by its chevrons or the arrow keys. Moved out of
 *  `StepWorkbench`. */
export function useRailMove({
  rail,
  onMoveTo,
  attempts,
  flowId,
  nodeId,
}: {
  rail?: Rail;
  onMoveTo?: (nodeId: string) => void;
  attempts: Attempt[];
  flowId?: string;
  nodeId: string;
}) {
  /** Move along the rail. Forward, the newest attempt rides along as the next
   *  step's input — the items it routed down that edge's port. */
  const moveTo = useCallback(
    (target: RailStep, direction: 'previous' | 'next') => {
      if (!onMoveTo) return;
      const latest = attempts[0];
      if (direction === 'next' && flowId && latest && latest.result.status === 'succeeded') {
        carryInput(flowId, target.id, {
          from: nodeId,
          dryRun: latest.result.dry_run,
          items: (latest.result.ports[target.port] ?? []) as Array<Record<string, unknown>>,
        });
      }
      onMoveTo(target.id);
    },
    [attempts, flowId, nodeId, onMoveTo],
  );

  useEffect(() => {
    if (!rail || !onMoveTo) return undefined;
    const onKey = (event: KeyboardEvent) => {
      const direction = railDirection(event);
      const target = direction ? rail[direction][0] : undefined;
      if (!direction || !target) return;
      event.preventDefault();
      moveTo(target, direction);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [rail, onMoveTo, moveTo]);

  return moveTo;
}
