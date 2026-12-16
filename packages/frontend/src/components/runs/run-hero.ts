/**
 * **what the hero says**, as arithmetic over a run rather than
 * as JSX.
 *
 * This is the part that was never scheduled: the design
 * named it, but the plan the work executed from
 * did not carry it, so the top of `/runs/:id` is the one region nobody owned.
 *
 * Everything here is **pure**, and that is the whole reason the module exists:
 * the lede and the tiles each have four states, the states are where a page
 * like this goes wrong, and four states of a sentence are cheap to test and
 * expensive to eyeball. The page renders what this returns and decides nothing
 * about wording itself.
 *
 * The words come from the vocabulary that already exists — `statusWord`,
 * `formatDuration`, `formatUsd`, `formatTokens` — never from a second set typed
 * out here. A run described as *Done* by the badge in the eyebrow and
 * *Succeeded* by the tile under it is the drift the shared run vocabulary was written to end.
 */

import { statusWord, type RunOverallStatus } from './runtree/run-detail';
import type { RunNode } from './runtree/run-tree';
import { nodeName } from './runtree/run-tree';
import type { RunUsage } from './run-usage';
import { formatDuration, formatRunCost, formatTokens } from '../../lib/ui/format';

/** A run that has stopped moving, for the tenses below. `awaiting_human` is
 *  deliberately not here — a parked run is still going, it is simply not
 *  moving on its own. */
const OVER = new Set<RunOverallStatus>(['succeeded', 'failed', 'cancelled', 'skipped']);

/**
 * One segment of the hero's progress track: a top-level step of the run, and
 * what the run did to it.
 *
 * Read off the **tree**, not off `run_steps`, and the difference is the point:
 * the tree already decided what a step *is* — a loop and its passes are one
 * row, a sub-flow's twelve rows are one row — so a track built from it has one
 * segment per step of the workflow, which is what `6 of 6 steps` claims. Built
 * from the step rows it would say `19 of 19` for a six-step flow with a loop in
 * it.
 */
export interface RunProgressSegment {
  id: string;
  /** For the segment's `title`; the track is not a legend, so this is the only
   *  place a segment's name appears. */
  name: string;
  state: RunOverallStatus;
}

export interface RunProgress {
  segments: RunProgressSegment[];
  /** Steps that finished cleanly. Not "steps that have a row": a failed step
   *  ran and is not done, and counting it would put the track ahead of the
   *  run. */
  done: number;
  total: number;
  /** `4 of 6 steps` — the half of this that still answers the question when
   *  there are too many segments to draw (see `RunProgressTrack`). */
  label: string;
}

export interface RunHeroInput {
  /** The run's own status, off its record — never the tree's rollup, which
   *  cannot say `awaiting_human` or `cancelled` at all. */
  status: RunOverallStatus;
  /** The run tree's root. `null` while the steps are still loading. */
  root: RunNode | null;
  /** Wall clock, `null` on a run that never started. */
  durationMs: number | null;
  usage: RunUsage;
  /** The node id an approval gate has the run parked on, and how many items it
   *  is holding — the run record cannot say either. */
  waitingStepId?: string | null;
  waitingItems?: number | null;
  /** On a crew run, the members the lead asked (by name, first ask first)
   *  and how many it has. A crew moves no items, so this takes the third tile. */
  crew?: { asked: readonly string[]; total: number } | null;
  /** What the safety checks did, as Run details' Safety checks widget
   *  reads it (`checkCounts` over the trace, plus the run's `trust_status`).
   *  Without it the hero said "nothing needs your attention" over a run whose
   *  checks never looked. */
  checks?: { total: number; errored: number; trust: string } | null;
  /** (decision 3): a workflow's steps the run has no row for yet, off the
   *  definition that ran, as the map judges them: `idle` still to come,
   *  `skipped` a branch went the other way. With them a run in flight counts
   *  against the definition's steps, not the rows written so far, so the hero
   *  cannot say "step 3 of 3" on a five-step map. Ones that already have a row
   *  are ignored; a finished run's skipped steps are rows already. */
  ahead?: readonly { id: string; name: string; state: 'idle' | 'skipped' }[] | null;
  /** (decision 3): a crew's steps, as its step tree lists them
   *  (`crewStepSegments`). With them the track and the sentences count these,
   *  in place of the run's `run_steps` rows (one usage row per agent). */
  crewSteps?: readonly RunProgressSegment[] | null;
}

/** The guardrail verdicts that leave a person something to do. */
const TRUST_OWED: Record<string, { clause: string; detail: string }> = {
  blocked: { clause: 'a guardrail blocked content on it', detail: 'a guardrail blocked content' },
  escalated: {
    clause: 'a check handed something to a person to decide',
    detail: 'a check needs a person',
  },
  flagged: { clause: 'a check flagged something to look at', detail: 'a check flagged something' },
};

/** What the checks leave owed on a finished run, as a clause for the lede
 *  and a line for the Result tile. Null when they leave nothing: all passed,
 *  or a guardrail fixed something on its own (redacted, regenerated), which
 *  Run details says and no one has to act on. Wording follows the Safety
 *  checks widget, so the hero and the widget say one thing. */
function checksOwed(
  checks: RunHeroInput['checks'],
): { clause: string; detail: string; unchecked: boolean } | null {
  if (!checks) return null;
  const { total, errored, trust } = checks;
  const acted = TRUST_OWED[trust];
  if (acted) return { ...acted, unchecked: false };
  if (errored === 0) return null;
  if (errored === total) {
    const which = total === 1 ? 'its safety check' : 'its safety checks';
    return {
      clause: `${which} couldn’t run, so it went out unchecked`,
      detail: `${total === 1 ? '1 check' : `${total} checks`} couldn’t run`,
      unchecked: true,
    };
  }
  return {
    clause: `${errored} of its ${total} safety checks couldn’t run`,
    detail: `${errored} of ${total} checks couldn’t run`,
    unchecked: false,
  };
}

/** The asked members as a tile's detail line: two names, then a count. */
function askedNames(asked: readonly string[]): string {
  if (asked.length <= 2) return asked.join(', ');
  return `${asked.slice(0, 2).join(', ')} +${asked.length - 2} more`;
}

/** The run's top-level rows: one per step of the workflow, in execution order.
 *  A `never-ran` row is a step of the workflow too — it is exactly the segment
 *  that must stay grey rather than be missing. */
function topLevel(root: RunNode | null): RunNode[] {
  return [...(root?.children ?? [])];
}

/** A row's state, with the one correction the row cannot make for itself: the
 *  engine records a gate's step as `running` for as long as it waits, so the
 *  one step that is *not* executing is otherwise the one that looks busiest
 *  (the same fix `RunTree` makes with `waitingStepId`). */
function segmentState(node: RunNode, waitingStepId?: string | null): RunOverallStatus {
  if (waitingStepId && node.path === waitingStepId) return 'awaiting_human';
  return node.status;
}

/**
 * The track, from the run's own rows.
 *
 * **Takes only what it reads**, rather than the whole `RunHeroInput` the other
 * two exports want: the segments come from the tree and the one correction
 * comes from `waitingStepId`, and nothing here has ever consulted the status,
 * the duration or the usage. Narrowing it is what lets the *canvas* share this
 * model — the editor holds a tree and a waiting step, and it does not hold a
 * hero's input. Callers passing the full thing still fit.
 */
export function runProgress(
  input: Pick<RunHeroInput, 'root' | 'waitingStepId' | 'ahead' | 'crewSteps'>,
): RunProgress {
  if (input.crewSteps) return tally([...input.crewSteps]);
  const rows = topLevel(input.root);
  const segments = rows.map((node) => ({
    id: node.id,
    name: nodeName(node),
    state: segmentState(node, input.waitingStepId),
  }));
  const drawn = new Set(rows.map((node) => node.stepId ?? node.path));
  for (const step of input.ahead ?? []) {
    if (!drawn.has(step.id)) segments.push({ id: step.id, name: step.name, state: step.state });
  }
  return tally(segments);
}

function tally(segments: RunProgressSegment[]): RunProgress {
  const done = segments.filter((segment) => segment.state === 'succeeded').length;
  const total = segments.length;
  return {
    segments,
    done,
    total,
    label: `${done} of ${total} step${total === 1 ? '' : 's'}`,
  };
}

/** The step the run stopped at, 1-based, or `null` where nothing failed. */
function failedAt(progress: RunProgress): { index: number; name: string } | null {
  const index = progress.segments.findIndex((segment) => segment.state === 'failed');
  return index === -1 ? null : { index: index + 1, name: progress.segments[index].name };
}

/** The step the run is working on, 1-based — the first that is not finished. */
function currentAt(progress: RunProgress): { index: number; name: string } | null {
  const index = progress.segments.findIndex(
    (segment) => segment.state === 'running' || segment.state === 'awaiting_human',
  );
  if (index === -1) return null;
  return { index: index + 1, name: progress.segments[index].name };
}

/**
 * What came out of the end of the run, and which step produced it.
 *
 * The **last top-level row with a measured `itemsOut`**, not the root's own
 * count. The root has no count of its own, so `run-tree`'s rollup sums its
 * children — which for a pipeline adds up every item that moved *between*
 * steps and calls the total "produced". A six-step flow that carried 42 items
 * end to end would report 252. What a reader means by "items produced" is what
 * came out of the last step that produced anything, which is also what the
 * prototype's hero prints.
 */
function produced(root: RunNode | null): { count: number; from: string } | null {
  const rows = topLevel(root);
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    const node = rows[i];
    if (node.kind === 'never-ran' || node.itemsOut === undefined) continue;
    return { count: node.itemsOut, from: nodeName(node) };
  }
  return null;
}

const QUOTE = (name: string) => `“${name}”`;

/**
 * The lede — **one sentence**, state by state.
 *
 * One, not the prototype's two or three. `PageHeaderProps.lede` says why in as
 * many words: the lede is orientation, and the hero it is pinned inside runs
 * over the whole page. The prototype was drawn before that constraint existed
 * and its `succeeded` copy is three sentences; this keeps the substance of each
 * one — how much ran, how long it took, what came out, whether anything is owed
 * — inside a single clause chain.
 *
 * Every number in it is guarded, because every one of them can be missing: a
 * run recorded before port counts has none, a queued run has no duration, and a
 * draft test run has no never-ran rows to complete the total with. A clause
 * with nothing behind it is dropped rather than printed as `—`, which in a
 * sentence reads as a rendering fault.
 */
export function runLede(input: RunHeroInput): string {
  const progress = runProgress(input);
  const { status } = input;
  const took = input.durationMs === null ? null : formatDuration(input.durationMs);
  const out = produced(input.root);
  const where = (at: { index: number; name: string }) =>
    `step ${at.index} of ${progress.total}, ${QUOTE(at.name)}`;

  if (status === 'failed') {
    const at = failedAt(progress);
    const stopped = at ? `It stopped at ${where(at)}` : 'It stopped part-way through';
    const after = took ? `, after ${took}` : '';
    const left = progress.total - (at?.index ?? progress.done);
    const rest =
      left > 0 ? `, so the ${left} step${left === 1 ? '' : 's'} after it never ran` : '';
    return `${stopped}${after}${rest}.`;
  }

  if (status === 'awaiting_human') {
    const at = currentAt(progress);
    const holding = at ? `It is holding at ${where(at)}` : 'It is holding part-way through';
    const items =
      input.waitingItems && input.waitingItems > 0
        ? `${input.waitingItems} item${input.waitingItems === 1 ? '' : 's'}`
        : 'a decision';
    /* No duration here, though the run has one: the **Waiting for** tile below
       prints it and keeps counting, and a sentence that says "2 m 14 s" over a
       tile that already says 2 m 20 s is the hero disagreeing with itself. */
    return `${holding}, with ${items} waiting on you before anything else can run.`;
  }

  if (status === 'cancelled') {
    const ran = `${progress.done} of ${progress.total} step${progress.total === 1 ? '' : 's'}`;
    const after = took ? ` after ${took}` : '';
    return `You stopped this run${after}, with ${ran} finished — nothing past that point ran.`;
  }

  if (!OVER.has(status)) {
    const at = currentAt(progress);
    const on = at ? `It is on ${where(at)}` : 'It has not reached its first step yet';
    const elapsed = took ? `, ${took} in` : '';
    return `${on}${elapsed}.`;
  }

  /* Done. The one state with nothing owed, and the sentence has to say so —
     "nothing needs your attention" is the whole reason a finished run gets a
     lede at all.

     **`All N steps` only when all N ran.** A flow with a branch finishes
     without running the steps down the road not taken, and the first draft
     said *All 5 steps ran* beside a progress track reading *4 of 5* with a grey
     segment in it. Found in the browser, on the run this page was shot on. */
  const ranAll = progress.done === progress.total;
  const all =
    progress.total === 0
      ? 'This run finished'
      : ranAll
        ? `All ${progress.total} step${progress.total === 1 ? '' : 's'} ran`
        : `${progress.done} of ${progress.total} steps ran`;
  const inTime = took ? ` in ${took}` : '';
  const made = out && out.count > 0 ? `, producing ${out.count.toLocaleString()} item${out.count === 1 ? '' : 's'}` : '';
  /* The reassurance only when the checks leave nothing owed. */
  const owed = checksOwed(input.checks);
  if (owed) {
    return ranAll
      ? `${all}${inTime}${made}, but ${owed.clause}.`
      : `${all}${inTime}${made}; the flow branched past the rest, but ${owed.clause}.`;
  }
  /* Two em dashes in one sentence is one too many, so the branch clause takes
     the semicolon and the closing dash stays with the reassurance. */
  return ranAll
    ? `${all}${inTime}${made} — nothing needs your attention.`
    : `${all}${inTime}${made}; the flow branched past the rest, and nothing needs your attention.`;
}

/** One's four tiles, in the shape `StatTile` takes. */
export interface RunHeroTile {
  label: string;
  value: string;
  detail: string;
  tone?: 'alert' | 'danger' | 'muted';
}

/**
 * **four tiles, and their values are sentences in miniature.**
 *
 * `Progress · Duration · Usage` printed `9 steps`, `4.2 s`, `$0.04`: three
 * measurements, none of which is the answer to "how did this run go". The
 * replacement leads with **Result**, whose value is the outcome in words —
 * *Finished*, *Stopped at step 4*, *Waiting for you* — and keeps the
 * measurements as its neighbours.
 *
 * The labels move with the state, as the design draws them: a run still going
 * has spent *time so far* and produced *items so far*, and a parked one is
 * holding items rather than having produced any. A tile that says `Time taken`
 * over a number still climbing is the same lie as a progress bar at 100%.
 */
export function runHeroTiles(input: RunHeroInput): RunHeroTile[] {
  const progress = runProgress(input);
  const { status, usage } = input;
  const over = OVER.has(status);
  const waiting = status === 'awaiting_human';
  const failed = status === 'failed';
  const out = produced(input.root);

  const result: RunHeroTile = (() => {
    if (failed) {
      const at = failedAt(progress);
      return {
        label: 'Result',
        value: at ? `Stopped at step ${at.index}` : 'Failed',
        detail: at ? `${QUOTE(at.name)} failed` : 'the run did not finish',
        /* Red, not amber — the design paints a failed run's outcome in
           `--danger-ink`, and it is the same word the badge and the banner
           above it are already saying in that colour. */
        tone: 'danger',
      };
    }
    if (waiting) {
      const at = currentAt(progress);
      return {
        label: 'Result',
        value: 'Waiting for you',
        detail: at ? `held at ${QUOTE(at.name)}` : 'held at a decision',
        tone: 'alert',
      };
    }
    if (status === 'cancelled') {
      return {
        label: 'Result',
        value: 'Stopped',
        detail: `${progress.done} of ${progress.total} steps finished`,
      };
    }
    if (!over) {
      const at = currentAt(progress);
      return {
        label: 'Result',
        value: statusWord(status, false),
        detail: at ? `on step ${at.index} of ${progress.total}` : 'starting up',
      };
    }
    /* A finished run its checks left something on is not plainly
       "Finished". Amber, as a parked run is: it is owed a look. */
    const owed = checksOwed(input.checks);
    if (owed) {
      return {
        label: 'Result',
        value: owed.unchecked ? 'Finished unchecked' : 'Finished',
        detail: owed.detail,
        tone: 'alert',
      };
    }
    return {
      label: 'Result',
      value: 'Finished',
      /* Same guard as the lede's: `all 5 steps ran` under a track showing four
         green segments and one grey is the tile contradicting the picture
         above it. */
      detail:
        progress.total === 0
          ? 'nothing left to do'
          : progress.done === progress.total
            ? `all ${progress.total} step${progress.total === 1 ? '' : 's'} ran`
            : `${progress.done} of ${progress.total} steps ran`,
    };
  })();

  const time: RunHeroTile = {
    label: waiting ? 'Waiting for' : over ? 'Time taken' : 'Time so far',
    value: formatDuration(input.durationMs),
    detail: over ? 'start to finish' : 'and counting',
  };

  const items: RunHeroTile = (() => {
    if (waiting) {
      const held = input.waitingItems ?? null;
      return {
        label: 'Items held',
        value: held === null ? '—' : held.toLocaleString(),
        detail: 'waiting on your decision',
        /* Untoned, as the design draws it: on a parked run **Result** is the
           tile carrying the amber, and a strip with two coloured numbers in it
           has no emphasis left to spend on the one that matters. */
      };
    }
    if (input.crew) {
      const { asked, total } = input.crew;
      const value = `${asked.length} of ${total}`;
      if (asked.length === 0) {
        return { label: 'Members asked', value, detail: 'the lead answered alone', tone: 'muted' };
      }
      return { label: 'Members asked', value, detail: askedNames(asked) };
    }
    const label = over ? 'Items produced' : 'Items so far';
    if (!out) {
      return { label, value: '—', detail: 'nothing measured yet', tone: 'muted' };
    }
    if (out.count === 0) {
      return {
        label,
        value: '0',
        detail: failed ? 'nothing came out of it' : 'this run produced nothing',
        tone: failed ? 'danger' : 'muted',
      };
    }
    return {
      label,
      value: out.count.toLocaleString(),
      detail: over ? `from ${QUOTE(out.from)}` : 'more to come',
    };
  })();

  const cost: RunHeroTile = {
    /* `Cost`, not `Cost so far`, for a **parked** run as well as a finished
       one: nothing is spending while a run waits on a person, and "so far"
       promises a number that is going to move. */
    label: over || waiting ? 'Cost' : 'Cost so far',
    /* `formatRunCost`, not `formatUsd`: a zero here has three causes (nothing
       metered, a pinned replay, a call nobody priced) and `free` is only one
       of them — the word that was printed over run 01a0d34d's pinned steps. */
    value: formatRunCost(usage.cost, usage, usage.source),
    /* An unpriced step's spend is in no total, so the tile says how many
       there were. Silence there is what let 464,710 real tokens read as $0. */
    detail: [
      usage.tokens > 0 ? `${formatTokens(usage.tokens)} tokens` : null,
      usage.unpricedSteps > 0 ? `${usage.unpricedSteps} not priced` : null,
      usage.reusedSteps > 0 ? `${usage.reusedSteps} reused, not re-run` : null,
      usage.pinnedSteps > usage.reusedSteps
        ? `${usage.pinnedSteps - usage.reusedSteps} pinned, not re-run`
        : null,
    ]
      .filter(Boolean)
      .join(' · ') || (usage.meteredSteps > 0 ? 'no tokens' : 'no metered calls'),
    /* A run that metered nothing has nothing to report here, and `$0.00`
       in full ink reads as a measurement rather than as an absence. */
    tone: usage.meteredSteps === 0 ? 'muted' : undefined,
  };

  return [result, time, items, cost];
}
