/**
 * /evals/:id — one eval suite: its checks, its runs, the workflows it gates,
 * and which model grades it.
 *
 * These were four panels inside `/evals`'s master/detail split — hand-rolled
 * `rounded border border-line bg-surface` boxes with their own `font-[650]`
 * headings, sharing a 0.68fr column with no URL of their own. A suite is a
 * record, so it gets a record's page: `Section`s in the editor column, a rail
 * reporting what the last run found, and the destructive action in the hero's
 * overflow rather than loose in a settings row.
 *
 * **`NewCaseDialog` stays a `Modal`**, against the benchmark's "create is an
 * inline form of two or three fields". A check is a message plus a variable
 * number of rules, each a kind and a clause, added and removed while you write
 * it — a rule builder, not three fields. It is a create surface for a *child*
 * of this record, too, which is the case the inline-form rule was never about.
 *
 * **A flow's own suite** (`flow_id` set, saved from the step workbench) is
 * titled after its workflow, links back to it, lists its cases as payloads,
 * pins and checks (`FlowCasesSection`), and runs against that workflow's draft.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, ExternalLink, ListChecks, MoreHorizontal, Play, ShieldCheck, SlidersHorizontal, Trash2, X } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { Badge, Button, ConfirmDialog, CountChip, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, EmptyState, Field, IdentityTile, Input, Menu, MenuContent, MenuItem, MenuTrigger, MetaBar, PageHeader, RailEmpty, RailStat, RailWidget, Row, RowAddButton, RowList, Section, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Skeleton, TableSkeleton, Tooltip, useToast, Timestamp } from '../components/ui';
import { usePageHeader } from '../layouts/AppShell';
import {
  TERMINAL_EVAL_RUN,
  assertionClause,
  scoreIsPoor,
  scoreLabel,
  sourceLabel,
  suiteTone,
} from '../lib/evals/eval-card';
import {
  deleteEvalCase,
  deleteEvalSuite,
  getEvalRun,
  listEvalCases,
  listEvalRuns,
  listEvalSuites,
  triggerEvalRunOn,
  updateEvalSuite,
  type EvalCase,
  type EvalRun,
  type EvalSuite,
  type EvalTarget,
} from '../lib/api/evals';
import { listFlows, listGates, removeGate, upsertGate, type StudioFlowSummary } from '../lib/api/flows';
import { formatRunVersion } from '../lib/ui/format';
import { RunTargetSelect } from '../components/evals/RunTargetSelect';
import { ProfileSelect } from '../components/models/ProfileSelect';
import { listModelProfiles } from '../lib/api/models';
import { FlowCasesSection } from './flows/FlowCasesSection';
import { NewCaseDialog } from './flows/NewCaseDialog';

const RUN_POLL_MS = 1500;

export function EvalSuiteDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const suites = useQuery({ queryKey: ['eval-suites'], queryFn: listEvalSuites });
  const suite = suites.data?.items.find((entry) => entry.id === id) ?? null;
  const flowId = suite?.flow_id ?? null;
  const flows = useQuery({
    queryKey: ['flows'],
    queryFn: () => listFlows(),
    enabled: flowId !== null,
  });
  const flow = flowId ? (flows.data?.items.find((entry) => entry.id === flowId) ?? null) : null;
  const title = flow ? `Tests for ${flow.name}` : (suite?.name ?? '');

  // The shell owns the breadcrumb; the icon is the same lucide glyph as the
  // sidebar's Evaluations entry, so a suite reads as having come from there.
  usePageHeader({ title: title || 'Suite', icon: ListChecks, back: '/evals' });

  const runs = useQuery({
    queryKey: ['eval-runs', id],
    queryFn: () => listEvalRuns(id!),
    enabled: id != null,
    // Poll only while something is actually in flight, and stop the moment it
    // settles — the same rule every other polling surface here follows.
    refetchInterval: (query) =>
      (query.state.data?.items ?? []).some((run) => !TERMINAL_EVAL_RUN.has(run.status))
        ? RUN_POLL_MS
        : false,
  });

  const [confirmingDelete, setConfirmingDelete] = useState(false);
  /* A flow's own cases run against the draft unless told otherwise; one
     choice for the page, so a case's Run and Run all tests agree. */
  const [ownTarget, setOwnTarget] = useState<EvalTarget>('draft');
  const remove = useMutation({
    mutationFn: () => deleteEvalSuite(id!),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
      toast(`Deleted “${suite?.name ?? 'the suite'}”.`, 'success');
      navigate('/evals');
    },
    onError: () => toast('Couldn’t delete that suite.', 'error'),
  });

  if (suites.isLoading) {
    /* The same frame, wrapper and grid the loaded page uses, so the
       loading→loaded swap cannot reflow. */
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <div className="flex flex-col gap-3">
            <Skeleton className="h-4 w-56" />
            <Skeleton className="h-8 w-80" />
            <Skeleton className="h-5 w-96" />
          </div>
          <div className={DETAIL_GRID}>
            <div className={DETAIL_COLUMN}>
              <Skeleton className="h-6 w-40" />
              <Skeleton className="h-64 w-full rounded" />
              <Skeleton className="h-48 w-full rounded" />
            </div>
            <div className={DETAIL_RAIL_SCROLLING}>
              <Skeleton className="h-40 w-full rounded" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (suites.isError) {
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <p className="text-sm text-danger-ink">
          Couldn’t load this suite — refresh to try again.
        </p>
      </div>
    );
  }

  if (!suite) {
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <p className="text-sm text-ink-3">This suite doesn’t exist, or it was removed.</p>
      </div>
    );
  }

  const latest = runs.data?.items[0] ?? null;

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/evals', label: 'Evaluations' }}
          sticky
          eyebrow={
            <MetaBar
              items={[
                <Badge key="checks" tone={suiteTone(suite) === 'warn' ? 'warn' : 'neutral'}>
                  {flowId
                    ? suite.case_count === 0
                      ? 'No test cases'
                      : `${suite.case_count} test case${suite.case_count === 1 ? '' : 's'}`
                    : suite.case_count === 0
                      ? 'No checks'
                      : `${suite.case_count} check${suite.case_count === 1 ? '' : 's'}`}
                </Badge>,
                suite.judge_profile_name
                  ? `Graded by ${suite.judge_profile_name}`
                  : 'Graded by the workspace default',
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={suite.id} label={title} />
              {title}
            </span>
          }
          lede={
            suite.description ||
            (flowId
              ? 'The test cases saved from this workflow’s editor. Run them against its draft or a published version, or open one in the editor.'
              : 'Test conversations this suite runs against a workflow.')
          }
          docs="user-guide/runs/evals"
          actions={
            /* Cluster order: secondaries, the overflow, then the primary last.
               Delete lives in the overflow behind a confirm — it used to be a
               bare danger button in a settings row above the checks it
               destroys. */
            <div className="flex items-center gap-2">
            {flowId && (
              <Link
                to={`/flows/${flowId}/edit`}
                className="inline-flex items-center gap-1.5 rounded-btn px-2.5 py-1.5 text-sm font-medium text-ink hover:bg-hover"
              >
                <ExternalLink size={15} aria-hidden />
                Open workflow
              </Link>
            )}
            <Menu>
              <Tooltip content={`More actions for ${suite.name}`}>
                <MenuTrigger asChild>
                  <button
                    type="button"
                    aria-label={`More actions for ${suite.name}`}
                    className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                  >
                    <MoreHorizontal size={15} aria-hidden />
                  </button>
                </MenuTrigger>
              </Tooltip>
              <MenuContent align="end">
                <MenuItem
                  danger
                  icon={<Trash2 className="h-4 w-4" aria-hidden />}
                  onSelect={() => setConfirmingDelete(true)}
                >
                  Delete suite
                </MenuItem>
              </MenuContent>
            </Menu>
            </div>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {flowId ? (
              <FlowCasesSection suite={suite} flowId={flowId} target={ownTarget} />
            ) : (
              <CasesSection suite={suite} />
            )}
            <RunsSection
              suite={suite}
              flowId={flowId}
              runs={runs.data?.items ?? []}
              loading={runs.isLoading}
              ownTarget={ownTarget}
              onOwnTarget={setOwnTarget}
            />
            <GatesSection suite={suite} />
            <GradingSection suite={suite} />
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <RailWidget label="Last run" icon={Play}>
              {latest ? (
                <>
                  <RailStat label="Score" value={scoreLabel(latest)} />
                  <RailStat label="Version tested" value={`v${latest.flow_version}`} />
                  <RailStat label="When" value={<Timestamp iso={latest.created_at} />} />
                </>
              ) : (
                /* Never zeroes: a suite that has not run has no score, and
                   "0%" would read as a measurement of a perfectly bad answer. */
                <RailEmpty>
                  {flowId
                    ? 'These tests haven’t run yet. Run all tests below — they run in pretend mode, so nothing real happens.'
                    : 'This suite hasn’t run yet. Pick a published workflow below — tests run in pretend mode, so nothing real happens.'}
                </RailEmpty>
              )}
            </RailWidget>
          </div>
        </div>
      </div>

      <ConfirmDialog
        isOpen={confirmingDelete}
        onClose={() => setConfirmingDelete(false)}
        onConfirm={() => remove.mutate()}
        title={`Delete “${suite.name}”?`}
        description="Its checks and every recorded run go with it. Any workflow gated by this suite stops being gated."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

/* ------------------------------------------------------------------ Checks */

function CasesSection({ suite }: { suite: EvalSuite }) {
  const queryClient = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [confirming, setConfirming] = useState<EvalCase | null>(null);

  const cases = useQuery({
    queryKey: ['eval-cases', suite.id],
    queryFn: () => listEvalCases(suite.id),
  });
  const remove = useMutation({
    mutationFn: (caseId: string) => deleteEvalCase(suite.id, caseId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['eval-cases', suite.id] });
      void queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
    },
  });
  const items = cases.data?.items ?? [];

  return (
    <Section
      density="page"
      icon={ListChecks}
      title="Test conversations"
      count={items.length > 0 ? `· ${items.length}` : undefined}
      description="What a customer says, and what must be true about the answer. The best ones come from real runs — open any run and press “Add to eval suite”."
    >
      {cases.isLoading && (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      )}

      {cases.isError && (
        <p className="p-4 text-sm text-danger-ink">
          Couldn’t load this suite’s checks — refresh to try again.
        </p>
      )}

      {cases.data && items.length === 0 && (
        <EmptyState
          className="border-0"
          title="No checks yet."
          detail="A suite with no checks passes every gate it is attached to. Write one here, or save one from a run."
          action={
            <Button variant="secondary" onClick={() => setAdding(true)}>
              Write your first check
            </Button>
          }
        />
      )}

      {items.length > 0 && (
        <RowList>
          {items.map((evalCase) => (
            <Row
              key={evalCase.id}
              title={evalCase.name || 'Untitled check'}
              meta={
                <>
                  {sourceLabel(evalCase.source)}
                  {evalCase.source_run_id && (
                    <>
                      {' · '}
                      <Link to={`/runs/${evalCase.source_run_id}`} className="hover:text-ink">
                        see the run
                      </Link>
                    </>
                  )}
                  {' — '}
                  {evalCase.assertions.map(assertionClause).join(' · ') || 'no rules'}
                </>
              }
              actions={
                <Tooltip content={`Delete ${evalCase.name || 'check'}`}>
                  <Button
                    variant="icon"
                    size="sm"
                    aria-label={`Delete ${evalCase.name || 'check'}`}
                    icon={<Trash2 size={15} aria-hidden />}
                    className="text-danger-ink hover:bg-danger-soft hover:text-danger-ink"
                    disabled={remove.isPending}
                    onClick={() => setConfirming(evalCase)}
                  />
                </Tooltip>
              }
            />
          ))}
        </RowList>
      )}

      {items.length > 0 && <RowAddButton label="Write another check" onClick={() => setAdding(true)} />}

      {adding && <NewCaseDialog suite={suite} onClose={() => setAdding(false)} />}

      <ConfirmDialog
        isOpen={confirming !== null}
        onClose={() => setConfirming(null)}
        onConfirm={() => {
          if (confirming) remove.mutate(confirming.id);
          setConfirming(null);
        }}
        title={`Delete “${confirming?.name || 'this check'}”?`}
        description="The suite stops testing for it from the next run onwards. Past run results keep their record of it."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
      />
    </Section>
  );
}

/* -------------------------------------------------------------------- Runs */

function RunsSection({
  suite,
  flowId: ownFlowId,
  runs,
  loading,
  ownTarget = 'draft',
  onOwnTarget,
}: {
  suite: EvalSuite;
  /** A flow's own suite: it runs against that flow, no workflow picker. */
  flowId: string | null;
  runs: EvalRun[];
  loading: boolean;
  /** What a flow's own suite runs against (the page holds it). */
  ownTarget?: EvalTarget;
  onOwnTarget?: (target: EvalTarget) => void;
}) {
  const queryClient = useQueryClient();
  const [pickedFlowId, setFlowId] = useState('');
  const flowId = ownFlowId ?? pickedFlowId;
  const [openedRun, setOpenedRun] = useState<string | null>(null);
  /* A shared suite tests what is live unless told otherwise (settled
     2026-10-25); picking another workflow starts it on Live again. */
  const [sharedTarget, setSharedTarget] = useState<EvalTarget>('live');
  const target = ownFlowId ? ownTarget : sharedTarget;
  const setTarget = ownFlowId ? (onOwnTarget ?? (() => {})) : setSharedTarget;

  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const published = (flows.data?.items ?? []).filter((flow) => flow.published_version > 0);
  const flowById = (candidate: string) => flows.data?.items.find((flow) => flow.id === candidate);
  const liveVersion = flowId ? (flowById(flowId)?.published_version ?? 0) : 0;

  const trigger = useMutation({
    mutationFn: () => triggerEvalRunOn(suite.id, flowId, target),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['eval-runs', suite.id] }),
  });
  const detail = useQuery({
    queryKey: ['eval-run', suite.id, openedRun],
    queryFn: () => getEvalRun(suite.id, openedRun ?? ''),
    enabled: openedRun != null,
  });

  return (
    <Section
      density="page"
      icon={Play}
      title="Runs"
      count={runs.length > 0 ? `· ${runs.length}` : undefined}
      description={
        ownFlowId
          ? 'Every run of these test cases, and what each ran on — the workflow’s draft or a published version. Tests run in pretend mode — no real emails, refunds or messages.'
          : 'Every run of this suite against a workflow, and the version each ran on. Tests run in pretend mode — no real emails, refunds or messages.'
      }
      actions={
        <div className="flex items-center gap-2">
          {!ownFlowId && (
          <Select
            value={pickedFlowId}
            onValueChange={(next) => {
              setFlowId(next);
              setSharedTarget('live');
            }}
          >
            <SelectTrigger id="run-flow" aria-label="Workflow to test" className="w-52">
              <SelectValue placeholder="Choose a workflow…" />
            </SelectTrigger>
            <SelectContent>
              {published.map((flow: StudioFlowSummary) => (
                <SelectItem key={flow.id} value={flow.id}>
                  {flow.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          )}
          {flowId && liveVersion > 0 && (
            <RunTargetSelect
              flowId={flowId}
              liveVersion={liveVersion}
              value={target}
              onChange={setTarget}
            />
          )}
          <Button
            variant="secondary"
            size="sm"
            icon={<Play className="h-4 w-4" aria-hidden />}
            disabled={!flowId || suite.case_count === 0 || trigger.isPending}
            onClick={() => trigger.mutate()}
          >
            {ownFlowId ? 'Run all tests' : 'Run suite'}
          </Button>
        </div>
      }
    >
      {trigger.isError && (
        <p className="border-b border-line px-4 py-3 text-sm text-danger-ink">
          {trigger.error instanceof Error ? trigger.error.message : 'Couldn’t start the run.'}
        </p>
      )}

      {loading && (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      )}

      {!loading && runs.length === 0 && (
        <EmptyState
          className="border-0"
          title="Not run yet."
          detail={
            suite.case_count === 0
              ? ownFlowId
                ? 'Save a test case first — there is nothing to run yet.'
                : 'Write a check first — a suite with none has nothing to test.'
              : ownFlowId
                ? 'Run all tests above to run every case against the draft, or a version you pick.'
                : 'Pick a published workflow above and run the suite.'
          }
        />
      )}

      {runs.map((run) => {
        const ranFlow = flowById(run.flow_id);
        const flowName = ranFlow?.name;
        /* The caveat: a run of an older version pins the parent only — its
           child workflows ran whatever was live then (until). */
        const childCaveat =
          run.flow_version > 0 &&
          run.flow_version !== ranFlow?.published_version &&
          (ranFlow?.sub_workflow_ids?.length ?? 0) > 0;
        const opened = openedRun === run.id;
        const poor = scoreIsPoor(run);
        return (
          <div key={run.id} className="border-b border-line last:border-b-0">
            <button
              type="button"
              aria-expanded={opened}
              className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-nested"
              onClick={() => setOpenedRun(opened ? null : run.id)}
            >
              <span className="min-w-0 grow">
                <span className="block text-sm font-medium text-ink">
                  {flowName ?? 'workflow'} · {formatRunVersion(run.flow_version)}
                </span>
                {childCaveat && (
                  <span className="block text-xs text-ink-3">
                    Child workflows ran their live version, not v{run.flow_version}’s.
                  </span>
                )}
                <span className="block text-sm text-ink-3"><Timestamp iso={run.created_at} /></span>
              </span>
              {/* `poor === null` is a run with no score to judge — neither good
                  news nor bad, so it takes neither colour. */}
              <Badge tone={poor === null ? 'neutral' : poor ? 'danger' : 'good'}>
                {scoreLabel(run)}
              </Badge>
            </button>
            {opened && (
              <div className="space-y-1.5 px-4 pb-3">
                {run.error && <p className="text-sm text-danger-ink">{run.error}</p>}
                {detail.isLoading && <TableSkeleton rows={2} columns={3} />}
                {(detail.data?.results ?? []).map((outcome) => (
                  <div key={outcome.case_id} className="flex items-start gap-2">
                    <Badge tone={outcome.passed ? 'good' : 'danger'}>
                      {outcome.passed ? (
                        <Check size={12} aria-hidden />
                      ) : (
                        <X size={12} aria-hidden />
                      )}
                      {outcome.passed ? 'Pass' : 'Fail'}
                    </Badge>
                    <span className="min-w-0">
                      <span className="block text-sm font-medium text-ink">
                        {outcome.name || outcome.case_id.slice(0, 8)}
                      </span>
                      {outcome.detail && (
                        <span className="block text-sm text-ink-3">{outcome.detail}</span>
                      )}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </Section>
  );
}

/* ------------------------------------------------------------------- Gates */

/** The publish gates this suite is attached to (the gate-attach editor
 *  deferred here from the flow editor). One query walks every flow's gates —
 *  workspaces are small enough that N reads beat a new endpoint for now. */
function GatesSection({ suite }: { suite: EvalSuite }) {
  const queryClient = useQueryClient();
  const [flowId, setFlowId] = useState('');
  const [threshold, setThreshold] = useState('90');
  const [confirming, setConfirming] = useState<StudioFlowSummary | null>(null);

  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const gated = useQuery({
    queryKey: ['suite-gates', suite.id, flows.data?.items.length ?? 0],
    enabled: flows.data != null,
    queryFn: async () => {
      const all = await Promise.all(
        (flows.data?.items ?? []).map(async (flow) => ({
          flow,
          gates: (await listGates(flow.id)).items,
        })),
      );
      return all
        .map(({ flow, gates }) => ({
          flow,
          gate: gates.find((gate) => gate.suite_id === suite.id),
        }))
        .filter((entry) => entry.gate != null);
    },
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['suite-gates', suite.id] });
  const attach = useMutation({
    mutationFn: () => upsertGate(flowId, suite.id, Number(threshold) / 100),
    onSuccess: () => {
      setFlowId('');
      void refresh();
    },
  });
  const detach = useMutation({
    mutationFn: (gatedFlowId: string) => removeGate(gatedFlowId, suite.id),
    onSuccess: () => void refresh(),
  });

  const rows = gated.data ?? [];
  const available = (flows.data?.items ?? []).filter(
    (flow) => !rows.some((row) => row.flow.id === flow.id),
  );

  return (
    <Section
      density="page"
      icon={ShieldCheck}
      title="Publishing gate"
      count={rows.length > 0 ? `· ${rows.length}` : undefined}
      description="A workflow gated by this suite can’t publish a version that scores below the bar."
    >
      {rows.length === 0 && !gated.isLoading && (
        <p className="px-4 py-3 text-sm text-ink-3">Not gating any workflow yet.</p>
      )}

      {rows.length > 0 && (
        <RowList>
          {rows.map(({ flow, gate }) => (
            <Row
              key={flow.id}
              title={flow.name}
              meta={`Needs ≥ ${Math.round((gate?.threshold ?? 0) * 100)}%`}
              actions={
                <Tooltip content={`Remove the gate on ${flow.name}`}>
                  <Button
                    variant="icon"
                    size="sm"
                    aria-label={`Remove the gate on ${flow.name}`}
                    icon={<Trash2 size={15} aria-hidden />}
                    className="text-danger-ink hover:bg-danger-soft hover:text-danger-ink"
                    disabled={detach.isPending}
                    onClick={() => setConfirming(flow)}
                  />
                </Tooltip>
              }
            />
          ))}
        </RowList>
      )}

      <div className="flex flex-wrap items-end gap-3 border-t border-line px-4 py-3.5">
        <Field htmlFor="gate-flow" label="Gate a workflow" className="min-w-[16rem] grow">
          {(field) => (
            <Select value={flowId} onValueChange={setFlowId}>
              <SelectTrigger id={field.id}>
                <SelectValue placeholder="Choose a workflow…" />
              </SelectTrigger>
              <SelectContent>
                {available.map((flow) => (
                  <SelectItem key={flow.id} value={flow.id}>
                    {flow.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </Field>
        <Field htmlFor="gate-threshold" label="Pass mark %" className="w-28">
          {(field) => (
            <Input
              {...field}
              type="number"
              min={0}
              max={100}
              value={threshold}
              onChange={(event) => setThreshold(event.target.value)}
            />
          )}
        </Field>
        <Button
          size="sm"
          variant="secondary"
          disabled={!flowId || attach.isPending}
          onClick={() => attach.mutate()}
        >
          Attach
        </Button>
      </div>

      <ConfirmDialog
        isOpen={confirming !== null}
        onClose={() => setConfirming(null)}
        onConfirm={() => {
          if (confirming) detach.mutate(confirming.id);
          setConfirming(null);
        }}
        title={`Stop gating “${confirming?.name ?? ''}”?`}
        description="That workflow can publish a new version again without passing this suite."
        confirmLabel="Remove gate"
        danger
        isConfirming={detach.isPending}
      />
    </Section>
  );
}

/* ---------------------------------------------------------------- Grading */

function GradingSection({ suite }: { suite: EvalSuite }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const patch = useMutation({
    mutationFn: (judge: string | null) => updateEvalSuite(suite.id, { judge_profile_name: judge }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['eval-suites'] }),
    onError: () => toast('Couldn’t change the grading model.', 'error'),
  });

  return (
    <Section
      density="page"
      icon={SlidersHorizontal}
      title="Grading model"
      description="Which model reads a “judged” rule and decides whether the answer met it. Leave it on the workspace default unless this suite needs a stronger reader."
    >
      <div className="p-4">
        <Field
          htmlFor="suite-judge"
          label="Model"
          hint="Only “judged” rules use it — “must say” and “must not say” are plain text matches."
        >
          {(field) => (
            /* Chat only, and no collections: `judge_profile_name` is checked
               against `model_profiles` on save (`_require_profile`), so a slug
               here would be an option that answers 422. */
            <ProfileSelect
              id={field.id}
              value={suite.judge_profile_name ?? ''}
              onChange={(value) => patch.mutate(value === '' ? null : value)}
              profiles={profiles.data?.items}
              modality="chat"
              empty={{ label: 'Workspace default', isWorkspaceDefault: true }}
            />
          )}
        </Field>
        {suite.case_count > 0 && (
          <div className="mt-3 flex flex-wrap gap-1.5">
            <CountChip count={suite.case_count} label={suite.case_count === 1 ? 'check' : 'checks'} />
          </div>
        )}
      </div>
    </Section>
  );
}
