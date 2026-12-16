/**
 * The flow's tests, each with its last result — pass/fail,
 * the first failing check, and what it ran on. Choosing a case makes it the
 * Test with selection; a failure says where it broke.
 *
 * Workbench redesign: this used to be a band along the bottom of the
 * step drawer. The suite is the *flow's*, not the step's, so it now lives on
 * the editor's own toolbar as **Tests ▾** — a button whose dot is the suite's
 * last state, opening a popover with the cases. Choosing a case there still
 * sets the step's case chip (the selection is the URL's `?case=`), and a
 * failed case still names its first failing check, in words under it rather
 * than only in a tooltip.
 *
 * **The one test control on the toolbar (evals-only test data).** It also
 * took over what the separate "Test with" button did, so there is a single
 * flask to open: the trigger names the picked case, the list's first row is
 * "No test data" (a run with no test data), each case says when it doesn't fit
 * the workflow (picking one explains and links to the Evals page), and
 * **Manage tests** opens the suite there and **New test case** its new-case
 * editor (`?case=new`). Cases are made and edited on the
 * Evals page only.
 *
 * **A picker only (2026-10-26).** Picking a case opens test case mode, which is
 * where the draft is run with it; Run all and Run against moved out with the
 * rest of suite running to the Evals page ("Run all tests"). The menu shows the
 * last results, so it still reads as the suite's state at a glance.
 *
 * **Out of the draft toolbar.** Tests are reached a few
 * times a session, not on every edit, and the flask took the bar's first slot.
 * In the draft the menu now opens from ⋯ → Tests… (`anchorOnly`: no trigger of
 * its own, anchored where the page puts it). In test case mode it *is* the
 * bar's status chip — `Case: <name> ▾` in the case band's colour, with the
 * suite's `x / y passed` beside it — because there the case is where you are.
 */
import { useQuery } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  CircleDashed,
  FlaskConical,
  History,
  Plus,
  X,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';

import { ranOnLabel } from '../../components/evals/RunTargetSelect';
import { Badge, Button, Popover, PopoverAnchor, PopoverContent, PopoverTrigger } from '../../components/ui';
import { getFlowSuites } from '../../lib/api/evals';
import { cn } from '../../lib/ui/utils';
import { issuesBadge } from '../../lib/case-issues';
import { CaseUnfitDialog } from '../test-data/CaseUnfitDialog';
import { flowSuitesKey } from '../test-data/TestWithMenu';
import { shortRunId } from '../run/use-editor-run';
import { useTestWith } from '../test-data/use-test-with';

/** The suite at a glance, for the button's dot: any failure wins, then a
 *  pass for every case, else nothing to say yet. */
export function suiteState(passes: ReadonlyArray<boolean | undefined>): 'passed' | 'failed' | 'none' {
  if (passes.some((passed) => passed === false)) return 'failed';
  if (passes.length > 0 && passes.every((passed) => passed === true)) return 'passed';
  return 'none';
}

/** The picker's radio mark — filled for the chosen row. */
function Radio({ on }: { on: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        'mt-0.5 size-4 shrink-0 rounded-full bg-surface',
        on ? 'border-[5px] border-brand' : 'border-[1.5px] border-line-2',
      )}
    />
  );
}

const rowClass = (on: boolean) =>
  cn(
    'flex w-full items-start gap-3 rounded-md border px-2.5 py-2 text-left text-sm',
    on ? 'border-brand/30 bg-brand-soft' : 'border-transparent hover:bg-hover',
  );

export interface TestsMenuProps {
  flowId: string;
  /** Controlled open state, for a caller that opens it from elsewhere (⋯). */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** No trigger: an invisible anchor, opened only through `open`. */
  anchorOnly?: boolean;
}

export function TestsMenu({ flowId, open: openProp, onOpenChange, anchorOnly = false }: TestsMenuProps) {
  const navigate = useNavigate();
  const { selection, chooseCase, clear } = useTestWith();
  // A picked case that no longer fits the workflow says so at once.
  const [unfit, setUnfit] = useState<string | null>(null);
  /* Picking is the whole job: a pick closes the menu, so test case mode is
     what is on screen next. */
  const [openState, setOpenState] = useState(false);
  const open = openProp ?? openState;
  const setOpen = (next: boolean) => {
    setOpenState(next);
    onOpenChange?.(next);
  };
  const triggerRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  /* A click on the canvas must close it too. Radix defers an outside click to
     the `click` and keeps the popover open when the target stops the
     `mousedown` — which React Flow's pane (d3-zoom) does on every press. */
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (contentRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [open]);
  const suites = useQuery({ queryKey: flowSuitesKey(flowId), queryFn: () => getFlowSuites(flowId) });
  const own = suites.data?.own;

  const ownCases = own?.cases ?? [];
  /* The cases' last verdicts say what they ran on when they agree; a mix is
     left unlabelled for the list and named per case. */
  const lastVersions = new Set(
    ownCases.flatMap((testCase) => (testCase.last ? [testCase.last.flow_version] : [])),
  );
  const shownOn = lastVersions.size === 1 ? [...lastVersions][0] : null;
  const rows = ownCases.map((testCase) => ({
    testCase,
    passed: testCase.last?.passed,
    failure: testCase.last?.first_failure,
    on: testCase.last?.flow_version ?? null,
  }));
  const state = suiteState(rows.map((row) => row.passed));
  const passedCount = rows.filter((row) => row.passed === true).length;
  const failed = rows.filter((row) => row.passed === false).length;
  const notRun = rows.length - passedCount - failed;
  const pickedCase =
    selection.kind === 'case' ? ownCases.find((testCase) => testCase.id === selection.caseId) : undefined;
  const unfitCase = ownCases.find((testCase) => testCase.id === unfit);
  /* Nothing picked is just "Tests"; a picked case or run is named, so the
     button says what the draft is being worked on with. */
  const picked =
    selection.kind === 'case'
      ? (pickedCase?.name || 'Test case')
      : selection.kind === 'run'
        ? `Run #${shortRunId(selection.runId)}`
        : null;
  const choose = (testCase: (typeof ownCases)[number]) => {
    setOpen(false);
    chooseCase(testCase.id);
    if ((testCase.issues?.length ?? 0) > 0) setUnfit(testCase.id);
  };

  return (
    <>
    <Popover open={open} onOpenChange={setOpen}>
      {anchorOnly ? (
        <PopoverAnchor asChild>
          <span aria-hidden className="block h-7 w-0" />
        </PopoverAnchor>
      ) : (
      <PopoverTrigger asChild>
        <Button
          ref={triggerRef}
          variant="secondary"
          size="sm"
          data-testid="tests-menu"
          /* The case band's colour: in test case mode this chip is where you
             are, and the band below the bar wears the same. */
          className="min-w-0 rounded-full border-transparent bg-mode-case px-2.5 font-semibold text-mode-case-on hover:border-transparent hover:bg-mode-case"
          aria-label={`Tests: ${ownCases.length} case${ownCases.length === 1 ? '' : 's'}${
            state === 'failed' ? `, ${failed} failing` : state === 'passed' ? ', all passing' : ''
          }${picked ? `, ${selection.kind === 'run' ? 'data from' : 'testing with'} ${picked}` : ''}`}
        >
          {/* A run's data wears the run's icon, not a test's. */}
          {selection.kind === 'run' ? (
            <History className="h-4 w-4 shrink-0" aria-hidden />
          ) : (
            <FlaskConical className="h-4 w-4 shrink-0" aria-hidden />
          )}
          {picked ? (
            <span className="inline-flex min-w-0 max-w-[12rem] items-center" data-testid="tests-menu-picked">
              <span className="truncate">{selection.kind === 'case' ? `Case: ${picked}` : picked}</span>
            </span>
          ) : (
            'Tests'
          )}
          {(pickedCase?.issues?.length ?? 0) > 0 && (
            <AlertTriangle
              className="h-3.5 w-3.5"
              aria-label={issuesBadge(pickedCase?.issues ?? [])}
            />
          )}
          <ChevronDown className="h-3.5 w-3.5 opacity-70" aria-hidden />
        </Button>
      </PopoverTrigger>
      )}
      <PopoverContent ref={contentRef} align="end" className="w-[360px]">
        <div data-testid="case-strip">
          {!own || ownCases.length === 0 ? (
            <div className="flex flex-col items-center gap-2 px-6 py-6 text-center">
              <span className="flex size-10 items-center justify-center rounded-xl bg-brand-soft text-brand-ink">
                <FlaskConical className="h-5 w-5" aria-hidden />
              </span>
              <p className="text-sm font-[650] text-ink">No test cases yet</p>
              <p className="max-w-[16rem] text-xs leading-relaxed text-ink-3">
                Add them on the Evals page, or save a run as a test case.
              </p>
            </div>
          ) : (
            <>
              <div className="px-4 pb-2 pt-3.5">
                {/* The suite's name is the flow's, already on screen; "Test
                    cases" is what this list is. */}
                <p className="text-sm font-[650] text-ink" title={own.suite.name}>
                  Test cases
                </p>
                <p className="mt-0.5 text-xs text-ink-3" data-testid="case-strip-summary">
                  {passedCount > 0 && <span className="font-[650] text-good-ink">{passedCount} passed</span>}
                  {passedCount > 0 && (failed > 0 || notRun > 0) && ' · '}
                  {failed > 0 && <span className="font-[650] text-danger-ink">{failed} failed</span>}
                  {failed > 0 && notRun > 0 && ' · '}
                  {notRun > 0 && `${notRun} not run`}
                  {shownOn !== null && (
                    <span data-testid="case-strip-ran-on"> · last run {ranOnLabel(shownOn)}</span>
                  )}
                </p>
              </div>
              <p className="px-4 pb-1.5 text-xs font-[650] uppercase tracking-wider text-ink-3">
                Data from
              </p>
              <ul className="flex max-h-[320px] flex-col gap-0.5 overflow-y-auto px-2 pb-2">
                <li className="mb-1 border-b border-dashed border-line pb-1">
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      clear();
                    }}
                    aria-pressed={selection.kind === 'none'}
                    className={rowClass(selection.kind === 'none')}
                    data-testid="no-test-case"
                  >
                    <Radio on={selection.kind === 'none'} />
                    <span className="min-w-0 flex-1">
                      <span className="block font-[650] text-ink">No data</span>
                      <span className="block text-xs text-ink-3">The draft runs with an empty trigger</span>
                    </span>
                  </button>
                </li>
                {rows.map(({ testCase, passed, failure, on }) => {
                  const chosen = selection.kind === 'case' && selection.caseId === testCase.id;
                  return (
                    <li key={testCase.id}>
                      <button
                        type="button"
                        onClick={() => choose(testCase)}
                        title={
                          [failure, on !== null && testCase.last ? `Ran ${ranOnLabel(on)}` : null]
                            .filter(Boolean)
                            .join(' — ') || undefined
                        }
                        aria-pressed={chosen}
                        className={rowClass(chosen)}
                        data-testid="case-chip"
                      >
                        <Radio on={chosen} />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-[650] text-ink">
                            {testCase.name || 'case'}
                            {testCase.source === 'synthetic' && (
                              <span className="ml-1.5 font-normal text-ink-3">synthetic</span>
                            )}
                            {(testCase.issues?.length ?? 0) > 0 && (
                              <span className="ml-1.5 text-xs font-normal text-danger-ink">doesn’t fit</span>
                            )}
                          </span>
                          <span
                            className={cn(
                              'mt-0.5 flex items-start gap-1 text-xs leading-snug',
                              passed === undefined ? 'text-ink-3' : passed ? 'text-good-ink' : 'text-danger-ink',
                            )}
                          >
                            {passed === undefined ? (
                              <CircleDashed className="mt-px h-3 w-3 shrink-0" aria-hidden />
                            ) : passed ? (
                              <Check className="mt-px h-3 w-3 shrink-0" strokeWidth={2.75} aria-hidden />
                            ) : (
                              <X className="mt-px h-3 w-3 shrink-0" strokeWidth={2.75} aria-hidden />
                            )}
                            {passed === undefined
                              ? 'Not run yet'
                              : passed
                                ? 'Passed'
                                : `Failed — ${failure || 'see Evals'}`}
                          </span>
                        </span>
                        <ChevronRight className="mt-1 h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
          {own && (
            <div className="flex items-center justify-between gap-2 border-t border-line bg-surface-2/50 p-2">
              <button
                type="button"
                onClick={() => {
                  setOpen(false);
                  navigate(`/evals/${own.suite.id}?case=new`);
                }}
                className="flex h-8 items-center gap-2 rounded-lg px-2.5 text-sm font-medium text-ink-2 hover:bg-hover"
                data-testid="new-test-case"
              >
                <Plus className="h-4 w-4" aria-hidden />
                New test case
              </button>
              <button
                type="button"
                onClick={() => {
                  setOpen(false);
                  navigate(`/evals/${own.suite.id}`);
                }}
                className="flex h-8 items-center gap-2 rounded-lg px-2.5 text-sm font-medium text-ink-2 hover:bg-hover"
                data-testid="manage-tests"
              >
                Manage tests
                <ArrowUpRight className="h-4 w-4" aria-hidden />
              </button>
            </div>
          )}
        </div>
      </PopoverContent>
    </Popover>
    {/* The suite's last results at a glance, beside the chip. */}
    {!anchorOnly && rows.length > 0 && (
      <span data-testid="tests-passed" className="shrink-0">
        <Badge tone={failed > 0 ? 'danger' : passedCount === rows.length ? 'good' : 'neutral'}>
          {passedCount} / {rows.length} passed
        </Badge>
      </span>
    )}
    {unfitCase && <CaseUnfitDialog testCase={unfitCase} onClose={() => setUnfit(null)} />}
    </>
  );
}
