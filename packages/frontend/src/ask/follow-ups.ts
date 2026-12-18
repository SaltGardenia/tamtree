/**
 * Suggested next questions. The Ask lead ends a longer answer with one line,
 * `<follow-ups>["…", "…"]</follow-ups>` (`ask_crew.BASE_INSTRUCTIONS`); the
 * drawer shows the answer without it and the questions as chips. The tail is
 * hidden from the moment it starts streaming, so it never flashes as text.
 */

const OPEN = '<follow-ups>';
const MAX = 3;
const MAX_CHARS = 140;
/** A reply this short on one line ("You're welcome!") gets no chips, whatever
 *  the model added: suggestions after a thanks read as noise. */
const ONE_LINER_CHARS = 160;

export interface SplitAnswer {
  text: string;
  followUps: string[];
}

/** The answer without its follow-up tail, and the questions in it. A tail
 *  that is malformed or still streaming is dropped, with no chips. */
export function splitFollowUps(content: string): SplitAnswer {
  const at = content.lastIndexOf(OPEN);
  if (at < 0) return { text: content, followUps: [] };
  const text = content.slice(0, at).trimEnd();
  const match = /^<follow-ups>\s*(\[[\s\S]*\])\s*<\/follow-ups>\s*$/.exec(content.slice(at));
  if (!match) return { text, followUps: [] };
  let parsed: unknown;
  try {
    parsed = JSON.parse(match[1]);
  } catch {
    return { text, followUps: [] };
  }
  const followUps = Array.isArray(parsed)
    ? parsed
        .filter((item): item is string => typeof item === 'string')
        .map((item) => item.trim())
        .filter((item) => item && item.length <= MAX_CHARS)
        .slice(0, MAX)
    : [];
  const oneLiner = !text.includes('\n') && text.length <= ONE_LINER_CHARS;
  return { text, followUps: oneLiner ? [] : followUps };
}
