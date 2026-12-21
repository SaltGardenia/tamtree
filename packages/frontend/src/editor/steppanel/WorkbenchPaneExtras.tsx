import { noticeBox } from '../../components/ui';
import { AgentActions, type AgentActionsProps } from './AgentActions';
import { CaseControls, type CaseControlsProps } from './CaseControls';

/** The Output pane's controls row: the case's pin controls, then the agent's
 *  actions on the output on screen. Moved out of `StepWorkbench`. */
export function WorkbenchOutputControls({
  flowId,
  nodeId,
  selection,
  attempt,
  ports,
  params,
  paramDefaults,
  ...agent
}: CaseControlsProps & Omit<AgentActionsProps, 'flowId' | 'nodeId' | 'params'>) {
  return (
    <>
    <div className="min-w-0 flex-1">
    <CaseControls
      flowId={flowId}
      nodeId={nodeId}
      selection={selection}
      attempt={attempt}
      ports={ports}
      params={params}
      paramDefaults={paramDefaults}
    />
    </div>
    <AgentActions flowId={flowId} nodeId={nodeId} params={params ?? {}} {...agent} />
    </>
  );
}

/** Above the Input pane: a step before this one changed since the run its
 *  input came from, with the way to fetch it again. Moved out of `StepWorkbench`. */
export function InputStaleNotice({ onRefresh }: { onRefresh?: () => void }) {
  return (
    <div className={`mb-2 flex items-center justify-between gap-2 rounded-btn border ${noticeBox('warn')} px-2 py-1.5 text-xs text-warn-ink`} data-testid="input-stale">
      <span>⟳ A step before this one changed since this run.</span>
      {onRefresh && (
        <button
          type="button"
          className="font-[650] underline"
          onClick={onRefresh}
        >
          Refresh input
        </button>
      )}
    </div>
  );
}
