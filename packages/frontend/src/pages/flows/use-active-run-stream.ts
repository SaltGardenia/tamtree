import { useRef, useState, type Dispatch, type SetStateAction } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { applyRunEvent, type RunProgress } from '../../editor/run/run';
import { useRunStream } from '../../hooks/useRunStream';

/** Follows the stream of the run this editor started, folding its events into
 *  `progress`. Returns the setter that starts (a run id) or stops (`null`)
 *  following; the stream stops on its own when the run ends. */
export function useActiveRunStream(
  setProgress: Dispatch<SetStateAction<RunProgress | null>>,
): Dispatch<SetStateAction<string | null>> {
  const queryClient = useQueryClient();
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const activeRunIdRef = useRef<string | null>(null);
  activeRunIdRef.current = activeRunId;

  useRunStream(activeRunId, {
    onEvent: (data) => {
      setProgress((current) => {
        if (!current || current.runId !== activeRunIdRef.current) return current;
        return applyRunEvent(current, data);
      });
      /* A gate parked, or was answered. The drawer's approval banner is
         built from the persisted trace rather than from this frame, so
         what the stream owes it is an invalidation and nothing more: the run
         row's status moved, and so did the frame the banner reads. Both keys
         are the ones `/runs/:id` uses, so a reader with both surfaces open
         sees one answer. */
      const name =
        typeof data === 'object' && data !== null && 'event' in data
          ? (data as { event?: unknown }).event
          : undefined;
      const runId = activeRunIdRef.current;
      if (runId && (name === 'awaiting_human' || name === 'human_message')) {
        void queryClient.invalidateQueries({ queryKey: ['run', runId] });
        void queryClient.invalidateQueries({ queryKey: ['run-events', runId] });
      }
    },
    onTerminal: () => setActiveRunId(null),
    /* The editor followed the stream without ever asking whether it was
       still there, so a run whose connection died at step 3 of 5 kept a tile
       spinning and a clock ticking for as long as the tab stayed open — a
       frozen run rendered as a live one, which is the one thing a run surface
       must not do. Debounced in the hook (10s), so a routine reconnect never
       reaches here. */
    onConnectionChange: (live) => {
      setProgress((current) =>
        !current || current.runId !== activeRunIdRef.current
          ? current
          : { ...current, connection: live ? 'live' : 'lost' },
      );
    },
  });

  return setActiveRunId;
}
