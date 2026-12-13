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

function Highlighted({ text, pattern }: { text: string; pattern: RegExp | null }) {
  if (pattern === null) return <>{text}</>;
  return (
    <>
      {text.split(pattern).map((part, index) =>
        // Split with a capture group puts the delimiters at odd indices.
        index % 2 === 1 ? (
          <mark key={index} className="rounded-sm bg-brand-soft-2 px-0.5 text-ink">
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
  const terms = query
    .toLowerCase()
    .split(/\s+/)
    .filter((term) => term.length > 1)
    .map(escapeRegExp);
  const pattern = terms.length > 0 ? new RegExp(`(${terms.join('|')})`, 'gi') : null;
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
