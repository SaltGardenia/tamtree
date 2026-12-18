import { useCallback, useEffect, useMemo, useState } from 'react';
import type { QueryClient } from '@tanstack/react-query';

import { runProgress } from '../../components/runs/run-hero';
import type { CrewChatLive } from '../members/CrewChatPanel';
import { runSummary } from '../run/run-progress';
import type { EditorRunController } from '../run/use-editor-run';
import { RUN_HISTORY_ENABLED, runListPageSize } from '../rundrawer/run-list';
import type { useRunDrawer } from '../rundrawer/useRunDrawer';
import { useRunList } from '../rundrawer/useRunList';
import type { useRunTree } from '../rundrawer/useRunTree';
import type { CanvasRunProgress } from './RunProgressBar';

/** What the canvas hands the run feed. */
export interface EditorRunFeedInput {
  flowId: string;
  queryClient: QueryClient;
  /** A crew's runs are chat turns. */
  isCrew: boolean;
  runDrawer: Pick<ReturnType<typeof useRunDrawer>, 'mode' | 'height'>;
  /** The run this browser session started, if any. */
  sessionRunId: string | null;
  /** The run `?run=` pins, if any. */
  pinnedRunId: string | null;
  live: EditorRunController['live'];
  runTree: Pick<ReturnType<typeof useRunTree>, 'root' | 'context'>;
}

/** What the run drawer and the canvas hairline read: the drawer's run list,
 *  refreshed the moment this editor starts something (a chat turn or a test
 *  run), the conversations it marks as live, and the hairline's progress. */
export function useEditorRunFeed({
  flowId,
  queryClient,
  isCrew,
  runDrawer,
  sessionRunId,
  pinnedRunId,
  live,
  runTree,
}: EditorRunFeedInput) {
  /* What this editor is executing, for the run list's marker: the Try it
     chat's conversation (and the member workbench's), and a turn as soon as
     it starts — the list is refetched then, rather than on its idle poll, so
     the run is in the list without waiting. */
  const [dockChatId, setDockChatId] = useState<string | null>(null);
  const [memberChatId, setMemberChatId] = useState<string | null>(null);
  const liveConversationIds = useMemo(
    () => [dockChatId, memberChatId].filter((id): id is string => id !== null),
    [dockChatId, memberChatId],
  );
  const refreshRunList = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: ['editor-runs', flowId] }),
    [queryClient, flowId],
  );
  const onDockChatLive = useCallback(
    (chat: CrewChatLive) => {
      setDockChatId(chat.conversationId);
      if (chat.runId) refreshRunList();
    },
    [refreshRunList],
  );
  const onMemberChatLive = useCallback(
    (chat: CrewChatLive) => {
      setMemberChatId(chat.conversationId);
      if (chat.runId) refreshRunList();
    },
    [refreshRunList],
  );
  // A workflow's own test run: refreshed the moment it starts, likewise.
  useEffect(() => {
    if (sessionRunId) refreshRunList();
  }, [sessionRunId, refreshRunList]);

  const runList = useRunList({
    flowId,
    // A crew's runs are chat turns, so its list groups them by conversation.
    groupable: isCrew,
    pageSize: runListPageSize(runDrawer.height),
    /* A surface nobody can see must not fetch, and must not poll — `RunDrawer`
       unmounts its body while collapsed. **And detail view no longer counts as
       seeing it:** this list used to stay on with a run pinned, purely to feed
       Newer/Older, and handed that walk to `RunSwitcher` and its own fixed
       window. Enabled and visible are therefore the same condition now — the
       list fetches exactly when it is drawn. */
    enabled: RUN_HISTORY_ENABLED && runDrawer.mode !== 'collapsed' && !pinnedRunId,
    visible: RUN_HISTORY_ENABLED && runDrawer.mode !== 'collapsed' && !pinnedRunId,
  });
  /**
   * The hairline's numbers, from whichever source can actually answer.
   *
   * The stream first, because while it is open it is ahead of every fetch. The
   * fetched tree otherwise, which is the half that was missing: a run this
   * browser did not start has no stream at all, so `?run=<a running id>` in a
   * fresh tab painted every tile correctly under a canvas with no progress on
   * it. `runProgress` is the page hero's own model, which is why the two
   * surfaces now count a run's steps the same way.
   */
  const canvasProgress = useMemo<CanvasRunProgress | null>(() => {
    if (live) {
      const summary = runSummary(live, live.totalSteps, live.startedAt);
      return {
        fraction: summary.fraction,
        completed: summary.completed,
        total: live.totalSteps,
        label: summary.label,
        failed: summary.failed,
        status: live.status,
      };
    }
    if (!pinnedRunId || !runTree.root) return null;
    const progress = runProgress({
      root: runTree.root,
      waitingStepId: runTree.context.waitingStepId,
    });
    return {
      fraction: progress.total > 0 ? progress.done / progress.total : 0,
      completed: progress.done,
      total: progress.total,
      label: progress.label,
      failed: progress.segments.some((segment) => segment.state === 'failed'),
      /* The run record's status, not the tree's rollup — no row is ever
         `cancelled`, so a rollup calls a stopped run done. */
      status: runTree.context.runStatus ?? 'running',
    };
  }, [live, pinnedRunId, runTree.root, runTree.context.waitingStepId, runTree.context.runStatus]);

  return { liveConversationIds, onDockChatLive, onMemberChatLive, runList, canvasProgress };
}
