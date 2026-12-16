/**
 * One turn of a crew run as a step tree:
 * the turn, then each thing the lead did in order, with a delegation's member
 * steps indented under it. The left pane lists these and the inspector shows
 * the selected one.
 *
 * Built on `traceItems`, so a delegation's grouping (on `delegation_id`) and a
 * tool call's pairing with its result are the trace's own, not a second
 * reading of the same events. Guardrail decisions are not steps: they stay in
 * the turn's checks. A member's returned result is not a step either: it is the
 * delegation's output, so it moves onto the delegation's node.
 */

import type { RunEventOut } from '../../lib/api/flows';
import { isTraceCheckError } from '../../lib/api/guardrails';
import { splitChecks, type ToolCall } from './trace-shape';
import { pairItems, traceItems, type TraceItem } from './AgentTracePanel';

export type StepKind = 'turn' | 'call' | 'tool' | 'delegation' | 'said' | 'think' | 'other';

export interface StepNode {
  /** Stable within a run: `turn`, or the seq of the event the step starts at. */
  id: string;
  kind: StepKind;
  /** 0 for the turn, 1 for the lead's steps, 2 for a member's. */
  depth: 0 | 1 | 2;
  /** The turn's own name, `Turn 2`, once the host knows its place in the
   *  conversation. Without one the turn is `This turn`. */
  label?: string;
  /** Who did it: `null` is the lead. A delegation's is the member it asked. */
  member: string | null;
  /** The event for a model call, a thought, a reply, or anything else. */
  event?: RunEventOut;
  /** A tool step: the call and the result that answered it. */
  call?: ToolCall;
  /** A delegation step. */
  delegation?: {
    act: RunEventOut;
    /** What the member handed back; `null` while out, or never. */
    result: RunEventOut | null;
    open: boolean;
    stepCount: number;
  };
}

export interface TurnTree {
  nodes: StepNode[];
  /** The turn's guardrail decisions, shown on the turn. */
  checks: RunEventOut[];
  /** What the person said: the turn's first `human_message`. */
  asked: RunEventOut | null;
}

function callIdOf(event: RunEventOut): string | null {
  const value = event.payload.call_id;
  return typeof value === 'string' && value ? value : null;
}

function nodeOfEvent(event: RunEventOut, depth: 1 | 2): StepNode | null {
  const base = { id: String(event.seq), depth, member: event.member, event };
  switch (event.event) {
    case 'llm_call':
      return { ...base, kind: 'call' };
    case 'think':
      return { ...base, kind: event.payload.said === true ? 'said' : 'think' };
    case 'act':
      // An act with no call id was never paired: still a step, with no result.
      if (event.payload.act_type === 'delegate') {
        return {
          ...base,
          kind: 'delegation',
          member: String(event.payload.target ?? '') || null,
          delegation: { act: event, result: null, open: false, stepCount: 0 },
        };
      }
      return { ...base, kind: 'tool', call: { act: event, result: null } };
    case 'observe':
    case 'awaiting_human':
    case 'human_message':
      return { ...base, kind: 'other' };
    default:
      return null;
  }
}

function nodeOfItem(item: TraceItem, depth: 1 | 2): StepNode | null {
  if (item.kind === 'tool') {
    return {
      id: String(item.call.act.seq),
      kind: 'tool',
      depth,
      member: item.call.act.member,
      call: item.call,
    };
  }
  if (item.kind === 'event') return nodeOfEvent(item.event, depth);
  return null;
}

/** The tree with its turn named by its place in the conversation. */
export function numberedTree(tree: TurnTree, number: number | null): TurnTree {
  if (number === null) return tree;
  return {
    ...tree,
    nodes: tree.nodes.map((node) =>
      node.kind === 'turn' ? { ...node, label: `Turn ${number}` } : node,
    ),
  };
}

export function turnTree(events: readonly RunEventOut[]): TurnTree {
  const { checks, rest } = splitChecks(events);
  const asked = rest.find((event) => event.event === 'human_message') ?? null;
  const top = traceItems(rest);
  // A delegation's result is the observe whose call id is the delegation's.
  const results = new Map<string, RunEventOut>();
  for (const item of top) {
    if (item.kind === 'event' && item.event.event === 'observe') {
      const id = callIdOf(item.event);
      if (id) results.set(id, item.event);
    }
  }
  const delegated = new Set(
    top.flatMap((item) => (item.kind === 'delegation' ? [callIdOf(item.act) ?? ''] : [])),
  );

  const nodes: StepNode[] = [{ id: 'turn', kind: 'turn', depth: 0, member: null }];
  for (const item of top) {
    if (item.kind === 'delegation') {
      const callId = callIdOf(item.act) ?? '';
      nodes.push({
        id: String(item.act.seq),
        kind: 'delegation',
        depth: 1,
        member: String(item.act.payload.target ?? '') || null,
        delegation: {
          act: item.act,
          result: results.get(callId) ?? null,
          open: item.open,
          stepCount: item.steps.length,
        },
      });
      const steps = pairItems(item.steps.map((event) => ({ kind: 'event' as const, event })));
      for (const step of steps) {
        const node = nodeOfItem(step, 2);
        if (node) nodes.push(node);
      }
      continue;
    }
    if (item.kind === 'event' && item.event === asked) continue;
    if (item.kind === 'event' && item.event.event === 'observe') {
      const id = callIdOf(item.event);
      if (id && delegated.has(id)) continue;
    }
    const node = nodeOfItem(item, 1);
    if (node) nodes.push(node);
  }
  return { nodes, checks, asked };
}

/** The same agent's model call before this one, for "new since the previous
 *  call". `null` for its first. */
export function previousCall(nodes: readonly StepNode[], node: StepNode): StepNode | null {
  if (node.kind !== 'call') return null;
  const index = nodes.indexOf(node);
  for (let i = index - 1; i >= 0; i -= 1) {
    const other = nodes[i];
    if (other.kind === 'call' && other.member === node.member) return other;
  }
  return null;
}

/** Where a failed run stopped: the last delegation that never came back. */
export function openingStep(nodes: readonly StepNode[], runStatus: string): string {
  if (runStatus !== 'failed') return 'turn';
  const open = [...nodes].reverse().find((node) => node.delegation?.open);
  return open?.id ?? 'turn';
}

/** When an event happened: its own `ts`, which the worker stamps as it
 *  happens. `created_at` is when the row was written, and a segment's events
 *  are written together, so a tool's act and result can share one. */
export function eventTime(event: RunEventOut): string {
  const ts = event.payload.ts;
  return typeof ts === 'string' && ts ? ts : event.created_at;
}

/** A step's duration in ms, when its events say: a model call's own, a tool's
 *  act-to-result, a delegation's ask-to-return. */
export function stepDuration(node: StepNode): number | null {
  if (node.kind === 'call') {
    const ms = node.event?.payload.duration_ms;
    return typeof ms === 'number' ? ms : null;
  }
  const span = (from: RunEventOut, to: RunEventOut | null | undefined) => {
    if (!to) return null;
    const ms = Date.parse(eventTime(to)) - Date.parse(eventTime(from));
    return Number.isFinite(ms) && ms >= 0 ? ms : null;
  };
  if (node.kind === 'tool' && node.call) return span(node.call.act, node.call.result);
  if (node.kind === 'delegation' && node.delegation) {
    return span(node.delegation.act, node.delegation.result);
  }
  return null;
}

/** A model call's tokens, in and out together. */
export function callTokens(node: StepNode): number {
  const payload = node.event?.payload ?? {};
  const n = (value: unknown) => (typeof value === 'number' ? value : 0);
  return n(payload.tokens_in) + n(payload.tokens_out);
}

/** When a step ran, in epoch ms, or `null` when its events don't say. A
 *  model call's event is stamped as the call returns, so it started
 *  `duration_ms` earlier; a tool or a delegation runs from its act to the
 *  event that answered it. */
export function stepSpan(node: StepNode): { start: number; end: number } | null {
  const at = (event: RunEventOut | null | undefined) => {
    const ms = event ? Date.parse(eventTime(event)) : NaN;
    return Number.isFinite(ms) ? ms : null;
  };
  const took = stepDuration(node);
  if (took === null) return null;
  if (node.kind === 'call') {
    const end = at(node.event);
    return end === null ? null : { start: end - took, end };
  }
  const start = at(node.kind === 'tool' ? node.call?.act : node.delegation?.act);
  return start === null ? null : { start, end: start + took };
}

/** One bar of a turn's "where the time went", as fractions of the turn. */
export interface TimelineBar {
  id: string;
  label: string;
  kind: StepKind;
  /** 1 for the lead's steps, 2 for a member's (drawn inside its delegation). */
  depth: 1 | 2;
  /** Where the bar starts and how long it is, each 0–1 of the turn. */
  offset: number;
  width: number;
  ms: number;
  /** A tool or a delegation nothing answered: drawn to the turn's last
   *  event, since it was out at least that long. */
  open: boolean;
}

/** Every time a turn's events say anything happened, in epoch ms. */
function eventTimes(tree: TurnTree): number[] {
  const events = tree.nodes.flatMap((node) => [
    node.event,
    node.call?.act,
    node.call?.result,
    node.delegation?.act,
    node.delegation?.result,
  ]);
  return [tree.asked, ...events].flatMap((event) => {
    const ms = event ? Date.parse(eventTime(event)) : NaN;
    return Number.isFinite(ms) ? [ms] : [];
  });
}

/** When an unanswered tool or delegation was started, or `null`. */
function openStart(node: StepNode): number | null {
  const act =
    node.kind === 'tool' && node.call && !node.call.result
      ? node.call.act
      : node.kind === 'delegation' && node.delegation && !node.delegation.result
        ? node.delegation.act
        : null;
  const ms = act ? Date.parse(eventTime(act)) : NaN;
  return Number.isFinite(ms) ? ms : null;
}

/**
 * The turn's steps laid out on its span: from the person's message, or the
 * first step when that wasn't stored, to the last thing that happened. The
 * lead's steps (its model calls, its tools, the members it asked) and,
 * each member's own steps after the delegation they sit inside, in the tree's
 * order. A step nothing answered runs to the turn's end. Empty when nothing
 * has a span.
 */
export function turnTimeline(tree: TurnTree): TimelineBar[] {
  const spans = tree.nodes.flatMap((node) => {
    if (node.depth === 0) return [];
    const span = stepSpan(node);
    if (span) return [{ node, depth: node.depth, ...span, open: false }];
    const start = openStart(node);
    return start === null ? [] : [{ node, depth: node.depth, start, end: start, open: true }];
  });
  if (spans.length === 0) return [];
  const times = eventTimes(tree);
  const first = Math.min(...spans.map((span) => span.start));
  const asked = tree.asked ? Date.parse(eventTime(tree.asked)) : NaN;
  const from = Number.isFinite(asked) ? Math.min(asked, first) : first;
  const to = Math.max(...spans.map((span) => span.end), ...times);
  const total = Math.max(to - from, 1);
  return spans.map(({ node, depth, start, end, open }) => {
    const stop = open ? to : end;
    return {
      id: node.id,
      label: stepTitle(node),
      kind: node.kind,
      depth,
      offset: (start - from) / total,
      width: (stop - start) / total,
      ms: stop - start,
      open,
    };
  });
}

/** Below this share of the turn a step is not drawn on a crew's timeline: a
 *  long turn has hundreds of quick steps, and the question is where the time
 *  went. Shared by the inspector's "Where the time went" and the run page's
 *  Timing view, so the two drop the same steps. */
export const TIMELINE_MIN_SHARE = 0.01;

/** The share of the turn (0–1) no step of the lead's covers: waiting
 *  before the first step, between steps, and after the last. */
export function idleShare(bars: readonly TimelineBar[]): number {
  const lead = bars
    .filter((bar) => bar.depth === 1)
    .map((bar) => [bar.offset, bar.offset + bar.width] as const)
    .sort((a, b) => a[0] - b[0]);
  if (lead.length === 0) return 0;
  let covered = 0;
  let [from, to] = lead[0];
  for (const [start, end] of lead.slice(1)) {
    if (start > to) {
      covered += to - from;
      [from, to] = [start, end];
    } else {
      to = Math.max(to, end);
    }
  }
  covered += to - from;
  return Math.max(0, 1 - covered);
}

/** A step's name, as the tree and the inspector's heading both say it. */
export function stepTitle(node: StepNode): string {
  const who = node.member ?? 'lead';
  switch (node.kind) {
    case 'turn':
      return node.label ?? 'This turn';
    case 'call':
      return `Model call · ${who}`;
    case 'tool':
      return String(node.call?.act.payload.target ?? 'Tool');
    case 'delegation':
      return `Asked ${node.member ?? 'a member'}`;
    case 'said':
      return node.member ? `${node.member} said` : 'Reply';
    case 'think':
      return node.member ? `${node.member} thought` : 'Thought';
    default:
      if (node.event?.event === 'awaiting_human') return 'Waited for a person';
      if (node.event?.event === 'human_message') return 'A person replied';
      return 'Result';
  }
}

/** Where a step sits: `Turn › lead › Fact Checker`. */
export function stepPath(node: StepNode): string {
  // The turn is the root: its heading already names it, and a path of one
  // word under it ("Turn 2", then "Turn") only repeated it.
  if (node.kind === 'turn') return '';
  const owner = node.depth === 2 || node.kind === 'delegation' ? node.member : null;
  return owner ? `Turn › lead › ${owner}` : 'Turn › lead';
}

/** What the lead said to the person last in this turn (the `said` think), or
 *  `null` for a run from before it was stored. */
export function turnReply(tree: TurnTree): string | null {
  const said = [...tree.nodes].reverse().find((node) => node.kind === 'said' && !node.member);
  const text = said?.event?.payload.summary;
  return typeof text === 'string' && text ? text : null;
}

/** A turn's strip, as far as its events say: who was asked, which tools
 *  ran (each once, in first-use order), and what the checks did. Tokens and
 *  time are the run row's, which has them without the events. */
export interface TurnStrip {
  members: string[];
  tools: string[];
  checksActed: number;
  checksErrored: number;
}

export function turnStrip(tree: TurnTree): TurnStrip {
  const members: string[] = [];
  const tools: string[] = [];
  for (const node of tree.nodes) {
    if (node.kind === 'delegation' && node.member && !members.includes(node.member)) {
      members.push(node.member);
    }
    const tool = node.kind === 'tool' ? String(node.call?.act.payload.target ?? '') : '';
    if (tool && !tools.includes(tool)) tools.push(tool);
  }
  // A check that errored did not act (the "couldn't run").
  const errored = tree.checks.filter((check) => isTraceCheckError(check.payload)).length;
  return { members, tools, checksActed: tree.checks.length - errored, checksErrored: errored };
}

/**
 * (decision 3): what a crew run counts as a step: the work rows of its step
 * tree, at every depth (each model call, each delegation, each tool call).
 * Not its thoughts and replies, which are what the work said, and not its
 * `run_steps` rows, which are one usage row per agent and counted "4" over a
 * tree of eight. The server stores the same count on the run when it ends
 * (`runs.crew_step_count`), so the list, the hero and the tree agree.
 */
export const CREW_STEP_KINDS: ReadonlySet<StepKind> = new Set(['call', 'delegation', 'tool']);

/** A crew step as a hero track segment: done, still out, or never answered. */
export function crewStepSegments(
  tree: TurnTree,
  runStatus: string,
): { id: string; name: string; state: 'succeeded' | 'running' | 'failed' | 'cancelled' }[] {
  const moving = ['queued', 'running', 'awaiting_human'].includes(runStatus);
  const unanswered = moving ? 'running' : runStatus === 'cancelled' ? 'cancelled' : 'failed';
  return tree.nodes
    .filter((node) => CREW_STEP_KINDS.has(node.kind))
    .map((node) => {
      const out =
        (node.kind === 'delegation' && node.delegation?.open === true) ||
        (node.kind === 'tool' && node.call?.result === null);
      return { id: node.id, name: stepTitle(node), state: out ? unanswered : 'succeeded' };
    });
}
