/**
 * **Test with** — which test case the editor runs.
 *
 * Picking a case puts the editor in test case mode: it is what the workbench
 * shows, what Test step runs on, where Continue from here starts, and what Run
 * draft runs. Nothing picked is a run with no test data.
 *
 * **A picker, not an editor (evals-only test data).** Test cases and their data
 * are created and edited on the Evals page only. This menu lists the flow's own
 * tests, each with its last result (a pass/fail dot), and **Manage tests…**
 * opens the flow's suite there. It used to also make cases (New, Generate from
 * the schema, Generate edge cases, copy from another suite) and fix them in
 * place; with test data settable in several places nobody could tell what a
 * run started with.
 *
 * Not past runs (run view modes, 2026-10-23): a run's data reaches the draft
 * by saving the run as a test case, or by *Edit the draft with this data*
 * while viewing it.
 *
 * Workbench redesign: the `chip` variant is the step drawer's one test-case
 * control, and carries the step's case scope — read-only here: whether
 * the case keeps its own settings for the step, and a link to edit them in
 * Evals.
 */
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, ChevronDown, FlaskConical, History, ListChecks } from 'lucide-react';
import { useState } from 'react';
import { useNavigate } from 'react-router';

import {
  Button,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
} from '../../components/ui';
import { issuesBadge } from '../../lib/case-issues';
import { CaseUnfitDialog } from './CaseUnfitDialog';
import { type FlowCase, flowSuitesKey, getFlowSuites } from '../../lib/api/evals';
import { cn } from '../../lib/ui/utils';
import { shortRunId } from '../run/use-editor-run';
import { useTestWith } from './use-test-with';

export interface TestWithMenuProps {
  flowId: string;
  /** Workbench redesign: `chip` is the step drawer's one test-case control —
   *  "● Ada ▾", no "Test with" prefix — and carries the step's case scope. The
   *  toolbar keeps the default rendering. */
  variant?: 'toolbar' | 'chip';
  /** Whether the picked case keeps its own settings for this step. */
  scope?: CaseScope;
}

/** as the case chip carries it — read-only
 *  (evals-only test data): the case's settings are edited on the Evals page. */
export interface CaseScope {
  /** Whether the case keeps its own settings for this step. */
  kept: boolean;
  /** The Evals page, opened on the case. */
  editHref: string;
}

export { flowSuitesKey };

function CaseDot({ testCase }: { testCase: FlowCase }) {
  const passed = testCase.last?.passed;
  return (
    <span
      aria-label={passed === undefined ? 'not run' : passed ? 'passed' : 'failed'}
      className={cn(
        'inline-block size-2 shrink-0 rounded-full',
        passed === undefined ? 'bg-line-2' : passed ? 'bg-good' : 'bg-danger',
      )}
    />
  );
}

export function TestWithMenu({ flowId, variant = 'toolbar', scope }: TestWithMenuProps) {
  const navigate = useNavigate();
  const { selection, chooseCase, clear } = useTestWith();
  const suites = useQuery({ queryKey: flowSuitesKey(flowId), queryFn: () => getFlowSuites(flowId) });
  // A picked case that no longer fits the
  // workflow says so at once, rather than failing on Run. It is fixed on the
  // Evals page, like every other change to a case.
  const [unfit, setUnfit] = useState<string | null>(null);

  const own = suites.data?.own?.cases ?? [];
  const ownSuiteId = suites.data?.own?.suite.id;
  const empty = own.length === 0;
  const unfitCase = own.find((testCase) => testCase.id === unfit);

  const choose = (testCase: FlowCase) => {
    chooseCase(testCase.id);
    if ((testCase.issues?.length ?? 0) > 0) setUnfit(testCase.id);
  };

  const selectedCase =
    selection.kind === 'case' ? own.find((testCase) => testCase.id === selection.caseId) : undefined;
  const label =
    selection.kind === 'case'
      ? (selectedCase?.name || 'Test case')
      : selection.kind === 'run'
        ? `Run #${shortRunId(selection.runId)}`
        : empty
          ? 'No test cases yet'
          : 'No data';
  /* A run is never called a test. "Test", the flask and "test
     case" belong to test cases; a run's data says run, with its History icon. */
  const SourceIcon = selection.kind === 'run' ? History : FlaskConical;

  return (
    <>
      <Menu>
        <MenuTrigger asChild>
          <Button
            variant="ghost"
            size="sm"
            data-testid="test-with-trigger"
            title={
              variant !== 'chip'
                ? undefined
                : selection.kind === 'run'
                  ? 'The run this step’s data comes from'
                  : 'The test case this step is tested with'
            }
            className={cn(
              variant === 'chip' && 'rounded-full border border-line-2',
              variant === 'chip' && scope?.kept && 'border-brand/50 bg-brand-soft text-brand-ink hover:bg-brand-soft',
            )}
          >
            <SourceIcon className="h-4 w-4" aria-hidden />
            {variant === 'toolbar' && <span className="text-ink-3">Data from</span>}
            {variant === 'chip' && <span className="sr-only">Data from:</span>}
            {selectedCase && <CaseDot testCase={selectedCase} />}
            <span className="max-w-[12rem] truncate font-[650]">{label}</span>
            {(selectedCase?.issues?.length ?? 0) > 0 && (
              <AlertTriangle
                className="h-3.5 w-3.5 text-danger-ink"
                aria-label={issuesBadge(selectedCase?.issues ?? [])}
              />
            )}
            {variant === 'chip' && scope?.kept && (
              <span className="text-xs font-[650]">· separate settings</span>
            )}
            <ChevronDown className="h-3.5 w-3.5" aria-hidden />
          </Button>
        </MenuTrigger>
        <MenuContent align={variant === 'chip' ? 'end' : 'start'} className="min-w-[18rem]">
          {scope?.kept && (
            <>
              <MenuItem onSelect={() => navigate(scope.editHref)} data-testid="case-settings-in-evals">
                <span className="flex min-w-0 flex-col">
                  <span>This test has its own settings for this step</span>
                  <span className="text-xs font-normal text-ink-3">
                    Not the ones in the panel. Edit them in Evals.
                  </span>
                </span>
              </MenuItem>
              <MenuSeparator />
            </>
          )}
          {empty && (
            <p className="px-4 py-2 text-sm text-ink-3">
              No test cases yet. Add them on the Evals page, or save a run as a test case.
            </p>
          )}
          {own.length > 0 && (
            <>
              <p className="px-4 pb-1 pt-2 text-xs font-[750] text-ink-3">
                This flow's tests
              </p>
              {own.map((testCase) => (
                <MenuItem key={testCase.id} onSelect={() => choose(testCase)}>
                  <CaseDot testCase={testCase} />
                  <span className="truncate">{testCase.name || 'Untitled case'}</span>
                  {testCase.source === 'synthetic' && (
                    <span className="ml-auto text-xs text-ink-3">synthetic</span>
                  )}
                  {(testCase.issues?.length ?? 0) > 0 ? (
                    <span className="ml-auto text-xs text-danger-ink">doesn’t fit</span>
                  ) : (
                    (testCase.stale?.length ?? 0) > 0 && (
                      <span className="ml-auto text-xs text-warn-ink">stale</span>
                    )
                  )}
                </MenuItem>
              ))}
            </>
          )}
          {selection.kind !== 'none' && (
            <>
              <MenuSeparator />
              <MenuItem onSelect={clear}>
                {selection.kind === 'run' ? 'Stop using this run’s data' : 'Stop testing with this'}
              </MenuItem>
            </>
          )}
          {ownSuiteId && (
            <>
              <MenuSeparator />
              <MenuItem
                icon={<ListChecks className="h-4 w-4" />}
                onSelect={() => navigate(`/evals/${ownSuiteId}`)}
                data-testid="manage-tests"
              >
                Manage tests…
              </MenuItem>
            </>
          )}
        </MenuContent>
      </Menu>
      {selectedCase && (selectedCase.issues?.length ?? 0) > 0 && !unfit && (
        <button
          type="button"
          className="text-xs font-medium text-danger-ink hover:underline"
          onClick={() => setUnfit(selectedCase.id)}
          data-testid="test-with-unfit"
        >
          {issuesBadge(selectedCase.issues ?? [])}
        </button>
      )}
      {unfitCase && <CaseUnfitDialog testCase={unfitCase} onClose={() => setUnfit(null)} />}
    </>
  );
}
