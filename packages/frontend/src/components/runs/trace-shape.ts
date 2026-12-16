/**
 * Making an agent trace readable: the pure half of `AgentTracePanel`.
 *
 * Three problems made a crew's trace hard to read, and each has a rule here:
 *
 * - **A tool call was two unrelated rows.** "Used `web_fetch`" ×4, then four
 *   results further down, with nothing saying which answered which. Both events
 *   carry the model's `call_id`, so `pairToolCalls` folds each result into its
 *   call: one row that says what was fetched and how it went.
 * - **A result was a JSON string.** `observe.summary` is the tool output
 *   serialised (and cut at 500 characters by the worker), so it read as
 *   `{"output": {"url": …, "status": 403, …` with `\n` and `’` in it.
 *   `readToolResult` pulls out what a reader scans for (address, status,
 *   title, error) and turns the escapes back into text.
 * - **Checks drowned the work.** A privacy check fires on most model calls, so
 *   a member's story was interleaved with "Personal data hidden" cards.
 *   `splitChecks` lifts them out into one summary per section.
 */

import type { RunEventOut } from '../../lib/api/flows';
import { isTraceCheckError } from '../../lib/api/guardrails';

/** The worker's cap on `observe.summary` (`_OBSERVE_MAX`, tamtree_ai/events.py). */
export const OBSERVE_SUMMARY_MAX = 500;

export type ToolOutcome = 'ok' | 'failed' | 'blocked' | 'pending';

export interface ToolResultView {
  url: string | null;
  status: number | null;
  title: string | null;
  error: string | null;
  outcome: ToolOutcome;
  /** The result as text: formatted JSON when it parses, else unescaped. */
  body: string;
  /** The worker cut this summary; the rest was never stored. */
  cut: boolean;
}

/** Pages that answered but are not the page asked for. */
const BLOCKED_PATTERNS = [
  /made by a human/i,
  /captcha/i,
  /unusual traffic/i,
  /are you a robot/i,
  /access denied/i,
  /enable javascript and cookies/i,
];

function field(raw: string, key: string): string | null {
  const match = new RegExp(`"${key}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"`).exec(raw);
  return match ? unescapeJson(match[1]) : null;
}

/** `\n`, `\"`, `’`… back into the characters they stand for. Works on a
 *  string cut mid-way, where `JSON.parse` cannot. */
export function unescapeJson(text: string): string {
  return text
    .replace(/\\u([0-9a-fA-F]{4})/g, (_, hex: string) => String.fromCharCode(parseInt(hex, 16)))
    .replace(/\\n/g, '\n')
    .replace(/\\t/g, '\t')
    .replace(/\\r/g, '')
    .replace(/\\"/g, '"')
    .replace(/\\\//g, '/')
    .replace(/\\\\/g, '\\');
}

export function readToolResult(summary: string): ToolResultView {
  const cut = summary.length >= OBSERVE_SUMMARY_MAX - 1 && summary.endsWith('…');
  let body: string;
  try {
    body = JSON.stringify(JSON.parse(summary), null, 2);
    body = unescapeJson(body);
  } catch {
    body = summary.trimStart().startsWith('{') ? unescapeJson(summary) : summary;
  }
  const statusMatch = /"status(?:_code)?"\s*:\s*(\d{3})/.exec(summary);
  const status = statusMatch ? Number(statusMatch[1]) : null;
  const error = field(summary, 'error');
  const url = field(summary, 'url');
  const title = field(summary, 'title');
  const blocked = BLOCKED_PATTERNS.some((pattern) => pattern.test(summary));
  const outcome: ToolOutcome =
    error || (status !== null && status >= 400) ? 'failed' : blocked ? 'blocked' : 'ok';
  return { url, status, title, error, outcome, body, cut };
}

/** An address without its scheme or a trailing slash: what a reader scans. */
export function shortUrl(url: string): string {
  return url.replace(/^https?:\/\/(www\.)?/, '').replace(/\/$/, '');
}

function stringField(event: RunEventOut, key: string): string | null {
  const value = event.payload[key];
  return typeof value === 'string' && value ? value : null;
}

export function isToolAct(event: RunEventOut): boolean {
  return event.event === 'act' && event.payload.act_type !== 'delegate';
}

/** A tool call and what came back (`null` while it is still out, or when the
 *  result was never recorded). */
export interface ToolCall {
  act: RunEventOut;
  result: RunEventOut | null;
}

/**
 * Folds each tool result into the call it answers. Works on any list whose
 * entries may be events; others pass through untouched and in place. A result
 * whose call is not in the list stays where it is rather than vanishing.
 */
export function pairToolCalls<T>(
  items: readonly T[],
  asEvent: (item: T) => RunEventOut | null,
  toCall: (call: ToolCall) => T,
): T[] {
  const results = new Map<string, RunEventOut>();
  const calls = new Set<string>();
  for (const item of items) {
    const event = asEvent(item);
    if (!event) continue;
    const callId = stringField(event, 'call_id');
    if (!callId) continue;
    if (isToolAct(event)) calls.add(callId);
    else if (event.event === 'observe') results.set(callId, event);
  }
  const out: T[] = [];
  for (const item of items) {
    const event = asEvent(item);
    const callId = event ? stringField(event, 'call_id') : null;
    if (event && callId && isToolAct(event)) {
      out.push(toCall({ act: event, result: results.get(callId) ?? null }));
      continue;
    }
    if (event && callId && event.event === 'observe' && calls.has(callId)) continue;
    out.push(item);
  }
  return out;
}

/** Guardrail decisions, out of the story and into one summary per section. */
export function splitChecks(events: readonly RunEventOut[]): {
  checks: RunEventOut[];
  rest: RunEventOut[];
} {
  const checks: RunEventOut[] = [];
  const rest: RunEventOut[] = [];
  for (const event of events) (event.event === 'guardrail' ? checks : rest).push(event);
  return { checks, rest };
}

/** Checks a reader could not tell apart (same check, outcome and member),
 *  grouped, in the order each group first fired. */
export function groupChecks(checks: readonly RunEventOut[]): RunEventOut[][] {
  const groups = new Map<string, RunEventOut[]>();
  for (const event of checks) {
    const key = [
      event.payload.rule,
      event.payload.action,
      event.member,
      isTraceCheckError(event.payload),
    ]
      .map(String)
      .join('\u0000');
    const group = groups.get(key);
    if (group) group.push(event);
    else groups.set(key, [event]);
  }
  return [...groups.values()];
}

/** One tool call in a captured model call's body: the OpenAI message shape
 *  (`tool_calls: [{id, type, function: {name, arguments}}]`). */
export interface TranscriptToolCall {
  id: string | null;
  name: string;
  /** The arguments laid out for reading; empty when the model sent none. */
  args: string;
}

/**
 * The tool calls on one transcript message.
 * Without them an assistant turn that only called tools read as blank in
 * "View prompt & response". `arguments` is a JSON string in this shape; a body
 * from another source may carry it parsed, so both are read.
 */
export function toolCallsOf(message: Record<string, unknown>): TranscriptToolCall[] {
  const calls = message.tool_calls;
  if (!Array.isArray(calls)) return [];
  return calls.flatMap((call): TranscriptToolCall[] => {
    if (!call || typeof call !== 'object') return [];
    const record = call as Record<string, unknown>;
    const fn = (record.function ?? {}) as Record<string, unknown>;
    const name = typeof fn.name === 'string' ? fn.name : '';
    if (!name) return [];
    const raw = fn.arguments;
    const text = typeof raw === 'string' ? raw : raw == null ? '' : JSON.stringify(raw);
    const args = text && text !== '{}' ? readToolResult(text).body : '';
    return [{ id: typeof record.id === 'string' ? record.id : null, name, args }];
  });
}
