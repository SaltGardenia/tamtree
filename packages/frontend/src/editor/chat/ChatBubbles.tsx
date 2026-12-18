/**
 * Crew chat panel bubbles — thin renderers over chat events,
 * styled to match demo/v2.0 crew-editor.html.
 */

import { Check, Copy, Pencil, Sparkles } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';

import { Markdown } from '../../components/templates/ReadmeMarkdown';
import { Badge, Button, Input } from '../../components/ui';
import type { QueuedMessage } from '../../lib/api/conversations';
import { cn } from '../../lib/ui/utils';
import { CodeEditor } from '../code/CodeEditor';
import { AnswerRating } from './AnswerRating';
import type {
  AnswerCitation,
  AwaitingHumanState,
  ChatItem,
  PendingTool,
  UsageState,
} from '../run/run';

/** `panel`: the editor's Try-it chat. `ask`: the Ask drawer, styled as a
 *  chat app (soft question bubble, unboxed answer, message actions). */
export type ChatVariant = 'panel' | 'ask';

export function UserBubble({ content, variant = 'panel' }: { content: string; variant?: ChatVariant }) {
  if (variant === 'ask') {
    return (
      <div className="ask-msg max-w-[85%] self-end break-words rounded-[20px] rounded-br-md bg-brand-soft px-4 py-2.5 text-[15px] leading-relaxed text-ink">
        <Markdown source={content} />
      </div>
    );
  }
  return (
    <div className="max-w-[78%] self-end rounded rounded-br-[4px] bg-brand px-3.5 py-2.5 text-sm leading-[1.55] text-white">
      {content}
    </div>
  );
}

/** Chat midturn message: what the person sent while the crew was still
 *  answering. Under the transcript, not in it — each waits for the turn in
 *  front of it, and joins the transcript when its own turn takes it. */
export function QueuedMessages({ items }: { items: QueuedMessage[] }) {
  if (!items.length) return null;
  return (
    <div aria-label="Queued messages" className="mt-2.5 flex flex-col gap-1.5">
      {items.map((item) => (
        <div key={item.messageId} className="flex flex-col items-end gap-1 opacity-70">
          <UserBubble content={item.content} />
          <Badge>Queued</Badge>
        </div>
      ))}
    </div>
  );
}

export function AssistantBubble({
  content,
  streaming,
  citations,
  variant = 'panel',
}: {
  content: string;
  streaming?: boolean;
  citations?: AnswerCitation[];
  variant?: ChatVariant;
}) {
  // A crew's answer is usually a markdown report (headings, tables, lists).
  // `Markdown` builds elements from a closed AST, never an HTML string, so a
  // model's output can't put markup on the page.: cited
  // `[n]` markers in its text become superscripts naming their source.
  const bubble = (
    <div
      className={cn(
        'min-w-0 self-start text-ink',
        variant === 'ask'
          ? 'ask-msg w-full text-[15px] leading-relaxed'
          : 'max-w-[78%] rounded rounded-bl-[4px] border border-line bg-surface px-3.5 py-2.5 text-sm leading-[1.55]',
      )}
    >
      <Markdown
        source={content}
        renderText={
          citations?.length ? (value) => withCitationMarkers(value, citations) : undefined
        }
      />
      {streaming && <span className="ml-0.5 inline-block animate-pulse text-ink-3">▍</span>}
    </div>
  );
  if (!citations?.length) return bubble;
  return (
    <div className={cn('flex flex-col gap-1 self-start', variant === 'ask' ? 'w-full' : 'max-w-[78%]')}>
      {bubble}
      <details className="px-1 text-xs text-ink-2">
        <summary className="cursor-pointer">
          {citations.length === 1 ? '1 source' : `${citations.length} sources`}
        </summary>
        <ol className="mt-1 list-decimal space-y-1.5 pl-5">
          {citations.map((c) => (
            <li key={c.n} value={c.n}>
              {isHttp(c.uri) ? (
                <a href={c.uri} target="_blank" rel="noopener noreferrer" className="underline">
                  {citationLabel(c)}
                </a>
              ) : (
                <span>{citationLabel(c)}</span>
              )}
              {isHttp(c.image_ref) && (
                <>
                  {' · '}
                  <a href={c.image_ref} target="_blank" rel="noopener noreferrer" className="underline">
                    View page
                  </a>
                </>
              )}
              {c.snippet && <p className="mt-0.5 text-ink-3">{c.snippet}</p>}
            </li>
          ))}
        </ol>
      </details>
    </div>
  );
}

/** `Handbook, p. 4`: what a citation marker's tooltip and the source list say. */
export function citationLabel(citation: AnswerCitation): string {
  const name = citation.title || citation.uri || `Source ${citation.n}`;
  return citation.page !== undefined ? `${name}, p. ${citation.page}` : name;
}

function isHttp(url: string | undefined): url is string {
  return typeof url === 'string' && /^https?:\/\//i.test(url);
}

/** The answer with each cited `[n]` as a superscript naming its source; a
 *  number the run did not cite stays as typed. React nodes, never HTML. */
function withCitationMarkers(content: string, citations: AnswerCitation[]): ReactNode[] {
  const byNumber = new Map(citations.map((c) => [c.n, c]));
  const out: ReactNode[] = [];
  let last = 0;
  for (const match of content.matchAll(/\[(\d{1,3})\](?!\()/g)) {
    const citation = byNumber.get(Number(match[1]));
    if (!citation || match.index === undefined) continue;
    out.push(content.slice(last, match.index));
    out.push(
      <sup key={match.index} title={citationLabel(citation)} className="cursor-help text-ink-2">
        [{citation.n}]
      </sup>,
    );
    last = match.index + match[0].length;
  }
  out.push(content.slice(last));
  return out;
}

function TraceBubble({
  tag,
  children,
  className,
}: {
  tag: string;
  children: ReactNode;
  className: string;
}) {
  return (
    <div
      className={cn(
        'flex max-w-[85%] items-baseline gap-2 self-start rounded-btn px-[11px] py-1.5 text-sm',
        className,
      )}
    >
      <span className="shrink-0 text-xs font-bold tracking-[0.05em]">{tag}</span>
      <span className="min-w-0">{children}</span>
    </div>
  );
}

/** The crew member a trace item is attributed to. */
function MemberChip({ member }: { member?: string | null }) {
  if (!member) return null;
  return (
    <span className="mr-1.5 rounded bg-neutral-soft px-1 text-xs font-semibold text-ink-2">
      {member}
    </span>
  );
}

export function ThinkBubble({
  iteration,
  summary,
  member,
}: {
  iteration: number;
  summary: string;
  member?: string | null;
}) {
  return (
    <TraceBubble tag="THINKING" className="bg-neutral-soft text-ink-2">
      <MemberChip member={member} />
      {summary} (step {iteration})
    </TraceBubble>
  );
}

export function ActBubble({
  actType,
  target,
  member,
}: {
  actType: 'tool' | 'delegate';
  target: string;
  member?: string | null;
}) {
  const tag = actType === 'delegate' ? 'HANDOFF' : 'TOOL';
  return (
    <TraceBubble tag={tag} className="bg-running-soft text-running-ink">
      <MemberChip member={member} />
      {actType === 'delegate' ? (
        <>→ {target}</>
      ) : (
        <span className="font-mono text-xs">{target}</span>
      )}
    </TraceBubble>
  );
}

export function ObserveBubble({
  summary,
  member,
}: {
  summary: string;
  member?: string | null;
}) {
  return (
    <TraceBubble
      tag="SAW"
      className="border border-dashed border-line-2 bg-surface-2 text-ink-3"
    >
      {/* A member's returned result is chipped with the member's name. */}
      <MemberChip member={member} />
      {summary}
    </TraceBubble>
  );
}

/**
 * What each open delegation is doing right now — "alpha is calling
 * `lookup`…" — so a delegation is not silence until the member returns. Open
 * means its `act` has no returned result yet; a run that ended (a banner after
 * it) closes every delegation, whether or not the result arrived.
 */
export function openDelegations(items: ChatItem[]): { member: string; tool: string | null }[] {
  const open = new Map<string, { member: string; tool: string | null }>();
  for (const item of items) {
    if (item.type === 'banner') {
      open.clear();
    } else if (item.type === 'act' && item.actType === 'delegate' && item.callId) {
      open.set(item.callId, { member: item.target, tool: null });
    } else if (item.type === 'act' && item.delegationId && open.has(item.delegationId)) {
      open.get(item.delegationId)!.tool = item.target;
    } else if (item.type === 'observe' && !item.delegationId && item.callId) {
      open.delete(item.callId);
    }
  }
  return [...open.values()];
}

export function MemberActivityLine({ member, tool }: { member: string; tool: string | null }) {
  return (
    <TraceBubble tag="WORKING" className="animate-pulse bg-running-soft text-running-ink">
      {member}{' '}
      {tool ? (
        <>
          is calling <span className="font-mono text-xs">{tool}</span>…
        </>
      ) : (
        'is working…'
      )}
    </TraceBubble>
  );
}

/** One line per member: two open delegations to the same member (a lead that
 *  delegated twice in one step) read as one, and the most specific state wins
 *  ("is calling X" over "is working…"). */
export function memberActivity(items: ChatItem[]): { member: string; tool: string | null }[] {
  const byMember = new Map<string, string | null>();
  for (const { member, tool } of openDelegations(items)) {
    byMember.set(member, byMember.get(member) ?? tool);
  }
  return [...byMember].map(([member, tool]) => ({ member, tool }));
}

/** Ask's mark beside each answer. */
export function AskAvatar() {
  return (
    <span
      aria-hidden
      className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-brand-soft text-brand"
    >
      <Sparkles className="size-3.5" />
    </span>
  );
}

/** Three dots that say Ask is on it; `label` names who and what. */
export function AskThinking({ label }: { label: string }) {
  return (
    <div className="ask-msg flex items-center gap-3 self-start" role="status" aria-live="polite">
      <AskAvatar />
      <span className="flex items-center gap-2 text-sm text-ink-3">
        <span className="ask-dots" aria-hidden>
          <span />
          <span />
          <span />
        </span>
        {label}
      </span>
    </div>
  );
}

function activityLabel({ member, tool }: { member: string; tool: string | null }): string {
  return tool ? `${member} is using ${tool}…` : `${member} is working on it…`;
}

/** Copy (and, on your last question, Edit; on a turn's last answer, thumbs)
 *  under a message; shown on hover or focus, always on touch screens. */
function MessageActions({
  content,
  align,
  onEdit,
  rateRunId,
}: {
  content: string;
  align: 'start' | 'end';
  onEdit?: () => void;
  rateRunId?: string;
}) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(content).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  };
  const button =
    'inline-flex size-7 items-center justify-center rounded-md text-ink-3 hover:bg-hover hover:text-ink focus-visible:opacity-100';
  return (
    <div
      className={cn(
        'flex gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100',
        align === 'end' ? 'self-end' : 'self-start pl-10',
      )}
    >
      <button type="button" className={button} aria-label={copied ? 'Copied' : 'Copy'} title="Copy" onClick={copy}>
        {copied ? <Check className="size-3.5" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
      </button>
      {onEdit && (
        <button type="button" className={button} aria-label="Edit" title="Edit (↑)" onClick={onEdit}>
          <Pencil className="size-3.5" aria-hidden />
        </button>
      )}
      {rateRunId && <AnswerRating runId={rateRunId} buttonClass={button} />}
    </div>
  );
}

export function RetractedBubble() {
  // Shown in place of an answer an async guardrail retracted.
  return (
    <div className="max-w-[85%] self-start rounded-btn border border-dashed border-line-2 bg-surface-2 px-[11px] py-1.5 text-sm italic text-ink-3">
      This message was retracted by a guardrail.
    </div>
  );
}

export function GuardrailBadge({
  rule,
  action,
  detail,
  count = 1,
}: {
  rule: string;
  action: string;
  detail: string | null;
  /** How many findings in a row this line stands for. */
  count?: number;
}) {
  return (
    <TraceBubble tag="CHECK" className="bg-warn-soft text-warn-ink">
      {rule} — {action}
      {detail ? ` (${detail})` : ''}
      {count > 1 ? ` ×${count}` : ''}
    </TraceBubble>
  );
}

/** The op glyph on a composer edit chip. Unknown ops still render —
 *  the wire enum can grow ahead of the panel. */
const FLOW_EDIT_GLYPH: Record<string, string> = {
  add_node: '＋',
  update_node: '✎',
  remove_node: '−',
  add_connection: '→',
  remove_connection: '⇷',
  set_flow_settings: '⚙',
};

export function FlowEditChip({ op, summary }: { op: string; summary: string }) {
  // Deliberately quieter than a trace bubble: these stream in a burst of five
  // or ten per turn, and the assistant's summary is what the user reads.
  return (
    <div className="flex max-w-[85%] items-baseline gap-2 self-start rounded-btn border border-line-2 bg-surface-2 px-[11px] py-1.5 text-sm text-ink-2">
      <span aria-hidden className="shrink-0 text-xs text-ink-3">
        {FLOW_EDIT_GLYPH[op] ?? '•'}
      </span>
      <span className="min-w-0">{summary}</span>
      <span aria-hidden className="shrink-0 text-good-ink">
        ✓
      </span>
    </div>
  );
}

export function AwaitingBanner({
  state,
  disabled = false,
  onChoose,
  answered,
}: {
  state: AwaitingHumanState;
  disabled?: boolean;
  /** Reply with one of the offered answers. Without it (a transcript read
   *  back later) the choices aren't shown: there is nothing left to answer. */
  onChoose?: (choice: string) => void;
  /** The question was answered: shown in place, quietly, so the person can
   *  see what their reply answered. `answer` ticks the choice it matches. */
  answered?: { answer?: string };
}) {
  if (answered) return <AnsweredQuestion state={state} answer={answered.answer} />;
  const title =
    state.kind === 'approval' && state.pendingTool
      ? `Waiting for approval: ${state.pendingTool.name}`
      : 'Waiting for you';
  const choices = onChoose ? (state.choices ?? []) : [];
  return (
    <div className="rounded-md border-[1.5px] border-warn bg-warn-soft px-4 py-3 text-sm text-warn-ink">
      <b className="mb-0.5 block">✋ {title}</b>
      {/* A model writes its question in markdown (bold, a numbered list of
          things to answer). As plain text that ran into one unreadable block. */}
      <Markdown source={state.prompt} />
      {choices.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-2">
          {choices.map((choice) => (
            <Button
              key={choice}
              variant="secondary"
              size="sm"
              disabled={disabled}
              onClick={() => onChoose?.(choice)}
              /* A choice can be a whole sentence ("Enterprise - large orgs,
                 regulated industries, long sales cycles"): let it wrap inside
                 the bubble instead of running past it. */
              className="h-auto min-h-7 max-w-full whitespace-normal py-1 text-left"
            >
              {choice}
            </Button>
          ))}
        </div>
      )}
    </div>
  );
}

function AnsweredQuestion({ state, answer }: { state: AwaitingHumanState; answer?: string }) {
  const choices = state.choices ?? [];
  /* The card is where the reply is read: the transcript drops the reply's own
     bubble (see `answerBubbleIds`). A picked choice is ticked in the list; a
     reply of the person's own words is quoted under it. */
  const ownWords = answer !== undefined && answer !== '' && !choices.includes(answer);
  return (
    <div className="rounded-md border border-line bg-surface-2 px-4 py-3 text-sm text-ink-2">
      <b className="mb-0.5 block text-ink">
        {state.kind === 'approval' ? 'Approval' : 'Question'}{' '}
        <span className="font-normal text-ink-3">· Answered</span>
      </b>
      <Markdown source={state.prompt} />
      {choices.length > 0 && (
        <ul className="mt-2 flex flex-col gap-1">
          {choices.map((choice) => {
            const picked = choice === answer;
            return (
              <li
                key={choice}
                className={cn(
                  'flex items-baseline gap-2 rounded-btn px-2 py-1',
                  picked ? 'bg-surface font-medium text-ink' : 'text-ink-3',
                )}
              >
                <span aria-hidden className={cn('shrink-0', picked ? 'text-good-ink' : 'invisible')}>
                  ✓
                </span>
                <span className="min-w-0">{choice}</span>
                {picked && <span className="sr-only">(your answer)</span>}
              </li>
            );
          })}
        </ul>
      )}
      {ownWords && (
        <p className="mt-2 rounded-btn bg-surface px-2 py-1 font-medium whitespace-pre-wrap text-ink">
          <span className="mr-1.5 text-good-ink" aria-hidden>
            ✓
          </span>
          <span className="sr-only">Your answer: </span>
          {answer}
        </p>
      )}
    </div>
  );
}

/**
 * The user items that only repeat an answered question's reply. The question
 * card already shows the reply — ticked among its choices, or quoted — so
 * printing it again as a bubble right under the card said everything twice.
 * A reply is the first user item after its question; only that one is
 * dropped, and only when its text is the recorded answer.
 */
export function answerBubbleIds(items: readonly ChatItem[]): Set<string> {
  const ids = new Set<string>();
  items.forEach((item, index) => {
    if (item.type !== 'question' || item.answer === undefined) return;
    const reply = items.slice(index + 1).find((later) => later.type === 'user');
    if (reply?.type === 'user' && reply.content === item.answer) ids.add(reply.id);
  });
  return ids;
}

export function RunBanner({
  status,
  message,
  onRetry,
  retrying = false,
}: {
  status: 'succeeded' | 'failed' | 'cancelled';
  message?: string;
  /** Answer delivery: offered on a chat's failed latest turn only. */
  onRetry?: () => void;
  retrying?: boolean;
}) {
  const retry = status === 'failed' && onRetry;
  return (
    <div
      className={cn(
        'rounded-md px-4 py-3 text-sm font-semibold',
        retry && 'flex flex-wrap items-center justify-between gap-2',
        status === 'succeeded' && 'bg-good-soft text-good-ink',
        status === 'failed' && 'bg-danger-soft text-danger-ink',
        // Neutral, not danger: someone asked for this, it is not a fault.
        status === 'cancelled' && 'bg-surface-2 text-ink-2',
      )}
    >
      {status === 'succeeded'
        ? 'Run finished successfully'
        : status === 'cancelled'
          ? 'Run stopped'
          : (message ?? 'Run failed')}
      {retry && (
        <Button variant="secondary" size="sm" disabled={retrying} onClick={onRetry}>
          {retrying ? 'Retrying…' : 'Retry from where it failed'}
        </Button>
      )}
    </div>
  );
}

export function UsageFooter({ usage }: { usage: UsageState | null }) {
  if (!usage) return null;
  return (
    <div className="mt-2.5 flex gap-3.5 border-t border-line pt-2 text-xs text-ink-3">
      <span>
        Tokens: <b className="text-ink-2">{usage.tokensIn + usage.tokensOut}</b>
      </span>
      <span>
        Cost: <b className="text-ink-2">${usage.costUsd.toFixed(4)}</b>
      </span>
    </div>
  );
}

function formatToolArgs(tool: PendingTool): string {
  try {
    return JSON.stringify(tool.args, null, 2);
  } catch {
    return '{}';
  }
}

export interface ApprovalCardProps {
  pendingTool: PendingTool;
  onApprove: () => void;
  onReject: (message: string) => void;
  onEdit: (editedArgs: Record<string, unknown>) => void;
  disabled?: boolean;
}

export function ApprovalCard({
  pendingTool,
  onApprove,
  onReject,
  onEdit,
  disabled,
}: ApprovalCardProps) {
  const [argsText, setArgsText] = useState(formatToolArgs(pendingTool));
  const [rejectNote, setRejectNote] = useState('');
  // `code_run` is approved by reading the program, not a JSON string of it.
  const code =
    pendingTool.name === 'code_run' && typeof pendingTool.args?.code === 'string'
      ? pendingTool.args.code
      : null;

  return (
    <div className="rounded-md border border-line bg-surface-2 p-3 text-sm">
      <p className="font-semibold text-ink">
        Approve <span className="font-mono text-sm">{pendingTool.name}</span>?
      </p>
      {code !== null ? (
        <CodeEditor
          className="mt-2 h-48"
          language="python"
          value={code}
          onChange={() => {}}
          readOnly
          wrap
        />
      ) : (
        <pre className="mt-2 max-h-28 overflow-auto rounded bg-surface p-2 font-mono text-xs text-ink-2">
          {argsText}
        </pre>
      )}
      <label className="mt-2 block text-sm font-medium text-ink-3">Edit arguments</label>
      <textarea
        className="mt-1 w-full rounded-btn border border-line-2 bg-surface px-2 py-1.5 font-mono text-xs text-ink"
        rows={4}
        value={argsText}
        onChange={(event) => setArgsText(event.target.value)}
        disabled={disabled}
      />
      <div className="mt-2 flex flex-wrap gap-2">
        <Button size="sm" onClick={onApprove} disabled={disabled}>
          Approve
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            try {
              onEdit(JSON.parse(argsText) as Record<string, unknown>);
            } catch {
              /* keep editing */
            }
          }}
          disabled={disabled}
        >
          Approve with edits
        </Button>
        <Button
          size="sm"
          variant="danger"
          onClick={() => onReject(rejectNote)}
          disabled={disabled}
        >
          Reject
        </Button>
      </div>
      <Input
        className="mt-2"
        placeholder="Optional note when rejecting…"
        value={rejectNote}
        onChange={(event) => setRejectNote(event.target.value)}
        disabled={disabled}
      />
    </div>
  );
}

/** The turn's leftovers, as a checklist. An item that names a step is a
 *  button — clicking it selects that step, which is where the credential or
 *  the missing value is actually filled in. Items that name nothing (a crew
 *  topology note, a deployment that cannot test-run code) stay plain text, so
 *  nothing looks clickable that does not lead anywhere. */
export function OpenItemsList({
  items,
  onSelectNode,
}: {
  items: { text: string; nodeId: string | null }[];
  onSelectNode?: (nodeId: string) => void;
}) {
  return (
    <div className="max-w-[85%] self-start rounded-md border border-line bg-surface-2 px-3 py-2.5">
      <p className="mb-1.5 text-sm font-medium text-ink-2">Open items</p>
      <ul className="flex flex-col gap-1">
        {items.map((item, index) => (
          <li
            key={`${index}-${item.text}`}
            className="flex items-baseline gap-1.5 text-sm text-ink-2"
          >
            <span aria-hidden className="shrink-0 text-ink-3">
              ◦
            </span>
            {item.nodeId && onSelectNode ? (
              <button
                type="button"
                className="text-left underline decoration-line-2 underline-offset-2 hover:text-ink"
                onClick={() => onSelectNode(item.nodeId!)}
              >
                {item.text}
              </button>
            ) : (
              <span>{item.text}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The three trace event types whose "summary" can be raw JSON —
 *  `_observe_summary` (packages/ai/tamtree_ai/events.py) falls back to
 *  `json.dumps` for any tool result that isn't already a string, which is
 *  exactly what a todo-list tool returns. Collapsing these behind an opt-in
 *  toggle sidesteps needing to parse or pretty-print that JSON: the noisy
 *  content never renders as primary UI, and an author who wants to see it
 *  still can. `guardrail`/`flow_edit` stay visible — they're findings, not
 *  raw internals. */
const TRACE_ITEM_TYPES: ReadonlySet<ChatItem['type']> = new Set(['think', 'act', 'observe']);

/** A guardrail that let the message through found nothing to act on, and
 *  every check on every turn printed one: it goes with the trace. Only a check
 *  that blocked, redacted or retracted stays a finding. */
function isTraceItem(item: ChatItem): boolean {
  return (
    TRACE_ITEM_TYPES.has(item.type) || (item.type === 'guardrail' && item.action === 'allow')
  );
}

/** The error behind a fail-open allow — the check never ran — or null. */
function detectorError(item: ChatItem): string | null {
  if (item.type !== 'guardrail' || item.action !== 'allow') return null;
  const match = item.detail?.match(/^detector error \([^)]*\): (.+)$/s);
  return match ? match[1] : null;
}

/** One line for every check that could not run, in place of a row per check
 *  per turn — the same missing judge model, repeated, said nothing new. */
function SkippedChecksNotice({ items }: { items: ChatItem[] }) {
  const rulesByError = new Map<string, Set<string>>();
  for (const item of items) {
    const error = detectorError(item);
    if (error === null || item.type !== 'guardrail') continue;
    rulesByError.set(error, (rulesByError.get(error) ?? new Set()).add(item.rule));
  }
  return (
    <>
      {[...rulesByError].map(([error, rules]) => (
        <TraceBubble key={error} tag="CHECK" className="bg-warn-soft text-warn-ink">
          Not running: {[...rules].join(', ')} — {error}
        </TraceBubble>
      ))}
    </>
  );
}

/** One rendered line: an item, and for a check, how many identical findings
 *  in a row it stands for (with their shared detail, or none if they differ). */
type ChatRow = { item: ChatItem; count: number; detail: string | null };

/** A crew's members redact PII on nearly every call, and each redaction
 *  printed its own CHECK line: dozens per reply. Findings of one rule and
 *  action that sit next to each other become one line with a count, as the
 *  trace panel groups them (`collapseGuardrails`). A check that could not
 *  run keeps its own notice. */
function collapseRepeatedChecks(items: readonly ChatItem[]): ChatRow[] {
  const rows: ChatRow[] = [];
  for (const item of items) {
    const detail = item.type === 'guardrail' ? item.detail : null;
    const last = rows.at(-1);
    if (
      item.type === 'guardrail' &&
      last?.item.type === 'guardrail' &&
      detectorError(item) === null &&
      detectorError(last.item) === null &&
      last.item.rule === item.rule &&
      last.item.action === item.action
    ) {
      rows[rows.length - 1] = {
        item: last.item,
        count: last.count + 1,
        detail: last.detail === detail ? detail : null,
      };
      continue;
    }
    rows.push({ item, count: 1, detail });
  }
  return rows;
}

/** The last answer of each turn: a thumb rates the turn, so it goes there once. */
function lastAnswerPerRun(items: ChatItem[]): Set<string> {
  const last = new Map<string, string>();
  for (const item of items) {
    if (item.type === 'assistant' && item.runId) last.set(item.runId, item.id);
  }
  return new Set(last.values());
}

export function ChatMessageList({
  items,
  onSelectNode,
  onRetry,
  retrying,
  variant = 'panel',
  onEditLast,
  thinking = false,
}: {
  items: ChatItem[];
  /** Makes open-item chips actionable. Absent for every other panel,
   *  which renders the same items as plain text. */
  onSelectNode?: (nodeId: string) => void;
  /** Answer delivery: shown on the last item when it is a failed banner. */
  onRetry?: () => void;
  retrying?: boolean;
  variant?: ChatVariant;
  /** `ask` only: Edit on the person's last question hands its text back. */
  onEditLast?: (content: string) => void;
  /** `ask` only: a turn is running, so show who is working (or that Ask is
   *  thinking) until the answer starts to stream. */
  thinking?: boolean;
}) {
  const [showTrace, setShowTrace] = useState(false);
  const hiddenCount = items.filter(isTraceItem).length;
  // A chat turn is its own run, so a success banner closed every reply; the
  // reply is the evidence. Failed and stopped turns keep theirs.
  const shown = items.filter((item) => item.type !== 'banner' || item.status !== 'succeeded');
  const firstSkipped = showTrace ? undefined : items.find((item) => detectorError(item) !== null);
  const answerBubbles = answerBubbleIds(items);
  const visible = (
    showTrace ? shown : shown.filter((item) => !isTraceItem(item) || item === firstSkipped)
  ).filter((item) => !answerBubbles.has(item.id));
  const ask = variant === 'ask';
  const lastUserId = ask ? [...items].reverse().find((item) => item.type === 'user')?.id : undefined;
  const ratedAnswers = ask ? lastAnswerPerRun(items) : new Set<string>();
  const streamingAnswer = items.some((item) => item.type === 'assistant' && item.streaming);
  const activity = ask ? memberActivity(items) : openDelegations(items);

  return (
    <div className={cn('flex flex-col', ask ? 'gap-4' : 'gap-2.5')}>
      {hiddenCount > 0 && (
        <button
          type="button"
          onClick={() => setShowTrace((was) => !was)}
          className={cn(
            'self-start text-xs font-medium text-ink-3 hover:text-ink hover:underline',
            ask && 'rounded-full border border-line px-2.5 py-1 hover:no-underline',
          )}
        >
          {showTrace ? 'Hide trace' : `Show trace (${hiddenCount} step${hiddenCount === 1 ? '' : 's'})`}
        </button>
      )}
      {collapseRepeatedChecks(visible).map(({ item, count, detail }) => {
        switch (item.type) {
          case 'user':
            if (ask) {
              return (
                <div key={item.id} className="group flex flex-col gap-1">
                  <UserBubble content={item.content} variant="ask" />
                  <MessageActions
                    content={item.content}
                    align="end"
                    onEdit={
                      item.id === lastUserId && onEditLast ? () => onEditLast(item.content) : undefined
                    }
                  />
                </div>
              );
            }
            return <UserBubble key={item.id} content={item.content} />;
          case 'question':
            // While it is open, the live banner under the list asks it.
            if (item.answer === undefined) return null;
            return (
              <AwaitingBanner
                key={item.id}
                state={{
                  kind: 'input',
                  prompt: item.prompt,
                  pendingTool: null,
                  nodeId: null,
                  ...(item.choices ? { choices: item.choices } : {}),
                }}
                answered={{ answer: item.answer }}
              />
            );
          case 'assistant':
            if (ask) {
              return (
                <div key={item.id} className="group flex flex-col gap-1">
                  <div className="flex gap-3">
                    <AskAvatar />
                    <AssistantBubble
                      content={item.content}
                      streaming={item.streaming}
                      citations={item.citations}
                      variant="ask"
                    />
                  </div>
                  {!item.streaming && (
                    <MessageActions
                      content={item.content}
                      align="start"
                      rateRunId={ratedAnswers.has(item.id) ? item.runId : undefined}
                    />
                  )}
                </div>
              );
            }
            return (
              <AssistantBubble
                key={item.id}
                content={item.content}
                streaming={item.streaming}
                citations={item.citations}
              />
            );
          case 'think':
            return (
              <ThinkBubble
                key={item.id}
                iteration={item.iteration}
                summary={item.summary}
                member={item.member}
              />
            );
          case 'act':
            return (
              <ActBubble
                key={item.id}
                actType={item.actType}
                target={item.target}
                member={item.member}
              />
            );
          case 'observe':
            return <ObserveBubble key={item.id} summary={item.summary} member={item.member} />;
          case 'guardrail':
            if (item === firstSkipped) return <SkippedChecksNotice key={item.id} items={items} />;
            return (
              <GuardrailBadge
                key={item.id}
                rule={item.rule}
                action={item.action}
                detail={detail}
                count={count}
              />
            );
          case 'banner':
            return (
              <RunBanner
                key={item.id}
                status={item.status}
                message={item.message}
                onRetry={item === items.at(-1) ? onRetry : undefined}
                retrying={retrying}
              />
            );
          case 'retracted':
            return <RetractedBubble key={item.id} />;
          case 'flow_edit':
            return <FlowEditChip key={item.id} op={item.op} summary={item.summary} />;
          case 'open_items':
            return (
              <OpenItemsList key={item.id} items={item.items} onSelectNode={onSelectNode} />
            );
          default:
            return null;
        }
      })}
      {ask
        ? thinking &&
          !streamingAnswer &&
          (activity.length ? (
            activity.map((line) => <AskThinking key={line.member} label={activityLabel(line)} />)
          ) : (
            <AskThinking label="Thinking…" />
          ))
        : activity.map((line, index) => (
            <MemberActivityLine key={`${line.member}-${index}`} {...line} />
          ))}
    </div>
  );
}

export interface ChatInputBarProps {
  enabled: boolean;
  placeholder: string;
  onSend: (content: string) => void;
  pending?: boolean;
  /** Incremented by the "Try your crew" header control to focus this input
   *  — a crew has no test run, so its run affordance opens the chat. */
  focusSignal?: number;
  /** Load text into the draft without sending it — the composer's empty
   *  state offers example prompts the user is meant to edit before sending.
   *  Re-applied whenever `nonce` changes, so clicking the same example twice
   *  after typing over it still works. */
  prefill?: { text: string; nonce: number };
}

export function ChatInputBar({
  enabled,
  placeholder,
  onSend,
  pending,
  focusSignal,
  prefill,
}: ChatInputBarProps) {
  const [draft, setDraft] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);
  const prefillNonce = prefill?.nonce ?? 0;
  const prefillText = prefill?.text ?? '';

  useEffect(() => {
    if (!prefillNonce) return;
    setDraft(prefillText);
    inputRef.current?.focus();
    // `prefillText` is deliberately not a dependency: the nonce is the signal,
    // so re-rendering with the same example does not overwrite the user's edit.
  }, [prefillNonce]);

  // Focus on each new signal (0 is the initial no-op). Skipped while disabled —
  // a mid-run input is not focusable, matching the `disabled` attribute below.
  useEffect(() => {
    if (!focusSignal || !enabled) return;
    inputRef.current?.focus();
  }, [focusSignal, enabled]);

  const submit = () => {
    const text = draft.trim();
    if (!text || !enabled || pending) return;
    onSend(text);
    setDraft('');
  };

  return (
    <div
      className={cn(
        'mt-3 flex items-center gap-2 rounded-md border border-line-2 bg-surface py-2 pr-2 pl-3.5',
        !enabled && 'opacity-55',
      )}
    >
      <input
        ref={inputRef}
        className="min-w-0 flex-1 border-0 bg-transparent text-sm text-ink outline-none placeholder:text-ink-3 disabled:cursor-not-allowed"
        placeholder={placeholder}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            submit();
          }
        }}
        disabled={!enabled || pending}
      />
      <Button size="sm" onClick={submit} disabled={!enabled || pending || !draft.trim()}>
        Send
      </Button>
    </div>
  );
}
