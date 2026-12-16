/**
 * A crew conversation as a Markdown file
 * the reader downloads: every turn's message and reply, with the facts the
 * turn strip shows (who was asked, which tools ran, how long, tokens). Built in
 * the browser from what the drawer reads anyway; no endpoint.
 */

import { formatDuration, formatTokens } from '../../lib/ui/format';
import { turnReply, turnStrip, type TurnTree } from './step-tree';

export interface TranscriptTurn {
  id: string;
  number: number;
  status: string;
  createdAt?: string | null;
  tree: TurnTree;
  /** The lead's answer from the run's output, for a turn whose trace has none. */
  answer: string | null;
  /** What went wrong, for a failed turn. */
  failure: string | null;
  tookMs: number | null;
  tokens: number;
}

/** Each line of `text` quoted, so a reply's own headings stay inside it. */
function quoted(text: string): string {
  return text
    .split('\n')
    .map((line) => (line ? `> ${line}` : '>'))
    .join('\n');
}

export function conversationMarkdown(
  conversationId: string,
  turns: readonly TranscriptTurn[],
  exportedAt: Date = new Date(),
): string {
  const out = [
    `# Conversation ${conversationId}`,
    '',
    `${turns.length} ${turns.length === 1 ? 'turn' : 'turns'} · downloaded ${exportedAt.toISOString()}`,
  ];
  for (const turn of turns) {
    out.push('', `## Turn ${turn.number}`, '');
    const meta = [`run \`${turn.id}\``, turn.status];
    if (turn.createdAt) meta.push(turn.createdAt);
    out.push(meta.join(' · '), '');
    const asked = turn.tree.asked ? String(turn.tree.asked.payload.content ?? '') : '';
    out.push('**Person**', '', asked ? quoted(asked) : '_What was asked wasn’t recorded._', '');
    const reply = turnReply(turn.tree) ?? turn.answer;
    if (turn.failure) {
      out.push('**Failed**', '', quoted(turn.failure));
    } else {
      out.push('**Crew**', '', reply ? quoted(reply) : '_No reply._');
    }
    const strip = turnStrip(turn.tree);
    const facts = [
      strip.members.length > 0 ? `asked ${strip.members.join(', ')}` : null,
      strip.tools.length > 0 ? `tools ${strip.tools.join(', ')}` : null,
      turn.tookMs !== null ? formatDuration(turn.tookMs) : null,
      turn.tokens > 0 ? `${formatTokens(turn.tokens)} tokens` : null,
      strip.checksActed > 0 ? `${strip.checksActed} checks acted` : null,
      strip.checksErrored > 0 ? `${strip.checksErrored} checks couldn’t run` : null,
    ].filter((fact): fact is string => fact !== null);
    if (facts.length > 0) out.push('', `_${facts.join(' · ')}_`);
  }
  return `${out.join('\n')}\n`;
}
