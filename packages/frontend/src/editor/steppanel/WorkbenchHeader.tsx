/**
 * The drawer header's run controls.
 *
 * **Test step** (⌘↵) is primary and ephemeral: it calls the Test step
 * endpoint, leaves no run, and becomes an attempt in the Output pane. **Continue
 * from here** (⇧⌘↵) is secondary and opens the run panel on this step; it is
 * hidden when nothing is downstream. Both use the Test with selection.
 *
 * Test step is the one run that opens no panel, so its
 * plan is inline. The step's own choice is on its button (`Test step · Preview
 * ▾`), its menu holds this step's options (Preview, Send, Use pinned output),
 * and one line under the bar says where the steps before it come from, with
 * Full plan opening the panel. Sending is that choice and nothing else: there
 * is no send setting and no confirm dialog.
 */
import { useQuery } from '@tanstack/react-query';
import { ChevronDown, History, Loader2, Pin, Play, Send, StepForward } from 'lucide-react';
import { useEffect } from 'react';

import {
  Button,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
} from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { getRunPlan, type PlanStep, type TestStepMode } from '../../lib/api/flows';
import type { SendPlanSteps } from '../run/send-plan';
import { shortRunId } from '../run/use-editor-run';
import type { TestWithSelection } from '../test-data/use-test-with';

/** The run plan as one line per step that matters, for the hover. */
export function planSummary(plan: readonly PlanStep[]): string[] {
  return plan.flatMap((step) => {
    if (step.how === 'skipped') return [];
    if (step.how === 'recorded') return [`${step.name}: from run #${(step.from_run_id ?? '').slice(-6)}`];
    if (step.how === 'mocked') return [`${step.name}: mocked`];
    if (step.how === 'pinned') return [`${step.name}: pinned, won't run`];
    if (step.mode === 'live') return [`${step.name}: runs, SENDS FOR REAL`];
    if (step.mode === 'dry_run') return [`${step.name}: runs as a dry run`];
    if (step.mode === 'blocked') return [`${step.name}: can't dry-run, will be refused`];
    return [`${step.name}: runs`];
  });
}

/** Test step's plan as one line: where the steps before it come from
 *  ("↺ run #x for Topic → Lines", "Settings runs (changed)"). Empty when
 *  nothing comes before it. */
export function testStepPlanLine(plan: readonly PlanStep[], nodeId: string): string[] {
  const before = plan.filter((step) => step.node_id !== nodeId && step.how !== 'skipped');
  const parts: string[] = [];
  const recorded = before.filter((step) => step.how === 'recorded');
  if (recorded.length > 0) {
    const run = recorded[0].from_run_id;
    parts.push(`↺ ${run ? `run #${shortRunId(run)}` : 'the run'} for ${recorded.map((step) => step.name).join(' → ')}`);
  }
  for (const step of before) {
    if (step.how === 'pinned') parts.push(`${step.name} pinned`);
    else if (step.how === 'mocked') parts.push(`${step.name} mocked`);
    else if (step.how !== 'recorded') parts.push(`${step.name} runs${step.changed?.length ? ' (changed)' : ''}`);
  }
  return parts;
}

export interface WorkbenchHeaderProps {
  flowId: string;
  nodeId: string;
  stepName: string;
  selection: TestWithSelection;
  hasDownstream: boolean;
  hasPin: boolean;
  testing: boolean;
  /** The flow's sending / can't-dry-run steps: whether this step has a Send
   *  choice at all, and whether it can preview. */
  sendPlanSteps?: SendPlanSteps;
  /** This step's own choice for Test step: send for real, or preview. */
  sends: boolean;
  onSendsChange: (sends: boolean) => void;
  onTestStep: (mode: TestStepMode) => void;
  onContinue?: () => void;
}

export function WorkbenchHeader({
  nodeId,
  hasDownstream,
  hasPin,
  testing,
  sendPlanSteps,
  sends,
  onSendsChange,
  onTestStep,
  onContinue,
}: WorkbenchHeaderProps) {
  const canSend = sendPlanSteps?.sending.includes(nodeId) ?? false;
  /* A step that can't dry-run has no preview: it is tested by sending, and
     only once Send is picked (nothing that sends is a default). */
  const cannotPreview = sendPlanSteps?.blocked.includes(nodeId) ?? false;
  const ready = !cannotPreview || sends;

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key !== 'Enter' || event.altKey) return;
      // A code editor's own ⌘↵ (Run code) has already handled it.
      if (event.defaultPrevented) return;
      event.preventDefault();
      if (event.shiftKey) {
        if (hasDownstream && onContinue) onContinue();
      } else if (!testing && ready) {
        onTestStep('dry_run');
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [hasDownstream, onContinue, onTestStep, testing, ready]);

  return (
    <div className="flex items-center gap-2" data-testid="workbench-header">
      <span className="inline-flex">
        <Button
          size="sm"
          onClick={() => onTestStep('dry_run')}
          disabled={testing || !ready}
          title={
            ready
              ? 'Test this step (⌘↵)'
              : 'This step can’t preview: pick Send in the menu to test it for real'
          }
          data-testid="test-step"
          className={cn('rounded-r-none', sends && 'bg-danger text-ink-inv hover:bg-danger active:bg-danger')}
        >
          {testing ? (
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          ) : sends ? (
            <Send className="h-4 w-4" aria-hidden />
          ) : (
            <Play className="h-4 w-4" aria-hidden />
          )}
          Test step
          {canSend && (
            <span className="font-medium opacity-85 @max-[860px]/bar:hidden" data-testid="test-step-choice">
              · {sends ? 'Send' : cannotPreview ? 'choose' : 'Preview'}
            </span>
          )}
        </Button>
        <Menu>
          <MenuTrigger asChild>
            <Button
              size="sm"
              aria-label="More ways to test this step"
              data-testid="test-step-menu"
              disabled={testing}
              className={cn(
                'rounded-l-none border-l border-white/25 px-1.5',
                sends && 'bg-danger text-ink-inv hover:bg-danger active:bg-danger',
              )}
            >
              <ChevronDown className="h-3.5 w-3.5" aria-hidden />
            </Button>
          </MenuTrigger>
          <MenuContent align="end">
            {canSend && (
              <>
                <MenuItem
                  disabled={cannotPreview}
                  onSelect={() => onSendsChange(false)}
                  aria-checked={!sends}
                >
                  <Play className="h-4 w-4" aria-hidden />
                  Preview only
                  {cannotPreview && <span className="ml-auto text-xs text-ink-3">can’t dry-run</span>}
                </MenuItem>
                <MenuItem onSelect={() => onSendsChange(true)} aria-checked={sends}>
                  <Send className="h-4 w-4" aria-hidden />
                  Send for real
                </MenuItem>
              </>
            )}
            <MenuItem disabled={!hasPin} onSelect={() => onTestStep('pinned')}>
              <Pin className="h-4 w-4" aria-hidden />
              Use pinned output
              {!hasPin && <span className="ml-auto text-xs text-ink-3">no pin</span>}
            </MenuItem>
          </MenuContent>
        </Menu>
      </span>
      {hasDownstream && onContinue && (
        <Button
          variant="secondary"
          size="sm"
          onClick={onContinue}
          title="Plan a run of this step and everything after it (⇧⌘↵)"
          data-testid="continue-from-here"
        >
          <StepForward className="h-4 w-4" aria-hidden />
          {/* A narrow bar keeps the icon; the name stays for screen readers. */}
          <span className="@max-[860px]/bar:sr-only">Continue from here</span>
        </Button>
      )}
    </div>
  );
}

/** Test step's plan, one line under the bar. */
export function TestStepPlan({
  flowId,
  nodeId,
  selection,
  onFullPlan,
}: {
  flowId: string;
  nodeId: string;
  selection: TestWithSelection;
  /** Opens the run panel on this step. */
  onFullPlan?: () => void;
}) {
  const plan = useQuery({
    queryKey: ['test-step-plan', flowId, nodeId, selection],
    queryFn: async () =>
      (
        await getRunPlan(flowId, nodeId, {
          scope: 'step',
          dryRun: true,
          ...(selection.kind === 'case' ? { caseId: selection.caseId } : {}),
          ...(selection.kind === 'run' ? { sourceRunId: selection.runId } : {}),
        })
      ).plan,
    retry: false,
  });
  const parts = plan.data ? testStepPlanLine(plan.data, nodeId) : [];
  if (parts.length === 0) return null;
  return (
    <p
      className="flex min-w-0 basis-full flex-wrap items-center gap-x-1.5 border-t border-line pt-1.5 text-xs text-ink-3"
      data-testid="test-step-plan"
    >
      <History className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0">{parts.join(' · ')}</span>
      {onFullPlan && (
        <button
          type="button"
          onClick={onFullPlan}
          className="font-[650] text-brand-ink hover:underline"
          data-testid="test-step-full-plan"
        >
          Full plan
        </button>
      )}
    </p>
  );
}
