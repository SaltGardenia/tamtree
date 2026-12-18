/**
 * Pure edits to a chat transcript (`ChatItem[]`) that `applyRunEvent` makes
 * as run events arrive: ids and sort keys for new items, streamed answers,
 * citations, retractions, questions and their answers, and the optimistic echo
 * of what the person sent.
 */
import type { AnswerCitation, ChatItem } from './run';

let chatSeq = 0;
export function chatId(prefix: string): string {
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

export function appendToken(messages: ChatItem[], delta: string, runId?: string): ChatItem[] {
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
export function attachCitations(messages: ChatItem[], citations: AnswerCitation[]): ChatItem[] {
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
export function finalizeAssistantStream(messages: ChatItem[]): ChatItem[] {
  if (!messages.some((item) => item.type === 'assistant' && item.streaming)) return messages;
  return messages.map((item) =>
    item.type === 'assistant' && item.streaming ? { ...item, streaming: false } : item,
  );
}

/** Replace the most recent assistant answer with a retracted placeholder
 * (the crew streams all answers under one `crew` step, so the flagged content
 * is the latest assistant bubble). No-op when there is no assistant bubble. */
export function retractLastAssistant(messages: ChatItem[]): ChatItem[] {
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

export function parseHumanContent(content: string): string {
  try {
    const parsed = JSON.parse(content) as { message?: string; decision?: string };
    if (parsed.decision) return parsed.message?.trim() || parsed.decision;
  } catch {
    /* plain text */
  }
  return content;
}

/** A `human_message` echo as the person typed it. `normalize` is the panel's
 *  own rewrite (`ApplyRunEventOptions.normalizeEcho`). */
export function echoContent(content: string, normalize?: (content: string) => string): string {
  const text = parseHumanContent(content);
  return normalize ? normalize(text) : text;
}

/** The reply answers the question still open, if there is one. */
export function answerQuestion(messages: ChatItem[], content: string): ChatItem[] {
  const open = openQuestionIndex(messages);
  if (open === -1) return messages;
  return messages.map((item, index) =>
    index === open && item.type === 'question' ? { ...item, answer: content } : item,
  );
}

export function openQuestionIndex(messages: ChatItem[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const item = messages[index];
    if (item?.type === 'question' && item.answer === undefined) return index;
  }
  return -1;
}

/** Both chat panels append an optimistic `optimistic-…` user item
 *  the moment a message is sent, before the server has echoed it back over
 *  SSE. Nothing reconciled the two, so every user turn printed twice. Replace
 *  the trailing optimistic item when this `human_message` matches what it
 *  held; otherwise (no optimistic item, or the content genuinely differs —
 *  e.g. a decision posted with no local echo) append as before. */
export function reconcileHumanMessage(messages: ChatItem[], content: string, wireSeq: number): ChatItem[] {
  const last = messages.at(-1);
  if (last?.type === 'user' && last.id.startsWith('optimistic-') && last.content === content) {
    return [...messages.slice(0, -1), { id: chatId('user'), seq: wireSeq, type: 'user', content }];
  }
  return [...messages, { id: chatId('user'), seq: wireSeq, type: 'user', content }];
}
