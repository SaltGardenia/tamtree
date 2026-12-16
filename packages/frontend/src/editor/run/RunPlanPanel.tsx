/**
 * The one run panel (design v5).
 *
 * Every run but Test step opens here first: the toolbar's Run…, a step's
 * Continue from here and Resume from <step>. The entry points differ only in
 * where Start at is set; the panel's own button is the one that runs, and it
 * names the start and how many steps really send. One row per step, each with
 * exactly one source picked in one control, listing only what is possible and
 * naming the reason for the rest. A row still waiting for a choice holds the
 * run button.
 *
 * The panel stays open once its run starts. The same rows turn into the
 * run's live status (the footer has Stop run), then its result (Back to plan
 * keeps the choices, Run again repeats them, a failed row offers Resume from
 * here).
 *
 * Presentational: the plan, the picks and the actions come from the editor,
 * which owns the run, re-plans as the picks change, and moves the canvas when a
 * row is selected. The look follows the design mock's `.plan` panel
 * (02-design-resume-plan.html): a header with Start at and Data from, rows
 * tinted for the start and for changed steps, one source picker per row, and
 * a footer band with the totals and the run button.
 *
 *  (design v6): the panel says it is a plan and nothing has run yet. A
 * stage line heads it (Run plan · not started → Running → Result), the title
 * names what the run button does, the pickers are outlined selects with a
 * hue dot under "This run will…" (filled chips are kept for live status, so a
 * plan never looks like a result), and the totals start with "Plan:".
 *
 * continue-gating: a start that would have to execute a step before it is
 * blocked, never quietly widened. The header says why and offers to start at
 * that step instead; Start at grays out every such step; nothing before the
 * start is a choice, so that group folds into one line.
 */

import { ArrowLeft, ChevronDown, CircleAlert, FlaskConical, Loader2, Play, RotateCw, Square, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { RunStatusMark } from '../../components/runs/run-status-mark';
import {
  Button,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui';
import type { PlanGate, PlanSource, PlanStep } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { NodeIcon } from '../canvas/node-icons';
import type { RunProgress } from './run';
import {
  OUTCOME_LABEL,
  type PlanEntry,
  type PlanPhase,
  type PlanRow,
  type RowGroup,
  type RowChoices,
  type RowOutcome,
  SOURCE_LABEL,
  beforeSummary,
  canSendAll,
  gateHint,
  gateMessage,
  outcomeSummary,
  planPreset,
  planTotals,
  runButtonLabel,
  safeDefaults,
  sendAll,
} from './run-plan-rows';
import type { NodeManifest } from '../types';
import { shortRunId } from './use-editor-run';

/* Each source's chip, after the mock's `.c-*` classes. */
const SOURCE_CHIP: Record<PlanSource, string> = {
  reuse: 'bg-reuse-soft text-reuse-ink',
  case: 'bg-reuse-soft text-reuse-ink',
  run: 'bg-brand-soft text-brand-ink',
  send: 'bg-danger-soft text-danger-ink',
  preview: 'bg-dry-run-soft text-dry-run-ink',
  stop: 'bg-surface-2 text-ink-3',
};

/* The picker's hue dot: the source's colour without a filled chip. */
const SOURCE_DOT: Record<PlanSource, string> = {
  reuse: 'bg-reuse',
  case: 'bg-reuse',
  run: 'bg-brand',
  send: 'bg-danger',
  preview: 'bg-dry-run',
  stop: 'bg-line-2',
};

const OUTCOME_CHIP: Record<RowOutcome, string> = {
  pending: 'bg-surface-2 text-ink-3',
  running: 'bg-running-soft text-running-ink',
  reused: SOURCE_CHIP.reuse,
  ran: SOURCE_CHIP.run,
  sent: SOURCE_CHIP.send,
  previewed: SOURCE_CHIP.preview,
  failed: 'bg-danger-soft text-danger-ink',
  stopped: 'bg-surface-2 text-ink-3',
  not_reached: 'bg-surface-2 text-ink-3',
};

/* An outcome drawn in the run surfaces' own status vocabulary. */
const OUTCOME_MARK: Record<RowOutcome, string> = {
  pending: 'idle',
  running: 'running',
  reused: 'succeeded',
  ran: 'succeeded',
  sent: 'succeeded',
  previewed: 'succeeded',
  failed: 'failed',
  stopped: 'skipped',
  not_reached: 'skipped',
};

const GROUPS: RowGroup[] = ['before', 'start', 'after'];

const GROUP_LABEL: Record<RowGroup, string> = {
  before: 'Before the start',
  start: 'Start',
  after: 'After the start',
};

/** Start at's value for a whole-draft run (Radix Select refuses ''). */
const WHOLE_DRAFT = '__draft__';

export interface RunPlanPanelProps {
  entry: PlanEntry;
  /** Undefined until the first plan arrives. */
  rows: PlanRow[] | undefined;
  loading?: boolean;
  error?: string | null;
  /** What Data from names ("Run #x", "Test case “Ada”", "No data"). Shown,
   *  not picked: it is the editor's mode (a run's data in run edit mode, a
   *  test case in test case mode), so the panel never switches it. */
  dataFrom: string;
  startName?: string;
  /** Start at: the step the run starts on (none: the whole draft), the steps
   *  it can start on, and the way to move it. */
  startNodeId?: string;
  /** Each step Start at offers; `blocked` grays it out, with why. */
  startOptions?: Array<{ id: string; name: string; blocked?: PlanGate }>;
  onStartChange?: (nodeId: string | undefined) => void;
  /** Whether Start at offers the whole draft. Not with a past run as Data
   *  from: running it all again would only repeat that run. */
  wholeDraft?: boolean;
  /** The subtitle's flow ("StickStage · draft"). */
  flowName?: string;
  /** Resume: why the step it resumes from failed in the run. */
  failure?: { step: string; error: string } | null;
  /** Why this start can't run without running a step
   *  before it. The run button waits; the header offers that step instead. */
  gate?: PlanGate | null;
  /** For each row's icon and type name. */
  manifests?: ReadonlyMap<string, NodeManifest>;
  selectedNodeId?: string | null;
  onSelectRow?: (nodeId: string) => void;
  onHoverRow?: (nodeId: string | null) => void;
  onChoose: (nodeId: string, source: PlanSource) => void;
  /** run-presets: the header's Send all / Safe defaults, as an edit of
   *  all the picks at once. Without it the heading offers neither. */
  onChooseAll?: (update: (picks: RowChoices) => RowChoices) => void;
  onRun: () => void;
  running?: boolean;
  onClose: () => void;
  /** Continue from here: back to the step panel it was opened from. */
  onBack?: () => void;
  backLabel?: string;
  /** Plan until Run is pressed, then the run's progress and its result. */
  phase?: PlanPhase;
  /** Each row's outcome by step, outside the plan phase. */
  outcomes?: Readonly<Record<string, RowOutcome>>;
  /** Why a failed row failed, by step. */
  errors?: Readonly<Record<string, string | null>>;
  runStatus?: RunProgress['status'] | null;
  onStop?: () => void;
  stopping?: boolean;
  /** Result: back to the same choices, ready to change. */
  onBackToPlan?: () => void;
  /** Result: the same run again. */
  onRunAgain?: () => void;
  /** Result: a failed row's way back in, the plan again started on it. */
  onResumeFrom?: (nodeId: string) => void;
  /** The run the reused outputs came from ("run #x"), for the result line. */
  reusedFrom?: string;
  /** Result: save the run as a test case, its reused outputs as the case's pins. */
  onSaveAsCase?: () => void;
}

/** Why a reused output may be out of date: the steps it was made from, and
 *  for each whether it runs again in this plan or changed since the run.
 *  Null when the step reads nothing that moved. */
function staleInput(step: PlanStep, rowById: ReadonlyMap<string, PlanRow>) {
  const ids = step.input_changed ?? [];
  if (ids.length === 0) return null;
  const and = (names: string[]) =>
    names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  const again = ids.filter((id) => ['run', 'send'].includes(rowById.get(id)?.choice ?? ''));
  const changed = ids.filter((id) => !again.includes(id));
  const why = [
    again.length > 0 && `${and(again)} ${again.length === 1 ? 'runs' : 'run'} again now`,
    changed.length > 0 && `${and(changed)} changed since the run`,
  ].filter(Boolean);
  return { from: and(ids), why: why.join('; ') };
}

const seconds = (ms: number) => (ms >= 1000 ? `${Math.round(ms / 1000)} s` : `${ms} ms`);
const dollars = (usd: number) => `$${usd.toFixed(3)}`;

/* The header's compact selects, after the mock's `.p-head select`. */
/* A header field: its label over its control, in one cell of the row. */
const HEAD_PAIR = 'flex min-w-0 flex-col gap-1';

/* A header value that can't change here, at a select's height. */
const HEAD_STATIC = 'h-7 min-w-0 max-w-full';

const HEAD_SELECT =
  'h-7 w-auto max-w-[11rem] gap-1.5 rounded-btn px-2 py-0 text-xs font-semibold [&>span]:truncate';

export function RunPlanPanel({
  entry,
  rows,
  loading = false,
  error = null,
  dataFrom,
  startName,
  startNodeId,
  startOptions,
  onStartChange,
  wholeDraft = true,
  flowName,
  failure = null,
  gate = null,
  manifests,
  selectedNodeId = null,
  onSelectRow,
  onHoverRow,
  onChoose,
  onChooseAll,
  onRun,
  running = false,
  onClose,
  onBack,
  backLabel,
  phase = 'plan',
  outcomes = {},
  errors = {},
  runStatus = null,
  onStop,
  stopping = false,
  onBackToPlan,
  onRunAgain,
  onResumeFrom,
  reusedFrom,
  onSaveAsCase,
}: RunPlanPanelProps) {
  const planning = phase === 'plan';
  const start = startName ?? rows?.find((row) => row.group === 'start')?.step.node_id;
  const totals = rows ? planTotals(rows) : null;
  const label = runButtonLabel(entry, start, totals?.sends ?? 0);
  const cantRun = !rows || loading || running || Boolean(gate);
  const list = useRef<HTMLDivElement>(null);
  const rowById = new Map((rows ?? []).map((row) => [row.step.node_id, row]));
  /* The title names what the run button does, without its send count;
     And, from a step, which run's outputs it starts on. */
  const title =
    entry !== 'run' && start && dataFrom !== 'No data'
      ? `${runButtonLabel(entry, start, 0)} with ${dataFrom}`
      : runButtonLabel(entry, start, 0);
  /* Nothing before the start is a choice, so it folds into one line. It
     opens on a click, and on its own when a row there is selected or blocks. */
  const [beforeOpen, setBeforeOpen] = useState(false);
  const beforeRows = (rows ?? []).filter((row) => row.group === 'before');
  const beforeRun = beforeRows.find((row) => row.step.from_run_id)?.step.from_run_id;
  const showBefore =
    beforeOpen ||
    beforeRows.some((row) => row.step.node_id === selectedNodeId || row.step.node_id === gate?.step);

  /* Clicking a node selects its row: bring it into view. */
  useEffect(() => {
    if (!selectedNodeId) return;
    list.current
      ?.querySelector(`[data-row="${CSS.escape(selectedNodeId)}"]`)
      ?.scrollIntoView?.({ block: 'nearest' });
  }, [selectedNodeId]);

  return (
    <section
      aria-label="Run plan"
      className="flex h-full min-h-0 flex-col overflow-hidden rounded-lg border border-line bg-surface shadow-panel"
      data-testid="run-plan-panel"
    >
      <header className="flex-none border-b border-line px-4 pb-3 pt-3.5">
        <div className="flex items-center justify-between gap-2 pb-1.5">
          <StageLine phase={phase} rows={rows} outcomes={outcomes} runStatus={runStatus} />
          {onBack && planning && (
            <button
              type="button"
              onClick={onBack}
              className="text-xs font-semibold text-brand-ink hover:underline"
              data-testid="run-plan-back"
            >
              ← {backLabel ?? 'Back'}
            </button>
          )}
        </div>
        <div className="flex items-center justify-between gap-2.5">
          <h2 className="truncate text-base font-[650] text-ink">{title}</h2>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close the run plan">
            <X className="size-4" aria-hidden />
          </Button>
        </div>
        <p className="text-xs text-ink-3">{flowName ? `${flowName} · draft` : 'Draft'}</p>
        {failure && planning && (
          <p
            className="mt-2.5 flex items-start gap-2 rounded-btn bg-danger-soft px-2.5 py-1.5 text-xs text-danger-ink"
            data-testid="run-plan-failure"
          >
            <CircleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span>
              <b>{failure.step}</b> failed in {dataFrom.toLowerCase()}: <span className="font-mono">{failure.error}</span>
            </span>
          </p>
        )}
        {/* One row at any width: each label sits over its control, and a long
            step name truncates rather than wrapping the row. */}
        <div className="mt-2.5 grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] gap-2 text-xs text-ink-2">
          <span className={HEAD_PAIR}>
            Start at
            {startOptions && startOptions.length > 0 && onStartChange ? (
              <Select
                value={startNodeId ?? WHOLE_DRAFT}
                onValueChange={(value) => onStartChange(value === WHOLE_DRAFT ? undefined : value)}
                disabled={!planning}
              >
                <SelectTrigger className={cn(HEAD_SELECT, 'w-full max-w-none')} aria-label="Start at" data-testid="run-plan-start">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent className="w-auto min-w-[12rem]">
                  {wholeDraft && <SelectItem value={WHOLE_DRAFT}>The trigger (whole draft)</SelectItem>}
                  {startOptions.map((option) => (
                    <SelectItem
                      key={option.id}
                      value={option.id}
                      disabled={Boolean(option.blocked)}
                      hint={option.blocked ? gateHint(option.blocked) : undefined}
                      title={option.blocked ? gateMessage(option.blocked, dataFrom) : undefined}
                    >
                      {option.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <span className={cn(STATIC_SELECT, HEAD_STATIC)} data-testid="run-plan-start">
                <span className="truncate">{start ?? 'The trigger'}</span>
              </span>
            )}
          </span>
          <span className={HEAD_PAIR}>
            Data from
            <span className={cn(STATIC_SELECT, HEAD_STATIC)} data-testid="run-plan-data-from">
              <span className="truncate">{dataFrom.startsWith('Run ') ? `↺ ${dataFrom}` : dataFrom}</span>
            </span>
          </span>
          {/* run-presets: one pick rewrites every row from the start on.
              Neither stays on; the rows stay the only thing the run reads. */}
          {planning && rows && onChooseAll && (
            <span className={HEAD_PAIR}>
              Steps
              <Select
                value={planPreset(rows)}
                onValueChange={(value) =>
                  onChooseAll((picks) => (value === 'send-all' ? sendAll(rows, picks) : safeDefaults(rows, picks)))
                }
                disabled={loading || running}
              >
                <SelectTrigger className={HEAD_SELECT} aria-label="Steps" data-testid="run-plan-presets">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent className="w-auto min-w-[14rem]">
                  <SelectItem value="defaults" hint="each step’s default" data-testid="run-plan-safe-defaults">
                    Safe defaults
                  </SelectItem>
                  {canSendAll(rows) && (
                    <SelectItem value="send-all" hint="for real" data-testid="run-plan-send-all">
                      Send all
                    </SelectItem>
                  )}
                  {planPreset(rows) === 'custom' && (
                    <SelectItem value="custom" disabled>
                      Your picks
                    </SelectItem>
                  )}
                </SelectContent>
              </Select>
            </span>
          )}
        </div>
        {planning && gate && (
          <div
            className="mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-btn bg-warn-soft px-2.5 py-1.5 text-xs text-warn-ink"
            data-testid="run-plan-blocked"
          >
            <CircleAlert className="size-3.5 shrink-0" aria-hidden />
            <span>
              Can’t run from {start} yet. {gateMessage(gate, dataFrom)}
            </span>
            {gate.reason !== 'no_data' && onStartChange && (
              <button
                type="button"
                onClick={() => onStartChange(gate.step)}
                className="font-semibold underline underline-offset-2"
                data-testid="run-plan-start-instead"
              >
                Start at {gate.step} instead
              </button>
            )}
          </div>
        )}
      </header>

      <div ref={list} className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {error ? (
          <p className="px-4 py-3 text-sm text-danger-ink">{error}</p>
        ) : !rows ? (
          <p className="flex items-center gap-2 px-4 py-3 text-sm text-ink-3">
            <Loader2 className="size-4 animate-spin" aria-hidden />
            Planning the run…
          </p>
        ) : (
          /* Each group is a card of its own, apart from the next (design v7). */
          <div className="flex flex-col gap-4 px-3 pb-3 pt-1">
            {GROUPS.filter((group) => rows.some((row) => row.group === group)).map((group, index) => {
              const inGroup = rows.filter((row) => row.group === group);
              const isStart = group === 'start';
              return (
                <div key={group} role="group" aria-label={GROUP_LABEL[group]} className="flex flex-col gap-1.5">
                  <p
                    className={cn(
                      'sticky top-0 z-[2] flex items-center gap-2 bg-surface px-1 pb-1 pt-2 text-xs font-bold uppercase tracking-[.06em]',
                      isStart ? 'text-brand-ink' : 'text-ink-2',
                    )}
                  >
                    <span
                      className={cn(
                        'grid size-[18px] place-items-center rounded-full text-xs tracking-normal',
                        isStart ? 'bg-brand text-white' : 'bg-surface text-ink-2 ring-1 ring-line',
                      )}
                      aria-hidden
                    >
                      {index + 1}
                    </span>
                    {GROUP_LABEL[group]}
                    <span className="font-normal normal-case tracking-normal text-ink-3">
                      {isStart ? 'runs first' : `${inGroup.length} ${inGroup.length === 1 ? 'step' : 'steps'}`}
                    </span>
                    {/* The column's heading, on the first group only. */}
                    {index === 0 && (
                      <span className="ml-auto font-semibold normal-case tracking-normal" data-testid="run-plan-column">
                        {planning ? 'This run will…' : 'Status'}
                      </span>
                    )}
                  </p>
                  {group === 'before' && (
                    <button
                      type="button"
                      onClick={() => setBeforeOpen((open) => !open)}
                      aria-expanded={showBefore}
                      className="flex items-center gap-1.5 rounded-lg border border-line bg-surface px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2"
                      data-testid="run-plan-before-summary"
                    >
                      <ChevronDown
                        className={cn('size-3.5 shrink-0 transition-transform', !showBefore && '-rotate-90')}
                        aria-hidden
                      />
                      {beforeSummary(inGroup, beforeRun ? `run #${shortRunId(beforeRun)}` : undefined)}
                    </button>
                  )}
                  {(group !== 'before' || showBefore) && (
                    <ul
                      className={cn(
                        'overflow-hidden rounded-lg bg-surface',
                        isStart ? 'border-[1.5px] border-brand' : 'border border-line',
                      )}
                    >
                      {inGroup.map((row) => (
                        <PlanRowItem
                          key={row.step.node_id}
                          row={row}
                          stale={staleInput(row.step, rowById)}
                          manifest={manifests?.get(row.step.node_type)}
                          failedInRun={failure?.step === row.step.node_id}
                          selected={row.step.node_id === selectedNodeId}
                          onSelect={onSelectRow}
                          onHover={onHoverRow}
                          onChoose={onChoose}
                          phase={phase}
                          outcome={outcomes[row.step.node_id]}
                          error={errors[row.step.node_id] ?? null}
                          onResumeFrom={onResumeFrom}
                        />
                      ))}
                    </ul>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <footer className="flex-none border-t border-line bg-surface-2 px-4 pb-3 pt-2.5">
        {phase === 'progress' ? (
          <ProgressFooter rows={rows} outcomes={outcomes} runStatus={runStatus} onStop={onStop} stopping={stopping} />
        ) : phase === 'result' ? (
          <ResultFooter
            rows={rows}
            outcomes={outcomes}
            runStatus={runStatus}
            onBackToPlan={onBackToPlan}
            onRunAgain={onRunAgain}
            running={running}
            reusedFrom={reusedFrom}
            onSaveAsCase={onSaveAsCase}
          />
        ) : (
          <>
            {rows && totals && <PlanTotalsLine rows={rows} />}
            <div className="mt-2 flex items-center justify-end gap-2">
              <Button variant="secondary" onClick={onClose} data-testid="run-plan-cancel">
                Cancel
              </Button>
              <Button
                onClick={onRun}
                disabled={cantRun}
                data-testid="run-plan-run"
                autoFocus
                className={cn(totals && totals.sends > 0 && 'bg-danger hover:bg-danger-ink active:bg-danger-ink')}
              >
                {running ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
                {label}
              </Button>
            </div>
          </>
        )}
      </footer>
    </section>
  );
}

/** The panel's first line: which stage it is in, so a plan is never
 *  mistaken for a run that happened. */
function StageLine({
  phase,
  rows,
  outcomes,
  runStatus,
}: {
  phase: PlanPhase;
  rows: PlanRow[] | undefined;
  outcomes: Readonly<Record<string, RowOutcome>>;
  runStatus: RunProgress['status'] | null;
}) {
  const done = rows?.filter((row) => !['pending', 'running'].includes(outcomes[row.step.node_id] ?? 'pending')).length;
  const [text, tone, dot] =
    phase === 'plan'
      ? ['Run plan · not started', 'text-ink-3', 'border-[1.5px] border-dashed border-ink-3']
      : phase === 'progress'
        ? runStatus === 'awaiting_human'
          ? ['Paused · waiting for approval', 'text-warn-ink', 'bg-warn']
          : [`Running${rows ? ` · ${done} of ${rows.length}` : ''}`, 'text-brand-ink', 'animate-pulse bg-brand']
        : ['Result', runStatus === 'failed' ? 'text-danger-ink' : 'text-good-ink', runStatus === 'failed' ? 'bg-danger' : 'bg-good'];
  return (
    <p
      className={cn('inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-[.06em]', tone)}
      data-testid="run-plan-stage"
    >
      <span className={cn('size-[7px] rounded-full', dot)} aria-hidden />
      {text}
    </p>
  );
}

/* A select's look for a value that can't change here. */
const STATIC_SELECT =
  'inline-flex items-center rounded-btn border border-line-2 bg-surface px-2 py-0.5 font-semibold text-ink';

/** The footer's totals: what executes, what is reused, what sends, and what
 *  reuse saves (the mock's `.tot`). */
function PlanTotalsLine({ rows }: { rows: PlanRow[] }) {
  const totals = planTotals(rows);
  const count = (source: PlanSource) => rows.filter((row) => row.choice === source).length;
  const executes = count('run') + count('send');
  return (
    <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-ink-2" data-testid="run-plan-totals">
      <span className="text-ink-3">Plan:</span>
      <span>
        <b className="text-ink">{executes}</b> will run
      </span>
      {count('reuse') + count('case') > 0 && (
        <span>
          <b className="text-ink">{count('reuse') + count('case')}</b> reused
        </span>
      )}
      {count('preview') > 0 && (
        <span>
          <b className="text-ink">{count('preview')}</b> preview
        </span>
      )}
      {count('stop') > 0 && (
        <span>
          stops before <b className="text-ink">{count('stop')}</b>
        </span>
      )}
      {/* Only a plan with a step that could send says whether it does: on a
          plan with none, "No live sends" reads as "nothing runs live". */}
      {(totals.sends > 0 || canSendAll(rows)) && (
        <span className={cn('font-semibold', totals.sends > 0 ? 'text-danger-ink' : 'text-ink-2')}>
          {totals.sends > 0 ? `${totals.sends} live send${totals.sends === 1 ? '' : 's'}` : 'No live sends'}
        </span>
      )}
      {totals.savedMs > 0 && (
        <span className="font-semibold text-good-ink">
          saves ~{seconds(totals.savedMs)}
          {totals.savedUsd > 0 && ` · ${dollars(totals.savedUsd)}`}
        </span>
      )}
    </p>
  );
}

function ProgressFooter({
  rows,
  outcomes,
  runStatus,
  onStop,
  stopping,
}: {
  rows: PlanRow[] | undefined;
  outcomes: Readonly<Record<string, RowOutcome>>;
  runStatus: RunProgress['status'] | null;
  onStop?: () => void;
  stopping: boolean;
}) {
  const current = rows?.find((row) => outcomes[row.step.node_id] === 'running');
  const done = rows?.filter(
    (row) => !['pending', 'running'].includes(outcomes[row.step.node_id] ?? 'pending'),
  ).length;
  return (
    <>
      <p className="text-xs text-ink-2" data-testid="run-plan-progress" aria-live="polite">
        {runStatus === 'awaiting_human' ? 'Paused, waiting for approval' : 'Running'}
        {current && (
          <>
            {' · '}
            <b className="text-ink">{current.step.node_id}</b>
          </>
        )}
        {rows && ` · ${done} of ${rows.length} steps`}
      </p>
      {onStop && (
        <div className="mt-2 flex justify-end">
          <Button variant="secondary" onClick={onStop} disabled={stopping} data-testid="run-plan-stop">
            {stopping ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Square className="size-4" aria-hidden />}
            {stopping ? 'Stopping…' : 'Stop run'}
          </Button>
        </div>
      )}
    </>
  );
}

const RESULT_HEADLINE: Partial<Record<RunProgress['status'], string>> = {
  succeeded: 'Finished',
  failed: 'Failed',
  cancelled: 'Stopped by you',
};

function ResultFooter({
  rows,
  outcomes,
  runStatus,
  onBackToPlan,
  onRunAgain,
  running,
  reusedFrom,
  onSaveAsCase,
}: {
  rows: PlanRow[] | undefined;
  outcomes: Readonly<Record<string, RowOutcome>>;
  runStatus: RunProgress['status'] | null;
  onBackToPlan?: () => void;
  onRunAgain?: () => void;
  running: boolean;
  reusedFrom?: string;
  onSaveAsCase?: () => void;
}) {
  const summary = outcomeSummary(
    (rows ?? []).map((row) => outcomes[row.step.node_id] ?? 'not_reached'),
    reusedFrom,
  );
  return (
    <>
      <p className="text-xs text-ink-2" data-testid="run-plan-result">
        <b className={cn(runStatus === 'failed' ? 'text-danger-ink' : 'text-ink')}>
          {(runStatus && RESULT_HEADLINE[runStatus]) ?? 'Ended'}
        </b>
        {summary && ` · ${summary}`}
      </p>
      <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
        {/* A case saved from this run pins every step as the run left it,
            so a reused output becomes the case's pin, with the run that made it. */}
        {onSaveAsCase && (
          <button
            type="button"
            onClick={onSaveAsCase}
            className="mr-auto flex items-center gap-1 px-1 py-[7px] text-sm font-semibold text-ink-2 underline underline-offset-[3px]"
            data-testid="run-plan-save-case"
          >
            <FlaskConical className="size-3.5" aria-hidden />
            Save as test case
          </button>
        )}
        <div className="ml-auto flex items-center gap-2">
          {onBackToPlan && (
            <Button variant="secondary" onClick={onBackToPlan} data-testid="run-plan-replan">
              <ArrowLeft className="size-4" aria-hidden />
              Back to plan
            </Button>
          )}
          {onRunAgain && (
            <Button onClick={onRunAgain} disabled={running} data-testid="run-plan-again">
              {running ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <RotateCw className="size-4" aria-hidden />}
              Run again
            </Button>
          )}
        </div>
      </div>
    </>
  );
}

/* A value in a changed field, short enough for the row's diff. */
function shown(value: unknown): string {
  const text = typeof value === 'string' ? value : JSON.stringify(value) ?? '—';
  return text.length > 40 ? `${text.slice(0, 39)}…` : text;
}

function Chip({ className, children }: { className: string; children: React.ReactNode }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 whitespace-nowrap rounded-full px-[7px] py-px text-xs font-semibold',
        className,
      )}
    >
      {children}
    </span>
  );
}

function Note({ tone = 'warn', children }: { tone?: 'warn' | 'quiet' | 'bad'; children: React.ReactNode }) {
  return (
    <p
      className={cn(
        'mt-[5px] flex items-start gap-1.5 text-xs',
        tone === 'warn' ? 'text-warn-ink' : tone === 'bad' ? 'text-danger-ink' : 'text-ink-3',
      )}
    >
      {children}
    </p>
  );
}

function PlanRowItem({
  row,
  stale,
  manifest,
  failedInRun,
  selected,
  onSelect,
  onHover,
  onChoose,
  phase,
  outcome,
  error,
  onResumeFrom,
}: {
  row: PlanRow;
  stale: ReturnType<typeof staleInput>;
  manifest?: NodeManifest;
  failedInRun: boolean;
  selected: boolean;
  onSelect?: (nodeId: string) => void;
  onHover?: (nodeId: string | null) => void;
  onChoose: (nodeId: string, source: PlanSource) => void;
  phase: PlanPhase;
  outcome?: RowOutcome;
  error: string | null;
  onResumeFrom?: (nodeId: string) => void;
}) {
  const { step, choice, group } = row;
  const changed = step.changed ?? [];
  const planning = phase === 'plan';
  const failed = outcome === 'failed';
  const isStart = group === 'start';
  const isChanged = changed.length > 0;
  /* Stopped by a Stop before further up: nothing to pick. */
  const unreached = planning && step.how === 'stopped' && choice !== 'stop';
  const cost = step.recorded_cost;
  return (
    <li
      data-row={step.node_id}
      data-testid="run-plan-row"
      aria-current={selected || undefined}
      onClick={() => onSelect?.(step.node_id)}
      onMouseEnter={() => onHover?.(step.node_id)}
      onMouseLeave={() => onHover?.(null)}
      className={cn(
        'grid cursor-pointer grid-cols-[22px_minmax(0,1fr)_auto] items-start gap-2 border-l-[3px] border-t border-l-transparent border-t-line py-[9px] pl-[13px] pr-4 first:rounded-t-[calc(var(--radius-lg)-1px)] first:border-t-0 last:rounded-b-[calc(var(--radius-lg)-1px)]',
        isStart ? 'bg-brand-soft' : isChanged ? 'border-l-warn bg-warn-soft' : selected ? 'bg-hover' : 'hover:bg-surface-2',
        /* Selected: the row's own left stripe, never a box of its own. An
           outline in the brand hue read as a second Start card, or as the
           failed step's highlight. */
        selected && 'border-l-brand',
        unreached && 'opacity-50',
      )}
    >
      <span className="mt-px grid size-[22px] place-items-center rounded-sm bg-surface-2 text-ink-2">
        <NodeIcon type={step.node_type} manifest={manifest} size={13} />
      </span>
      <div className="min-w-0">
        <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1 text-sm font-semibold text-ink">
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              onSelect?.(step.node_id);
            }}
            className="min-w-0 truncate text-left"
          >
            {step.node_id}
          </button>
          <span className="text-xs font-normal text-ink-3">{manifest?.display_name ?? step.name}</span>
          {isChanged && <Chip className="border border-warn bg-warn-soft text-warn-ink">changed</Chip>}
          {failedInRun && planning && <Chip className="bg-danger-soft text-danger-ink">failed in run</Chip>}
          {step.side_effecting && <Chip className="bg-surface-2 text-ink-2">sends</Chip>}
        </div>
        {planning && cost && group !== 'after' && (
          <p className="mt-px text-xs text-ink-3">
            last time <b className="font-semibold text-ink-2">{seconds(cost.duration_ms)}</b>
            {cost.tokens_in + cost.tokens_out > 0 &&
              ` · ${(cost.tokens_in + cost.tokens_out).toLocaleString()} tokens`}
            {cost.cost_usd > 0 && ` · ${dollars(cost.cost_usd)}`}
          </p>
        )}
        {planning && isChanged && (
          <div
            className="mt-[5px] inline-flex flex-wrap items-center gap-1.5 rounded-sm border border-line bg-surface px-[7px] py-0.5 font-mono text-xs text-ink-2"
            data-testid="run-plan-changed"
          >
            {changed.map((change) => (
              <span key={change.path}>
                {change.path.replace(/^params\./, '')}: <del className="text-danger-ink">{shown(change.before)}</del> →{' '}
                <ins className="font-semibold text-good-ink no-underline">{shown(change.after)}</ins>
              </span>
            ))}
          </div>
        )}
        {planning && unreached && <Note tone="quiet">Not reached: the run stops before an earlier step.</Note>}
        {planning && !unreached && (
          <>
            {/* Only a reused output can be out of date: a step that runs
                reads its inputs' new output. Before Reuse is picked, the
                same reason is the Reuse option's hint. */}
            {choice === 'reuse' && stale && (
              <Note>
                <span data-testid="run-plan-input-changed">
                  ⚠ Reuses output made from the old output of <b>{stale.from}</b>: {stale.why}, so it may be out of
                  date.
                </span>
              </Note>
            )}
            {/* Only a step before the start is left with no
                source, and it is what blocks the run. Nothing here to choose. */}
            {choice === null && (
              <Note>
                <span data-testid="run-plan-no-output">
                  ⚠ Nothing stands in for this step, so the run can’t start after it. Start at it to run it.
                </span>
              </Note>
            )}
            {choice === 'send' && group !== 'after' && step.target && (
              <Note tone="bad">
                <span>
                  ⚠ <b>Sends again</b> to {step.target}.
                </span>
              </Note>
            )}
            {choice === 'preview' && (
              <Note tone="quiet">
                Builds the request without calling {step.target ?? 'its target'}. Its output is a placeholder.
              </Note>
            )}
            {step.recorded_dry_run && choice === 'reuse' && (
              <Note>Recorded from a dry run: its output is a placeholder.</Note>
            )}
          </>
        )}
        {!planning && failed && (error || (phase === 'result' && onResumeFrom)) && (
          <div className="mt-[5px] flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            {error && <span className="min-w-0 flex-1 text-danger-ink">{error}</span>}
            {phase === 'result' && onResumeFrom && (
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  onResumeFrom(step.node_id);
                }}
                className="font-semibold text-brand-ink underline underline-offset-2"
                data-testid="run-plan-resume-row"
              >
                Resume from here…
              </button>
            )}
          </div>
        )}
      </div>
      <div onClick={(event) => event.stopPropagation()}>
        {!planning ? (
          <OutcomeChip outcome={outcome ?? 'pending'} />
        ) : unreached ? (
          <span className={cn(PICK, 'cursor-default border-dashed bg-surface-2 text-ink-3')}>Not reached</span>
        ) : (
          <SourcePicker
            step={step}
            choice={choice}
            group={group}
            stale={stale}
            onChoose={(source) => onChoose(step.node_id, source)}
          />
        )}
      </div>
    </li>
  );
}

function OutcomeChip({ outcome }: { outcome: RowOutcome }) {
  return (
    <span
      className={cn(
        'inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-semibold',
        OUTCOME_CHIP[outcome],
      )}
      data-testid="run-plan-outcome"
      data-outcome={outcome}
    >
      <RunStatusMark status={OUTCOME_MARK[outcome]} size={12} />
      {OUTCOME_LABEL[outcome]}
    </span>
  );
}

/* The picker's button, after the mock's `.pick`: an outlined select. */
const PICK =
  'inline-flex min-w-[150px] items-center justify-between gap-1.5 rounded-btn border border-line-2 px-[9px] py-1 text-xs font-semibold';

/** What each source does for this step: the menu's second line. */
function hintFor(source: PlanSource, step: PlanStep, stale: ReturnType<typeof staleInput>): string {
  const cost = step.recorded_cost;
  switch (source) {
    case 'reuse':
      if (stale) return `Made from the old output of ${stale.from}: ${stale.why}`;
      return cost && cost.duration_ms > 0
        ? `Recorded output · last time ${seconds(cost.duration_ms)}${cost.cost_usd > 0 ? ` · ${dollars(cost.cost_usd)}` : ''}`
        : 'Recorded output';
    case 'case':
      return 'The test case’s pinned output';
    case 'run':
      return step.changed?.length ? 'Uses your current settings' : 'Executes; sends nothing';
    case 'send':
      return step.target ? `Executes for real: ${step.target}` : 'Executes for real';
    case 'preview':
      return 'Shows the request it would send, without sending. Steps after it get an empty result.';
    case 'stop':
      return 'End the run cleanly before this step';
  }
}

/** One control per row: what this step's output comes from. */
function SourcePicker({
  step,
  choice,
  group,
  stale,
  onChoose,
}: {
  step: PlanStep;
  choice: PlanSource | null;
  group: RowGroup;
  stale: ReturnType<typeof staleInput>;
  onChoose: (source: PlanSource) => void;
}) {
  const options = step.options ?? [];
  const available = options.filter((option) => option.available);
  const missing = options.filter((option) => !option.available && option.reason);
  /* An author's pin stands in as itself, not as a reuse. */
  const reuseLabel =
    step.how === 'pinned'
      ? 'Pinned'
      : step.from_run_id
        ? `Reuse run #${shortRunId(step.from_run_id)}`
        : SOURCE_LABEL.reuse;
  const labelOf = (source: PlanSource) => (source === 'reuse' ? reuseLabel : SOURCE_LABEL[source]);
  const isStart = group === 'start';
  /* Before the start the step keeps the server's default: nothing to
     pick. One with no default has nothing to stand in
     for it, and the plan's gate says so. */
  const before = group === 'before';
  const fixed = before || (available.length < 2 && choice !== null);
  return (
    <Menu>
      <MenuTrigger asChild disabled={fixed}>
        <button
          type="button"
          className={cn(
            PICK,
            !choice
              ? 'border-warn bg-warn-soft text-warn-ink shadow-[0_0_0_3px_var(--warn-soft)]'
              : fixed
                ? 'cursor-default border-dashed bg-surface-2 text-ink-2'
                : 'cursor-pointer bg-surface text-ink hover:bg-surface-2',
          )}
          data-testid="run-plan-source"
          data-source={choice ?? undefined}
          aria-label={`${step.node_id}: ${choice ? labelOf(choice) : before ? 'no saved output' : 'choose a source'}`}
          title={
            !fixed
              ? undefined
              : isStart
                ? 'The start point always runs'
                : before
                  ? choice === null
                    ? 'Nothing stands in for this step, so the run can’t start later than it'
                    : choice === 'run'
                      ? 'The trigger passes the run’s input through'
                      : 'Steps before the start keep what was recorded'
                  : 'The only choice here'
          }
        >
          <span className="inline-flex items-center gap-[7px]">
            {choice && <span className={cn('size-2 shrink-0 rounded-full', SOURCE_DOT[choice])} aria-hidden />}
            {choice ? labelOf(choice) : before ? 'No saved output' : 'Choose…'}
          </span>
          {fixed ? (
            <span className="text-xs font-semibold text-ink-3">{isStart ? 'start' : before ? 'before' : 'fixed'}</span>
          ) : (
            <ChevronDown className="size-3 opacity-60" aria-hidden />
          )}
        </button>
      </MenuTrigger>
      <MenuContent align="end" className="w-[290px] max-w-[290px] p-1">
        {available.map((option) => {
          const checked = option.source === choice;
          return (
            <MenuItem
              key={option.source}
              aria-checked={checked}
              onSelect={() => onChoose(option.source)}
              className={cn(
                'grid grid-cols-[16px_1fr] items-start gap-x-2 gap-y-0.5 rounded-sm px-2 py-[7px]',
                checked && 'bg-surface-2',
              )}
            >
              <span
                className={cn(
                  'mt-1 size-2.5 rounded-full border-2',
                  checked ? 'border-brand bg-brand shadow-[inset_0_0_0_2px_var(--surface)]' : 'border-line-2',
                )}
                aria-hidden
              />
              <span className="flex items-baseline gap-2 text-sm font-semibold">
                {labelOf(option.source)}
                {option.source === step.default && <span className="text-xs font-normal text-ink-3">default</span>}
              </span>
              <span className="col-start-2 text-xs font-normal text-ink-3">{hintFor(option.source, step, stale)}</span>
            </MenuItem>
          );
        })}
        {missing.length > 0 && (
          <>
            <MenuSeparator />
            <p className="px-2 pb-0.5 pl-8 text-xs font-semibold text-ink-3">Not available</p>
            {missing.map((option) => (
              <p key={option.source} className="py-0.5 pl-8 pr-2 text-xs text-ink-3">
                <span className="font-semibold">{labelOf(option.source)}:</span> {option.reason}
              </p>
            ))}
          </>
        )}
      </MenuContent>
    </Menu>
  );
}
