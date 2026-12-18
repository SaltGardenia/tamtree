/**
 * Run progress over SSE events. `applyRunEvent` is a pure
 * reducer from wire payloads to per-node run state and the crew chat transcript
 * — the canvas rings, output drawer, and chat panel all read `RunProgress`.
 */

import type { ProposedChange } from '../composer/proposal';
import type { FlowDefinition, RunStatus } from '../types';

export interface NodeRunState {
  status: RunStatus;
  outputRef: string | null;
  durationMs: number | null;
  stepStatus: string | null;
  /** Why this step failed, from `run_failed`'s `message` when the worker
   *  blamed this node (`node_id`). Null everywhere else — including on a
   *  `step_complete` failure, which carries no reason on the wire. The canvas
   *  shows this beside the failed tile; without it the tile can only say
   *  "something here went wrong", which is not worth a colour. */
  error: string | null;
  /** A failed Code step's line — where in the code it broke, 1-based — and the
   *  fingerprint of the code that ran (`codeDigest`, `lib/api/code.ts`), both from
   *  its `step_complete`. The panel paints the line only while its buffer still
   *  hashes to `errorCodeHash`; once edited, the number is only *said*.
   *  Absent on every other step and from a worker that predates them. */
  errorLine?: number | null;
  errorCodeHash?: string | null;
  /** The parameter `run_failed` blamed, when the classified error names one —
   *  what the banner's "Open the failing …" link opens. */
  errorField?: string | null;
  /** When this run of the step started, by the client's clock — same
   *  reasoning as `RunProgress.startedAt`: the wire carries no worker
   *  timestamp the viewer can trust. Stamped on `step_start`, cleared once
   *  the step reaches a terminal state; the ticking-elapsed pill only reads
   *  it while `status === 'running'`, so a stale value lingering would never
   *  be shown, but clearing it is the honest answer to "when did the step
   *  that already finished start ticking" — nobody's asking anymore. */
  startedAt: number | null;
  /** The step handed its work off and is waiting — for a callback to
   *  its resume URL, or on a poll schedule — until `deadline` (ISO). Set by
   *  `step_waiting`; the step's next `step_start`/`step_complete` builds a fresh
   *  state without it.
   *  The run stays `running`; this is what turns a spinner into "Waiting for
   *  callback · 58 min left". */
  waiting?: RunWaiting | null;
  /** Step Workbench: the side-effect guard ran this step as a dry run —
   *  it built its request and sent nothing. From `step_complete`; absent from
   *  a worker that predates it. */
  dryRun?: boolean;
}

export interface RunWaiting {
  kind: 'callback' | 'poll';
  deadline: string;
}

/** The tile's words for a waiting step, at `now` (ms). Minutes while under
 *  two hours, then hours, then days — the precision a person waiting wants. */
export function waitingLabel(waiting: RunWaiting, now: number): string {
  const what = waiting.kind === 'poll' ? 'Checking on the job' : 'Waiting for callback';
  const left = Date.parse(waiting.deadline) - now;
  if (!Number.isFinite(left)) return what;
  if (left <= 0) return `${what} · time is up`;
  // Rounded, not ceiled: the deadline lands a few seconds after "now + max
  // wait", and ceil read a 60-minute wait as "61 min left". Never "0 min".
  const minutes = Math.max(1, Math.round(left / 60_000));
  if (minutes < 120) return `${what} · ${minutes} min left`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${what} · ${hours} h left`;
  return `${what} · ${Math.round(hours / 24)} d left`;
}

export type ChatRunStatus =
  | 'idle'
  | 'running'
  | 'awaiting_human'
  | 'succeeded'
  | 'failed'
  | 'cancelled';

export interface PendingTool {
  name: string;
  args: Record<string, unknown>;
}

export interface AwaitingHumanState {
  kind: 'input' | 'approval';
  prompt: string;
  pendingTool: PendingTool | null;
  /**
   * The gate's node, for a **pipeline** approval. `tamtree.approval` publishes
   * `node_id` and the crew's tool approval does not, which is the whole
   * difference between the two shapes this one event carries — and dropping it
   * was why a parked pipeline run could not say *where* it was parked.
   * `null` for a crew gate, which is answered through its conversation.
   */
  nodeId: string | null;
  /**
   * The answers a crew's `request_human_input` offered, for the chat to show
   * as buttons. Absent when it offered none, or for an approval. The reply is
   * still free text: a typed answer is as good as a picked one.
   */
  choices?: string[];
}

/**
 * issues-manual #5: every item carries the wire's `seq` (or a
 * synthesized one, for items no single wire event owns — see `nextChatSeq`),
 * so the transcript can be sorted back into true event order after an SSE
 * reconnect/retry delivers events out of arrival order. Plain array-append
 * order used to be the only ordering there was.
 */
interface ChatItemBase {
  id: string;
  seq: number;
}

/** One passage an answer cites, as the run's `citations` event carries it. */
export interface AnswerCitation {
  n: number;
  chunk_id?: string;
  kb_id?: string;
  document_id?: string;
  title?: string;
  uri?: string;
  page?: number;
  image_ref?: string;
  snippet?: string;
}

/**
 * Who a trace item belongs to. A crew member's own steps carry its name
 * and the `delegationId` of the lead's `task` call they ran inside; the lead's
 * own items carry neither, except its delegation's returned result, which is
 * stamped with the member. `callId` pairs a delegation's act with that
 * result, which is how the chat knows a delegation is still open.
 */
interface MemberStep {
  member?: string | null;
  delegationId?: string | null;
  callId?: string | null;
}

export type ChatItem =
  | (ChatItemBase & { type: 'user'; content: string })
  | (ChatItemBase & {
      type: 'assistant';
      content: string;
      streaming?: boolean;
      /** The turn (run) that wrote it, so a reply can be rated. */
      runId?: string;
      /** The passages the answer cites as `[n]`. */
      citations?: AnswerCitation[];
    })
  | (ChatItemBase & MemberStep & { type: 'think'; iteration: number; summary: string })
  | (ChatItemBase &
      MemberStep & { type: 'act'; iteration: number; actType: 'tool' | 'delegate'; target: string })
  | (ChatItemBase & MemberStep & { type: 'observe'; iteration: number; summary: string })
  | (ChatItemBase & {
      type: 'guardrail';
      rule: string;
      action: string;
      detail: string | null;
      iteration: number;
    })
  | (ChatItemBase & {
      type: 'banner';
      status: 'succeeded' | 'failed' | 'cancelled';
      message?: string;
      /** The failed run's taxonomy code, so a panel can offer the next step. */
      errorCode?: string;
    })
  // A question the crew asked (`request_human_input`), kept in the transcript
  // so the person can see what each reply answered. While it is open the live
  // banner under the list asks it; once answered, the list shows it, with the
  // reply in `answer`.
  | (ChatItemBase & { type: 'question'; prompt: string; choices?: string[]; answer?: string })
  // A placeholder left in place of an answer an async guardrail retracted.
  | (ChatItemBase & { type: 'retracted' })
  // One edit the composer applied to its working copy — advisory chip
  // UI. The authoritative result of the turn is `composerResult.definition`.
  | (ChatItemBase & { type: 'flow_edit'; op: string; summary: string; revision: number })
  // What the user still has to finish. `nodeId` is resolved
  // by the panel against the applied definition — an item naming a real step
  // becomes a chip that selects it, landing the user on the param panel where
  // the job actually gets done.
  | (ChatItemBase & { type: 'open_items'; items: { text: string; nodeId: string | null }[] })
  // The turn's product, offered rather than applied. Derived client-side
  // from the definition `composer_done` carried (`composer/proposal.ts`) and
  // frozen at that moment: the list is a statement about what *this turn*
  // proposed, and one that rewrote itself as the canvas moved underneath would
  // stop being that. The canvas holds the pending definition and draws it; this
  // holds the record, including after the decision is made — a discarded
  // proposal stays in the log, because discarding is a decision, not a delete.
  | (ChatItemBase & {
      type: 'proposal';
      changes: ProposedChange[];
      status: 'pending' | 'applied' | 'discarded';
      /** How many steps it adds — the applied footer's "+N nodes". */
      addedNodes: number;
      /** How long the turn that produced this took, measured client-side from
       *  `RunProgress.startedAt`. Recorded once, when the card is built, for the
       *  same reason a step's `durationMs` is: a number that keeps ticking after
       *  the thing it measures has finished is not an elapsed time. `null` when
       *  the turn had no start to measure from. */
      elapsedMs: number | null;
    });

export interface UsageState {
  tokensIn: number;
  tokensOut: number;
  costUsd: number;
}

/**
 * The finished product of a composer turn. The reducer only *records*
 * it — applying a definition touches the canvas, which is an effect, so the
 * panel does that once per `turnId + revision` and the reducer stays pure.
 */
export interface ComposerResult {
  status: 'applied' | 'no_changes' | 'failed';
  definition: FlowDefinition | null;
  openItems: string[];
  revision: number;
}

export interface RunProgress {
  runId: string;
  /**
   * The own vocabulary, `awaiting_human` included. It was missing, and its
   * absence was a defect rather than an omission: the gate only moved
   * `chatStatus`, so a session run parked on `tamtree.approval` went on
   * reporting `running` — a spinning ticker on a run that had stopped and was
   * waiting for a person, corrected only by a reload, which is the tell.
   * `queued` is deliberately still absent: a progress exists because a run was
   * started here, so there is no queued state this reducer can be in.
   */
  status: 'running' | 'awaiting_human' | 'succeeded' | 'failed' | 'cancelled';
  /** When the client started this run (`Date.now()`), so elapsed time is a
   *  measured fact rather than something inferred from step durations. The
   *  wire carries no start timestamp the editor can trust for this — the
   *  worker's clock is not the viewer's. */
  startedAt: number;
  /** When the terminal event arrived, or null while the run is in flight. A
   *  finished run's elapsed time is a fixed number; without this the readout
   *  would keep counting whenever anything else re-rendered it. */
  endedAt: number | null;
  /** Steps in the flow *as submitted*. Fixed at run start on purpose: the live
   *  canvas is editable mid-run, and letting it drive the denominator would
   *  move "3 of 5" to "3 of 6" because someone dropped a node while watching.
   *  It also means the header chip and the canvas bar cannot disagree. */
  totalSteps: number;
  nodes: Record<string, NodeRunState>;
  error: string | null;
  chatStatus: ChatRunStatus;
  messages: ChatItem[];
  awaitingHuman: AwaitingHumanState | null;
  usage: UsageState | null;
  composerResult?: ComposerResult;
  /**
   * Whether the SSE stream is still carrying this run.
   *
   * Not a run status — the run on the server is unaffected by our socket, and
   * conflating the two would report a network blip as a failed run. It is a
   * statement about *this view's* evidence, which is why everything derived
   * from `nodes` keeps its last value while it is `lost`: freezing is the
   * honest response to losing the stream. What was missing is saying so. A run
   * frozen at step 3 of 5 used to go on spinning its tile and ticking its clock
   * indefinitely, indistinguishable from a step taking a long time.
   *
   * Set by `useRunStream`'s debounced `onConnectionChange`, never by a wire
   * event. Absent on a progress built outside a stream.
   */
  connection?: 'live' | 'lost';
  /**
   * What this run's wire `seq` is shifted by before it becomes a sort key.
   * The `seq` restarts at 1 on every run, and a chat turn is its own run,
   * so a transcript carried into the next turn holds items from several runs.
   * Unshifted, turn 2's events sorted in among turn 1's and every user message
   * gathered at the top. Set by `continueRunProgress`; absent means 0.
   */
  seqBase?: number;
  /**
   * What the chat had spent before this run: the earlier turns' total. A
   * `usage` event is cumulative for its **run** only, so without this the
   * footer of a chat's second turn dropped back to that turn's own spend the
   * moment its first call reported, and a reopened chat showed nothing. The
   * footer reads `usageBase` + the run's own figure: the whole chat. Set by
   * `continueRunProgress`; absent means nothing before.
   */
  usageBase?: UsageState | null;
}

/** The per-run monotonic ordering — every wire event carries it except
 *  `token` (best-effort pub/sub, no `publish_stamped`, always `0`). */
interface WirePayloadBase {
  seq: number;
}
/** Wire shapes, narrowed to the fields the editor consumes. */
/**
 * The qualified step id, equal to the `node_id` of the `run_steps` row this
 * event opens or closes (`enrich.format`, `batch:3.send` — see
 * `RUN_STEP_PATH_SEP` in `lib/api/flows.ts`). `step_id` stays the bare canvas node
 * id, which means a nested step's `step_id` can collide with an unrelated node
 * of *this* flow; `step_path` is the identity that cannot. Optional: an earlier
 * worker sends none, and a reader falls back to `step_id` — right for a
 * top-level step, ambiguous only inside nesting, which is the behaviour today.
 */
interface StepPathFields {
  step_path?: string | null;
}
interface StepStartPayload extends WirePayloadBase, StepPathFields {
  event: 'step_start';
  step_id: string;
}
interface StepWaitingPayload extends WirePayloadBase, StepPathFields {
  event: 'step_waiting';
  step_id: string;
  kind: 'callback' | 'poll';
  deadline: string;
}
interface StepCompletePayload extends WirePayloadBase, StepPathFields {
  event: 'step_complete';
  step_id: string;
  status: string;
  duration_ms: number;
  output_ref: string | null;
  /**
   * `node_id` repeats `step_id` so both step events read the same pair;
   * `iteration` names the loop pass. The counts are `null` when unmeasured and
   * `0` for a measured nothing — the tree draws `—` for the first and `0` for
   * the second, and a failed step reports `0` out because that is a fact about
   * the step rather than a gap in the record.
   */
  node_id?: string | null;
  iteration?: number | null;
  items_in?: number | null;
  items_out?: number | null;
  ports?: Record<string, number> | null;
  /** A failed Code step: the line its code broke on and that code's
   *  fingerprint. Optional on the same terms as the counts above. */
  error_line?: number | null;
  code_hash?: string | null;
  /** Ran as a dry run (Step Workbench). Optional like the fields above. */
  dry_run?: boolean | null;
}
interface RunCompletePayload extends WirePayloadBase {
  event: 'run_complete';
  status: string;
}
interface RunFailedPayload extends WirePayloadBase {
  event: 'run_failed';
  error_code: string;
  message: string;
  /**
   * Blame and its support handle, as the worker classified them. All
   * optional: a run that failed before this shipped carries none of them, so
   * readers derive the category from `error_code` rather than assume it is
   * here.
   */
  category?: string;
  ref?: string | null;
  node_id?: string | null;
  attempt?: number;
  /** The parameter at fault, when the classified error names one. */
  field?: string | null;
}
interface TokenPayload extends WirePayloadBase {
  event: 'token';
  step_id: string;
  delta: string;
}
interface ThinkPayload extends WirePayloadBase {
  event: 'think';
  iteration: number;
  summary: string;
  member?: string | null;
  delegation_id?: string | null;
  /** Text the lead said, stored for the trace. Chat already has it as tokens. */
  said?: boolean | null;
}
interface ActPayload extends WirePayloadBase {
  event: 'act';
  iteration: number;
  act_type: 'tool' | 'delegate';
  target: string;
  member?: string | null;
  delegation_id?: string | null;
  call_id?: string | null;
}
interface ObservePayload extends WirePayloadBase {
  event: 'observe';
  iteration: number;
  summary: string;
  member?: string | null; // The crew member this result is attributed to
  delegation_id?: string | null;
  call_id?: string | null;
}
interface AwaitingHumanPayload extends WirePayloadBase {
  event: 'awaiting_human';
  kind: 'input' | 'approval';
  prompt: string;
  /* Two shapes over one event. The crew's tool approval sends `{name, args}`;
     the pipeline gate sends `{node_id, step_id, message, items_count, …}`
     (`activities/pipeline.py`). Typed as the union rather than as the crew's
     half, which is what silently discarded the pipeline's every field. */
  payload:
    | { name?: string; args?: Record<string, unknown>; node_id?: string; choices?: unknown }
    | null;
}
interface HumanMessagePayload extends WirePayloadBase {
  event: 'human_message';
  content: string;
}
interface GuardrailPayload extends WirePayloadBase {
  event: 'guardrail';
  rule: string;
  action: string;
  detail: string | null;
  iteration?: number;
  retracted_step_id?: string | null; // Retract the flagged streamed answer
}
interface UsagePayload extends WirePayloadBase {
  event: 'usage';
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
}
interface CitationsPayload extends WirePayloadBase {
  event: 'citations';
  citations: AnswerCitation[];
}
interface FlowEditPayload extends WirePayloadBase {
  event: 'flow_edit';
  op: string;
  node_id: string | null;
  summary: string;
  revision: number;
}
interface ComposerDonePayload extends WirePayloadBase {
  event: 'composer_done';
  status: 'applied' | 'no_changes' | 'failed';
  definition: FlowDefinition | null;
  open_items: string[];
  revision: number;
}

type KnownEvent =
  | StepStartPayload
  | StepWaitingPayload
  | StepCompletePayload
  | RunCompletePayload
  | RunFailedPayload
  | TokenPayload
  | ThinkPayload
  | ActPayload
  | ObservePayload
  | AwaitingHumanPayload
  | HumanMessagePayload
  | GuardrailPayload
  | UsagePayload
  | CitationsPayload
  | FlowEditPayload
  | ComposerDonePayload;

let chatSeq = 0;
function chatId(prefix: string): string {
  chatSeq += 1;
  return `${prefix}-${chatSeq}`;
}

/**
 * The sort key for a new chat item. A real wire `seq` (`token` excepted —
 * always `0`, per `WirePayloadBase`) is authoritative and used as-is; anything
 * else (a token's first bubble, an optimistic user echo, the composer's
 * synthetic summary/open-items chips) gets appended after whatever is already
 * in the transcript, matching today's append-time behaviour for exactly the
 * events that carry no reliable ordering of their own.
 */
export function nextChatSeq(messages: ChatItem[], wireSeq = 0): number {
  if (wireSeq > 0) return wireSeq;
  let max = 0;
  for (const item of messages) max = Math.max(max, item.seq);
  return max + 1;
}

/** Stable sort into true wire order (issues-manual #5) — an SSE
 *  reconnect/retry/replay can deliver events out of arrival order, and plain
 *  array-append has no way to correct for that afterwards. */
function sortChatItems(messages: ChatItem[]): ChatItem[] {
  return [...messages].sort((a, b) => a.seq - b.seq);
}

export function newRunProgress(
  runId: string,
  totalSteps = 0,
  startedAt: number = Date.now(),
): RunProgress {
  return {
    runId,
    startedAt,
    endedAt: null,
    totalSteps,
    status: 'running',
    nodes: {},
    error: null,
    chatStatus: 'running',
    messages: [],
    awaitingHuman: null,
    usage: null,
  };
}

/** The next turn of a chat whose transcript is already on screen: a fresh run
 *  that keeps `previous`'s messages and usage, with its wire `seq` shifted past
 *  everything already there so its items sort after them (see `seqBase`), and
 *  its spend added to the chat's so far (see `usageBase`). */
export function continueRunProgress(runId: string, previous: RunProgress): RunProgress {
  return {
    ...newRunProgress(runId),
    messages: previous.messages,
    usage: previous.usage,
    usageBase: previous.usage,
    seqBase: nextChatSeq(previous.messages) - 1,
  };
}

/** Idle chat transcript before the first crew test message lands. */
export function idleChatProgress(startedAt: number = Date.now()): RunProgress {
  return {
    runId: '',
    startedAt,
    endedAt: null,
    totalSteps: 0,
    status: 'running',
    nodes: {},
    error: null,
    chatStatus: 'idle',
    messages: [],
    awaitingHuman: null,
    usage: null,
  };
}

export const KNOWN_EVENTS = new Set([
  'step_start',
  'step_waiting',
  'step_complete',
  'run_complete',
  'run_failed',
  'token',
  'think',
  'act',
  'observe',
  'awaiting_human',
  'human_message',
  'guardrail',
  'usage',
  'citations',
  'flow_edit',
  'composer_done',
]);

function isKnownEvent(data: unknown): data is KnownEvent {
  return (
    typeof data === 'object' &&
    data !== null &&
    'event' in data &&
    KNOWN_EVENTS.has(String((data as { event: unknown }).event))
  );
}

function pendingToolFromPayload(
  payload: AwaitingHumanPayload['payload'],
): PendingTool | null {
  if (!payload?.name) return null;
  return { name: payload.name, args: payload.args ?? {} };
}

/** The offered answers, as the widget reads them: non-empty strings only, so
 *  a malformed list reads as no choices rather than as blank buttons. */
function choicesFromPayload(payload: AwaitingHumanPayload['payload']): string[] | undefined {
  if (!Array.isArray(payload?.choices)) return undefined;
  const choices = payload.choices.filter(
    (choice): choice is string => typeof choice === 'string' && choice.trim() !== '',
  );
  return choices.length > 0 ? choices : undefined;
}

function appendToken(messages: ChatItem[], delta: string, runId?: string): ChatItem[] {
  const last = messages[messages.length - 1];
  if (last?.type === 'assistant' && last.streaming) {
    return [
      ...messages.slice(0, -1),
      { ...last, content: last.content + delta },
    ];
  }
  return [
    ...messages,
    {
      id: chatId('assistant'),
      seq: nextChatSeq(messages),
      type: 'assistant',
      content: delta,
      streaming: true,
      ...(runId ? { runId } : {}),
    },
  ];
}

/** Citations follow the answer they belong to — the latest one. */
function attachCitations(messages: ChatItem[], citations: AnswerCitation[]): ChatItem[] {
  if (!citations.length) return messages;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const item = messages[i];
    if (item.type === 'assistant') {
      const next = messages.slice();
      next[i] = { ...item, citations };
      return next;
    }
  }
  return messages;
}

/** Close every still-streaming answer, not just a trailing one: a `guardrail`
 *  badge lands after the answer and before `run_complete`, so the answer is no
 *  longer last when the turn ends and its caret would otherwise blink forever. */
function finalizeAssistantStream(messages: ChatItem[]): ChatItem[] {
  if (!messages.some((item) => item.type === 'assistant' && item.streaming)) return messages;
  return messages.map((item) =>
    item.type === 'assistant' && item.streaming ? { ...item, streaming: false } : item,
  );
}

/** Replace the most recent assistant answer with a retracted placeholder
 * (the crew streams all answers under one `crew` step, so the flagged content
 * is the latest assistant bubble). No-op when there is no assistant bubble. */
function retractLastAssistant(messages: ChatItem[]): ChatItem[] {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (messages[i].type === 'assistant') {
      const next = [...messages];
      // Same slot, same seq — a retraction replaces the bubble in place, it
      // does not move it.
      next[i] = { id: messages[i].id, seq: messages[i].seq, type: 'retracted' };
      return next;
    }
  }
  return messages;
}

function parseHumanContent(content: string): string {
  try {
    const parsed = JSON.parse(content) as { message?: string; decision?: string };
    if (parsed.decision) return parsed.message?.trim() || parsed.decision;
  } catch {
    /* plain text */
  }
  return content;
}

/** Both chat panels append an optimistic `optimistic-…` user item
 *  the moment a message is sent, before the server has echoed it back over
 *  SSE. Nothing reconciled the two, so every user turn printed twice. Replace
 *  the trailing optimistic item when this `human_message` matches what it
 *  held; otherwise (no optimistic item, or the content genuinely differs —
 *  e.g. a decision posted with no local echo) append as before. */
/** Keep an `input` question in the transcript. A re-delivered event for the
 *  question still open adds nothing. */
function askQuestion(
  messages: ChatItem[],
  data: AwaitingHumanPayload,
  choices: string[] | undefined,
): ChatItem[] {
  if (data.kind !== 'input') return messages;
  const open = messages[openQuestionIndex(messages)];
  if (open?.type === 'question' && open.prompt === data.prompt) return messages;
  return [
    ...messages,
    {
      id: chatId('question'),
      seq: nextChatSeq(messages, data.seq),
      type: 'question',
      prompt: data.prompt,
      ...(choices ? { choices } : {}),
    },
  ];
}

/** The reply answers the question still open, if there is one. */
function answerQuestion(messages: ChatItem[], content: string): ChatItem[] {
  const open = openQuestionIndex(messages);
  if (open === -1) return messages;
  return messages.map((item, index) =>
    index === open && item.type === 'question' ? { ...item, answer: content } : item,
  );
}

function openQuestionIndex(messages: ChatItem[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const item = messages[index];
    if (item?.type === 'question' && item.answer === undefined) return index;
  }
  return -1;
}

function reconcileHumanMessage(messages: ChatItem[], content: string, wireSeq: number): ChatItem[] {
  const last = messages.at(-1);
  if (last?.type === 'user' && last.id.startsWith('optimistic-') && last.content === content) {
    return [...messages.slice(0, -1), { id: chatId('user'), seq: wireSeq, type: 'user', content }];
  }
  return [...messages, { id: chatId('user'), seq: wireSeq, type: 'user', content }];
}

/** Injectable clock, so the reducer stays deterministic under test. */
let now = (): number => Date.now();

/** Test seam: pin the clock `applyRunEvent` stamps terminal events with. */
export function setRunClock(clock: () => number): void {
  now = clock;
}

/** Attach a run-level failure reason to the node the worker blamed. */
function blameNode(
  nodes: Record<string, NodeRunState>,
  nodeId: string | null | undefined,
  message: string,
  field?: string | null,
): Record<string, NodeRunState> {
  if (!nodeId) return nodes;
  const existing = nodes[nodeId];
  return {
    ...nodes,
    [nodeId]: {
      status: 'failed',
      outputRef: existing?.outputRef ?? null,
      durationMs: existing?.durationMs ?? null,
      stepStatus: existing?.stepStatus ?? null,
      error: message,
      // The step's own `step_complete` came first and said where its code
      // broke; the run-level blame adds the why without erasing the where.
      errorLine: existing?.errorLine ?? null,
      errorCodeHash: existing?.errorCodeHash ?? null,
      errorField: field ?? null,
      dryRun: existing?.dryRun ?? false,
      startedAt: null,
    },
  };
}

export interface ApplyRunEventOptions {
  /** Rewrites a `human_message` echo before it is matched with the optimistic
   *  copy. Ask passes one that drops the lines its server adds to each message,
   *  so the echo equals what the person typed and the two bubbles become one. */
  normalizeEcho?: (content: string) => string;
}

/** Fold one SSE `data:` payload (already JSON-parsed) into the progress —
 *  issues-manual #5: sorted back into true wire order before returning, since
 *  an SSE reconnect/retry/replay can hand this one event's payload to the
 *  reducer out of the order the worker actually produced it in. */
export function applyRunEvent(progress: RunProgress, data: unknown): RunProgress {
  return applyRunEventWith(progress, data, {});
}

/** `applyRunEvent` with the caller's own echo handling. */
export function applyRunEventWith(
  progress: RunProgress,
  data: unknown,
  options: ApplyRunEventOptions,
): RunProgress {
  const next = applyRunEventUnsorted(progress, shiftWireSeq(data, progress.seqBase ?? 0), options);
  return next.messages === progress.messages
    ? next
    : { ...next, messages: sortChatItems(next.messages) };
}

/** A real wire `seq` moved past the turns before this run; a token's `0`
 *  stays `0`, so `nextChatSeq` still appends it. */
function shiftWireSeq(data: unknown, base: number): unknown {
  if (base === 0 || typeof data !== 'object' || data === null) return data;
  const seq = (data as { seq?: unknown }).seq;
  return typeof seq === 'number' && seq > 0 ? { ...data, seq: seq + base } : data;
}

function applyRunEventUnsorted(
  progress: RunProgress,
  data: unknown,
  options: ApplyRunEventOptions,
): RunProgress {
  if (!isKnownEvent(data)) return progress;
  switch (data.event) {
    case 'step_start':
      return {
        ...progress,
        nodes: {
          ...progress.nodes,
          [data.step_id]: {
            status: 'running',
            outputRef: null,
            durationMs: null,
            stepStatus: null,
            error: null,
            startedAt: now(),
          },
        },
      };
    case 'step_waiting': {
      const current = progress.nodes[data.step_id];
      return {
        ...progress,
        nodes: {
          ...progress.nodes,
          [data.step_id]: {
            status: 'running',
            outputRef: null,
            durationMs: null,
            stepStatus: null,
            error: null,
            startedAt: current?.startedAt ?? now(),
            waiting: { kind: data.kind, deadline: data.deadline },
          },
        },
      };
    }
    case 'step_complete':
      return {
        ...progress,
        messages: finalizeAssistantStream(progress.messages),
        nodes: {
          ...progress.nodes,
          [data.step_id]: {
            status: data.status === 'succeeded' ? 'succeeded' : 'failed',
            outputRef: data.output_ref,
            durationMs: data.duration_ms,
            stepStatus: data.status,
            error: null,
            errorLine: data.error_line ?? null,
            errorCodeHash: data.code_hash ?? null,
            dryRun: data.dry_run ?? false,
            startedAt: null,
          },
        },
      };
    case 'run_complete': {
      // A stopped run is not a fault — collapsing it into 'failed' would put
      // the red banner and "Run failed" copy on a run that ended exactly the
      // way the person who stopped it asked for.
      const terminal =
        data.status === 'succeeded'
          ? 'succeeded'
          : data.status === 'cancelled'
            ? 'cancelled'
            : 'failed';
      return {
        ...progress,
        status: terminal,
        endedAt: now(),
        chatStatus: terminal,
        awaitingHuman: null,
        messages: [
          ...finalizeAssistantStream(progress.messages),
          {
            id: chatId('banner'),
            seq: nextChatSeq(progress.messages, data.seq),
            type: 'banner',
            status: terminal,
          },
        ],
      };
    }
    case 'run_failed':
      return {
        ...progress,
        status: 'failed',
        endedAt: now(),
        chatStatus: 'failed',
        error: data.message,
        /* Gives `run_failed` the node it blamed. That was being dropped:
           the reason reached the chat banner but never the step it was about,
           so the canvas could only colour a tile red. Fold it onto that node —
           and mark it failed, since a run can die before the step ever emits a
           `step_complete`. `node_id` is optional (runs from before carry
           none), so a payload without it leaves the node map alone. */
        nodes: blameNode(progress.nodes, data.node_id, data.message, data.field),
        awaitingHuman: null,
        messages: [
          ...finalizeAssistantStream(progress.messages),
          {
            id: chatId('banner'),
            seq: nextChatSeq(progress.messages, data.seq),
            type: 'banner',
            status: 'failed',
            message: data.message,
            errorCode: data.error_code,
          },
        ],
      };
    case 'token':
      return {
        ...progress,
        chatStatus: 'running',
        awaitingHuman: null,
        messages: appendToken(progress.messages, data.delta, progress.runId || undefined),
      };
    case 'think':
      // The lead's own text, stored so the trace can show it. It reached
      // chat as `token` deltas already; appending it would say it twice.
      if (data.said) return progress;
      return {
        ...progress,
        chatStatus: 'running',
        awaitingHuman: null,
        messages: [
          ...finalizeAssistantStream(progress.messages),
          {
            id: chatId('think'),
            seq: nextChatSeq(progress.messages, data.seq),
            type: 'think',
            iteration: data.iteration,
            summary: data.summary,
            member: data.member ?? null,
            delegationId: data.delegation_id ?? null,
          },
        ],
      };
    case 'act':
      return {
        ...progress,
        chatStatus: 'running',
        awaitingHuman: null,
        messages: [
          ...finalizeAssistantStream(progress.messages),
          {
            id: chatId('act'),
            seq: nextChatSeq(progress.messages, data.seq),
            type: 'act',
            iteration: data.iteration,
            actType: data.act_type,
            target: data.target,
            member: data.member ?? null,
            delegationId: data.delegation_id ?? null,
            callId: data.call_id ?? null,
          },
        ],
      };
    case 'observe':
      return {
        ...progress,
        chatStatus: 'running',
        messages: [
          ...finalizeAssistantStream(progress.messages),
          {
            id: chatId('observe'),
            seq: nextChatSeq(progress.messages, data.seq),
            type: 'observe',
            iteration: data.iteration,
            summary: data.summary,
            member: data.member ?? null,
            delegationId: data.delegation_id ?? null,
            callId: data.call_id ?? null,
          },
        ],
      };
    case 'awaiting_human': {
      const choices = data.kind === 'input' ? choicesFromPayload(data.payload) : undefined;
      return {
        ...progress,
        status: 'awaiting_human',
        chatStatus: 'awaiting_human',
        awaitingHuman: {
          kind: data.kind,
          prompt: data.prompt,
          pendingTool: pendingToolFromPayload(data.payload),
          nodeId: typeof data.payload?.node_id === 'string' ? data.payload.node_id : null,
          ...(choices ? { choices } : {}),
        },
        messages: askQuestion(finalizeAssistantStream(progress.messages), data, choices),
      };
    }
    case 'human_message': {
      const content = (options.normalizeEcho ?? ((text: string) => text))(
        parseHumanContent(data.content),
      );
      return {
        ...progress,
        status: 'running',
        chatStatus: 'running',
        awaitingHuman: null,
        messages: reconcileHumanMessage(
          answerQuestion(progress.messages, content),
          content,
          nextChatSeq(progress.messages, data.seq),
        ),
      };
    }
    case 'guardrail': {
      // A `retract_and_regenerate` decision pulls the flagged answer off
      // the surface, then leaves the guardrail badge explaining why.
      const base = data.retracted_step_id
        ? retractLastAssistant(progress.messages)
        : progress.messages;
      return {
        ...progress,
        messages: [
          ...base,
          {
            id: chatId('guardrail'),
            seq: nextChatSeq(base, data.seq),
            type: 'guardrail',
            rule: data.rule,
            action: data.action,
            detail: data.detail,
            iteration: data.iteration ?? 0,
          },
        ],
      };
    }
    case 'citations':
      return {
        ...progress,
        messages: attachCitations(
          progress.messages,
          (Array.isArray(data.citations) ? data.citations : []).filter(
            (c) => typeof c?.n === 'number',
          ),
        ),
      };
    case 'usage': {
      // The event is this run's running total; the footer is the chat's.
      const base = progress.usageBase;
      return {
        ...progress,
        usage: {
          tokensIn: (base?.tokensIn ?? 0) + data.tokens_in,
          tokensOut: (base?.tokensOut ?? 0) + data.tokens_out,
          costUsd: (base?.costUsd ?? 0) + data.cost_usd,
        },
      };
    }
    case 'flow_edit':
      // Chip strip only. The canvas is not touched until `composer_done`, so a
      // turn the user stops mid-way leaves their draft exactly as it was.
      return {
        ...progress,
        chatStatus: 'running',
        messages: [
          ...finalizeAssistantStream(progress.messages),
          {
            id: chatId('flow-edit'),
            seq: nextChatSeq(progress.messages, data.seq),
            type: 'flow_edit',
            op: data.op,
            summary: data.summary,
            revision: data.revision,
          },
        ],
      };
    case 'composer_done':
      // Recorded, not applied — see `ComposerResult`. `run_complete` /
      // `run_failed` still follows and is what closes the stream.
      return {
        ...progress,
        messages: finalizeAssistantStream(progress.messages),
        composerResult: {
          status: data.status,
          definition: data.definition,
          openItems: data.open_items,
          revision: data.revision,
        },
      };
  }
}

export const TERMINAL_RUN_STATUSES = new Set(['succeeded', 'failed']);
