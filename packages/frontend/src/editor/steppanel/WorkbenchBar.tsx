import { X } from 'lucide-react';

import { Button } from '../../components/ui';
import { type CaseScope, TestWithMenu } from '../test-data/TestWithMenu';
import { TestsMenu } from './CaseStrip';
import { RailBar } from './RailBar';
import type { Rail, RailStep } from './step-rail';
import { TestStepPlan, WorkbenchHeader, type WorkbenchHeaderProps } from './WorkbenchHeader';

export type WorkbenchBarProps = Omit<WorkbenchHeaderProps, 'flowId'> & {
  /** Absent (tests, read-only): no run controls. */
  flowId?: string;
  flowName?: string;
  /** The steps either side; absent when the drawer cannot move. */
  rail?: Rail;
  position?: { position: number; total: number };
  latestStatus?: string;
  onMove: (target: RailStep, direction: 'previous' | 'next') => void;
  onClose?: () => void;
  showTestsMenu: boolean;
  caseScope?: CaseScope;
};

/** One bar: where you are on the flow, what data the test uses, the run
 *  controls and the way out. The rail used to be a second bar under this
 *  one, and the Settings card a third place naming the step and its
 *  neighbours; the close lived inside the Settings card, a pane away from
 *  everything else that acts on the drawer. Moved out of `StepWorkbench`. */
export function WorkbenchBar({
  flowId,
  flowName,
  rail,
  position,
  latestStatus,
  onMove,
  onClose,
  showTestsMenu,
  caseScope,
  ...header
}: WorkbenchBarProps) {
  const railShown = Boolean(rail && (rail.previous.length > 0 || rail.next.length > 0));
  const closeButton = onClose ? (
    <Button
      variant="icon"
      onClick={onClose}
      aria-label="Close the step panel"
      title="Close (Esc)"
      className="size-8 shrink-0 rounded-btn"
      icon={<X className="size-[18px]" aria-hidden />}
    />
  ) : null;
  if (flowId === undefined && !railShown && !closeButton) return null;
  const { nodeId, stepName, selection, onContinue } = header;
  return (
    <div
      className="@container/bar pointer-events-auto mb-2 flex min-h-12 flex-wrap items-center justify-between gap-x-3 gap-y-1.5 rounded-lg border border-line-2 bg-surface px-3 py-1.5"
      data-testid="workbench-bar"
    >
      <div className="min-w-0 flex-1">
        <RailBar
          flowId={flowId}
          flowName={flowName}
          current={stepName}
          rail={railShown ? rail : undefined}
          position={position}
          latestStatus={latestStatus}
          onMove={onMove}
        />
      </div>
      <div className="flex shrink-0 items-center gap-2">
        {flowId !== undefined && (
          <>
            {/* One test control in view. With the flow bar hidden its Tests
                menu comes here, and names the case itself (the scope band
                says when the case keeps its own settings for this step).
                Otherwise the chip names the case, and says in its menu when
                the case keeps its own settings (read-only: edited in Evals).
                None on a run's data (`?run=<id>&mode=edit`): that view runs
                the draft on a past execution, not on the flow's tests. */}
            {selection.kind !== 'run' && (
              <>
                {showTestsMenu ? (
                  <TestsMenu flowId={flowId} />
                ) : (
                  <TestWithMenu flowId={flowId} variant="chip" scope={caseScope} />
                )}
                <span className="h-5 w-px bg-line-2" aria-hidden />
              </>
            )}
            <WorkbenchHeader flowId={flowId} {...header} />
          </>
        )}
        {closeButton && flowId !== undefined && <span className="h-5 w-px bg-line-2" aria-hidden />}
        {closeButton}
      </div>
      {flowId !== undefined && (
        <TestStepPlan flowId={flowId} nodeId={nodeId} selection={selection} onFullPlan={onContinue} />
      )}
    </div>
  );
}
