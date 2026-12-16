/**
 * The run panel's rows (design v5).
 *
 * Every run shows its plan first. The server's plan (`PlanStepOut`) says, per
 * step, which sources are possible (`options`) and which one it would pick
 * (`default`). Before the start nothing is the author's to pick:
 * a step there with no default is one the run would have
 * to execute, and the plan's gate blocks the run instead. After it, the
 * author's picks overlay the defaults, and compile back to the one request the
 * engine reads:
 * `rerun` for a step that runs although something could stand in, `live` for
 * a step that sends, `stop_before` for a clean end. Everything else is the
 * planner's own answer, so nothing here re-derives what the server decided.
 */

import type { PlanGate, PlanSource, PlanStep, TestRunOptions } from '../../lib/api/flows';
import type { NodeRunState } from './run';

export type RowGroup = 'before' | 'start' | 'after';

export interface PlanRow {
  step: PlanStep;
  group: RowGroup;
  /** The author's pick, else the server's default; null still needs one. */
  choice: PlanSource | null;
  /** Whether the author picked it (it then wins over a default). */
  picked: boolean;
}

/** The author's picks, by step. */
export type RowChoices = Readonly<Record<string, PlanSource>>;

const STANDS_IN = new Set<PlanStep['how']>(['recorded', 'mocked', 'pinned']);

/** A pick that is no longer possible (the step changed, a run was unpicked)
 *  falls back to the default rather than compiling to something refused. */
function possible(step: PlanStep, source: PlanSource): boolean {
  return step.options?.some((option) => option.source === source && option.available) ?? false;
}

export function planRows(
  plan: readonly PlanStep[],
  startNodeId: string | undefined,
  choices: RowChoices,
): PlanRow[] {
  const shown = plan.filter((step) => step.how !== 'skipped' || choices[step.node_id] === 'stop');
  // A whole-flow run starts at the trigger, which the plan lists first.
  const startIndex = startNodeId ? shown.findIndex((step) => step.node_id === startNodeId) : 0;
  return shown.map((step, index) => {
    const group: RowGroup = index < startIndex ? 'before' : index === startIndex ? 'start' : 'after';
    // Before the start the server's default stands:
    // a pick made while the step was after the start no longer applies.
    const pick = group === 'before' ? undefined : choices[step.node_id];
    const picked = pick !== undefined && possible(step, pick);
    return {
      step,
      group,
      choice: picked ? pick : (step.default ?? null),
      picked,
    };
  });
}

/* ---- run-presets: the header's two bulk edits of the picks ---- */

/** Send all: Send on every row from the start on that can send. A row whose
 *  default already is Send (a start step that can't preview) needs no pick,
 *  so Safe defaults has nothing to undo there. Rows before the start are the
 *  server's and keep whatever they had. */
export function sendAll(rows: readonly PlanRow[], picks: RowChoices): RowChoices {
  const next: Record<string, PlanSource> = { ...picks };
  for (const { step, group } of rows) {
    if (group === 'before' || !possible(step, 'send')) continue;
    if (step.default === 'send') delete next[step.node_id];
    else next[step.node_id] = 'send';
  }
  return next;
}

/** Safe defaults: no picks from the start on, so every row there takes the
 *  server's default again. Not a mode: it only edits the rows. */
export function safeDefaults(rows: readonly PlanRow[], picks: RowChoices): RowChoices {
  const next: Record<string, PlanSource> = { ...picks };
  for (const { step, group } of rows) if (group !== 'before') delete next[step.node_id];
  return next;
}

/** Whether Send all has a row to act on. */
export function canSendAll(rows: readonly PlanRow[]): boolean {
  return rows.some(({ step, group }) => group !== 'before' && possible(step, 'send'));
}

/** Which preset the rows from the start on match, for the header's Steps
 *  select: no picks is Safe defaults, every row that can send sending is Send
 *  all, anything else is the author's own picks. */
export type PlanPreset = 'defaults' | 'send-all' | 'custom';

export function planPreset(rows: readonly PlanRow[]): PlanPreset {
  if (!hasPicks(rows)) return 'defaults';
  const after = rows.filter(({ step, group }) => group !== 'before' && possible(step, 'send'));
  return after.length > 0 && after.every((row) => row.choice === 'send') ? 'send-all' : 'custom';
}

/** Whether Safe defaults has a pick to clear. */
export function hasPicks(rows: readonly PlanRow[]): boolean {
  return rows.some((row) => row.group !== 'before' && row.picked);
}

/** The rows as the request the run panel sends (and re-plans with). */
export function compileRows(
  rows: readonly PlanRow[],
): Required<Pick<TestRunOptions, 'rerun' | 'stopBefore' | 'live' | 'dryRun'>> {
  const rerun: string[] = [];
  const stopBefore: string[] = [];
  const live: string[] = [];
  for (const { step, choice } of rows) {
    if (choice === 'stop') stopBefore.push(step.node_id);
    if (choice === 'send') live.push(step.node_id);
    if ((choice === 'run' || choice === 'send' || choice === 'preview') && STANDS_IN.has(step.how)) {
      rerun.push(step.node_id);
    }
  }
  // Sending is a row's choice, never a mode: every other sending step builds
  // its request and sends nothing.
  return { rerun, stopBefore, live, dryRun: true };
}

export interface PlanTotals {
  /** Steps that really send. */
  sends: number;
  /** What reuse saves, from the run being reused. */
  savedMs: number;
  savedUsd: number;
}

export function planTotals(rows: readonly PlanRow[]): PlanTotals {
  let sends = 0;
  let savedMs = 0;
  let savedUsd = 0;
  for (const { step, choice } of rows) {
    if (choice === 'send') sends += 1;
    if (choice === 'reuse' && step.recorded_cost) {
      savedMs += step.recorded_cost.duration_ms;
      savedUsd += step.recorded_cost.cost_usd;
    }
  }
  return { sends, savedMs, savedUsd };
}

/** Why the run can't start here, in the words the panel
 *  shows. `dataFrom` is what Data from names ("Run #x", "Test case “Ada”"). */
export function gateMessage(gate: Pick<PlanGate, 'reason' | 'step'>, dataFrom: string): string {
  const source = dataFrom.replace(/^Test case/, 'test case');
  switch (gate.reason) {
    case 'no_saved_output':
      return `${gate.step} has no saved output in ${source}.`;
    case 'sent_nothing':
      return `In ${source}, ${gate.step} sent nothing to this step.`;
    case 'no_data':
      return 'Pick a run or test case in Data from to continue from a step.';
  }
}

/** Start at's short note on a step it grays out. */
export function gateHint(gate: Pick<PlanGate, 'reason' | 'step'>): string {
  return gate.reason === 'sent_nothing' ? `${gate.step} sent nothing` : `needs ${gate.step}`;
}

/** The folded "Before the start" line, by where each
 *  step's output comes from ("3 reused from run #x · 1 pinned"). */
export function beforeSummary(rows: readonly PlanRow[], reusedFrom?: string): string {
  const count = (test: (row: PlanRow) => boolean) => rows.filter(test).length;
  const reused = count((row) => row.step.how === 'recorded');
  const cased = count((row) => row.step.how === 'mocked');
  const pinned = count((row) => row.step.how === 'pinned');
  const input = count((row) => row.step.how === 'run' && row.choice === 'run');
  const missing = count((row) => row.choice === null);
  return [
    reused && `${reused} reused${reusedFrom ? ` from ${reusedFrom}` : ''}`,
    cased && `${cased} from the test case`,
    pinned && `${pinned} pinned`,
    input && 'the trigger’s input',
    missing && `${missing} with no saved output`,
  ]
    .filter(Boolean)
    .join(' · ');
}

export type PlanEntry = 'run' | 'continue' | 'resume';

/** The panel's one run button names where it starts and what it sends
 *  ("Run draft", "Run from Voice", "Resume from Render · 1 send"). */
export function runButtonLabel(entry: PlanEntry, startName: string | undefined, sends: number): string {
  const what =
    entry === 'resume'
      ? `Resume from ${startName ?? 'here'}`
      : entry === 'continue' && startName
        ? `Run from ${startName}`
        : 'Run draft';
  return sends > 0 ? `${what} · ${sends} send` : what;
}

export const SOURCE_LABEL: Record<PlanSource, string> = {
  reuse: 'Reuse',
  case: 'Test case data',
  run: 'Run',
  send: 'Send',
  preview: 'Preview only',
  stop: 'Stop before',
};

/* ---- the same rows, once the run is going and once it has ended ---- */

export type PlanPhase = 'plan' | 'progress' | 'result';

/** What happened to a row's step in the run the panel started (the design's
 *  chips: Reused, Running…, Ran, Sent, Previewed, Stopped here). */
export type RowOutcome =
  | 'pending'
  | 'running'
  | 'reused'
  | 'ran'
  | 'sent'
  | 'previewed'
  | 'failed'
  | 'stopped'
  | 'not_reached';

/** A row's outcome from the stream's view of its step. A reused step never
 *  runs, so it reads Reused from the start; a step the stream never reached is
 *  Pending while the run goes and Not reached once it has ended. */
export function rowOutcome(
  choice: PlanSource | null,
  state: Pick<NodeRunState, 'status'> | undefined,
  ended: boolean,
): RowOutcome {
  switch (state?.status) {
    case 'running':
      return 'running';
    case 'failed':
      return 'failed';
    case 'succeeded':
      if (choice === 'reuse' || choice === 'case') return 'reused';
      if (choice === 'send') return 'sent';
      if (choice === 'preview') return 'previewed';
      return 'ran';
    default:
      if (choice === 'reuse' || choice === 'case') return 'reused';
      if (choice === 'stop') return ended ? 'stopped' : 'pending';
      return ended ? 'not_reached' : 'pending';
  }
}

export const OUTCOME_LABEL: Record<RowOutcome, string> = {
  pending: 'Pending',
  running: 'Running…',
  reused: 'Reused',
  ran: 'Ran',
  sent: 'Sent',
  previewed: 'Previewed',
  failed: 'Failed',
  stopped: 'Stopped here',
  not_reached: 'Not reached',
};

/** The result line: "3 ran · 1 sent · 2 reused from run #e8f61d · stopped
 *  before 1". `reusedFrom` names the run the reused outputs came from. */
export function outcomeSummary(outcomes: readonly RowOutcome[], reusedFrom?: string): string {
  const count = (outcome: RowOutcome) => outcomes.filter((each) => each === outcome).length;
  return [
    count('ran') && `${count('ran')} ran`,
    count('sent') && `${count('sent')} sent`,
    count('previewed') && `${count('previewed')} previewed`,
    count('reused') && `${count('reused')} reused${reusedFrom ? ` from ${reusedFrom}` : ''}`,
    count('failed') && `${count('failed')} failed`,
    count('stopped') && `stopped before ${count('stopped')}`,
  ]
    .filter(Boolean)
    .join(' · ');
}
