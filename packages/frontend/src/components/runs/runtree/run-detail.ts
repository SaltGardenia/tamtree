/**
 * The words a run surface says about one row, and the transcript behind them.
 *
 * Lives here rather than in `editor/rundrawer/` because it is no longer the
 * drawer's alone: `/runs/:id` renders the same model at page density.
 *
 * The rule is that the detail pane opens with **one plain sentence** and then
 * shows the data — `format produced 2 items in 7 ms`, not a status chip beside a
 * duration chip beside a count chip that the reader assembles into that sentence
 * themselves. Which means the sentence is a piece of logic with cases (a skipped
 * step produced nothing and took no time; a running one has a count that is
 * still moving; the run root is not a step at all), and cases are what get
 * quietly wrong. So they live here, pure, with a test each, and the components
 * are left with only layout to get wrong.
 *
 * The vocabulary is fixed and small: **Output, Input, Logs**, and since
 * **Values**. Never *Rows*, and never *Table* as a name for the data — a table
 * is a way of drawing items, and naming the data after one of its renderings is
 * how a product ends up with "the table" and "the JSON" as though they were two
 * different answers.
 *
 * *Values* is fixed on the same terms as the other three, and it names the
 * run's `$vars` — not *State*, which is what an engine calls it, and not
 * *Variables*, which is what the flow's settings call the **declarations**. The
 * declaration is a name and a type; the value is what one run put in it, and
 * the tab shows the second.
 */

import { formatDuration } from '../../../lib/ui/format';
import { RUN_STATUS_WORD } from '../RunStatusBadge';
import { formatStepDuration } from '../../../editor/run/last-run';
import type { RunStatus } from '../../../editor/types';
import { nodeName, type RunNode, type Siblings } from './run-tree';

/** Which of the detail pane's views is showing. `output` is always the
 *  default: the first question about a step that ran is what came out of it.
 *  `values` is the only one that is not about this step's own data — it is the
 *  run's, seen from here.
 *
 *  `trace` is last and is the only **conditional** one: it exists on agent and
 *  crew rows and nowhere else, because nothing else has internals to show
 *  (`hasAgentTrace`). It is a view rather than an expanded-mode region because
 *  what the agent did is a *step* fact, like every other tab here —. */
export type DetailView = 'output' | 'input' | 'logs' | 'values' | 'trace' | 'raw' | 'metadata';

/** A run's own status. `cancelled` and `awaiting_human` are run-level outcomes
 *  with no per-step equivalent — no step is "cancelled", the run stopped and
 *  its steps were left where they were; and a parked run's gate step is
 *  recorded as `running` even while it waits — so they widen the union here
 *  rather than being forced into `RunStatus` and mis-describing every row. */
export type RunOverallStatus = RunStatus | 'cancelled' | 'awaiting_human';

export const DETAIL_VIEW_LABEL: Record<DetailView, string> = {
  output: 'Output',
  input: 'Input',
  logs: 'Logs',
  values: 'Values',
  /* **Agent**, not *What the agent did* — which is the page's section heading
     and was the first label tried here. The browser settled it: five words in a
     row of one-word tabs clipped against the dock's right edge the moment the
     step panel took its inset, so the tab that says what happened was the one
     you could not read. And the width was the smaller half of the problem. Tabs
     here name their *subject* — Output, Input, Logs, Values — and a tab phrased
     as a sentence reads as a different kind of control from the four beside it.
     The panel says the rest. */
  trace: 'Agent',
  /* Run-view consistency: the two tabs every step has in a crew's inspector,
     named the same here. Raw replaced the Readable / JSON switch. */
  raw: 'Raw',
  metadata: 'Metadata',
};

/** How the Output and Input views draw the items they are showing: as records
 *  of their fields, or as the JSON behind them. Two views of one answer — "what
 *  is in it" and "what exactly is in it" — and never a third name for the data
 *  itself, which stays *items* in both. */
export type ItemShape = 'items' | 'json';

export const ITEM_SHAPE_LABEL: Record<ItemShape, string> = {
  /* **Readable**, not *Items*. The tab's job is to say what it does to
     the data, and both tabs are showing items — so a pair labelled `Items |
     JSON` implied the second one was something else, which is the confusion
     this vocabulary was chosen to avoid. The state stays `items`: the tab is a
     rendering, the data is items either way. */
  items: 'Readable',
  json: 'JSON',
};

/**
 * The status as a **word**, for the places that must not rely on colour alone
 * (WCAG 1.4.1 — and, colour aside, "amber" is not a status anyone can name).
 *
 * The words come from `RUN_STATUS_WORD`, so this surface cannot drift from the
 * badge sitting a few pixels above it. Two statuses are not in that map
 * and are not run states at all:
 *
 * - `stale` — a row whose last known state the run has since moved past. No
 *   run is ever `stale`, so it has no badge word to borrow.
 * - `idle` — the one that needs context, which a status-to-word map cannot
 *   carry: a step with no row yet is *queued* while the run is in flight, and
 *   *didn't run* once the run is over. The same absence, but the first is a
 *   promise and the second is a fact, and the single "Not started" would
 *   flatten them into the vaguer of the two.
 */
export function statusWord(status: RunOverallStatus, runFinished: boolean): string {
  if (status === 'stale') return 'Stale';
  if (status === 'idle') return runFinished ? 'Didn’t run' : 'Queued';
  return RUN_STATUS_WORD[status] ?? status;
}

/**
 * A **run's** duration, as opposed to a step's.
 *
 * `formatDuration` is the run scale every other surface prints — `0.9 s`,
 * `2 m 04 s` — and it is right until the run is faster than a tenth of a
 * second, where one decimal place has no digits left and a 22 ms run reads
 * `0.0 s`. Which is what the browser showed: a run that took no time at all,
 * according to the drawer. Below that threshold the step scale is the honest
 * one, and it is the only place the two overlap.
 */
export function runDurationLabel(ms: number): string {
  return ms < 100 ? formatStepDuration(ms) : formatDuration(ms);
}

/**
 * Why a row that never ran never ran, as the clause that follows the dash.
 *
 * Extracted from the pane's sentence so the tree row can say it too: a
 * never-ran row has no description, and `node.description || status` left it
 * printing its own status twice — once as a subtitle and once in the status
 * column. The reason is the one thing about such a row worth a second line.
 *
 * Lower-case leading, because its home is mid-sentence. Callers that start a
 * line with it capitalise (`RunTree`).
 */
export function skippedReason(node: RunNode): string {
  const because = node.skippedBecause ?? [];
  if (because.length === 0) return 'no branch reached it';
  const upstream =
    because.length === 1
      ? because[0]
      : `${because.slice(0, -1).join(', ')} and ${because[because.length - 1]}`;
  return `${upstream} sent nothing this way`;
}

/** `2 items` / `1 item`, pluralised where it matters and nowhere else. */
export function itemCount(count: number): string {
  return `${count.toLocaleString()} item${count === 1 ? '' : 's'}`;
}

/**
 * The tree row's count pill — **only on success**.
 *
 * A running row's count is half a number that is about to change, and a failed
 * row's is a number nobody asked for; both rows have something more useful to
 * say in that space (their state). An unmeasured count (a run recorded before)
 * prints nothing rather than `0 items`, which would be a claim.
 */
export function rowItemLabel(node: RunNode): string | null {
  // The run root counts steps, not items: "5 items out" is already in the
  // header a line above it, and how big the run is happens to be the one fact
  // the tree can give that nothing else does.
  if (node.kind === 'run') {
    const steps = countSteps(node);
    return steps === 0 ? null : `${steps} step${steps === 1 ? '' : 's'}`;
  }
  if (node.status !== 'succeeded' || node.itemsOut === undefined) return null;
  return itemCount(node.itemsOut);
}

/**
 * Every row under the root that is a **step of the workflow** — groups and
 * passes are scaffolding, and counting them would inflate "6 steps" into "11".
 *
 * `never-ran` counts. It is a step the run went around, and it is still one of
 * the steps the workflow has: excluding it made the tree's root say *4 steps*
 * over a list of five rows, under a section heading and a hero progress track
 * that both said five. That exclusion was never a decision — the kind was added
 * after this was written, and a row with no `run_steps` behind it simply fell
 * out of a test for the two kinds that have one.
 */
function countSteps(node: RunNode): number {
  const children = node.children ?? [];
  const counts = node.kind === 'step' || node.kind === 'subrun' || node.kind === 'never-ran';
  return (counts ? 1 : 0) + children.reduce((total, child) => total + countSteps(child), 0);
}

/** `2 → 5`, with `—` for either half that was never measured. The arrow is the
 *  point: reading it down a run finds where items stopped flowing without
 *  opening a single step. */
export function itemFlow(node: RunNode): string {
  const side = (value: number | undefined) => (value === undefined ? '—' : value.toLocaleString());
  if (node.itemsIn === undefined && node.itemsOut === undefined) return '—';
  return `${side(node.itemsIn)} → ${side(node.itemsOut)}`;
}

/** What the row prints where its duration goes. A row with no duration says
 *  what it is doing instead, because a bare `—` in that column reads as a
 *  measurement that failed rather than a step that has not run. */
/**
 * Is this the row a parked run is waiting on?
 *
 * **Both identities**, and that is the whole of it: `stepId` is set only on a
 * surface with a canvas holding the node, and `path` is what a row is called
 * everywhere else. Comparing one of them worked in the drawer and silently did
 * nothing on `/runs/:id`, where no row has a `stepId` at all — found in a
 * browser, on a run parked at a gate whose footer said it was "still working".
 * Three readers asked this question and two of them agreed; now there is one.
 */
export function isWaitingRow(node: RunNode, waitingStepId?: string | null): boolean {
  if (!waitingStepId) return false;
  return node.stepId === waitingStepId || node.path === waitingStepId;
}

export function durationLabel(node: RunNode, runFinished: boolean, waitingStepId?: string | null): string {
  if (node.durationMs !== undefined) return formatStepDuration(node.durationMs);
  /* The gate. `park_for_approval` writes a `running` step row and leaves it
     open for as long as the wait lasts — right as persistence, and a lie as a
     word: nothing is executing. The run's own record knows which node it is
     parked on, so the row that is waiting says so and every other running row
     is genuinely running. */
  if (isWaitingRow(node, waitingStepId)) {
    return 'waiting for you';
  }
  if (node.status === 'running') return 'running…';
  if (node.status === 'skipped') return 'skipped';
  return runFinished ? '—' : 'queued';
}

export interface DetailContext {
  /** The run itself has reached a terminal state. */
  runFinished: boolean;
  /**
   * The step a parked run is waiting on, when it is parked on one. The
   * engine leaves that step's row `running` while it waits, so this is the
   * only thing that can tell the row apart from a step genuinely executing.
   */
  waitingStepId?: string | null;
  /** How the run ended, for the root row's sentence. */
  runStatus: RunOverallStatus;
  /** The run's wall-clock duration, when it has one. */
  runDurationMs?: number;
}

/**
 * The sentence above the body — the whole point of the pane.
 *
 * The run root gets a sentence about the run; every other row gets one about
 * itself, in the past tense once it is over and the present while it is not.
 */
export function detailSentence(node: RunNode, context: DetailContext): string {
  const took = node.durationMs !== undefined ? ` in ${formatStepDuration(node.durationMs)}` : '';

  if (node.kind === 'run') {
    if (!context.runFinished) {
      if (context.runStatus === 'awaiting_human') return 'This run is waiting for you';
      return context.runStatus === 'running' ? 'This run is still going' : 'This run has not started';
    }
    const millis = context.runDurationMs ?? node.durationMs;
    const total = millis !== undefined ? ` in ${runDurationLabel(millis)}` : '';
    if (context.runStatus === 'cancelled') return `This run was stopped${total}`;
    if (context.runStatus === 'idle') return 'This run has not started';
    /* A verb, not the badge's word with a lower-case first letter. That
       shortcut read as "This run finished succeeded" while the word was
       `Succeeded`, and the rename would have made it "finished done" —
       which is how a vocabulary change turns a merely awkward sentence into a
       broken one. The pane's whole argument is that the sentence is the
       design, so each outcome gets a sentence. */
    if (context.runStatus === 'failed') return `This run failed${total}`;
    if (context.runStatus === 'succeeded') return `This run finished${total}`;
    return `This run ended ${statusWord(context.runStatus, true).toLowerCase()}${total}`;
  }

  /* The sentence is the one place the pane speaks, so it speaks the
     workflow's own words — "Fetch orders produced 128 items", not
     "fetch_orders produced 128 items". `nodeName` falls back to the id where
     nobody could say, which is every row in the drawer. */
  const name = nodeName(node);
  /* The fourth case. `run-detail` used to assume a row had output, input or
     logs — one that never ran has none of the three, and the sentence is the
     whole answer. The reason comes from the same graph walk the canvas paints
     from, so the tree and the tiles cannot disagree about why. */
  if (node.kind === 'never-ran') return `${name} never ran — ${skippedReason(node)}`;

  /* The engine records a gate's step as `running` for as long as it waits,
     which is right as persistence and wrong as a sentence — nothing is
     executing. The tree row beside this pane has said "waiting for you" since
     Bucket 1; the pane said "is running" until a browser put the two side by
     side. */
  if (isWaitingRow(node, context.waitingStepId)) return `${name} is waiting for you`;

  switch (node.status) {
    case 'succeeded':
      return node.itemsOut === undefined
        ? `${name} finished${took}`
        : `${name} produced ${itemCount(node.itemsOut)}${took}`;
    case 'failed':
      return node.durationMs === undefined
        ? `${name} failed`
        : `${name} failed after ${formatStepDuration(node.durationMs)}`;
    case 'running':
      return node.itemsOut === undefined
        ? `${name} is running`
        : `${name} is running — ${itemCount(node.itemsOut)} so far`;
    case 'skipped':
      // The reason belongs in the sentence, not in a body: "skipped" on its own
      // is the exact moment a person asks "skipped by what?", and the answer is
      // always the same one.
      return `${name} was skipped — nothing came down this branch`;
    case 'stale':
      return `${name} ran before this step was edited`;
    default:
      return context.runFinished ? `${name} never ran` : `${name} hasn’t run yet`;
  }
}

/**
 * **what this row's outcome did to the rest of the run**, in one line
 * under the footer's buttons.
 *
 * The design frees this space by removing the actions that started new work
 * ("Run it again", "Run again from here"): a page that is a record of one
 * execution has no business launching another, and what belongs in the room
 * that frees is the thing a reader is actually holding in their head — *and
 * then what happened?* The sentence at the top of the pane says what this step
 * did. This says what followed from it.
 *
 * Every case is a fact the model already holds, and the ones it does not hold
 * are not guessed: without a walk (`nav`) there is no "after it", so a row says
 * only what is true of itself. Consequences are also **sibling-scoped**, for the
 * same reason the walk is — the steps after Pass 2 are Pass 3 and nothing else,
 * and telling a reader that four steps never ran because a loop pass failed
 * would be an accusation the tree cannot support.
 */
export function consequenceCaption(
  node: RunNode,
  context: DetailContext,
  nav: Siblings | null,
): string {
  if (node.kind === 'run') {
    if (context.runStatus === 'awaiting_human') {
      return 'This run is paused at the question above. It carries on once you answer.';
    }
    if (!context.runFinished) {
      return 'Stopping it leaves the steps that already finished exactly as they are.';
    }
    if (context.runStatus === 'cancelled') {
      return 'It was stopped part way. What finished before that is kept, and nothing after it ran.';
    }
    // Both outcomes, deliberately: the reader of a failed run is the one most
    // likely to be looking for the button that re-runs it, and the honest
    // answer is that this page does not have one because this run is over.
    return 'A finished run is a permanent record — it never changes.';
  }

  const after = nav && nav.index >= 0 ? nav.list.length - nav.index - 1 : 0;
  const next = nav && nav.index >= 0 ? nav.list[nav.index + 1] : undefined;
  /* The loop or sub-flow this row ran inside, if it ran inside one. `run` is
     the top level and is not a place. */
  const inside = nav?.parent && nav.parent.kind !== 'run' ? nav.parent : null;
  const steps = (count: number) => `${count} step${count === 1 ? '' : 's'}`;

  if (node.kind === 'never-ran') {
    return 'It never ran, so it has no input or output of its own.';
  }
  if (isWaitingRow(node, context.waitingStepId)) {
    const held = node.itemsIn === undefined ? '' : ` releases ${itemCount(node.itemsIn)} and`;
    return after > 0
      ? `Answering${held} lets the ${steps(after)} after it run.`
      : `Answering${held} lets this run finish.`;
  }

  switch (node.status) {
    case 'running':
      return 'Still working — its output is not final yet.';
    case 'failed':
      return after > 0
        ? `Because this step failed, the ${steps(after)} after it never ran.`
        : inside
          ? `It failed on the last step inside \u201c${nodeName(inside)}\u201d.`
          : 'This was the last step, so nothing after it was affected.';
    case 'idle':
      return context.runFinished
        ? 'It never ran, so it has no input or output of its own.'
        : 'Waiting its turn — the steps before it have not finished.';
    case 'skipped':
      return 'Nothing came down this branch, so it had nothing to do and passed nothing on.';
    case 'stale':
      return 'The run ended before this step reported back, so what it did is not recorded.';
    default:
      /* A pass hands nothing to the pass after it — the loop does, with the
         next batch of items. Saying "its output went on to Pass 2" would
         describe a wiring that does not exist. */
      if (node.kind === 'iteration' && next) {
        return `The loop carried on to ${nodeName(next)}.`;
      }
      if (next) return `Its output went on to \u201c${nodeName(next)}\u201d.`;
      if (inside) {
        return inside.kind === 'loop'
          ? `This was the last pass inside \u201c${nodeName(inside)}\u201d.`
          : `This was the last step inside \u201c${nodeName(inside)}\u201d.`;
      }
      return 'This was the last step in the run.';
  }
}

export interface InputSource {
  /** The upstream step's canvas id — also its path, since only a top-level row
   *  can have upstreams we can name. */
  stepId: string;
  /** The port the items left by, when it is not the default one. `parity ·
   *  true` is the difference between "where did these come from" and "which
   *  branch am I on". */
  port?: string;
}

/**
 * Where a step's items came from, read off the flow's own connections.
 *
 * Only for a row that is a step of **this** flow: a step inside a sub-flow has
 * upstreams in a definition this editor does not have open, and guessing from
 * the parent's graph would name the wrong step confidently. Those rows say what
 * they received and stop there, which is the honest half.
 */
export function inputSources(
  node: RunNode,
  connections: readonly { from_node: string; from_port: string; to_node: string }[],
): InputSource[] {
  if (!node.stepId) return [];
  return connections
    .filter((connection) => connection.to_node === node.stepId)
    .map((connection) => ({
      stepId: connection.from_node,
      port: connection.from_port === 'main' ? undefined : connection.from_port,
    }));
}

/**
 * `Parity · true`, or `Even + Odd` where a step joins two branches.
 *
 * `nameOf` is reaching the one place that names a step the reader did not
 * click: a source comes out of the run's wiring as a node id, and printing
 * `refund` under a header reading *Gate* is the split that rule exists to
 * close. It is optional and the drawer passes nothing — there the ids are the
 * canvas's own labels, which is what the canvas beside it is showing.
 */
export function inputSourceLabel(
  sources: readonly InputSource[],
  nameOf?: (stepId: string) => string | undefined,
): string {
  return sources
    .map((source) => {
      const name = nameOf?.(source.stepId) ?? source.stepId;
      return source.port ? `${name} · ${source.port}` : name;
    })
    .join(' + ');
}

/**
 * The marker for a value the engine judged too large to persist.
 *
 * Mirrors `TRUNCATION_MARKER` in `engine/models.py`, and is a **string
 * sentinel** rather than a flag on the wire because the alternative was a
 * second shape for every value. The cost is stated rather than hidden: a
 * variable whose real value is literally this string renders as truncated. It
 * is one character long in the ellipsis and reads as prose in the middle of a
 * JSON snapshot, which is about as unlikely as a sentinel gets — and the
 * failure mode is a slightly wrong label on a value the reader can still see
 * the name of, not lost data.
 */
export const VARIABLE_TRUNCATED = '\u2026truncated';

/**
 * (F): the marker the engine prepends when it kept only the tail of a
 * step's output (`LOGS_TRUNCATED_MARKER`, engine `models.py`). It is a whole
 * line rather than a value sentinel, so — unlike `VARIABLE_TRUNCATED` — code
 * that happened to print this exact string cannot be mistaken for it: the
 * marker is only ever the *first* line, and the engine only puts it there when
 * it dropped something.
 */
export const LOGS_TRUNCATED = '\u2026earlier output truncated';

/**
 * What the **Logs** view is looking at, as one of four facts rather than an
 * array it has to re-interrogate at each branch.
 *
 * `absent` is the one worth being careful with: a Set node, a step still
 * running, and a run recorded before all reach it, and none of them means
 * "this step printed nothing". `empty` is that, and it is a different sentence.
 */
export interface StepOutputLog {
  state: 'absent' | 'empty' | 'lines';
  /** The captured lines, with the truncation marker removed. */
  lines: string[];
  /** Whether the engine dropped output before what is here. */
  truncated: boolean;
}

export function stepOutputLog(node: RunNode): StepOutputLog {
  const logs = node.logs;
  if (logs === undefined) return { state: 'absent', lines: [], truncated: false };
  const truncated = logs[0] === LOGS_TRUNCATED;
  const lines = truncated ? logs.slice(1) : logs;
  /* `lines`, not `empty`, when truncation left nothing behind: the step
     printed — enough to be trimmed — and saying "printed nothing" there would
     be the one reading the marker exists to prevent. */
  if (lines.length === 0 && !truncated) return { state: 'empty', lines: [], truncated: false };
  return { state: 'lines', lines, truncated };
}

/** How bad a finding is. */
export type FindingLevel = 'error' | 'warning' | 'info';

const FINDING_RANK: Record<FindingLevel, number> = { error: 0, warning: 1, info: 2 };

/**
 * One log line a function wrote as a structured finding, such as
 * `{"check":"faces-safe","level":"error","frame":940,"message":"…"}`.
 *
 * `chips` are the line's other keys, in the order it wrote them, each value as
 * text. They are the function's own locators (`check: faces-safe`,
 * `frame: 940`). The pane cannot know which ones matter, so it keeps them all.
 */
export interface LogFinding {
  level: FindingLevel;
  message: string;
  chips: { key: string; value: string }[];
}

/**
 * A captured line as a finding, or `null` when it is not one.
 *
 * The test is strict on purpose: a JSON object whose `level` is one of the
 * three words and whose `message` is a string. Anything looser would turn
 * ordinary JSON a step printed (an API response, a debug dump) into a red row
 * it never meant. A line that fails the test stays a plain line.
 */
export function logFinding(line: string): LogFinding | null {
  const text = line.trim();
  if (!text.startsWith('{')) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return null;
  const { level, message, ...rest } = parsed as Record<string, unknown>;
  if (level !== 'error' && level !== 'warning' && level !== 'info') return null;
  if (typeof message !== 'string') return null;
  const chips = Object.entries(rest).map(([key, value]) => ({
    key,
    value: typeof value === 'string' ? value : JSON.stringify(value) ?? String(value),
  }));
  return { level, message, chips };
}

/**
 * The captured lines, split into findings and plain lines.
 *
 * Findings sort errors first, then warnings, then info, and keep the
 * function's own order within a level. Someone reading a failed step is
 * looking for the error, and in the run that prompted this it was the second
 * of four lines. Plain lines keep their order and stay together: they are
 * prose, and reordering them would break it.
 */
export function logFindings(lines: readonly string[]): { findings: LogFinding[]; plain: string[] } {
  const findings: LogFinding[] = [];
  const plain: string[] = [];
  for (const line of lines) {
    const finding = logFinding(line);
    if (finding) findings.push(finding);
    else plain.push(line);
  }
  /* `sort` is stable, so equal levels keep the order they were written in. */
  findings.sort((a, b) => FINDING_RANK[a.level] - FINDING_RANK[b.level]);
  return { findings, plain };
}

/**
 * A step's findings, from wherever it has them.
 *
 * SDK 2.8.0 stores them on the step, and those win: they are the
 * function's own statement, already sorted errors first. A step without them
 * (a run from before, or a function that still writes JSON log lines) falls
 * back to parsing its logs, so the reading keeps working.
 *
 * `check` and `path` lead the chips because they are the function's handle on
 * the rule and on the input. `at`'s keys follow, in the order it wrote them.
 */
export function stepFindings(node: RunNode): LogFinding[] {
  if (node.findings === undefined) return logFindings(stepOutputLog(node).lines).findings;
  return node.findings.map((finding) => {
    const chips: LogFinding['chips'] = [];
    if (finding.check) chips.push({ key: 'check', value: finding.check });
    if (finding.path) chips.push({ key: 'path', value: finding.path });
    for (const [key, value] of Object.entries(finding.at ?? {})) {
      chips.push({
        key,
        value: typeof value === 'string' ? value : JSON.stringify(value) ?? String(value),
      });
    }
    return { level: finding.level, message: finding.message, chips };
  });
}

/** One step of a finding's path into an item's JSON: a key or an index. */
export type PathSegment = string | number;

/**
 * A finding's `path` as an item index and the keys under its `json`.
 *
 * The syntax is the data picker's: `items[0].json.skit.beats[10]`, with
 * `["key with spaces"]` for a key a dot can't spell. Anything else — a path
 * into `binary`, a path that doesn't start at an item — is `null`, and the
 * chip stays plain text. A wrong link is worse than no link.
 */
export function parseItemPath(path: string): { item: number; segments: PathSegment[] } | null {
  const head = /^items\[(\d+)\]\.json/.exec(path);
  if (!head) return null;
  const segments: PathSegment[] = [];
  const token = /\.([^.[\]"']+)|\[(\d+)\]|\["((?:[^"\\]|\\.)*)"\]|\['([^']*)'\]/y;
  token.lastIndex = head[0].length;
  while (token.lastIndex < path.length) {
    const match = token.exec(path);
    if (!match) return null;
    if (match[1] !== undefined) segments.push(match[1]);
    else if (match[2] !== undefined) segments.push(Number(match[2]));
    else if (match[3] !== undefined) segments.push(match[3].replace(/\\(.)/g, '$1'));
    else segments.push(match[4]);
  }
  return { item: Number(head[1]), segments };
}

/**
 * The value a parsed path points at in a list of items, or `found: false`
 * when the items don't have it (they were trimmed, or the function's path is
 * wrong). The caller says which, rather than showing `undefined`.
 */
export function valueAtPath(
  items: readonly { json?: unknown }[],
  path: { item: number; segments: PathSegment[] },
): { found: true; value: unknown } | { found: false } {
  let value: unknown = items[path.item]?.json;
  if (value === undefined) return { found: false };
  for (const segment of path.segments) {
    if (value === null || typeof value !== 'object') return { found: false };
    if (typeof segment === 'number' ? !Array.isArray(value) : Array.isArray(value)) {
      return { found: false };
    }
    if (!Object.prototype.hasOwnProperty.call(value, segment)) return { found: false };
    value = (value as Record<string | number, unknown>)[segment];
  }
  return { found: true, value };
}

/**
 * Whether the step's own failure said a retry won't help: a Cloud Function
 * whose reply set `retryable: false` (SDK 2.8.0). The engine has already
 * stopped retrying it. This is for the sentence that tells the reader why.
 */
export function retryWontHelp(node: RunNode): boolean {
  return node.status === 'failed' && node.error?.retryable === 'false';
}

/**
 * One row of the **Values** view: a variable, what it held, and whether this
 * step is the one that changed it.
 */
export interface VariableRow {
  name: string;
  /**
   * Which of the three things this value is. `unset` is a variable the flow
   * declares and nothing has put a value in yet; `truncated` is one that had a
   * value too big to keep. They render differently on purpose — stores
   * both, and reading "—" for a variable holding a 4 MB document would be
   * the more misleading of the two mistakes.
   */
  state: 'value' | 'unset' | 'truncated';
  /** The value as text, for `state === 'value'`. Never HTML: run data is
   *  hostile input, the rule `insertpicker/InsertPicker.tsx` states. */
  text: string;
  /**
   * This step wrote it — it differs from what the step before had.
   *
   * **The whole point of the view.** A snapshot on its own answers "what was
   * `retries` here"; the marker turns the tree into a trace of *who wrote
   * what*, which is how a `while` loop's last pass answers "why did it stop".
   */
  changed: boolean;
}

/** A variable's value as the pane prints it. Strings go through unquoted —
 *  they are the common case and quoting them would make every row look like
 *  JSON — and everything else is its JSON, indented, because the shape is the
 *  answer for an object and a one-line dump hides it. */
export function variableValueText(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2) ?? String(value);
  } catch {
    /* A cycle, or a value no JSON encoder will take. The engine caps and
       serializes before storing, so this is a belt — but a pane that throws
       while rendering a run is a worse answer than a pane that says it cannot
       read one value. */
    return String(value);
  }
}

/**
 * The **Values** view's rows: every variable in this row's snapshot, in the
 * order the snapshot has them.
 *
 * Order is the snapshot's own, which is the flow's declaration order — the
 * engine seeds `$vars` from `variable_defaults` and nothing reorders a dict
 * afterwards. Sorting alphabetically here would make a reader scan for a
 * variable in a place their own settings screen does not put it.
 *
 * Returns `null` for a row that never captured a snapshot, which is a
 * different fact from a row that captured an empty one — the caller has a
 * sentence for each, and this function refuses to flatten them.
 */
export function variableRows(node: RunNode): VariableRow[] | null {
  const snapshot = node.variables;
  if (snapshot === undefined) return null;
  const before = node.variablesBefore;
  return Object.entries(snapshot).map(([name, value]) => ({
    name,
    state: value === null ? 'unset' : value === VARIABLE_TRUNCATED ? 'truncated' : 'value',
    text: variableValueText(value),
    /* No previous snapshot, nothing changed: on the first row of a run every
       variable is at its declared starting value, and marking all of them
       would make the marker mean "this is a variable" rather than "this step
       wrote it". A name the previous snapshot did not have counts as changed —
       it appeared. */
    changed: before !== undefined && !sameValue(before[name], value, name in before),
  }));
}

/** Whether two snapshot values are the same value. By their JSON, because that
 *  is what the snapshot is: two dicts with the same keys in the same order are
 *  the same state, and the engine writes them in a stable order (it copies one
 *  dict forward and assigns into it). */
function sameValue(before: unknown, now: unknown, present: boolean): boolean {
  if (!present) return false;
  if (before === now) return true;
  return variableValueText(before) === variableValueText(now);
}

/** How many of a row's variables this step wrote — the summary above the
 *  rows, so a reader with twenty variables knows whether to look before they
 *  start looking. */
export function changedCount(rows: readonly VariableRow[]): number {
  return rows.filter((row) => row.changed).length;
}

export interface LogLine {
  /** `10:24:31.402`, or `--:--:--` for a line about something that never
   *  happened — which is a time, and is not the same as no line at all. */
  time: string;
  text: string;
}

/**
 * The **Logs** view: a transcript of this step's own lifecycle.
 *
 * Not raw stdout — the engine does not send any, and pretending a step's log is
 * its print output would make an empty pane look like a broken one. And never
 * empty: a step that never ran gets a line saying so at `--:--:--`, because the
 * question "what happened here" has an answer even when the answer is nothing.
 */
export function logLines(node: RunNode, context: DetailContext): LogLine[] {
  const lines: LogLine[] = [];
  const started = node.startedAt ? clockTime(node.startedAt) : null;

  if (started) {
    lines.push({ time: started, text: 'started' });
    if (node.itemsIn !== undefined) {
      lines.push({ time: started, text: `received ${itemCount(node.itemsIn)}` });
    }
  } else {
    lines.push({
      time: NO_TIME,
      text:
        node.status === 'skipped'
          ? 'skipped — nothing came down this branch'
          : context.runFinished
            ? 'never ran'
            : 'queued, waiting on the steps before it',
    });
  }

  const finished = node.finishedAt ? clockTime(node.finishedAt) : null;
  if (finished || node.durationMs !== undefined) {
    const took = node.durationMs !== undefined ? formatStepDuration(node.durationMs) : null;
    const verb =
      node.status === 'failed'
        ? took
          ? `failed after ${took}`
          : 'failed'
        : took
          ? `finished in ${took}`
          : 'finished';
    lines.push({
      time: finished ?? NO_TIME,
      text: node.itemsOut === undefined ? verb : `${verb}, ${itemCount(node.itemsOut)} out`,
    });
  } else if (node.status === 'running') {
    lines.push({ time: NO_TIME, text: 'still running…' });
  }

  return lines;
}

const NO_TIME = '--:--:--';

/** `10:24:31.402` in the reader's own timezone. Milliseconds included on
 *  purpose: steps in this product routinely finish inside the same second, and
 *  a transcript where three lines share a timestamp has stopped being one. */
export function clockTime(iso: string): string {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return NO_TIME;
  const pad = (value: number, width = 2) => String(value).padStart(width, '0');
  return (
    `${pad(when.getHours())}:${pad(when.getMinutes())}:${pad(when.getSeconds())}` +
    `.${pad(when.getMilliseconds(), 3)}`
  );
}
