/**
 * The right pane of a crew run: the step
 * picked in the tree, in tabs. Input, Output, Prompt, Raw, Metadata; a step
 * only gets the tabs it can fill (a tool has no prompt, a reply no input).
 *
 * Everything here is drawn by the trace's own pieces (`TranscriptMessage`,
 * `ToolResultBody`, `ArgumentsBlock`, `ReturnedBlock`, `ChecksSummary`), so a
 * step reads the same in the inspector as it did inline. A model call's body is
 * fetched under the same query key as the inline row's, so the two share it.
 *
 * With model-call capture off there are no model calls in the tree at all (the
 * event is only written when capture is on), and a tool's or a delegation's
 * Input says what it was asked only when capture was on (decision 5).
 */

import { useQuery } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';

import { Skeleton } from '../ui/skeleton';
import { Disclosure } from '../ui/disclosure';
import { ExpandableText } from '../ui/expandable-text';
import { LogBlock } from '../ui/log-block';
import { AssistantBubble } from '../../editor/chat/ChatBubbles';
import { isRunInFlight } from '../../editor/run/use-editor-run';
import { getRunEventPayload, type RunEventOut, type RunEventPayload } from '../../lib/api/flows';
import { formatDuration, formatTokens, formatUsd } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';
import {
  argumentsOf,
  ArgumentsBlock,
  CaptureOffNote,
  ChecksSummary,
  resolvedModel,
  ReturnedBlock,
  ToolResultBody,
  toolOutcomeOf,
  TraceRow,
  TranscriptMessage,
  useRunSteps,
} from './AgentTracePanel';
import {
  callTokens,
  eventTime,
  previousCall,
  stepDuration,
  stepPath,
  stepTitle,
  idleShare,
  turnTimeline,
  TIMELINE_MIN_SHARE,
  type StepNode,
  type TurnTree,
} from './step-tree';
import { KIND_ICON } from './CrewTranscript';
import { InspectorFacts, InspectorRaw, InspectorShell, stepLink } from './InspectorShell';
import { toolCallsOf } from './trace-shape';
import { TryOnDraft } from './TryOnDraft';
import { Timestamp } from '../ui/timestamp';

export { findRanges, stepLink } from './InspectorShell';

type Tab = 'input' | 'output' | 'prompt' | 'raw' | 'metadata';

const TAB_LABEL: Record<Tab, string> = {
  input: 'Input',
  output: 'Output',
  prompt: 'Prompt',
  raw: 'Raw',
  metadata: 'Metadata',
};

/** The tabs a step can fill, in order. */
export function tabsFor(node: StepNode): Tab[] {
  switch (node.kind) {
    case 'turn':
    case 'delegation':
      return ['input', 'output', 'metadata'];
    case 'call':
      return ['input', 'output', 'prompt', 'raw', 'metadata'];
    case 'tool':
      return ['input', 'output', 'raw', 'metadata'];
    case 'said':
    case 'think':
      return ['output', 'metadata'];
    default:
      return ['output', 'raw', 'metadata'];
  }
}

function summaryOf(event: RunEventOut | null | undefined): string {
  const value = event?.payload.summary;
  return typeof value === 'string' ? value : '';
}

function Quiet({ children }: { children: ReactNode }) {
  return <p className="text-sm text-ink-3">{children}</p>;
}

const Facts = InspectorFacts;
const RawJson = InspectorRaw;

function useCallBody(runId: string, event: RunEventOut | undefined) {
  const kept = Boolean(event?.payload.payload_ref);
  return useQuery({
    queryKey: ['run-event-payload', runId, event?.seq],
    queryFn: () => getRunEventPayload(runId, event?.seq ?? 0),
    enabled: kept && event !== undefined,
  });
}

function textOf(message: Record<string, unknown>): string {
  const content = message.content;
  return typeof content === 'string' ? content : JSON.stringify(content ?? '');
}

/** The tool names a body's calls carry, so a tool message can say which call
 *  it answered. */
function toolNamesOf(body: RunEventPayload | undefined): Map<string, string> {
  return new Map(
    [...(body?.messages ?? []), ...(body ? [body.completion] : [])]
      .flatMap((message) => toolCallsOf(message as Record<string, unknown>))
      .flatMap((call) => (call.id ? [[call.id, call.name] as const] : [])),
  );
}

/**
 * Which of a call's messages are new since the same agent's previous call: the
 * previous call's messages and its reply come back as this call's history, so
 * everything after them is new. A first call is all new. Unknown (nothing
 * marked) when either body was shortened, since the counts no longer line up.
 */
export function firstNewMessage(
  body: RunEventPayload,
  previous: RunEventPayload | null | undefined,
): number | null {
  if (previous === undefined) return null;
  if (previous === null) return 0;
  if (body.truncated || previous.truncated) return null;
  return Math.min(body.messages.length, previous.messages.length + 1);
}

function CallInspector({
  tab,
  runId,
  node,
  nodes,
}: {
  tab: Tab;
  runId: string;
  node: StepNode;
  nodes: readonly StepNode[];
}) {
  const steps = useRunSteps();
  const event = node.event!;
  const kept = Boolean(event.payload.payload_ref);
  const body = useCallBody(runId, event);
  const before = previousCall(nodes, node);
  const prior = useCallBody(runId, before?.event);
  const payload = event.payload as {
    model?: string;
    tokens_in?: number;
    tokens_out?: number;
    cost_usd?: number;
    duration_ms?: number;
  };

  if (tab === 'metadata') {
    const ran = resolvedModel(steps, event.member);
    return (
      <Facts
        rows={[
          ['Agent', event.member ?? 'lead'],
          ['Model', ran ?? payload.model ?? null],
          ['Profile', ran && payload.model && ran !== payload.model ? payload.model : null],
          [
            'Tokens',
            `${formatTokens(payload.tokens_in ?? 0)} in · ${formatTokens(payload.tokens_out ?? 0)} out`,
          ],
          ['Cost', payload.cost_usd ? formatUsd(payload.cost_usd) : null],
          ['Started', <Timestamp iso={eventTime(event)} />],
          ['Took', payload.duration_ms != null ? formatDuration(payload.duration_ms) : null],
        ]}
      />
    );
  }
  if (tab === 'raw') {
    return <RawJson value={body.data ? { event, body: body.data } : { event }} />;
  }
  if (!kept) return <CaptureOffNote />;
  if (body.isPending) {
    return (
      <div className="space-y-2" aria-busy="true">
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-5/6" />
        <Skeleton className="h-4 w-2/3" />
      </div>
    );
  }
  if (body.isError || !body.data) {
    return <Quiet>That call is no longer stored — trace retention may have removed it.</Quiet>;
  }
  const data = body.data;
  const names = toolNamesOf(data);

  if (tab === 'output') {
    return <TranscriptMessage label="Model replied" message={data.completion} toolNames={names} />;
  }

  const system = data.messages.filter((message) => message.role === 'system');
  if (tab === 'prompt') {
    const priorSystem = prior.data?.messages.filter((message) => message.role === 'system');
    return (
      <div className="space-y-2">
        {system.length === 0 && <Quiet>This call was sent no system prompt.</Quiet>}
        {system.map((message, index) => {
          const text = textOf(message as Record<string, unknown>);
          const same =
            priorSystem?.[index] !== undefined &&
            textOf(priorSystem[index] as Record<string, unknown>) === text;
          return (
            <Disclosure
              key={index}
              dense
              title="System prompt"
              aside={
                <span className="shrink-0 text-xs text-ink-3">
                  {`${text.length.toLocaleString()} characters${same ? ' · same as the previous call' : ''}`}
                </span>
              }
            >
              <LogBlock wrap className="max-h-[32rem] overflow-auto px-3 py-2 text-xs">
                {text}
              </LogBlock>
            </Disclosure>
          );
        })}
      </div>
    );
  }

  // Input: the conversation as sent, system prompt left to the Prompt tab.
  const fresh = firstNewMessage(data, before ? (prior.data ?? undefined) : null);
  return (
    <div className="space-y-2">
      {data.truncated && (
        <p className="rounded bg-warn-soft px-2 py-1 text-xs text-warn-ink">
          This call was too long to store in full and has been shortened.
        </p>
      )}
      {fresh !== null && fresh > 0 && (
        <p className="text-xs text-ink-3">Earlier messages are dimmed; what is new since this agent’s previous call is not.</p>
      )}
      {data.messages.map((message, index) =>
        message.role === 'system' ? null : (
          <div
            key={index}
            className={cn(
              'border-l-2 pl-2',
              fresh !== null && index >= fresh ? 'border-brand' : 'border-line-2',
              fresh !== null && index < fresh && 'opacity-60',
            )}
          >
            <TranscriptMessage
              label={String(message.role ?? 'message')}
              message={message as Record<string, unknown>}
              toolNames={names}
            />
          </div>
        ),
      )}
    </div>
  );
}

function ToolInspector({ tab, runId, node }: { tab: Tab; runId: string; node: StepNode }) {
  const call = node.call!;
  if (tab === 'input') {
    const args = argumentsOf(call.act);
    return args ? (
      <ArgumentsBlock text={args} />
    ) : (
      <Quiet>What this tool was asked is kept only while model-call capture is on.</Quiet>
    );
  }
  if (tab === 'output') return <ToolResultBody call={call} runId={runId} />;
  if (tab === 'raw') return <RawJson value={{ act: call.act, result: call.result }} />;
  const outcome = toolOutcomeOf(call);
  const took = stepDuration(node);
  return (
    <Facts
      rows={[
        ['Tool', <span className="font-mono text-xs">{String(call.act.payload.target ?? '')}</span>],
        ['Called by', call.act.member ?? 'lead'],
        ['Outcome', call.result ? (outcome.label ?? 'Done') : 'No result'],
        ['Started', <Timestamp iso={eventTime(call.act)} />],
        ['Took', took !== null ? formatDuration(took) : null],
      ]}
    />
  );
}

function DelegationInspector({
  tab,
  runId,
  node,
  runStatus,
}: {
  tab: Tab;
  runId: string;
  node: StepNode;
  runStatus: string;
}) {
  const delegation = node.delegation!;
  const member = node.member ?? 'The member';
  if (tab === 'input') {
    const args = argumentsOf(delegation.act);
    const summary = summaryOf(delegation.act);
    if (args) return <ArgumentsBlock text={args} />;
    if (summary) return <ExpandableText className="text-sm text-ink-2" text={summary} />;
    return <Quiet>What {member} was asked is kept only while model-call capture is on.</Quiet>;
  }
  if (tab === 'output') {
    if (delegation.result) return <ReturnedBlock event={delegation.result} runId={runId} />;
    return (
      <Quiet>
        {delegation.open && isRunInFlight(runStatus)
          ? `${member} is still working.`
          : `${member} didn’t hand anything back to the lead.`}
      </Quiet>
    );
  }
  const took = stepDuration(node);
  return (
    <Facts
      rows={[
        ['Member', member],
        ['Steps', String(delegation.stepCount)],
        ['Started', <Timestamp iso={eventTime(delegation.act)} />],
        ['Took', took !== null ? formatDuration(took) : null],
      ]}
    />
  );
}

function TurnInspector({
  tab,
  tree,
  answer,
  runId,
  runStatus,
  onSelect,
  canTry = false,
}: {
  tab: Tab;
  tree: TurnTree;
  answer: string | null;
  runId: string;
  runStatus: string;
  onSelect?: (stepId: string) => void;
  canTry?: boolean;
}) {
  if (tab === 'input') {
    const asked = tree.asked ? String(tree.asked.payload.content ?? '') : '';
    return asked ? (
      <p className="whitespace-pre-wrap rounded bg-surface-2 px-3 py-2 text-sm text-ink-2">{asked}</p>
    ) : (
      <Quiet>What was asked wasn’t recorded for this run.</Quiet>
    );
  }
  if (tab === 'output') {
    const said = [...tree.nodes].reverse().find((node) => node.kind === 'said' && !node.member);
    const reply = answer ?? (said ? summaryOf(said.event) : null);
    return (
      <div className="space-y-2">
        {reply ? (
          <div className="flex flex-col" aria-label="The lead’s answer">
            <AssistantBubble content={reply} />
          </div>
        ) : (
          <Quiet>
            {isRunInFlight(runStatus) ? 'The crew is still working.' : 'This turn ended without a reply.'}
          </Quiet>
        )}
        <ChecksSummary checks={tree.checks} />
        {canTry && !isRunInFlight(runStatus) && <TryOnDraft runId={runId} reply={reply} />}
      </div>
    );
  }
  const calls = tree.nodes.filter((node) => node.kind === 'call');
  const tokens = calls.reduce((sum, node) => sum + callTokens(node), 0);
  const members = [
    ...new Set(tree.nodes.flatMap((node) => (node.kind === 'delegation' && node.member ? [node.member] : []))),
  ];
  const tools = [
    ...new Set(
      tree.nodes.flatMap((node) =>
        node.kind === 'tool' ? [String(node.call?.act.payload.target ?? '')] : [],
      ),
    ),
  ];
  return (
    <div className="space-y-4">
      <Facts
        rows={[
          ['Run', <span className="font-mono text-xs">{runId}</span>],
          ['Status', runStatus],
          ['Started', tree.asked ? <Timestamp iso={eventTime(tree.asked)} /> : null],
          ['Members asked', members.join(', ') || 'none'],
          ['Tools used', tools.join(', ') || 'none'],
          ['Model calls', calls.length > 0 ? String(calls.length) : null],
          ['Tokens', tokens > 0 ? `${formatTokens(tokens)} (model calls kept in the trace)` : null],
        ]}
      />
      <TimeWent tree={tree} onSelect={onSelect} />
    </div>
  );
}

/** The turn's steps drawn on its span: the lead's, and each member's
 *  under the delegation it sits in, with the tree's icons. A bar picks its step
 *  in the tree. A step nothing answered is drawn to the turn's end, faded. */
function TimeWent({ tree, onSelect }: { tree: TurnTree; onSelect?: (stepId: string) => void }) {
  const all = turnTimeline(tree);
  if (all.length === 0) return null;
  // A long turn has hundreds of quick steps (an `ls`, a `glob`); the question
  // is where the time went, so only steps worth a sliver of the turn are drawn.
  const bars = all.filter((bar) => bar.width >= TIMELINE_MIN_SHARE);
  const left = all.length - bars.length;
  const idle = idleShare(all);
  const turnMs = all[0].width > 0 ? all[0].ms / all[0].width : 0;
  return (
    <div data-testid="turn-timeline">
      <p className="mb-1.5 text-xs font-semibold text-ink-3">Where the time went</p>
      <ul className="space-y-0.5">
        {bars.map((bar) => {
          const Icon = KIND_ICON[bar.kind];
          const row = (
            <>
              <div className="flex justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5">
                  <Icon className="h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden />
                  <span className="truncate">{bar.label}</span>
                </span>
                <span className="shrink-0 tabular-nums text-ink-3">
                  {bar.open ? `${formatDuration(bar.ms)}+, no answer` : formatDuration(bar.ms)}
                </span>
              </div>
              <div className="relative mt-0.5 h-1.5 rounded-full bg-surface-2">
                <span
                  className={cn(
                    'absolute inset-y-0 min-w-[2px] rounded-full',
                    bar.depth === 2 ? 'bg-brand/60' : 'bg-brand',
                    bar.open && 'opacity-40',
                  )}
                  style={{ left: `${bar.offset * 100}%`, width: `${bar.width * 100}%` }}
                />
              </div>
            </>
          );
          return (
            <li
              key={bar.id}
              className={cn('text-xs text-ink-2', bar.depth === 2 && 'pl-4')}
              data-testid="turn-timeline-bar"
            >
              {onSelect ? (
                <button
                  type="button"
                  className="block w-full rounded px-1 py-1 text-left hover:bg-nested focus-visible:outline-2 focus-visible:outline-focus"
                  title={`Show ${bar.label}`}
                  onClick={() => onSelect(bar.id)}
                >
                  {row}
                </button>
              ) : (
                <div className="px-1 py-1">{row}</div>
              )}
            </li>
          );
        })}
      </ul>
      {left > 0 && (
        <p className="mt-1.5 text-xs text-ink-3">
          {bars.length === 0
            ? `${left} steps, each under 1% of the turn.`
            : `And ${left} shorter ${left === 1 ? 'step' : 'steps'}, each under 1% of the turn.`}
        </p>
      )}
      {idle >= TIMELINE_IDLE_NOTE && turnMs > 0 && (
        <p className="mt-1.5 text-xs text-ink-3" data-testid="turn-timeline-idle">
          {formatDuration(idle * turnMs)} ({Math.round(idle * 100)}%) of the turn is between the
          lead’s steps: waiting to start, or work no event records.
        </p>
      )}
    </div>
  );
}

/** At or above this share of the turn outside every lead step, say so. */
const TIMELINE_IDLE_NOTE = 0.05;

export interface StepInspectorProps {
  runId: string;
  runStatus: string;
  node: StepNode;
  tree: TurnTree;
  answer: string | null;
  /** Picks another step of this turn (the timing view's bars). */
  onSelect?: (stepId: string) => void;
  /** The turn belongs to a conversation, so it can be tried on the draft. */
  canTry?: boolean;
  /** The host's actions for this step, pinned under the tab (the run page's
   *  "Suggest a fix"). */
  footer?: ReactNode;
}

export function StepInspector({
  runId,
  runStatus,
  node,
  tree,
  answer,
  onSelect,
  canTry = false,
  footer,
}: StepInspectorProps) {
  const tabs = tabsFor(node);
  /* A finished turn opens on its answer: its Input is the question the
     transcript above already shows. One still in flight has no answer yet, so
     it opens on what was asked, as a running workflow step does. */
  const [picked, setPicked] = useState<Tab>(
    node.kind === 'turn' && !isRunInFlight(runStatus) ? 'output' : tabs[0],
  );
  // The tab stays across steps (compare two calls' prompts); a step without it
  // shows its first.
  const tab = tabs.includes(picked) ? picked : tabs[0];

  let body: ReactNode;
  if (node.kind === 'turn') {
    body = (
      <TurnInspector
        tab={tab}
        tree={tree}
        answer={answer}
        runId={runId}
        runStatus={runStatus}
        onSelect={onSelect}
        canTry={canTry}
      />
    );
  } else if (node.kind === 'call') {
    body = <CallInspector tab={tab} runId={runId} node={node} nodes={tree.nodes} />;
  } else if (node.kind === 'tool') {
    body = <ToolInspector tab={tab} runId={runId} node={node} />;
  } else if (node.kind === 'delegation') {
    body = <DelegationInspector tab={tab} runId={runId} node={node} runStatus={runStatus} />;
  } else if (tab === 'metadata') {
    body = (
      <Facts
        rows={[
          ['Agent', node.member ?? 'lead'],
          ['At', node.event ? <Timestamp iso={eventTime(node.event)} /> : null],
        ]}
      />
    );
  } else if (tab === 'raw') {
    body = <RawJson value={node.event} />;
  } else if (node.kind === 'said' || node.kind === 'think') {
    body = <ExpandableText className="text-sm text-ink" text={summaryOf(node.event) || '…'} />;
  } else {
    body = node.event ? <TraceRow runId={runId} event={node.event} /> : null;
  }

  return (
    <InspectorShell
      testId="step-inspector"
      label={stepTitle(node)}
      title={stepTitle(node)}
      subtitle={stepPath(node)}
      tabs={tabs.map((each) => ({ value: each, label: TAB_LABEL[each] }))}
      tab={tab}
      onTabChange={setPicked}
      link={() => stepLink(window.location.href, runId, node.id)}
      footer={footer}
    >
      {body}
    </InspectorShell>
  );
}
