import type { ComponentProps } from 'react';

import { Button } from '../../components/ui';
import type { CanvasMode } from '../../editor/canvas/CanvasModeStrip';
import type { ToolbarLayout } from '../../editor/canvas/toolbar-layout';
import { ModeChip } from '../../editor/ModeChip';
import { SaveStatus } from '../../editor/publish/SaveStatus';
import { LiveStatusChip } from '../../editor/run/LiveStatusChip';
import { TestsMenu } from '../../editor/steppanel/CaseStrip';

/** What the editor toolbar hands its status cluster. */
export interface EditorStatusClusterProps {
  /** Whether there is a save receipt, which status chip, and whether ⋯ offers Tests. */
  toolbar: Pick<ToolbarLayout, 'saveReceipt' | 'status' | 'overflowAdds'>;
  canvasMode: CanvasMode;
  lockedOut: boolean;
  saveStatus: ComponentProps<typeof SaveStatus>;
  liveStatus: ComponentProps<typeof LiveStatusChip>;
  testsMenu: Omit<ComponentProps<typeof TestsMenu>, 'anchorOnly'>;
  modeChip: Omit<ComponentProps<typeof ModeChip>, 'mode'>;
  /** On a run's data: how many steps the draft has changed since the run. */
  runStepsDiffer: number | null;
  onOpenRunDiff: () => void;
}

/** The toolbar's middle-left cluster (design rule 1: where you are) — autosave's
 *  receipt, then one status chip. */
export function EditorStatusCluster({
  toolbar,
  canvasMode,
  lockedOut,
  saveStatus,
  liveStatus,
  testsMenu,
  modeChip,
  runStepsDiffer,
  onOpenRunDiff,
}: EditorStatusClusterProps) {
  return (
    <>
      {/* The read-only modes have no receipt: nothing on a past run or a
          published version is saved. */}
      {toolbar.saveReceipt && <SaveStatus {...saveStatus} />}
      {/* Live status is its own chip — what is live and whether its
          triggers fire — and Publish is the verb alone, offered only while
          the draft differs from what is live. */}
      {toolbar.status.kind === 'live' && <LiveStatusChip {...liveStatus} />}
      {/* In test case mode the chip is the case — it switches cases —
          with the suite's last results beside it. In the draft the same
          menu has no button and opens from ⋯ → Tests…. One instance in one
          place for both, so picking a case (which enters case mode) keeps
          its "doesn't fit" notice instead of unmounting it. */}
      {(toolbar.status.kind === 'case' || (toolbar.overflowAdds.includes('tests') && !lockedOut)) && (
        <TestsMenu {...testsMenu} anchorOnly={toolbar.status.kind !== 'case'} />
      )}
      {canvasMode.kind !== 'draft' && canvasMode.kind !== 'case' && <ModeChip mode={canvasMode} {...modeChip} />}
      {/* On a run's data, how far the draft has moved since the run,
          one click from the list of what changed. */}
      {canvasMode.kind === 'run-data' && Boolean(runStepsDiffer) && (
        <Button variant="ghost" size="sm" className="shrink-0 underline-offset-2 hover:underline" onClick={onOpenRunDiff}>
          {runStepsDiffer} {runStepsDiffer === 1 ? 'step changed' : 'steps changed'}
        </Button>
      )}
    </>
  );
}
