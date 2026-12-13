/**
 * A passage as a person reads it (UX review, 2026-12-13).
 *
 * The markdown splitter keeps each section's heading line in the passage, so
 * the stored text starts `## Carry-over`. Shown raw, the `#`s read as noise in
 * every result, the document drawer and an attached collection's points. A
 * heading line is drawn as a heading instead: markers gone, set in the ink and
 * weight a heading has. Nothing else is interpreted — this is not a markdown
 * renderer, and a passage's other text keeps its own line breaks (the caller's
 * container is `whitespace-pre-wrap`).
 *
 * `query`, when given, highlights its terms client-side: a reading aid over
 * text the user can see in full, not a claim about why the passage matched.
 */

import { Fragment } from 'react';

const HEADING = /^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$/;

/** Each line of `text`, and whether it was a markdown heading. */
export function passageLines(text: string): { text: string; heading: boolean }[] {
  return text.split('\n').map((line) => {
    const match = HEADING.exec(line);
    return match ? { text: match[1], heading: true } : { text: line, heading: false };
  });
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * Words a question is made of rather than about. Marking "do", "I" or "can"
 * lit up half of every passage, and inside other words too ("do" in
 * "doctor's"). It said nothing about the match (journey review, 2026-12-13).
 */
const STOP_WORDS = new Set(
  (
    'a an and are as at be but by can could did do does for from get got had has have how i if in into ' +
    'is it its me my no not of on or our should so than that the their them then there these they this ' +
    'to us was we were what when where which who why will with would you your'
  ).split(' '),
);

/** The query's terms worth marking: punctuation stripped, stop words and single letters dropped. */
export function highlightTerms(query: string): string[] {
  return query
    .toLowerCase()
    .split(/\s+/)
    .map((term) => term.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ''))
    .filter((term) => term.length > 1 && !STOP_WORDS.has(term));
}

/**
 * Terms match from the start of a word, so "day" marks "days" and "holiday"
 * marks "holidays", but "do" never marks "doctor's" mid-word. Lookbehind for
 * the boundary so that Unicode letters count as word characters, which `\b`
 * does not do.
 */
function termPattern(query: string): RegExp | null {
  const terms = highlightTerms(query).map(escapeRegExp);
  return terms.length > 0 ? new RegExp(`(?<![\\p{L}\\p{N}])(${terms.join('|')})`, 'giu') : null;
}

function Highlighted({ text, pattern }: { text: string; pattern: RegExp | null }) {
  if (pattern === null) return <>{text}</>;
  return (
    <>
      {text.split(pattern).map((part, index) =>
        // Split with a capture group puts the delimiters at odd indices. No
        // horizontal padding on the mark: it sits mid-word ("holiday|s"), and
        // padding opened a visible gap inside the word.
        index % 2 === 1 ? (
          <mark key={index} className="rounded-sm bg-brand-soft-2 text-ink">
            {part}
          </mark>
        ) : (
          <Fragment key={index}>{part}</Fragment>
        ),
      )}
    </>
  );
}

export function PassageText({ text, query = '' }: { text: string; query?: string }) {
  const pattern = termPattern(query);
  const lines = passageLines(text);
  return (
    <>
      {lines.map((line, index) => (
        <Fragment key={index}>
          {index > 0 && '\n'}
          {line.heading ? (
            <span className="font-semibold text-ink">
              <Highlighted text={line.text} pattern={pattern} />
            </span>
          ) : (
            <Highlighted text={line.text} pattern={pattern} />
          )}
        </Fragment>
      ))}
    </>
  );
}
