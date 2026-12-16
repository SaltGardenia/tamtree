/**
 * A run's real shape, from the flat list of steps the server returns.
 *
 * `GET /api/runs/{id}/steps` answers in `step_index` order, and a flat list does
 * not so much hide a run's nesting as lie about it: a sub-flow's twelve steps
 * sit inline between the step that invoked them and the one after it, and a
 * loop's four hundred passes read as four hundred sibling steps of the parent
 * flow. Neither is what happened.
 *
 * The nesting is already on the wire, encoded in each row's `node_id`. A
 * sub-flow, a crew-as-node and every loop pass share their parent's run and
 * namespace their rows with a dot-terminated prefix (`step_prefix`), so
 * `node_id` is a **path** through the run tree:
 *
 * ```
 * fetch                 a step of this flow
 * enrich                the step that invokes the `enrich` sub-flow
 * enrich.format         the `format` step inside it
 * batch                 the loop step
 * batch:3.send          the `send` step of the fourth pass
 * ```
 *
 * So this module is a parser, not a fetcher: the whole tree — nesting, loop
 * passes, arbitrary depth — arrives in one response, and no row is ever lazy.
 * (An earlier plan had a `child_run_id` on each step and a fetch per expand.
 * There is no child run: there is one run with prefixed rows.)
 *
 * Pure and synchronous on purpose. Everything here is `steps in, tree out` with
 * no React and no I/O, because this is the part that has to be right — a tree
 * that mis-nests a failure is worse than no tree — and the cheapest way to know
 * it is right is a unit test per rule.
 */

import {
  RUN_STEP_PASS_SEP,
  RUN_STEP_PATH_SEP,
  type StepFinding,
  type StepOut,
} from '../../../lib/api/flows';
import { weakestCostSource, type CostSource } from '../../../lib/ui/format';
import type { RunStatus } from '../../../editor/types';

/**
 * What a row *is*, which decides its badge and how its children read.
 *
 * `run` is the synthetic root. `step` is one node's execution. `subrun` is the
 * body of a sub-flow or crew a step invoked; `loop` is a loop step's set of
 * passes and `iteration` is one pass. `loop` and `subrun` are separate kinds
 * rather than one "group" because they answer different questions — a sub-flow
 * asks *what did that other flow do*, a loop asks *which pass went wrong*.
 *
 * `never-ran` is the one kind with **no row behind it**: a step a branch
 * decision went around, which `run_steps` records nothing at all for. It is a
 * separate kind rather than a `step` with empty fields precisely so nothing
 * downstream can mistake it for something that executed — it carries no
 * duration, no counts, no ports, no output ref and no error, and every reader
 * that asks "what did this produce" has a kind to check first.
 */
export type RunNodeKind = 'run' | 'step' | 'subrun' | 'loop' | 'iteration' | 'never-ran';

export interface RunNode {
  /** Unique within the tree, and stable across refetches — the row's path, or
   *  a derived one for the synthetic nodes. This is the React key and the
   *  expand-state key, which is why it may not be an array index. */
  id: string;
  kind: RunNodeKind;
  /** The row's **technical** name: the bare node id for a step, the loop's id
   *  for a loop, `Pass N` for an iteration. Kept whatever else is known about
   *  the row — it is the id a person pastes into an expression, matches against
   *  a log line, or types into the API, and a plain-language layer that
   *  *replaced* it would take that away rather than add to it. */
  label: string;
  /**
   * What the step is called in the workflow — `Fetch orders`, not
   * `fetch_orders`. Set only where a caller could say (see `describe`), so a
   * reader downstream can tell "nobody told us" from "it is called that": the
   * drawer sits beside a canvas already printing every node's name and passes
   * nothing, and a `never-ran` row has no `run_steps` row to read a type off.
   */
  displayName?: string;
  /** The manifest's one-liner — *"Reads new orders from the store"*. The
   *  half of plain language a rename cannot buy: a name says which step this
   *  is, a description says what it was for. */
  description?: string;
  /** What this run's step produced, as one line (`outputPreviewLine`).
   *  The row prints it in place of `description`: the blurb says what kind of
   *  step this is, which the name and icon already say; this says what it did. */
  outputPreview?: string;
  /**
   * The node **type** behind the row — `tamtree.set_fields`, `crew.delegate`.
   * Straight off the `run_steps` row, so a group reached only as somebody's
   * ancestor has none until its own row lands, and a `never-ran` row (which has
   * no row at all) never has one.
   *
   * The detail header's tile needs it: a step is recognised by its
   * icon before its name is read, and the icon belongs to the type. Kept as the
   * bare string rather than a resolved manifest so the model stays pure over
   * `StepOut[]` — who turns a type into a picture is the caller's business
   * (`manifestOf`, the same seam `describe` uses for words).
   */
  nodeType?: string;
  /** The qualified `node_id` this node covers — a real row's path for a step,
   *  the common prefix for a group. */
  path: string;
  /**
   * The canvas node id, set **only** when this row maps to a step of the flow
   * currently open. A step inside a sub-flow has a path but no `stepId`, and
   * that absence is load-bearing: it is what stops a tree click from selecting
   * an unrelated same-named node on this canvas.
   */
  stepId?: string;
  /** Which pass, on an `iteration` node. */
  iterationIndex?: number;
  status: RunStatus;
  /** Wall-clock for a step; the sum of the subtree for a group. */
  durationMs?: number;
  /** `undefined` is *unmeasured* and renders as `—`; `0` is a measured nothing.
   *  An earlier run has neither count, and must render degraded, not broken. */
  itemsIn?: number;
  itemsOut?: number;
  /** The per-port split of `itemsOut` — what lets a branch say "2 went true,
   *  3 went false" rather than having the UI infer it. */
  ports?: Record<string, number>;
  /** The step's error bag, verbatim. Open-shaped: the worker may start writing
   *  a key without a client release. */
  error?: Record<string, unknown>;
  /** The step's output document ref, for the detail pane's lazy fetch. */
  outputRef?: string;
  /**
   * What this row spent. Straight off the `run_steps` row for a step,
   * and **summed** over the subtree for a group.
   *
   * Summed, where `itemsIn`/`itemsOut` deliberately are not. The counts stop at
   * a group that has its own: a sub-flow's invoking row reports what it handed
   * back to *this* flow, and adding up what moved between the child flow's own
   * steps would report items that never arrived here. Cost has no such reading
   * — an invoking row's own `cost_usd` is `0` because the money was spent
   * inside, so a group that did not sum would report the one number that is
   * certainly wrong.
   *
   * `undefined` is *this row spent nothing measurable* — a `never-ran` row, or
   * a group whose rows have not landed. `0` is a measured nothing, and unlike
   * the counts the server draws that line for us: these fields default to `0`
   * rather than `null` (`StepOut`), so the distinction is only ever about
   * whether a row exists at all.
   */
  tokensIn?: number;
  tokensOut?: number;
  costUsd?: number;
  /**
   * Which rung of the pricing ladder produced `costUsd` — and on a group, the
   * **weakest** rung anywhere in its subtree.
   *
   * Unlike `model`, disagreement here has an answer worth reporting: a group
   * that priced four calls exactly and one not at all is not an exact figure,
   * and the weakest source is what says so. `undefined`/`null` is a row that
   * predates cost sourcing.
   *
   * Note that an `unpriced` row has no `costUsd` at all — it spent tokens
   * nothing could price — so it drops out of the sum while still dragging the
   * group's source down, which is exactly the pair of facts the reader needs.
   */
  costSource?: CostSource;
  /** The step replayed pinned data and never ran (`StepOut.origin`). */
  pinned?: boolean;
  /** What a stand-in replayed — a past run's output (`fromRunId`),
   *  a test case's mock or a pin — and whether it was reused although the
   *  step or its input had changed since (`stale`). Absent on a row that ran,
   *  and on one written before the columns. */
  reuse?: { source: 'recorded' | 'case' | 'pinned'; fromRunId?: string; stale?: boolean };
  /**
   * The model and provider behind the row — and on a group, **only when its
   * whole subtree agrees**.
   *
   * A sub-flow whose four steps all ran one model ran that model. One that ran
   * three has no single answer, and naming the first would be a claim the
   * reader has no way to see through: unlike a sum, a wrong model name looks
   * exactly like a right one. Disagreement reports nothing, which the usage
   * line renders as no model rather than as a guess.
   */
  model?: string;
  provider?: string;
  /** On a `never-ran` row, the upstream steps that *did* run and whose
   *  branch went elsewhere. The answer to "skipped by what?", taken from
   *  `run-graph`'s verdict rather than inferred a second time here. */
  skippedBecause?: string[];
  /** The row's window, as ISO strings, straight off the wire. The detail
   *  pane's **Logs** view is a transcript of when things happened, and a
   *  transcript derived from `durationMs` alone can only say how long — which
   *  is the one thing the row already prints. */
  startedAt?: string;
  finishedAt?: string;
  /**
   * The `$vars` snapshot — the run's variables as of the end of this row.
   * Absent means *never captured* (an earlier run, or a row still in its
   * opening `running` write); `{}` means the flow declares none. The Values
   * view says those two things differently, so the distinction survives the
   * build.
   *
   * On the **run root** this is the last snapshot the run recorded — where its
   * variables ended up — which is the one fact about a run that belongs on the
   * run's own row rather than on any step of it.
   */
  variables?: Record<string, unknown>;
  /**
   * The snapshot the step *before* this one recorded, for the Values view's
   * **changed** marker. Absent on the first captured row of a run, where there
   * is nothing to have changed from — and absence is why that row marks
   * nothing rather than marking everything.
   *
   * Kept as the whole previous snapshot rather than a precomputed set of
   * changed names because the comparison is the pane's, not the tree's: it is
   * a rendering decision (what counts as different) and it belongs beside the
   * rendering.
   */
  variablesBefore?: Record<string, unknown>;
  /**
   * (F): what this step's code printed, as captured lines.
   *
   * Absent means *never captured* — an earlier run, a row still in its opening
   * `running` write, or a node with no authored code to print. `[]` is a
   * measured nothing: the code ran and stayed quiet. The Logs view says those
   * two differently, so the distinction survives the build the same way
   * `variables`' does.
   *
   * A truncated log arrives with the marker as its first line rather than
   * shortened silently, so the pane never has to guess whether it has the
   * whole thing.
   */
  logs?: string[];
  /** SDK 2.8.0: what the step found about its input. Absent is never reported. */
  findings?: StepFinding[];
  children?: RunNode[];
}

/**
 * One segment of a path, parsed.
 *
 * The loop separator is a colon *inside* a segment, never a dot: nesting depth
 * counts dots (`MAX_NESTING_DEPTH`), so a 500-pass loop has to charge exactly
 * one level. That makes `batch:3` one segment naming a pass, not two levels.
 */
interface Segment {
  /** The node id, with any pass index stripped. */
  nodeId: string;
  /** The pass index, when this segment is a loop pass. */
  iteration?: number;
}

export function parseSegment(raw: string): Segment {
  const cut = raw.lastIndexOf(RUN_STEP_PASS_SEP);
  if (cut <= 0) return { nodeId: raw };
  const iteration = Number(raw.slice(cut + 1));
  // A colon that is not followed by a plain integer is part of the node's own
  // name, not a pass marker. `graph.py`'s `_LOOP_ID_RE` forbids `:` in a loop
  // id so the engine can never produce an ambiguous one, but a hand-written or
  // imported flow is not bound by that, and mis-reading a name as a pass index
  // would silently invent an iteration that never ran.
  if (!Number.isInteger(iteration) || iteration < 0) return { nodeId: raw };
  return { nodeId: raw.slice(0, cut), iteration };
}

export function parsePath(path: string): Segment[] {
  return path.split(RUN_STEP_PATH_SEP).map(parseSegment);
}

/**
 * Rollup precedence: the worst thing anywhere in a subtree is what its ancestor
 * rows report. A failure buried three levels inside a sub-flow has to be
 * visible at the run root **without expanding anything** — that is the whole
 * reason the tree beats the flat list it replaces.
 *
 * `running` outranks `skipped` and `succeeded` but not `failed`: a group that is
 * still going has not finished failing, but one that already failed is not
 * "still working" in any sense a person cares about.
 */
const STATUS_RANK: Record<string, number> = {
  failed: 4,
  running: 3,
  skipped: 2,
  succeeded: 1,
  stale: 1,
  idle: 0,
};

export function worstStatus(statuses: readonly RunStatus[]): RunStatus {
  return statuses.reduce<RunStatus>(
    (worst, status) => ((STATUS_RANK[status] ?? 0) > (STATUS_RANK[worst] ?? 0) ? status : worst),
    'idle',
  );
}

/** The wire's `status` string, narrowed. Anything unrecognised reads as `idle`
 *  rather than throwing: a status this build has not heard of is a reason to
 *  render a row plainly, never a reason to lose the whole tree. */
function toRunStatus(raw: string): RunStatus {
  return raw in STATUS_RANK && raw !== 'stale' ? (raw as RunStatus) : 'idle';
}

/** Sum of defined values, or `undefined` when nothing was measured. Keeps the
 *  `—` / `0` distinction intact through a rollup: a group whose children all
 *  predate port counts must not report `0`. */
function sumDefined(values: readonly (number | undefined)[]): number | undefined {
  const known = values.filter((value): value is number => value !== undefined);
  return known.length === 0 ? undefined : known.reduce((total, value) => total + value, 0);
}

/** The one value everybody named, or `undefined` where they disagreed — or
 *  where nobody said. A group's model name is only true of the group when its
 *  whole subtree ran the same one; see `RunNode.model`. */
function unanimous(values: readonly (string | undefined)[]): string | undefined {
  const known = values.filter((value): value is string => value !== undefined);
  if (known.length === 0) return undefined;
  return known.every((value) => value === known[0]) ? known[0] : undefined;
}

/**
 * A mutable node under construction, before children are ordered and rolled up.
 *
 * `order` is **the node's own `step_index`**, and it is `undefined` until the
 * node's own row arrives. That is the correction a real loop run forced:
 * `step_index` restarts at 0 inside every sub-run and every loop pass, so it is
 * only comparable *between siblings of one scope*. Ordering a group by the
 * smallest index beneath it — the first rule here — compared a child scope's
 * numbering against this one's and put a loop whose first pass ran `start` at
 * index 0 *before* the flow's own `start` at index 0. The run read as though it
 * had begun in the middle.
 *
 * `seq` is first-appearance order in the response, the tiebreak for the one
 * case that has no index to compare: a group mid-run, whose collecting row has
 * not landed yet. Rows arrive in `step_index` order, so it is execution order
 * for everything at the same depth, and it keeps a not-yet-collected sub-flow
 * where it was met rather than promoting it to the front of the run.
 */
interface Building {
  node: RunNode;
  order?: number;
  seq: number;
  children: Map<string, Building>;
}

let sequence = 0;

function makeBuilding(node: RunNode, order?: number): Building {
  return { node, order, seq: sequence++, children: new Map() };
}

/**
 * Build the tree for a run.
 *
 * `flow` is the definition currently open on the canvas, and it is used for
 * exactly one thing: deciding whether a row maps to a node the user can see.
 * A step's `stepId` is set only when its path is a single segment *and* that id
 * is in this flow — so the tree of a sub-flow's run, viewed from the parent,
 * never claims a canvas node it does not have.
 */
/**
 * How a caller turns a row into words a person reads.
 *
 * A function rather than a map because the callers hold different things: the
 * page has `/api/node-types` keyed by node type, and it is the page that
 * decides how a bare id becomes a name. The builder stays ignorant of both — it
 * is pure over `StepOut[]` and must remain so, which is the property it was moved
 * it here to keep.
 */
export type DescribeStep = (node: {
  /** The node's **own** id — the last segment of the step's path, so a step
   *  inside a sub-flow is asked about as `inner`, not `outer.inner`. */
  nodeId: string;
  /** The node type behind it, for looking up what this kind of step does. */
  nodeType: string;
}) => { name?: string; description?: string } | undefined;

/**
 * A step's output preview as one line — `name: Ada · total: 3`. Text as
 * written, anything else as JSON; the row truncates, so nothing is clipped
 * here. Empty for no preview, so a caller can fall back with `||`.
 */
export function outputPreviewLine(preview: Record<string, unknown> | null | undefined): string {
  if (!preview) return '';
  return Object.entries(preview)
    .map(([key, value]) => `${key}: ${typeof value === 'string' ? value : JSON.stringify(value)}`)
    .join(' · ');
}

/**
 * The row's **human** name, falling back to its technical one.
 *
 * Every reader of a row's name goes through here rather than reaching for
 * `label` — the tree, the pane's sentence, the row title — so that naming is
 * one decision made once, and not a `labelFor` prop threaded to whichever
 * components remembered to take it. (That prop shipped first, as the
 * anti-regression slice; this replaces it.)
 */
export function nodeName(node: Pick<RunNode, 'label' | 'displayName'>): string {
  return node.displayName || node.label;
}

/**
 * A node id as a person would write it: `fetch_orders` → **Fetch orders**.
 *
 * Sentence case, not Title Case. `Send Notifications To Slack` is a heading;
 * `Send notifications to slack` is a step, and a tree of forty Title Cased rows
 * reads as forty headings. The prototype's names are sentence case for the same
 * reason.
 *
 * Deliberately conservative. It splits on the separators an id can actually
 * contain and does nothing else — no dictionary, no camelCase guessing, no
 * stripping of trailing digits. An id nobody made readable (`n1`, `node_3`)
 * comes back barely changed, which is honest: the name a person sees is the
 * name a person gave, and inventing a better one would make the tree disagree
 * with the canvas pill that prints the raw id beside it.
 */
export function humaniseNodeId(nodeId: string): string {
  const words = nodeId.replace(/[_-]+/g, ' ').trim();
  if (!words) return nodeId;
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function buildRunTree(
  steps: readonly StepOut[],
  /** Only the ids are read, so this takes the narrowest shape that carries
   *  them — a `FlowDefinition` satisfies it, and so does the id list the editor
   *  already keeps for the tree's sake. */
  flow: { nodes: readonly { id: string }[] },
  options: { runLabel?: string; describe?: DescribeStep } = {},
): RunNode {
  const canvasNodes = new Set(flow.nodes.map((node) => node.id));
  const root = makeBuilding({
    id: '',
    kind: 'run',
    /* The **technical** name, as on every other row: the run's short id, which
       is what a person greps a log for and pastes into a ticket. It rides along
       in the row's `title` rather than being replaced. */
    label: options.runLabel ?? 'Run',
    /* For the one row that is not a step. It read `run_019ffdca · Done`,
       which is an identifier and a status where the tree's every other row has
       a name and a sentence — and the words for it already existed, in the
       *detail pane*, where the same node is described as "The whole run · 6
       steps". They simply never reached the row.
       Set here rather than by the caller because the run root is not a node of
       anybody's canvas: there is no surface that could name it better, so the
       drawer gets it too — one tree, one root row. */
    displayName: 'The whole run',
    description: 'Every step together',
    path: '',
    status: 'idle',
  });

  /* What `$vars` looked like one step earlier, keyed by the row it is the
     predecessor of. Execution order is the row order this list already arrives
     in (`step_index`), so the walk is a single pass with one carried value —
     and only a row that *captured* a snapshot advances it, so an earlier row or
     one still in its opening `running` write neither claims a predecessor nor
     hides the real one from the row after it. */
  const previousVariables = new Map<string, Record<string, unknown>>();
  let carried: Record<string, unknown> | undefined;
  for (const step of steps) {
    if (step.node_id === null || step.variables === null) continue;
    if (carried !== undefined) previousVariables.set(step.node_id, carried);
    carried = step.variables;
  }

  for (const step of steps) {
    if (step.node_id === null) continue; // a row with no coordinates cannot be placed
    placeStep(root, step, canvasNodes, options.describe, previousVariables);
  }

  /* The run's own row carries where its variables ended up. The last
     snapshot any step recorded *is* the run's final state — nothing runs after
     the last step — and it is a run-level fact, which is why it goes here and
     not onto whichever step happened to be last. */
  if (carried !== undefined) root.node.variables = carried;

  return finalize(root).node;
}

/**
 * A finished run cannot contain a running step.
 *
 * Found in the browser, on a run that died inside a step. The chip said **Run
 * failed**; the row for the step it died in said **running…**; and it went on
 * saying that indefinitely. The row is not lying about what it was told — only
 * `_execute_step` and `_precomplete_pinned` publish `step_complete`, so a run
 * killed mid-step leaves its `run_steps` row open and nothing ever closes it.
 * But a tree reporting a step as in-flight underneath a run that ended two
 * minutes ago is a run surface asserting something it can see is false, which is
 * worse than saying nothing.
 *
 * `stale` is the existing word for exactly this: the last state we were told,
 * which the run has since moved past. Deliberately not `failed` — this step is
 * not *known* to have failed, and blaming it for the run's death when the run
 * may have been cancelled out from under it is a different wrong answer.
 *
 * Pure, and applied after the build rather than folded into it, so the two
 * questions stay separate: the builder answers "what do the rows say", this one
 * answers "and what can still be true".
 */
export function settleRunningRows(root: RunNode, runFinished: boolean): RunNode {
  if (!runFinished) return root;
  const settle = (node: RunNode): RunNode => {
    const children = node.children?.map(settle);
    const status: RunStatus = node.status === 'running' ? 'stale' : node.status;
    return { ...node, status, ...(children ? { children } : {}) };
  };
  return settle(root);
}

/**
 * Walk a step's path from the root, creating the ancestors it implies, and fill
 * the leaf in from the row itself.
 *
 * A node can be reached twice — once as somebody's ancestor, once by its own
 * row — and in either order, because a sub-flow's invoking step writes its row
 * *after* the steps inside it. So `kind` is **promoted, never demoted**: a node
 * that has passes under it is a `loop` and a node that has steps under it is a
 * `subrun`, whichever visit got there first. Downgrading a group back to `step`
 * when its own row finally lands is how a sub-flow would lose its children's
 * badge halfway through a run.
 */
function placeStep(
  root: Building,
  step: StepOut,
  canvasNodes: ReadonlySet<string>,
  describe?: DescribeStep,
  previousVariables?: ReadonlyMap<string, Record<string, unknown>>,
): void {
  const segments = parsePath(step.node_id as string);
  let parent = root;
  let prefix = '';

  segments.forEach((segment, depth) => {
    const last = depth === segments.length - 1;
    const isPass = segment.iteration !== undefined;
    // Only a top-level node is a node of *this* canvas. One inside a sub-flow
    // is not, and must never be selectable as though it were.
    const stepId = depth === 0 && canvasNodes.has(segment.nodeId) ? segment.nodeId : undefined;

    if (isPass) {
      // A loop pass is two nodes, not one: the loop that owns every pass, and
      // the pass itself. Splitting them is what lets 400 passes collapse behind
      // one row instead of flooding the parent with 400 siblings.
      const loopKey = prefix + segment.nodeId;
      // No order from this visit: this is the loop *seen through a pass*, and
      // the pass's `step_index` belongs to the pass's own scope. The loop takes
      // its position from its own collecting row when that lands.
      parent = ensureChild(parent, loopKey, undefined, 'loop', () => ({
        id: loopKey,
        kind: 'loop',
        label: segment.nodeId,
        path: loopKey,
        stepId,
        status: 'idle',
      }));
      const passKey = `${loopKey}${RUN_STEP_PASS_SEP}${segment.iteration}`;
      // Passes order by their pass number, which is the one index that means
      // the same thing to every row inside them — rows for pass 1 and pass 0
      // can and do arrive in either order.
      parent = ensureChild(parent, passKey, segment.iteration, 'iteration', () => ({
        id: passKey,
        kind: 'iteration',
        // One-based, because "Pass 1" is what a person counts. The zero-based
        // index stays on `iterationIndex` for anything matching the wire.
        label: `Pass ${(segment.iteration as number) + 1}`,
        path: passKey,
        iterationIndex: segment.iteration,
        status: 'idle',
      }));
      prefix = `${passKey}${RUN_STEP_PATH_SEP}`;
    } else {
      const selfKey = prefix + segment.nodeId;
      // Only the node's *own* row carries an index it may be ordered by. An
      // ancestor visit passes none — its `step_index` counts steps in a scope
      // one level down.
      const order = last ? step.step_index : undefined;
      parent = ensureChild(parent, selfKey, order, last ? 'step' : 'subrun', () => ({
        id: selfKey,
        kind: last ? 'step' : 'subrun',
        label: segment.nodeId,
        path: selfKey,
        stepId,
        status: 'idle',
      }));
      prefix = `${selfKey}${RUN_STEP_PATH_SEP}`;
    }

    if (last) fillFromStep(parent.node, step, describe, previousVariables);
  });
}

/** How strongly a kind describes a node. A visit may raise a node's kind but
 *  never lower it — see `placeStep`. `iteration` is its own peak: a pass is
 *  only ever reached as a pass. */
const KIND_RANK: Record<RunNodeKind, number> = {
  run: 4,
  loop: 3,
  iteration: 3,
  subrun: 2,
  step: 1,
  // Never reached: `never-ran` rows are folded in after the build, by
  // `withSkippedSteps`, precisely because no row ever promotes into one.
  'never-ran': 0,
};

function ensureChild(
  parent: Building,
  key: string,
  order: number | undefined,
  kind: RunNodeKind,
  create: () => RunNode,
): Building {
  const existing = parent.children.get(key);
  if (existing) {
    // The first real index wins and is never lowered by a later visit: the only
    // visit that carries one is the node's own row, and there is exactly one of
    // those.
    if (existing.order === undefined) existing.order = order;
    if (KIND_RANK[kind] > KIND_RANK[existing.node.kind]) existing.node.kind = kind;
    return existing;
  }
  const made = makeBuilding(create(), order);
  parent.children.set(key, made);
  return made;
}

/** Copy a row's own measurements onto its node. Only the fields the row
 *  actually carries — an absent count stays absent, so the rollup below can
 *  still tell "unmeasured" from "zero". */
function fillFromStep(
  node: RunNode,
  step: StepOut,
  describe?: DescribeStep,
  previousVariables?: ReadonlyMap<string, Record<string, unknown>>,
): void {
  node.status = toRunStatus(step.status);
  /* Named from the row that ran, not from the path: only a row carries a
     `node_type`, which is the key the manifest is found by. That is also why a
     group reached solely as somebody's ancestor stays technically named until
     its own row lands — it has nothing to look itself up with, and printing a
     child's name on a parent would be worse than printing the id. */
  node.nodeType = step.node_type;
  const said = describe?.({ nodeId: node.label, nodeType: step.node_type });
  if (said?.name) node.displayName = said.name;
  if (said?.description) node.description = said.description;
  if (step.duration_ms !== null) node.durationMs = step.duration_ms;
  if (step.items_in !== null) node.itemsIn = step.items_in;
  if (step.items_out !== null) node.itemsOut = step.items_out;
  if (step.ports !== null) node.ports = step.ports;
  if (step.error !== null) node.error = step.error;
  if (step.output_ref !== null) node.outputRef = step.output_ref;
  const preview = outputPreviewLine(step.output_preview);
  if (preview) node.outputPreview = preview;
  /* Not guarded on `!== null` like the fields around it: the server sends
     numbers here, never nulls, and a row that spent nothing sends zeros. */
  node.tokensIn = step.tokens_in;
  node.tokensOut = step.tokens_out;
  /* `cost_usd` *is* nullable, unlike the counts above: a step whose
     model nothing could price reports no cost rather than a zero. `undefined`
     keeps it out of the sums; `costSource` is what carries the reason. */
  node.costUsd = step.cost_usd ?? undefined;
  node.costSource = step.cost_source;
  if (step.origin === 'pinned') node.pinned = true;
  if (step.source) {
    node.reuse = {
      source: step.source,
      ...(step.source_run_id ? { fromRunId: step.source_run_id } : {}),
      ...(step.stale ? { stale: true } : {}),
    };
  }
  if (step.model !== null) node.model = step.model;
  if (step.provider !== null) node.provider = step.provider;
  if (step.started_at !== null) node.startedAt = step.started_at;
  if (step.finished_at !== null) node.finishedAt = step.finished_at;
  /* Absent stays absent, like the counts above: `null` is *never captured* and
     `{}` is a flow with no variables, and the Values view has a different
     sentence for each. */
  if (step.variables !== null) {
    node.variables = step.variables;
    const before = previousVariables?.get(step.node_id as string);
    if (before !== undefined) node.variablesBefore = before;
  }
  /* Same rule again, and the same reason: `null` is a Set node that could not
     have printed, `[]` is a Code node that did not. */
  if (step.logs !== null && step.logs !== undefined) node.logs = step.logs;
  if (step.findings !== null && step.findings !== undefined) node.findings = step.findings;
}

/**
 * Order the children by when they ran and roll the subtree up into its parent.
 *
 * Order is the row's own `step_index` within its own scope, never wall-clock
 * and never a sort the user picked: the tree's order *is* execution order, and
 * re-sorting it destroys the nesting that is the point of drawing it. A node
 * with no row yet sorts last among its siblings and keeps first-appearance
 * order against other such nodes — see `Building`.
 */
function finalize(building: Building): Building {
  const children = [...building.children.values()]
    .sort((a, b) => (a.order ?? Infinity) - (b.order ?? Infinity) || a.seq - b.seq)
    .map(finalize);
  if (children.length === 0) return building;

  building.node.children = children.map((child) => child.node);
  const statuses = children.map((child) => child.node.status);
  // A group row shows the worst of itself and everything under it. A sub-flow's
  // invoking step succeeds when the sub-flow does, so without the rollup a
  // failure inside it would be invisible until someone expanded the row —
  // which is the flat list's failure, reproduced with indentation.
  building.node.status = worstStatus([building.node.status, ...statuses]);
  if (building.node.durationMs === undefined) {
    building.node.durationMs = sumDefined(children.map((child) => child.node.durationMs));
  }
  // Counts roll up only where the group has none of its own. A sub-flow's
  // invoking step reports what it handed back to *this* flow, which is the
  // honest number for that row — summing its children would count the items
  // that moved between the child flow's steps as though they had all arrived
  // here.
  if (building.node.itemsIn === undefined && building.node.itemsOut === undefined) {
    building.node.itemsIn = sumDefined(children.map((child) => child.node.itemsIn));
    building.node.itemsOut = sumDefined(children.map((child) => child.node.itemsOut));
  }
  /* Usage rolls up **including the group's own row**, where the counts
     above roll up only in its absence — see `RunNode.costUsd` for why the two
     rules differ. A sub-flow's invoking row spent nothing itself and the steps
     under it spent everything, so `own + subtree` is the only sum that answers
     "what did this cost". */
  building.node.tokensIn = sumDefined([
    building.node.tokensIn,
    ...children.map((child) => child.node.tokensIn),
  ]);
  building.node.tokensOut = sumDefined([
    building.node.tokensOut,
    ...children.map((child) => child.node.tokensOut),
  ]);
  building.node.costUsd = sumDefined([
    building.node.costUsd,
    ...children.map((child) => child.node.costUsd),
  ]);
  building.node.costSource = weakestCostSource([
    building.node.costSource ?? null,
    ...children.map((child) => child.node.costSource ?? null),
  ]);
  building.node.model = unanimous([
    building.node.model,
    ...children.map((child) => child.node.model),
  ]);
  building.node.provider = unanimous([
    building.node.provider,
    ...children.map((child) => child.node.provider),
  ]);
  return building;
}

/**
 * The deepest failing node, for **Jump to failure** and for auto-expand.
 *
 * Deepest, not first: a failed sub-flow row and the step inside it that
 * actually threw are both `failed`, and landing on the parent tells the user
 * only what they already knew from the root.
 */
export function deepestFailure(root: RunNode): RunNode | undefined {
  if (root.status !== 'failed') return undefined;
  const failedChild = root.children?.find((child) => child.status === 'failed');
  return failedChild ? (deepestFailure(failedChild) ?? failedChild) : root;
}

/**
 * A row's neighbours — **its siblings, not the run's top-level steps.**
 *
 * The walk (`‹ Fetch orders · Step 4 of 6 · Score risk ›`) has to answer
 * "next what?", and the answer depends on where the row sits: the step after a
 * top-level step is the run's next step, but the pass after `Pass 1` is `Pass 2`
 * **of the same loop** — not whatever follows the loop. The prototype's own note
 * records getting this wrong and telling Pass 1 it was the last step of the run.
 *
 * Matched on `id`, which is unique across the tree by construction (it is the
 * React key and the expand-state key). The prototype matched on `label`, which a
 * step inside a sub-flow can share with a top-level one.
 *
 * `null` when the node is not in this tree at all — a focus held across a
 * refetch that dropped it — so a caller draws no walk rather than a wrong one.
 */
export interface Siblings {
  /** The rows at this node's level, in execution order. */
  list: readonly RunNode[];
  /** Where the node sits in `list`. `-1` for the run root, which has no
   *  siblings — the root is the level, not a row on one. */
  index: number;
  /** The row's parent: `null` for the run root, and the root itself for a
   *  top-level step. That is what lets a caller say "Step 4 of 6" where the
   *  parent is the run and "2 of 3 inside “For each order”" where it is not. */
  parent: RunNode | null;
}

export function siblingsOf(root: RunNode, node: RunNode): Siblings | null {
  if (node.id === root.id) return { list: root.children ?? [], index: -1, parent: null };
  const walk = (parent: RunNode): Siblings | null => {
    const children = parent.children ?? [];
    const index = children.findIndex((child) => child.id === node.id);
    if (index >= 0) return { list: children, index, parent };
    for (const child of children) {
      const hit = walk(child);
      if (hit) return hit;
    }
    return null;
  };
  return walk(root);
}

/**
 * Every ancestor id of a node, root first — what has to be expanded to reveal
 * it, for auto-expand-to-failure and for revealing a canvas selection's row.
 *
 * A loop pass contributes **two** ancestors, not one (`batch` then `batch:3`),
 * because the tree splits the loop from its passes. Slicing the path on dots
 * alone would skip the loop row and leave the pass hidden under a collapsed
 * parent — the bug this function exists to not have.
 */
export function ancestorIds(path: string): string[] {
  const ids: string[] = [''];
  let prefix = '';
  const segments = parsePath(path);
  segments.forEach((segment, depth) => {
    const last = depth === segments.length - 1;
    const nodeKey = prefix + segment.nodeId;
    if (!last) ids.push(nodeKey);
    if (segment.iteration !== undefined) {
      // The loop is an ancestor of the pass even when the pass is the target.
      if (last) ids.push(nodeKey);
      const passKey = `${nodeKey}${RUN_STEP_PASS_SEP}${segment.iteration}`;
      if (!last) ids.push(passKey);
      prefix = `${passKey}${RUN_STEP_PATH_SEP}`;
    } else {
      prefix = `${nodeKey}${RUN_STEP_PATH_SEP}`;
    }
  });
  return ids;
}

/**
 * Fold in the steps that never ran.
 *
 * The rows come from `run-graph`'s `skippedStepRows`, which is the same walk
 * the canvas already paints from: the tree does not re-decide what was
 * skipped, it renders a verdict that has already been reached. Anything else
 * is two implementations of one rule, which is exactly how the tiles and the
 * edges came to disagree about a run before.
 *
 * **Placement is deterministic, and it has to be**: a synthesised row has no
 * `step_index`, so it cannot be left to a sort over a key it does not have.
 * Each one goes immediately after the *last* row belonging to the step that
 * decided against it — which is where the reader's eye already is when they ask
 * why the flow stopped there. A row whose `because` names nothing on this level
 * goes last, in a stable order, rather than being dropped: it is still true.
 *
 * Top level only. A skipped step inside a sub-flow would need that child flow's
 * definition at the version it ran, which the editor does not hold — see the
 * caller's version guard for the same reasoning one level up.
 */
export function withSkippedSteps(
  root: RunNode,
  rows: readonly { nodeId: string; because: readonly string[] }[],
  /**
   * for the rows nobody recorded. A synthesised row is a step like any
   * other to a reader, and one called `refuse` in a tree of *Start · Greet ·
   * Gate · Pay* is the exact inconsistency plain-language labels exist to remove.
   *
   * Narrower than `DescribeStep` on purpose: that takes a node *type*, and a
   * step the run never reached has no `run_steps` row to carry one. The id is
   * all there is, which is enough for the name and not for a description — and
   * a never-ran row has `skippedBecause`, which says more than a type's
   * one-liner would.
   */
  nameOf?: (nodeId: string) => string | undefined,
): RunNode {
  if (rows.length === 0) return root;
  const children = root.children ?? [];
  // A node that already has a row is not missing — the caller filters on the
  // run's facts, but the tree is the authority on what it drew.
  const drawn = new Set(children.map((child) => child.stepId ?? child.path));
  const missing = rows.filter((row) => !drawn.has(row.nodeId));
  if (missing.length === 0) return root;

  const made = new Map<string, RunNode>(
    missing.map((row) => [
      row.nodeId,
      {
        id: row.nodeId,
        kind: 'never-ran' as const,
        label: row.nodeId,
        displayName: nameOf?.(row.nodeId),
        path: row.nodeId,
        stepId: row.nodeId,
        status: 'skipped' as const,
        /* Named the same way, and for the same reason: the pane's sentence
           reads *"Decline never ran — Gate sent nothing this way"*, and half of
           that in human words and half in node ids is worse than either. The
           only reader of this field is that sentence. */
        skippedBecause: row.because.map((id) => nameOf?.(id) ?? id),
      },
    ]),
  );

  /* Which anchor each row follows: the last of its `because` steps to appear
     in the tree, because that is the row after which the branch was decided. */
  const anchoredAt = new Map<number, string[]>();
  const orphans: string[] = [];
  for (const row of missing) {
    let at = -1;
    for (const source of row.because) {
      const index = children.findIndex((child) => child.stepId === source);
      if (index > at) at = index;
    }
    if (at < 0) orphans.push(row.nodeId);
    else anchoredAt.set(at, [...(anchoredAt.get(at) ?? []), row.nodeId]);
  }

  const next: RunNode[] = [];
  children.forEach((child, index) => {
    next.push(child);
    for (const id of anchoredAt.get(index) ?? []) next.push(made.get(id) as RunNode);
  });
  for (const id of orphans) next.push(made.get(id) as RunNode);

  /* The root's own status is deliberately **not** re-rolled. `skipped` ranks
     below `failed` and above `succeeded`, so folding these in would turn a run
     that succeeded down one branch into a run reported as skipped — a branch
     not taken is how a conditional works, not an outcome. */
  return { ...root, children: next };
}
