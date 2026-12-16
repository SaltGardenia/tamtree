/**
 * /evals/:id for a flow's own suite (`kind = 'flow_tests'`): the flow's test
 * cases. Each runs the whole flow with an input and a configuration and checks
 * what it produces, so a row reads as input ·
 * configuration · checks · last result, and a failed case shows each check
 * with what was expected and what came back.
 *
 * The conversation section beside it reads a case as "what a customer says";
 * a workflow case has no message, so that view showed only a name.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Download, ExternalLink, FlaskConical, Pencil, Play, Trash2, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';

import {
  Badge,
  Button,
  ConfirmDialog,
  EmptyState,
  RowAddButton,
  RowList,
  Section,
  Skeleton,
  Tooltip,
} from '../../components/ui';
import { TERMINAL_EVAL_RUN, assertionClause } from '../../lib/evals/eval-card';
import {
  type EvalSuite,
  type FlowCase,
  type FlowFixture,
  deleteEvalCase,
  downloadSuiteExport,
  flowSuitesKey,
  getEvalRun,
  getFlowSuites,
  triggerEvalRunOn,
  type EvalTarget,
} from '../../lib/api/evals';
import { ranOnLabel } from '../../components/evals/RunTargetSelect';
import { CaseFileActions, errorLines } from '../../components/evals/CaseFileActions';
import { issuesBadge } from '../../lib/case-issues';
import { FlowCaseEditor } from './FlowCaseEditor';
import { valueText } from './flow-case-form';

const RUN_POLL_MS = 1500;

const CASE_SOURCE: Record<string, string> = {
  run: 'saved from a run',
  synthetic: 'generated',
  manual: 'written by hand',
};

/** The trigger payload as one line: the first item's JSON, and how many more.
 *  A case with no fixture (a crew's turn) shows its input. */
export function payloadLine(fixture: FlowFixture | null | undefined, input?: Record<string, unknown>): string {
  if (!fixture && input && Object.keys(input).length > 0) {
    const text = JSON.stringify(input);
    return text.length > 140 ? `${text.slice(0, 139)}…` : text;
  }
  const items = fixture?.trigger?.items ?? [];
  if (items.length === 0) return 'No input';
  const first = (items[0] as { json?: unknown }).json ?? items[0];
  const text = JSON.stringify(first);
  const more = items.length > 1 ? ` + ${items.length - 1} more` : '';
  return `${text.length > 140 ? `${text.slice(0, 139)}…` : text}${more}`;
}

/** The case's configuration as short `name = value` facts. */
export function configLine(fixture: FlowFixture | null | undefined): string[] {
  const variables = Object.entries(fixture?.variables ?? {}).map(
    ([name, value]) => `$vars.${name} = ${valueText(value)}`,
  );
  // A case saved from a run keeps every setting of every step by default:
  // a step keeping many reads as a count.
  const overrides = Object.entries(fixture?.overrides ?? {}).flatMap(([step, params]) => {
    const entries = Object.entries(params);
    return entries.length > KEPT_LISTED
      ? [`${step}: ${entries.length} settings kept`]
      : entries.map(([param, value]) => `${step}.${param} = ${valueText(value)}`);
  });
  return [...variables, ...overrides];
}

/** The most kept settings of one step the configuration line lists one by one. */
const KEPT_LISTED = 3;

/** What a stale case names that the draft no longer has (steps, then variables). */
export function staleLine(testCase: FlowCase): string | null {
  const steps = testCase.stale ?? [];
  const variables = (testCase.stale_variables ?? []).map((name) => `$vars.${name}`);
  const gone = [...steps, ...variables];
  return gone.length > 0 ? `The workflow no longer has: ${gone.join(', ')}` : null;
}

/** The flow has moved on since the case was written. */
export function basisLine(fixture: FlowFixture | null | undefined): string {
  const version = fixture?.basis?.flow_version;
  const against = version ? `version ${version}` : 'an earlier draft';
  return `Written against ${against}; the workflow has changed since. Check its input, configuration and checks still fit.`;
}

function LastResult({ testCase, running }: { testCase: FlowCase; running: boolean }) {
  if (running) return <Badge tone="neutral">Running…</Badge>;
  if (!testCase.last) return <Badge tone="neutral">Not run</Badge>;
  /* What the verdict ran on, so a pass on v1 never reads as the draft's. */
  const on = ranOnLabel(testCase.last.flow_version ?? 0);
  return testCase.last.passed ? (
    <Badge tone="good">Passed {on}</Badge>
  ) : (
    <Badge tone="danger">Failed {on}</Badge>
  );
}

/** Each check of the case's last run: what it asked and what came back. */
function LastRunDetail({ suiteId, testCase }: { suiteId: string; testCase: FlowCase }) {
  const evalRunId = testCase.last?.eval_run_id;
  const detail = useQuery({
    queryKey: ['eval-run', suiteId, evalRunId],
    queryFn: () => getEvalRun(suiteId, evalRunId!),
    enabled: evalRunId !== undefined,
  });
  const outcome = detail.data?.results.find((entry) => entry.case_id === testCase.id);
  if (detail.isLoading) return <Skeleton className="h-10 w-full" />;
  if (!outcome) return null;
  const results = outcome.results as Array<{ type?: string; passed?: boolean; detail?: string | null }>;
  return (
    <ul className="flex flex-col gap-1 rounded bg-nested px-3 py-2 text-xs" data-testid="case-last-run">
      {outcome.detail && results.length === 0 && <li className="text-danger-ink">{outcome.detail}</li>}
      {results.map((result, index) => {
        const assertion = testCase.assertions[index];
        return (
          <li key={index} className="flex items-start gap-2">
            {result.passed ? (
              <Check size={13} className="mt-0.5 shrink-0 text-good-ink" aria-label="passed" />
            ) : (
              <X size={13} className="mt-0.5 shrink-0 text-danger-ink" aria-label="failed" />
            )}
            <span className="min-w-0">
              <span className="text-ink-2">{assertion ? assertionClause(assertion) : result.type}</span>
              {result.detail && <span className="block font-mono text-ink-3">{result.detail}</span>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

export function FlowCasesSection({
  suite,
  flowId,
  target = 'draft',
}: {
  suite: EvalSuite;
  flowId: string;
  /** What a case's Run runs against — the page's Run against choice. */
  target?: EvalTarget;
}) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState<FlowCase | 'new' | null>(null);
  const [confirming, setConfirming] = useState<FlowCase | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  /** An eval run of one case, and which case: polled until it settles. */
  const [running, setRunning] = useState<{ caseId: string; evalRunId: string } | null>(null);

  const suites = useQuery({ queryKey: flowSuitesKey(flowId), queryFn: () => getFlowSuites(flowId) });
  const cases = suites.data?.own?.cases ?? [];

  /* Evals-only test data: the editor's "Edit in Evals" links here with
     `?case=<id>`, which opens that case's editor once the cases load
     (`?case=new`, from the editor's Tests menu, opens a new one). The param is
     dropped as it opens, so closing the editor stays closed. */
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedCaseId = searchParams.get('case');
  useEffect(() => {
    if (!linkedCaseId || !suites.data) return;
    const linked = linkedCaseId === 'new' ? 'new' : cases.find((testCase) => testCase.id === linkedCaseId);
    if (!linked) return;
    setEditing(linked);
    setSearchParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.delete('case');
        return next;
      },
      { replace: true },
    );
  }, [linkedCaseId, cases, suites.data, setSearchParams]);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: flowSuitesKey(flowId) });
    await queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
    await queryClient.invalidateQueries({ queryKey: ['eval-runs', suite.id] });
  };

  const remove = useMutation({
    mutationFn: (caseId: string) => deleteEvalCase(suite.id, caseId),
    onSettled: refresh,
  });

  const exportOne = useMutation({ mutationFn: (caseId: string) => downloadSuiteExport(suite.id, caseId) });

  const runOne = useMutation({
    mutationFn: (caseId: string) => triggerEvalRunOn(suite.id, flowId, target, { caseIds: [caseId] }),
    onSuccess: (evalRun, caseId) => setRunning({ caseId, evalRunId: evalRun.id }),
  });

  const progress = useQuery({
    queryKey: ['eval-run', suite.id, running?.evalRunId],
    queryFn: () => getEvalRun(suite.id, running!.evalRunId),
    enabled: running !== null,
    refetchInterval: (query) =>
      query.state.data && TERMINAL_EVAL_RUN.has(query.state.data.status) ? false : RUN_POLL_MS,
  });
  useEffect(() => {
    if (running && progress.data && TERMINAL_EVAL_RUN.has(progress.data.status)) {
      const caseId = running.caseId;
      setRunning(null);
      setOpened(caseId);
      void refresh();
    }
    // The run settling is the only trigger; `refresh` reads nothing from render.
  }, [running, progress.data]);

  return (
    <Section
      density="page"
      icon={FlaskConical}
      title="Test cases"
      count={cases.length > 0 ? `· ${cases.length}` : undefined}
      description="Each case runs the whole workflow with an input and a configuration, and checks what it produces."
      actions={
        <CaseFileActions suiteId={suite.id} flowId={flowId} hasCases={cases.length > 0} onImported={refresh} />
      }
    >
      {exportOne.error && (
        <div className="px-4 pt-3 text-sm text-danger-ink">
          <p>{errorLines(exportOne.error).message}</p>
          {errorLines(exportOne.error).detail.map((line) => (
            <p key={line} className="font-mono text-xs">
              {line}
            </p>
          ))}
        </div>
      )}

      {suites.isLoading && (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-14 w-full" />
          <Skeleton className="h-14 w-full" />
        </div>
      )}

      {suites.isError && (
        <p className="p-4 text-sm text-danger-ink">
          Couldn’t load this workflow’s test cases — refresh to try again.
        </p>
      )}

      {suites.data && cases.length === 0 && (
        <EmptyState
          className="border-0"
          title="No test cases yet."
          detail="Run the workflow in the editor and save the run as a test case, or write one here."
          action={
            <Button variant="secondary" onClick={() => setEditing('new')}>
              New test case
            </Button>
          }
        />
      )}

      {cases.length > 0 && (
        <RowList>
          {cases.map((testCase) => {
            const label = testCase.name || 'Untitled case';
            const config = configLine(testCase.fixture);
            const stubs = Object.keys(testCase.fixture?.mocks ?? {});
            const isRunning = running?.caseId === testCase.id || (runOne.isPending && runOne.variables === testCase.id);
            const showDetail = opened === testCase.id && testCase.last !== null;
            return (
              <div
                key={testCase.id}
                className="flex flex-col gap-2 border-b border-line px-4 py-3 last:border-0"
                data-testid="flow-case-row"
              >
                <div className="flex items-start gap-3">
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        className="truncate text-left text-base font-medium text-ink hover:underline"
                        aria-expanded={showDetail}
                        onClick={() => setOpened(opened === testCase.id ? null : testCase.id)}
                      >
                        {label}
                      </button>
                      <LastResult testCase={testCase} running={isRunning} />
                      {(testCase.issues?.length ?? 0) > 0 ? (
                        <Tooltip
                          content={(testCase.issues ?? []).map((issue) => issue.message.replaceAll('`', '')).join(' ')}
                        >
                          <span>
                            <Badge tone="danger">{issuesBadge(testCase.issues ?? [])}</Badge>
                          </span>
                        </Tooltip>
                      ) : staleLine(testCase) && (
                        <Tooltip content={staleLine(testCase)}>
                          <span>
                            <Badge tone="warn">Stale</Badge>
                          </span>
                        </Tooltip>
                      )}
                      {testCase.basis_changed && (
                        <Tooltip content={basisLine(testCase.fixture)}>
                          <span>
                            <Badge tone="neutral">Workflow changed</Badge>
                          </span>
                        </Tooltip>
                      )}
                    </div>
                    <p className="text-xs text-ink-3">{CASE_SOURCE[testCase.source] ?? testCase.source}</p>
                    <p className="truncate font-mono text-xs text-ink-2" title={payloadLine(testCase.fixture, testCase.input)}>
                      <span className="font-sans text-ink-3">Input </span>
                      {payloadLine(testCase.fixture, testCase.input)}
                    </p>
                    {config.length > 0 && (
                      <p className="truncate font-mono text-xs text-ink-2" title={config.join(' · ')}>
                        <span className="font-sans text-ink-3">Configuration </span>
                        {config.join(' · ')}
                      </p>
                    )}
                    {stubs.length > 0 && (
                      <p className="truncate text-xs text-ink-3">
                        Stubs <span className="font-mono text-ink-2">{stubs.join(', ')}</span>
                      </p>
                    )}
                    <p className="truncate text-xs text-ink-3">
                      Expects{' '}
                      <span className="text-ink-2">
                        {testCase.assertions.map(assertionClause).join(' · ') || 'nothing yet — add a check'}
                      </span>
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={<Play size={14} aria-hidden />}
                      disabled={isRunning || running !== null}
                      onClick={() => runOne.mutate(testCase.id)}
                    >
                      Run
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={<Pencil size={14} aria-hidden />}
                      onClick={() => setEditing(testCase)}
                    >
                      Edit
                    </Button>
                    <Tooltip content="Open in the editor with this test data">
                      <Link
                        to={`/flows/${flowId}/edit?case=${testCase.id}`}
                        aria-label={`Open ${label} in the editor`}
                        className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                      >
                        <ExternalLink size={15} aria-hidden />
                      </Link>
                    </Tooltip>
                    <Tooltip content="Export as a YAML file">
                      <Button
                        variant="icon"
                        size="sm"
                        aria-label={`Export ${label}`}
                        icon={<Download size={15} aria-hidden />}
                        disabled={exportOne.isPending}
                        onClick={() => exportOne.mutate(testCase.id)}
                      />
                    </Tooltip>
                    <Tooltip content={`Delete ${label}`}>
                      <Button
                        variant="icon"
                        size="sm"
                        aria-label={`Delete ${label}`}
                        icon={<Trash2 size={15} aria-hidden />}
                        className="text-danger-ink hover:bg-danger-soft hover:text-danger-ink"
                        disabled={remove.isPending}
                        onClick={() => setConfirming(testCase)}
                      />
                    </Tooltip>
                  </div>
                </div>
                {showDetail && <LastRunDetail suiteId={suite.id} testCase={testCase} />}
              </div>
            );
          })}
        </RowList>
      )}

      {runOne.isError && (
        <p className="px-4 py-2 text-sm text-danger-ink">
          {runOne.error instanceof Error ? runOne.error.message : 'Couldn’t start the test.'}
        </p>
      )}

      {cases.length > 0 && <RowAddButton label="New test case" onClick={() => setEditing('new')} />}

      {editing !== null && (
        <FlowCaseEditor
          flowId={flowId}
          suiteId={suite.id}
          testCase={editing === 'new' ? undefined : editing}
          onClose={() => setEditing(null)}
        />
      )}

      <ConfirmDialog
        isOpen={confirming !== null}
        onClose={() => setConfirming(null)}
        onConfirm={() => {
          if (confirming) remove.mutate(confirming.id);
          setConfirming(null);
        }}
        title={`Delete “${confirming?.name || 'this test case'}”?`}
        description="It leaves this workflow's tests and the editor's Tests menu. Past run results keep their record of it."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
      />
    </Section>
  );
}
