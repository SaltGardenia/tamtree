/**
 * The crew test chat's history picker: a chat the person left (↻ restarts the
 * panel, it never deletes) reopened in the panel, so they can read it and go on
 * talking. The transcript is the one `/conversations/:id` reads
 * (`GET /api/conversations/{id}`), mapped onto the panel's own chat items.
 *
 * A latest turn that is still going is left out of the transcript: the panel
 * follows that run over its stream instead, which replays the turn's events
 * (its question included, so the "Waiting for you" banner comes back).
 *
 * A finished turn is rebuilt from its **persisted trace** when it has one: the
 * same events the panel folded in live (each member's think / act / observe,
 * the checks, the question with its choices, the reply), replayed through the
 * same reducer, then the turn's answer from the transcript. The transcript
 * alone keeps only messages, so a chat left and reopened used to come back
 * with every model step gone. A turn whose trace can't be read (pruned, or the
 * request failed) falls back to its transcript lines, as before.
 */

import {
  getRunEventsAfter,
  type RunEventOut,
  type StudioConversation,
  type StudioConversationGroup,
  type StudioRun,
  type StudioRunGroupItem,
  type TranscriptEntry,
} from '../../lib/flows';
import {
  applyRunEvent,
  continueRunProgress,
  idleChatProgress,
  type AnswerCitation,
  type ChatItem,
  type RunProgress,
  type UsageState,
} from '../run';

/** Turn states the stream still has something to say about. */
const LIVE = new Set(['queued', 'running', 'awaiting_human']);

const DECISION_TEXT: Record<string, string> = {
  approve: 'Approved',
  reject: 'Rejected',
  edit: 'Approved with edits',
  respond: 'Replied',
};

/** The editor's own test chats, newest first. A widget visitor's chat is
 *  theirs to continue, not the author's, and is the only kind that carries an
 *  `end_user_id`. The version is no guide: once a crew is published, the
 *  editor's test chat runs on the published version, not the draft. */
export function editorChats(items: readonly StudioRunGroupItem[]): StudioConversationGroup[] {
  return items.flatMap((item) =>
    item.kind === 'conversation' && item.conversation && !item.conversation.end_user_id
      ? [item.conversation]
      : [],
  );
}

/** A chat's name: its first message, as the Test panel's history list shows
 *  it. A chat with none kept as text still needs something to be called, and
 *  the run drawer's Conversations list calls it the same. */
export function conversationName(group: StudioConversationGroup): string {
  return group.title?.trim() || 'Untitled chat';
}

/** The picker's search: the chat's name, case-insensitive, all words. */
export function matchesChat(chat: StudioConversationGroup, query: string): boolean {
  const name = (chat.title ?? '').toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => name.includes(word));
}

/** A row's tooltip: what the name and the age leave out. */
export function chatSummary(chat: StudioConversationGroup): string {
  const parts = [`${chat.turns} ${chat.turns === 1 ? 'turn' : 'turns'}`];
  if (chat.failed_turns > 0) parts.push(`${chat.failed_turns} failed`);
  if (chat.latest.status === 'running' || chat.latest.status === 'awaiting_human') {
    parts.push('still going');
  }
  return parts.join(' · ');
}

function entryItems(entries: readonly TranscriptEntry[], firstSeq = 1): ChatItem[] {
  const items: ChatItem[] = [];
  entries.forEach((entry, index) => {
    const seq = firstSeq + items.length;
    const id = `history-${entry.run_id}-${index}`;
    switch (entry.kind) {
      case 'user': {
        const decided = entry.decision ? (DECISION_TEXT[entry.decision] ?? entry.decision) : null;
        const content = decided ? (entry.text ? `${decided}: ${entry.text}` : decided) : entry.text;
        items.push({ id, seq, type: 'user', content });
        return;
      }
      case 'question': {
        // An approval's verdict is its own line; only a question asked for
        // input is kept, with the reply that answered it.
        if (entry.question_kind === 'approval') return;
        const reply = entries
          .slice(index + 1)
          .find((later) => later.run_id === entry.run_id && later.kind === 'user');
        items.push({
          id,
          seq,
          type: 'question',
          prompt: entry.text,
          ...(reply ? { answer: reply.text } : {}),
        });
        return;
      }
      case 'answer': {
        // 5.7: the sources were kept with the answer, so a reopened chat's
        // `[n]` markers still open them.
        const citations = (entry.citations ?? []).filter(
          (citation): citation is AnswerCitation & Record<string, unknown> =>
            typeof citation?.n === 'number',
        );
        items.push({
          id,
          seq,
          type: 'assistant',
          content: entry.text,
          ...(citations.length > 0 ? { citations } : {}),
        });
        return;
      }
      case 'error':
        items.push({ id, seq, type: 'banner', status: 'failed', message: entry.text });
        return;
      case 'notice':
        items.push({ id, seq, type: 'banner', status: 'cancelled', message: entry.text });
    }
  });
  return items;
}

export interface ReopenedChat {
  progress: RunProgress;
  /** The latest turn, when it is still going: the panel follows its stream. */
  liveRunId: string | null;
}

/** The trace events a reopened turn is rebuilt from: what the panel shows
 *  live, less the token stream (never persisted) and the run lifecycle. */
export const TURN_TRACE_TYPES = 'think,act,observe,guardrail,awaiting_human,human_message';

/** Pages a turn's trace may take: 500 events each. A turn longer than this
 *  shows its first 5,000 steps, then its answer. */
const TRACE_PAGES = 10;

/** One turn's persisted trace, oldest first; `null` when it can't be read. */
async function loadTurnTrace(runId: string): Promise<RunEventOut[] | null> {
  const events: RunEventOut[] = [];
  let after = 0;
  try {
    for (let page = 0; page < TRACE_PAGES; page += 1) {
      const result = await getRunEventsAfter(runId, TURN_TRACE_TYPES, after);
      events.push(...result.items);
      if (result.next_after_seq === null) break;
      after = result.next_after_seq;
    }
  } catch {
    return null;
  }
  return events;
}

/** The traces of a conversation's finished turns, by run id. The live turn is
 *  left out: its stream replays it. Failures are per turn, never the reopen. */
export async function loadTurnTraces(
  conversation: StudioConversation,
): Promise<Map<string, RunEventOut[]>> {
  const settled = conversation.turns.filter((turn) => !LIVE.has(turn.status));
  const traces = await Promise.all(settled.map((turn) => loadTurnTrace(turn.id)));
  const byRun = new Map<string, RunEventOut[]>();
  settled.forEach((turn, index) => {
    const trace = traces[index];
    if (trace) byRun.set(turn.id, trace);
  });
  return byRun;
}

/** What the transcript adds to a replayed turn: how it ended. Its messages and
 *  questions came from the trace. */
const ENDINGS = new Set<TranscriptEntry['kind']>(['answer', 'error', 'notice']);

/**
 * A finished turn, appended after `before`: replayed from its trace when the
 * trace holds the turn's messages, otherwise its transcript lines. A trace
 * without the turn's `human_message` is one that was cut short or pruned, and
 * replaying it would lose the person's own words.
 */
function turnMessages(
  before: ChatItem[],
  runId: string,
  entries: readonly TranscriptEntry[],
  trace: readonly RunEventOut[] | undefined,
): ChatItem[] {
  const nextSeq = before.reduce((max, item) => Math.max(max, item.seq), 0) + 1;
  const replayable =
    trace !== undefined &&
    (trace.some((event) => event.event === 'human_message') ||
      !entries.some((entry) => entry.kind === 'user'));
  if (!replayable) return [...before, ...entryItems(entries, nextSeq)];

  let progress: RunProgress = {
    ...idleChatProgress(),
    runId,
    messages: before,
    seqBase: nextSeq - 1,
  };
  for (const event of trace) {
    progress = applyRunEvent(progress, { ...event.payload, event: event.event, seq: event.seq });
  }
  const replayed = progress.messages;
  const endSeq = replayed.reduce((max, item) => Math.max(max, item.seq), 0) + 1;
  const ending = entryItems(
    entries.filter((entry) => ENDINGS.has(entry.kind)),
    endSeq,
  );
  // A finished turn closes as a live one does: a failure or a stop has its
  // own banner; a success gets the hidden one, which also closes any
  // delegation whose result never arrived, so no "… is working" lingers.
  const closed = ending.some((item) => item.type === 'banner');
  const closer: ChatItem[] = closed
    ? []
    : [{ id: `history-${runId}-done`, seq: endSeq + ending.length, type: 'banner', status: 'succeeded' }];
  return [...replayed, ...ending, ...closer];
}

/**
 * The footer's figures for a reopened chat: what the whole chat has spent, less
 * the live turn's, because that turn's stream replays its own `usage` events
 * and they are added on top (`usageBase`). The conversation's totals rather than
 * a sum over `turns`, which is one page of a long chat. `null` when nothing was
 * spent, so the footer stays hidden as it does on a new chat.
 */
function settledUsage(conversation: StudioConversation, live: StudioRun | null): UsageState | null {
  const tokensIn = conversation.tokens_in - (live?.tokens_in ?? 0);
  const tokensOut = conversation.tokens_out - (live?.tokens_out ?? 0);
  const costUsd = conversation.total_cost_usd - (live?.total_cost_usd ?? 0);
  if (tokensIn <= 0 && tokensOut <= 0 && costUsd <= 0) return null;
  return {
    tokensIn: Math.max(0, tokensIn),
    tokensOut: Math.max(0, tokensOut),
    costUsd: Math.max(0, costUsd),
  };
}

export function reopenConversation(
  conversation: StudioConversation,
  traces: ReadonlyMap<string, readonly RunEventOut[]> = new Map(),
): ReopenedChat {
  const latest = conversation.turns.at(-1) ?? null;
  const live = latest && LIVE.has(latest.status) ? latest : null;
  const settledEntries = live
    ? conversation.transcript.filter((entry) => entry.run_id !== live.id)
    : conversation.transcript;
  // Turn by turn, in the transcript's order.
  const runIds = [...new Set(settledEntries.map((entry) => entry.run_id))];
  const messages = runIds.reduce<ChatItem[]>(
    (acc, runId) =>
      turnMessages(
        acc,
        runId,
        settledEntries.filter((entry) => entry.run_id === runId),
        traces.get(runId),
      ),
    [],
  );
  const settled: RunProgress = {
    ...idleChatProgress(),
    runId: latest?.id ?? '',
    messages,
    usage: settledUsage(conversation, live),
  };
  if (live) return { progress: continueRunProgress(live.id, settled), liveRunId: live.id };
  return {
    progress: {
      ...settled,
      endedAt: Date.now(),
      // The failed status is what offers Retry on the closing banner.
      status:
        latest?.status === 'failed' ? 'failed' : latest?.status === 'cancelled' ? 'cancelled' : 'succeeded',
    },
    liveRunId: null,
  };
}
