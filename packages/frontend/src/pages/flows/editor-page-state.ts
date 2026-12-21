import { blockingLint, type FlowLintIssue } from '../../editor/flow-lint';
import { diffDefinitions } from '../../editor/history/diff';
import { liveTriggerNames } from '../../editor/live-triggers';
import { draftChangeCount } from '../../editor/publish/PublishControls';
import type { SaveState } from '../../editor/publish/SaveStatus';
import { isRunInFlight } from '../../editor/run/use-editor-run';
import type { FlowDefinition, NodeManifest } from '../../editor/types';
import type { StudioRun } from '../../lib/api/flows';
import { parseFlowIssues } from '../../lib/flows/flow-issues';

/** What the editor's bar says about the draft's state: flow-level lint,
 *  why Publish is blocked, the last refusal, and the save label. Moved out of
 *  `FlowEditorPage`. */
export function editorStatus({
  lockedOut,
  lintIssues,
  refusal,
  refusedChild,
  savePending,
  saveError,
  savedAt,
}: {
  lockedOut: boolean;
  lintIssues: FlowLintIssue[];
  refusal: unknown;
  refusedChild: string | null;
  savePending: boolean;
  saveError: boolean;
  savedAt: number | null;
}) {
  /* Flow-level lint (no node to chip, e.g. "add an Agent") surfaces in the
     header; error-severity lint blocks Publish until it is fixed (DoD-1).
     Warnings (CW-MC 1.4: a member pointing at a deleted tool) still chip the
     canvas but never gate — the run skips the dead id, so blocking would strand
     a draft on a change made elsewhere in the workspace.

     The reason names no rule family. It used to say "crew issues", which was
     honest only while every error-severity rule was a crew topology one; the
      undeclared-write error is the first that is not, and a pipeline with
     no crew in it being told to fix its crew is worse than saying less. */
  const flowLevelLint = lintIssues.filter((issue) => issue.nodeId === null);
  const publishBlockedReason = lockedOut
    ? 'Someone else is editing this workflow — it is read-only for you'
    : blockingLint(lintIssues).length > 0
      ? 'Fix the problems on the canvas before publishing'
      : null;
  /* What the server said when it refused the last save or publish. The
     issue list is the good case; the message is the floor, so a refusal that
     carried no issues still reaches the author instead of vanishing. */
  const refusalIssues = parseFlowIssues(refusal);
  const refusalMessage =
    refusal instanceof Error && refusalIssues.length === 0 ? refusal.message : null;
  /* With several documents in flight, an unattributed refusal is
     unactionable — "save failed" does not say which of three workflows still
     has unsaved work in it. The parent's own refusals keep their existing
     wording, because there is only ever one of those. */
  const refusalPrefix = refusedChild ? `Couldn’t save ${refusedChild}. ` : '';
  /* `error` outranks a past success: the label's job is to say whether
     what is on screen is safe, and a failed save means it is not, however
     recently an earlier one worked. */
  const saveState: SaveState = savePending
    ? 'saving'
    : saveError
      ? 'error'
      : savedAt !== null
        ? 'saved'
        : 'idle';
  return { flowLevelLint, publishBlockedReason, refusalIssues, refusalMessage, refusalPrefix, saveState };
}

/** The draft against the live version: whether the pinned run can become a
 *  test case, how many steps changed, and the triggers live now and after the
 *  next publish. Moved out of `FlowEditorPage`. */
export function draftSummary({
  runId,
  pinnedRun,
  liveDefinition,
  draftForCount,
  driftCount,
  manifests,
}: {
  runId: string | null;
  pinnedRun: StudioRun | undefined;
  liveDefinition: FlowDefinition | undefined;
  draftForCount: FlowDefinition | null | undefined;
  driftCount: number;
  manifests: ReadonlyMap<string, NodeManifest>;
}) {
  /* A test case is saved from what a run produced, so from a finished
     run only. A crew's is the turn: its message,
     the turns before it, and a judge on the reply. The run chip's menu offers
     it whether the run is viewed or edited on. */
  const canSaveRunAsCase =
    Boolean(runId) && Boolean(pinnedRun) && !isRunInFlight(pinnedRun?.status);

  /* Changed steps + connections between the live version and the draft.
     A plain computation (this is past the loading returns): the draft is a ref
     and edits don't re-render the page, so the count is as fresh as the last
     render — a save landing (`savedAt`, the refreshed flow) is one, so between
     keystroke and autosave it can trail by a debounce. */
  const changeCount =
    liveDefinition && draftForCount
      ? draftChangeCount(diffDefinitions(liveDefinition, draftForCount)) + driftCount
      : null;
  /* What the Active switch turns on — the live version's self-firing
     triggers. `null` until the live version loads, which shows the quiet grey
     chip for a moment rather than a warning — or a disabled switch — that
     might not apply. */
  const liveTriggers = liveDefinition ? liveTriggerNames(liveDefinition, manifests) : null;
  /* And the ones the next publish puts live — the draft's. */
  const draftTriggers = liveTriggerNames(draftForCount, manifests);
  return { canSaveRunAsCase, changeCount, liveTriggers, draftTriggers };
}
