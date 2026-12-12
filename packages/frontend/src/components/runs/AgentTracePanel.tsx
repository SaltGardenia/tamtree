/**
 * "What the agent did" (OB-T6) — the persisted §17.4 trace for one step,
 * rendered as the iteration story the chat surface already tells: a thought,
 * the tool or teammate it reached for, what came back, and any guardrail that
 * fired along the way.
 *
 * The events are fetched **once per run** and filtered here. A run's trace is
 * one cursor-paged list, and a step is a slice of it; refetching per step would
 * turn opening four steps into four round trips for the same rows.
 *
 * A crew member's own steps (CE1) carry the `delegation_id` of the lead's
 * `task` call they ran inside, and are grouped under that delegation's row —
 * collapsed, because the lead's story is what most people came for. Parallel
 * delegations each keep their own group.
 *
 * Guardrail decisions (one per model call a check acted on) arrive in bursts:
 * a research crew reading search results can trip the same check twenty times
 * in a minute. A run of them that a reader could not tell apart — same check,
 * same outcome, same member — collapses into one row with a count, expandable
 * to each decision, the way the Trust Centre's activity log does (C5). Each
 * says what the check did in plain words, not the detector's slug.
 *
 * Readability (crew-trace-readable): a tool call and its result are **one row**
 * (`pairToolCalls`) that says what was fetched and how it went, and opens to
 * the result as text; long reasoning and results are clamped with Show more,
 * never cut by the page; and checks are lifted out of the story into one
 * summary at the top of the section (`ChecksSummary`). The shaping rules live
 * in `trace-shape.ts`.
 *
 * Two absences are normal and neither is an error:
 *  - a run from before this feature shipped has no events at all;
 *  - a workspace with prompt capture off has no `llm_call` rows, so the prompt
 *    viewer offers the setting rather than pretending something broke.
 */

import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, Check, Loader2, ShieldCheck, X } from 'lucide-react';
import { createContext, useContext, useState, type ReactNode } from 'react';
import { Link } from 'react-router';

import { Disclosure } from '../ui/disclosure';
import { ExpandableText } from '../ui/expandable-text';
import { IconChip } from '../ui/icon-chip';
import { LogBlock } from '../ui/log-block';
import { RetrievalCard } from '../knowledge/RetrievalCard';
import { getRunEventPayload, type RunEventOut, type StepOut } from '../../lib/flows';
import { retrievalHeadline, retrievalOf } from '../../lib/retrieval';
import {
  actionOutcome,
  actionTone,
  detectorCopy,
  detectorErrorSentence,
  directionLabel,
  isTraceCheckError,
  parseRedaction,
  redactionSentence,
  totalRedaction,
  traceCheckHeadline,
} from '../../lib/guardrails';
import { detectorIcon } from '../../lib/icons';
import { getObservabilityConfig } from '../../lib/observability';
import { formatDuration, formatTokens, formatUsd } from '../../lib/format';
import { cn } from '../../lib/utils';
import {
  groupChecks,
  pairToolCalls,
  readToolResult,
  shortUrl,
  splitChecks,
  toolCallsOf,
  type ToolCall,
} from './trace-shape';
import { Timestamp } from '../ui';

/**
 * Does a step of this **type** have agent internals worth a trace panel?
 *
 * Takes the type rather than the row (Bucket 2, B5). The editor's drawer has no
 * `StepOut` — its model is the run tree, whose `RunNode.nodeType` is the same
 * string off the same row — so a predicate over `StepOut` could only ever have
 * served `/runs/:id`, which is how one gap analysis's central finding (two
 * renderings of one run drift) reproduces itself. `undefined` is a row whose
 * own `run_steps` row has not landed, or a `never-ran` row that has none: no
 * type, no claim.
 */
export function hasAgentTrace(nodeType: string | undefined): boolean {
  if (!nodeType) return false;
  return nodeType.startsWith('crew.') || nodeType === 'tamtree.agent';
}

/**
 * Did this run work as one conversation rather than as steps?
 *
 * A crew segment writes no `StepRecord` of its own, but it does write
 * bookkeeping rows: the lead's `crew-usage:<seq>` per turn, a member's
 * `crew-usage:m:…`, a `delegate:…` per hand-off and the member's own tool
 * steps. Their Agent view shows only their own model calls, so the run is a
 * conversation whatever its rows. Two signals say so: crew events
 * (`step_id: "crew"`), or the lead's top-level `crew-usage:<seq>` row, which
 * a workflow never has (a crew nested as a node qualifies it, `c.crew-usage:0`).
 * The row is the one to trust — a crew's events can carry no step id at all.
 * One rule, shared by `/runs/:id` and the conversation's turn pane, so the
 * two cannot disagree about which runs get a transcript.
 */
const CREW_LEAD_ROW = /^crew-usage:\d+$/;

export function isConversationRun(
  steps: readonly { node_id: string | null }[],
  events: readonly RunEventOut[],
): boolean {
  if (events.length === 0) return false;
  return (
    steps.length === 0 ||
    steps.some((step) => CREW_LEAD_ROW.test(step.node_id ?? '')) ||
    events.some((event) => event.step_id === 'crew')
  );
}

/**
 * The events belonging to one step — or, for `stepId: null`, to the whole run.
 *
 * The run-level case is not a convenience: a **crew run records no steps at
 * all** (a crew flow only runs through a conversation, and a crew segment
 * writes no `StepRecord`), so there is no step to hang its trace off and this
 * is the only way its story is reachable.
 *
 * A crew segment's events carry `step_id: "crew"` rather than a node id, so a
 * step with no id match falls back to those rather than showing nothing.
 *
 * The id, not the row (B5). `StepOut.node_id` and `RunNode.path` are the same
 * qualified node id — a sub-flow's steps and a loop's passes namespace theirs
 * with a dot-terminated prefix, and the events are keyed by exactly that — so
 * both surfaces can ask this question with what they already hold.
 */
export function eventsForStep(
  events: readonly RunEventOut[],
  stepId: string | null,
): RunEventOut[] {
  if (stepId === null) return [...events];
  const exact = events.filter((event) => event.step_id === stepId);
  return exact.length > 0 ? exact : events.filter((event) => event.step_id === 'crew');
}

function summaryOf(event: RunEventOut): string {
  const value = event.payload.summary;
  return typeof value === 'string' ? value : '';
}

function stringField(event: RunEventOut, key: string): string | null {
  const value = event.payload[key];
  return typeof value === 'string' && value ? value : null;
}

/** One row of the trace: a lead event, a delegation with its member's steps,
 * or a run of guardrail decisions a reader could not tell apart. */
export type TraceItem =
  | { kind: 'event'; event: RunEventOut }
  | {
      kind: 'delegation';
      act: RunEventOut;
      steps: RunEventOut[];
      /** The member's returned result has not come back yet. */
      open: boolean;
    }
  | { kind: 'guardrails'; events: RunEventOut[] }
  /** A tool call with the result that answered it. */
  | { kind: 'tool'; call: ToolCall };

/** Same check, same outcome, same member: one row, not several. */
function guardrailKey(event: RunEventOut): string | null {
  if (event.event !== 'guardrail') return null;
  return [event.payload.rule, event.payload.action, event.member].map(String).join('\u0000');
}

/**
 * Collapses each run of two or more adjacent, indistinguishable guardrail
 * events into one item. Only adjacent ones: merging across other steps would
 * misplace a decision in the story. Every event stays in exactly one item.
 */
export function collapseGuardrails(items: readonly TraceItem[]): TraceItem[] {
  const out: TraceItem[] = [];
  for (const item of items) {
    const key = item.kind === 'event' ? guardrailKey(item.event) : null;
    const last = out.at(-1);
    const lastKey =
      last?.kind === 'event'
        ? guardrailKey(last.event)
        : last?.kind === 'guardrails'
          ? guardrailKey(last.events[0])
          : null;
    if (key === null || key !== lastKey || item.kind !== 'event') {
      out.push(item);
    } else if (last?.kind === 'guardrails') {
      last.events.push(item.event);
    } else if (last?.kind === 'event') {
      out[out.length - 1] = { kind: 'guardrails', events: [last.event, item.event] };
    }
  }
  return out;
}

/**
 * The trace as rows: each member step moves under the delegation it ran
 * inside. A step whose delegation is not in this slice (an older run's
 * events, or a filtered page) stays where it is rather than vanishing.
 */
export function traceItems(events: readonly RunEventOut[]): TraceItem[] {
  const delegations = new Map<string, Extract<TraceItem, { kind: 'delegation' }>>();
  for (const event of events) {
    const callId = stringField(event, 'call_id');
    if (event.event === 'act' && event.payload.act_type === 'delegate' && callId) {
      delegations.set(callId, { kind: 'delegation', act: event, steps: [], open: true });
    }
  }
  const items: TraceItem[] = [];
  for (const event of events) {
    const callId = stringField(event, 'call_id');
    const group = delegations.get(stringField(event, 'delegation_id') ?? '');
    if (group) {
      group.steps.push(event);
      continue;
    }
    if (event.event === 'act' && callId && delegations.get(callId)?.act === event) {
      items.push(delegations.get(callId)!);
      continue;
    }
    if (event.event === 'observe' && callId && delegations.has(callId)) {
      delegations.get(callId)!.open = false;
    }
    items.push({ kind: 'event', event });
  }
  return pairItems(collapseGuardrails(items));
}

/** `pairToolCalls` over trace items: a tool `act` and its `observe` become one
 *  `tool` item. */
export function pairItems(items: readonly TraceItem[]): TraceItem[] {
  return pairToolCalls(
    items,
    (item) => (item.kind === 'event' ? item.event : null),
    (call): TraceItem => ({ kind: 'tool', call }),
  );
}

export function TraceItemRow({ runId, item }: { runId: string; item: TraceItem }) {
  if (item.kind === 'delegation') return <DelegationRow runId={runId} item={item} />;
  if (item.kind === 'guardrails') return <GuardrailGroupRow events={item.events} />;
  if (item.kind === 'tool') return <ToolCallRow runId={runId} call={item.call} />;
  return <TraceRow runId={runId} event={item.event} />;
}

export function itemKey(item: TraceItem): number {
  if (item.kind === 'delegation') return item.act.seq;
  if (item.kind === 'tool') return item.call.act.seq;
  if (item.kind === 'guardrails') return item.events[0].seq;
  return item.event.seq;
}

/**
 * C4 — a crew run, in parts: the whole conversation, then one part per
 * delegation, which is the crew's unit of work the way a step is a pipeline's.
 *
 * A delegation's part is its member's story whole: the lead asking, the
 * member's own steps, and what came back. `open` is a delegation whose result
 * never returned — still working, or, once the run is over, the one that did
 * not finish. Events carry no failure of their own, so that is the only honest
 * reading of "where did it stop".
 */
export interface CrewPart {
  id: string;
  /** The member asked, or `null` for the whole conversation. */
  member: string | null;
  /** The story, checks lifted out (see `checks`). */
  items: TraceItem[];
  /** This part's guardrail decisions, shown once as a summary. */
  checks: RunEventOut[];
  /** What the member handed back to the lead; `null` while out, or never. */
  result: RunEventOut | null;
  open: boolean;
  /** The member's own steps — what the row counts. */
  stepCount: number;
  /** Its tool calls, and how many of them failed or were blocked. */
  toolCalls: number;
  troubledCalls: number;
}

export function crewParts(events: readonly RunEventOut[]): CrewPart[] {
  const { checks, rest } = splitChecks(events);
  const top = traceItems(rest);
  const parts: CrewPart[] = [
    {
      id: 'whole',
      member: null,
      items: top,
      checks,
      result: null,
      open: false,
      stepCount: 0,
      toolCalls: 0,
      troubledCalls: 0,
    },
  ];
  for (const item of top) {
    if (item.kind !== 'delegation') continue;
    const callId = stringField(item.act, 'call_id');
    const result = top.find(
      (other): other is Extract<TraceItem, { kind: 'event' }> =>
        other.kind === 'event' &&
        other.event.event === 'observe' &&
        stringField(other.event, 'call_id') === callId,
    );
    const steps = pairItems(item.steps.map((event) => ({ kind: 'event' as const, event })));
    const calls = steps.flatMap((step) => (step.kind === 'tool' ? [step.call] : []));
    parts.push({
      id: `delegation:${item.act.seq}`,
      member: String(item.act.payload.target ?? ''),
      items: steps,
      checks: checks.filter(
        (check) => stringField(check, 'delegation_id') === callId,
      ),
      result: result?.event ?? null,
      open: item.open,
      stepCount: item.steps.length,
      toolCalls: calls.length,
      troubledCalls: calls.filter(
        (call) => call.result && readToolResult(summaryOf(call.result)).outcome !== 'ok',
      ).length,
    });
  }
  return parts;
}

function DelegationRow({
  runId,
  item,
}: {
  runId: string;
  item: Extract<TraceItem, { kind: 'delegation' }>;
}) {
  const target = String(item.act.payload.target ?? '');
  const count = item.steps.length;
  const description = item.open
    ? 'Working…'
    : count === 0
      ? 'No steps of its own'
      : `${count} ${count === 1 ? 'step' : 'steps'}`;
  if (count === 0 && !item.open) return <TraceRow runId={runId} event={item.act} />;
  return (
    <Disclosure
      title={
        <>
          Asked <span className="font-mono text-xs text-ink">{target}</span>
        </>
      }
      description={description}
      className="text-sm"
    >
      {count === 0 ? (
        <p className="text-sm text-ink-3">{target} is working…</p>
      ) : (
        <div className="space-y-2">
          {pairItems(
            collapseGuardrails(item.steps.map((event) => ({ kind: 'event', event }))),
          ).map((step) => (
            <TraceItemRow key={itemKey(step)} runId={runId} item={step} />
          ))}
        </div>
      )}
    </Disclosure>
  );
}

/** What one decision did, in plain words: "Hid 1 value (key or token)". */
function guardrailSentence(event: RunEventOut): string | null {
  if (isTraceCheckError(event.payload)) return detectorErrorSentence(String(event.payload.action ?? ''));
  const detail = typeof event.payload.detail === 'string' ? event.payload.detail : null;
  const redaction = parseRedaction(detail);
  return redaction ? redactionSentence(redaction) : detail;
}

function OutcomeBadge({ action, errored = false }: { action: string; errored?: boolean }) {
  return (
    <span
      className={cn(
        'shrink-0 rounded-full px-2 py-0.5 text-xs font-medium',
        actionTone({ action, detector_error: errored }),
      )}
    >
      {errored && action !== 'block' ? 'Not checked' : actionOutcome(action || 'flag')}
    </span>
  );
}

function MemberLabel({ member }: { member: string | null }) {
  if (!member) return null;
  return (
    <span className="mr-1.5 rounded bg-surface-2 px-1.5 py-0.5 text-xs font-semibold text-ink-2">
      {member}
    </span>
  );
}

function GuardrailRow({ event }: { event: RunEventOut }) {
  const rule = String(event.payload.rule ?? '');
  const action = String(event.payload.action ?? '');
  const line = [guardrailSentence(event), directionLabel(event.payload.direction)]
    .filter(Boolean)
    .join(' · ');
  return (
    <div className="flex items-start gap-2.5 rounded border border-line-2 bg-surface px-3 py-2">
      <IconChip icon={detectorIcon(rule)} tone="neutral" size={24} />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium text-ink">
          <MemberLabel member={event.member} />
          {traceCheckHeadline(event.payload)}
        </p>
        {line && <p className="mt-0.5 break-words text-sm text-ink-3">{line}</p>}
      </div>
      <OutcomeBadge action={action} errored={isTraceCheckError(event.payload)} />
    </div>
  );
}

function GuardrailGroupRow({ events }: { events: RunEventOut[] }) {
  const first = events[0];
  const rule = String(first.payload.rule ?? '');
  const action = String(first.payload.action ?? '');
  const total = totalRedaction(events.map((event) => event.payload.detail as string | null));
  const sides = [...new Set(events.map((event) => directionLabel(event.payload.direction)))]
    .filter((side): side is string => side !== null);
  const description = [
    total ? redactionSentence(total) : `${events.length} times`,
    sides.join(' and '),
  ]
    .filter(Boolean)
    .join(' · ');
  return (
    <Disclosure
      icon={detectorIcon(rule)}
      title={
        <span className="flex flex-wrap items-center gap-2">
          <span>
            <MemberLabel member={first.member} />
            {traceCheckHeadline(first.payload)} <span className="text-ink-3">×{events.length}</span>
          </span>
          <OutcomeBadge action={action} errored={isTraceCheckError(first.payload)} />
        </span>
      }
      description={description}
      className="text-sm"
    >
      <p className="text-sm text-ink-3">{detectorCopy(rule).description}</p>
      <ul className="mt-2 divide-y divide-line">
        {events.map((event) => (
          <li key={event.seq} className="flex flex-wrap items-baseline gap-x-2 py-1.5 text-sm">
            <span className="text-ink-2">{guardrailSentence(event) ?? actionOutcome(action)}</span>
            {directionLabel(event.payload.direction) && (
              <span className="text-ink-3">{directionLabel(event.payload.direction)}</span>
            )}
            <span className="ml-auto text-xs tabular-nums text-ink-3">
              <Timestamp iso={event.created_at} />
            </span>
          </li>
        ))}
      </ul>
    </Disclosure>
  );
}

/**
 * Why there is no prompt to look at. Shown two ways: on a recorded call whose
 * body could not be written, and — the common case — under a trace with no
 * model calls at all, because capture-off means the event is never emitted.
 */
export function CaptureOffNote() {
  return (
    <p className="text-sm text-ink-3">
      Prompt capture is off for this workspace — turn it on in{' '}
      <Link to="/settings/observability" className="font-semibold text-brand-ink hover:underline">
        Settings → Observability
      </Link>{' '}
      to see full prompts here.
    </p>
  );
}

/**
 * The model that actually answered, as the run's usage rows record it.
 *
 * An `llm_call` event names the model **profile** and the gateway it went
 * through ("Open router New", `tamtree-litellm`), not the model the provider
 * ran. A crew's `crew.usage` rows carry that one. The lead's rows are
 * `crew-usage:<n>`; a member's end in `:<member>`, before step mode
 * (`crew-usage:<n>:<member>`) and in it (`crew-usage:m:…:<member>`), as
 * `runstore.largest_output_tokens` reads them. Several different models for one
 * agent is no single answer, so it is none.
 */
export function resolvedModel(steps: readonly StepOut[], member: string | null): string | null {
  const models = new Set<string>();
  for (const step of steps) {
    const id = step.node_id;
    if (step.node_type !== 'crew.usage' || !step.model || !id) continue;
    const mine =
      member === null
        ? /^crew-usage:[0-9]+$/.test(id)
        : id.startsWith('crew-usage:') && id.endsWith(`:${member}`);
    if (mine) models.add(step.model);
  }
  return models.size === 1 ? [...models][0] : null;
}

/** The run's step rows, for rows deep in the trace that read them (the model
 *  a call resolved to). Empty where a surface has none to give. */
const RunStepsContext = createContext<readonly StepOut[]>([]);
export const RunStepsProvider = RunStepsContext.Provider;
export const useRunSteps = () => useContext(RunStepsContext);

/** One message of a captured model call: its text, then each tool call it
 *  made (T6a — a turn that only called tools used to read blank). A tool
 *  result is labelled with the tool it answered when the call is in the body. */
export function TranscriptMessage({
  label,
  message,
  toolNames,
}: {
  label: string;
  message: Record<string, unknown>;
  toolNames: ReadonlyMap<string, string>;
}) {
  const calls = toolCallsOf(message);
  const content = message.content;
  const text =
    typeof content === 'string'
      ? content
      : Array.isArray(content) && content.length === 0
        ? ''
        : JSON.stringify(content ?? '', null, 2);
  const answered =
    typeof message.tool_call_id === 'string' ? toolNames.get(message.tool_call_id) : undefined;
  return (
    <div>
      <p className="text-xs font-semibold uppercase tracking-wide text-ink-3">
        {label}
        {answered && <span className="font-mono normal-case tracking-normal"> · {answered}</span>}
      </p>
      {(text || calls.length === 0) && (
        <pre className="overflow-x-auto whitespace-pre-wrap rounded bg-surface px-2 py-1 font-mono text-xs text-ink-2">
          {text}
        </pre>
      )}
      {calls.map((call, index) => (
        <div key={call.id ?? index} className="mt-1 rounded bg-surface px-2 py-1 text-xs text-ink-2">
          <p>
            Called <span className="font-mono text-ink">{call.name}</span>
          </p>
          {call.args && (
            // Pretty-printed, a two-field object is already five lines: six
            // keeps a short call whole (F-T6-3).
            <ExpandableText className="mt-1 font-mono" lines={6} text={call.args} />
          )}
        </div>
      ))}
    </div>
  );
}

function LlmCallRow({ runId, event }: { runId: string; event: RunEventOut }) {
  const steps = useContext(RunStepsContext);
  const [open, setOpen] = useState(false);
  const payload = event.payload as {
    model?: string;
    tokens_in?: number;
    tokens_out?: number;
    cost_usd?: number;
    duration_ms?: number;
    payload_ref?: string | null;
  };
  const body = useQuery({
    queryKey: ['run-event-payload', runId, event.seq],
    queryFn: () => getRunEventPayload(runId, event.seq),
    enabled: open,
  });
  const tokens = (payload.tokens_in ?? 0) + (payload.tokens_out ?? 0);
  // The model that ran first, the profile it was asked for after it; one name
  // when they agree or nothing resolves.
  const ran = resolvedModel(steps, event.member);
  const resolved = ran && payload.model && ran !== payload.model ? ran : null;
  // A tool message names its call by id only; the call is earlier in the body.
  const toolNames = new Map(
    (body.data?.messages ?? [])
      .flatMap((message) => toolCallsOf(message))
      .flatMap((call) => (call.id ? [[call.id, call.name] as const] : [])),
  );

  return (
    <div className="rounded border border-line-2 bg-surface-2 px-3 py-2">
      <div className="flex flex-wrap items-center gap-2 text-sm text-ink-2">
        <span className="font-semibold text-ink">Model call</span>
        {resolved ? (
          <span>
            <span className="font-mono text-xs">{resolved}</span> · {payload.model}
          </span>
        ) : (
          payload.model && <span className="font-mono text-xs">{payload.model}</span>
        )}
        {tokens > 0 && <span className="tabular-nums">{formatTokens(tokens)} tokens</span>}
        {payload.cost_usd != null && payload.cost_usd > 0 && (
          <span className="tabular-nums">{formatUsd(payload.cost_usd)}</span>
        )}
        {payload.duration_ms != null && (
          <span className="tabular-nums">{formatDuration(payload.duration_ms)}</span>
        )}
      </div>
      {payload.payload_ref ? (
        <>
          <button
            type="button"
            onClick={() => setOpen((was) => !was)}
            className="mt-1 text-sm font-semibold text-brand-ink hover:underline"
          >
            {open ? 'Hide prompt & response' : 'View prompt & response'}
          </button>
          {open && (
            <div className="mt-2">
              {body.isPending && <p className="text-sm text-ink-3">Loading…</p>}
              {body.isError && (
                <p className="text-sm text-ink-3">
                  That transcript is no longer stored — trace retention may have removed it.
                </p>
              )}
              {body.data && (
                <div className="space-y-2">
                  {body.data.truncated && (
                    <p className="rounded bg-warn-soft px-2 py-1 text-xs text-warn-ink">
                      This transcript was too long to store in full and has been shortened.
                    </p>
                  )}
                  {body.data.messages.map((message, index) => (
                    <TranscriptMessage
                      key={index}
                      label={String(message.role ?? 'message')}
                      message={message}
                      toolNames={toolNames}
                    />
                  ))}
                  <TranscriptMessage
                    label="Reply"
                    message={body.data.completion}
                    toolNames={toolNames}
                  />
                </div>
              )}
            </div>
          )}
        </>
      ) : (
        <div className="mt-1">
          <CaptureOffNote />
        </div>
      )}
    </div>
  );
}

export function TraceRow({ runId, event }: { runId: string; event: RunEventOut }) {
  const member = event.member;
  const label = member && (
    <span className="mr-1.5 rounded bg-surface-2 px-1.5 py-0.5 text-xs font-semibold text-ink-2">
      {member}
    </span>
  );

  if (event.event === 'llm_call') return <LlmCallRow runId={runId} event={event} />;

  if (event.event === 'think' && event.payload.said === true) {
    // B1: what the agent said, its reply included, reads as speech, not as a
    // thought: without it the trace ended on a model call.
    return (
      <ExpandableText className="px-1 text-sm text-ink" prefix={label} text={summaryOf(event)} />
    );
  }

  if (event.event === 'think') {
    return (
      <ExpandableText
        className="rounded bg-surface-2 px-3 py-2 text-sm text-ink-2"
        prefix={label}
        text={summaryOf(event) || 'Thinking…'}
      />
    );
  }

  if (event.event === 'act') {
    const kind = event.payload.act_type === 'delegate' ? 'Asked' : 'Used';
    const target = String(event.payload.target ?? '');
    const args = argumentsOf(event);
    return (
      <div className="text-sm text-ink-2">
        <p>
          {label}
          {kind} <span className="font-mono text-xs text-ink">{target}</span>
        </p>
        {args && <ArgumentsBlock text={args} />}
      </div>
    );
  }

  if (event.event === 'observe') {
    // A member's returned work (it carries the member, not a delegation of
    // its own) reads as what it is; anything else is a result without its call.
    const returned = Boolean(member) && !stringField(event, 'delegation_id');
    const retrieval = retrievalOf(event.payload);
    if (retrieval && !returned) {
      // 5.6: a search without its call (an Agent step's trace) still reads as one.
      return (
        <div className="border-l-2 border-line-2 pl-2">
          <p className="text-sm text-ink-2">
            {label}
            {retrievalHeadline(retrieval)}
          </p>
          <RetrievalCard digest={retrieval} />
        </div>
      );
    }
    return returned ? (
      <ReturnedBlock event={event} runId={runId} />
    ) : (
      <ResultText
        className="border-l-2 border-line-2 pl-2 text-sm text-ink-3"
        prefix={label}
        summary={summaryOf(event) || 'Got a result back.'}
        runId={runId}
        event={event}
      />
    );
  }

  if (event.event === 'guardrail') return <GuardrailRow event={event} />;

  if (event.event === 'awaiting_human') {
    return (
      <p className="rounded bg-warn-soft px-2 py-1 text-sm font-semibold text-warn-ink">
        {label}Waited for a person
      </p>
    );
  }

  if (event.event === 'human_message') {
    return (
      <p className="rounded bg-surface-2 px-3 py-2 text-sm text-ink-2">
        {label}
        {String(event.payload.content ?? 'A person replied.')}
      </p>
    );
  }

  return null;
}

/** What a tool call was asked (T6b): set only when the workspace captures
 *  model calls, so with capture off the row reads exactly as before. */
export function argumentsOf(act: RunEventOut): string | null {
  const value = act.payload.arguments;
  return typeof value === 'string' && value ? value : null;
}

export function ArgumentsBlock({ text }: { text: string }) {
  return (
    <div className="mb-2 mt-1">
      <p className="text-xs font-semibold uppercase tracking-wide text-ink-3">Asked with</p>
      {/* Pretty-printed, so six lines: a short object reads whole (F-T6-3). */}
      <ExpandableText
        className="font-mono text-xs text-ink-2"
        lines={6}
        text={readToolResult(text).body}
      />
    </div>
  );
}

/**
 * Why a result ends where it does, when the worker cut it. With capture on the
 * worker also kept the whole result (T6b, `result_ref`): then the note offers
 * it, fetched only when asked, as the prompt view is.
 */
function CutNote({ runId, event }: { runId?: string; event?: RunEventOut | null }) {
  const [open, setOpen] = useState(false);
  const kept = Boolean(runId && event && stringField(event, 'result_ref'));
  const whole = useQuery({
    queryKey: ['run-event-payload', runId, event?.seq],
    queryFn: () => getRunEventPayload(runId ?? '', event?.seq ?? 0),
    enabled: open && kept,
  });
  if (!kept) {
    return (
      <p className="mt-1 text-xs text-ink-3">
        Cut at 500 characters when it was recorded — the rest wasn’t kept.
      </p>
    );
  }
  const content = whole.data?.messages[0]?.content;
  return (
    <div className="mt-1 text-xs text-ink-3">
      {!open && (
        <p>
          Cut at 500 characters in the trace.{' '}
          <button
            type="button"
            className="font-semibold text-brand-ink hover:underline"
            onClick={() => setOpen(true)}
          >
            Show all
          </button>
        </p>
      )}
      {open && whole.isPending && <p>Loading…</p>}
      {open && whole.isError && (
        <p>The whole result is no longer stored — trace retention may have removed it.</p>
      )}
      {open && whole.data && (
        <>
          {whole.data.truncated && (
            <p className="mb-1">This result was too long to store in full and has been shortened.</p>
          )}
          <LogBlock wrap className="max-h-96 overflow-auto px-3 py-2 text-xs">
            {readToolResult(typeof content === 'string' ? content : JSON.stringify(content ?? '')).body}
          </LogBlock>
        </>
      )}
    </div>
  );
}

/** A result as text: escapes turned back into characters, JSON laid out. */
export function ResultText({
  summary,
  prefix,
  className,
  runId,
  event,
}: {
  summary: string;
  prefix?: ReactNode;
  className?: string;
  /** With the result's event: offers the whole result when the worker kept it. */
  runId?: string;
  event?: RunEventOut;
}) {
  const view = readToolResult(summary);
  return (
    <ExpandableText
      className={className}
      prefix={prefix}
      text={view.body}
      note={view.cut ? <CutNote runId={runId} event={event} /> : undefined}
    />
  );
}

const OUTCOME: Record<
  ReturnType<typeof readToolResult>['outcome'] | 'pending',
  { icon: typeof Check; tone: string; label: string | null }
> = {
  ok: { icon: Check, tone: 'text-good-ink', label: null },
  failed: { icon: X, tone: 'text-danger-ink', label: 'Failed' },
  blocked: { icon: AlertTriangle, tone: 'text-warn-ink', label: 'Blocked' },
  pending: { icon: Loader2, tone: 'text-ink-3', label: 'No result' },
};

/** How a tool call went, as the row draws it: icon, tone and a word when it
 *  is not plain success. */
export function toolOutcomeOf(call: ToolCall) {
  const view = call.result ? readToolResult(summaryOf(call.result)) : null;
  return OUTCOME[view ? view.outcome : 'pending'];
}

/**
 * One tool call, one row: what it reached for (the address or title its
 * result names), how it went, and — opened — the result as text. Closed by
 * default: forty fetches are forty lines, not forty paragraphs.
 */
export function ToolCallRow({ call, runId }: { call: ToolCall; runId?: string }) {
  const tool = String(call.act.payload.target ?? '');
  const args = argumentsOf(call.act);
  const view = call.result ? readToolResult(summaryOf(call.result)) : null;
  const outcome = view ? view.outcome : 'pending';
  const { icon: Icon, tone, label } = OUTCOME[outcome];
  // 5.6: a knowledge search reads as what it asked and found, not as JSON.
  const retrieval = call.result ? retrievalOf(call.result.payload) : null;
  const found = retrieval ? retrieval.hits.filter((hit) => !hit.is_context).length : 0;
  const subject = retrieval
    ? retrievalHeadline(retrieval)
    : view?.url
      ? shortUrl(view.url)
      : (view?.title ?? null);
  const status = retrieval ? `${found} found` : (view?.status ?? null);
  return (
    <Disclosure
      dense
      title={
        <>
          <Icon aria-hidden className={cn('size-3.5 shrink-0', tone)} />
          {label && <span className="sr-only">{label}:</span>}
          <MemberLabel member={call.act.member} />
          <span className="shrink-0 font-mono text-xs text-ink">{tool}</span>
          {subject && (
            <span className="min-w-0 truncate text-ink-3" title={view?.url ?? undefined}>
              {subject}
            </span>
          )}
        </>
      }
      aside={
        (status !== null || label) && (
          <span className={cn('shrink-0 text-xs font-medium tabular-nums', tone)}>
            {[status, label].filter((part) => part !== null).join(' · ')}
          </span>
        )
      }
    >
      {args && <ArgumentsBlock text={args} />}
      <ToolResultBody call={call} runId={runId} />
    </Disclosure>
  );
}

/** What a tool call returned, as text: the page it names, the body, and the
 *  whole result when the trace cut it. Shared by the row and the inspector. */
export function ToolResultBody({ call, runId }: { call: ToolCall; runId?: string }) {
  const view = call.result ? readToolResult(summaryOf(call.result)) : null;
  if (!view) return <p className="text-sm text-ink-3">No result was recorded for this call.</p>;
  const retrieval = call.result ? retrievalOf(call.result.payload) : null;
  if (retrieval) return <RetrievalCard digest={retrieval} />;
  return (
    <>
      {view.title && view.url && <p className="mb-1 text-sm font-medium text-ink">{view.title}</p>}
      {view.url && (
        <a
          href={view.url}
          target="_blank"
          rel="noreferrer"
          className="mb-2 block truncate text-xs text-brand-ink hover:underline"
        >
          {view.url}
        </a>
      )}
      <LogBlock wrap className="max-h-96 overflow-auto px-3 py-2 text-xs">
        {view.body}
      </LogBlock>
      {view.cut && <CutNote runId={runId} event={call.result} />}
    </>
  );
}

/** What a member handed back to the lead — the point of the delegation, so it
 *  reads as an answer, not as one more trace line. */
export function ReturnedBlock({ event, runId }: { event: RunEventOut; runId?: string }) {
  return (
    <section className="rounded border border-line bg-surface px-3 py-2.5">
      <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-3">
        {event.member ? `${event.member} returned` : 'Returned'}
      </p>
      <ResultText
        className="text-sm text-ink-2"
        summary={summaryOf(event)}
        runId={runId}
        event={event}
      />
    </section>
  );
}

/**
 * A section's guardrail decisions as one block at its top, not interleaved
 * with the work: a privacy check fires on most model calls, and twenty cards
 * between the steps were most of what a member's story showed. Each group
 * still lists every decision, with its time.
 */
export function ChecksSummary({ checks }: { checks: readonly RunEventOut[] }) {
  if (checks.length === 0) return null;
  const groups = groupChecks(checks);
  // A check that couldn't run didn't act: say so, rather than count it in.
  const errored = checks.filter((check) => isTraceCheckError(check.payload)).length;
  const acted = checks.length - errored;
  const plural = (n: number) => `${n} ${n === 1 ? 'check' : 'checks'}`;
  const count = [
    acted > 0 && `${plural(acted)} acted`,
    errored > 0 && `${plural(errored)} couldn’t run`,
  ]
    .filter(Boolean)
    .join(' · ');
  return (
    <Disclosure
      dense
      title={
        <>
          <ShieldCheck aria-hidden className="size-3.5 shrink-0 text-ink-3" />
          <span>{count}</span>
          <span className="min-w-0 truncate text-ink-3">
            {groups
              .map((group) => `${traceCheckHeadline(group[0].payload)} ×${group.length}`)
              .join(' · ')}
          </span>
        </>
      }
    >
      <div className="space-y-2">
        {groups.map((group) =>
          group.length === 1 ? (
            <GuardrailRow key={group[0].seq} event={group[0]} />
          ) : (
            <GuardrailGroupRow key={group[0].seq} events={group} />
          ),
        )}
      </div>
    </Disclosure>
  );
}

interface Props {
  runId: string;
  /** The qualified node id whose slice to show, or `null` for the whole run
   *  (crew runs, which record no steps to hang a trace off). */
  stepId: string | null;
  events: readonly RunEventOut[];
  /** True while the run's events are still loading. */
  loading: boolean;
  /** Standalone, rather than nested inside a step inspector. */
  standalone?: boolean;
  /** The run's step rows, when the surface has them: a model call names the
   *  model that ran from them, not only the profile it asked for. A surface
   *  that already provides them (`RunStepsProvider`) can leave this out. */
  steps?: readonly StepOut[];
}

export function AgentTracePanel({ steps, ...props }: Props) {
  return steps ? (
    <RunStepsProvider value={steps}>
      <TracePanelBody {...props} />
    </RunStepsProvider>
  ) : (
    <TracePanelBody {...props} />
  );
}

function TracePanelBody({
  runId,
  stepId,
  events,
  loading,
  standalone = false,
}: Omit<Props, 'steps'>) {
  const mine = eventsForStep(events, stepId);
  // Capture-off does not produce empty `llm_call` rows — OB-T2 emits the event
  // only when capture is on — so the absence of model calls is silent unless we
  // go and ask why. Viewer-readable, and cached across every step's panel.
  const config = useQuery({
    queryKey: ['observability-config'],
    queryFn: getObservabilityConfig,
    staleTime: 5 * 60_000,
    retry: false,
  });
  const captureOff = config.data?.capture_prompts === false;
  const noModelCalls = mine.length > 0 && !mine.some((event) => event.event === 'llm_call');

  return (
    <section
      className={standalone ? '' : 'mt-4 border-t border-line pt-3'}
      data-testid="agent-trace"
    >
      {!standalone && (
        <p className="text-xs font-semibold uppercase tracking-wide text-ink-3">
          What the agent did
        </p>
      )}
      {loading ? (
        <p className="mt-2 text-sm text-ink-3">Loading…</p>
      ) : mine.length === 0 ? (
        <p className="mt-2 text-sm text-ink-3">
          No agent trace was recorded for this run.
        </p>
      ) : (
        <div className="mt-2 space-y-2">
          <ChecksSummary checks={splitChecks(mine).checks} />
          {traceItems(splitChecks(mine).rest).map((item) => (
            <TraceItemRow key={itemKey(item)} runId={runId} item={item} />
          ))}
          {noModelCalls && captureOff && <CaptureOffNote />}
        </div>
      )}
    </section>
  );
}
