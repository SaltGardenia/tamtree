/**
 * The parser behind the catalog README renderer.
 *
 * This is the app's first surface that renders structure out of untrusted
 * input: a README ships inside a template package, and the least-trusted tier
 * of the catalog is community-authored. The security posture is therefore
 * structural rather than configured — **there is no HTML in the pipeline at
 * all.** This module turns markdown text into a closed AST; `ReadmeMarkdown`
 * maps that AST onto React elements. No string of markup is ever produced, so
 * `dangerouslySetInnerHTML` has nothing to be passed and the app's count of it
 * stays at zero.
 *
 * Read that as the reason a dependency was not added. `marked` + `dompurify`
 * would make safety contingent on a sanitiser's configuration staying correct
 * through every future edit, and would pull the license-audit gate in
 * behind it. A closed node set makes the dangerous cases *unrepresentable*:
 * there is no AST node for a script, an iframe, an image or an event handler,
 * so no input can produce one.
 *
 * The node set is exactly the list — headings, paragraphs, lists, code
 * blocks, inline emphasis/code, links. Everything outside it, **raw HTML and
 * images included**, falls through to its own source text and renders as
 * visible characters. That is the deliberate choice over dropping it: a README
 * that silently loses a paragraph is worse than one that shows a stray
 * `<div>`, and a reader can see what the author wrote either way.
 */

import { safeHref } from './safe-href';

export type InlineNode =
  | { kind: 'text'; value: string }
  | { kind: 'code'; value: string }
  | { kind: 'strong'; children: InlineNode[] }
  | { kind: 'emphasis'; children: InlineNode[] }
  | { kind: 'link'; href: string; children: InlineNode[] };

export type HeadingLevel = 1 | 2 | 3 | 4 | 5 | 6;

export type TableAlign = 'left' | 'center' | 'right' | null;

export type BlockNode =
  | { kind: 'heading'; level: HeadingLevel; children: InlineNode[] }
  | { kind: 'paragraph'; children: InlineNode[] }
  // `start` only on an ordered list that doesn't start at 1.
  | { kind: 'list'; ordered: boolean; start?: number; items: InlineNode[][] }
  | { kind: 'codeBlock'; language: string | null; value: string }
  // Added for the crew chat, whose answers are model-written reports: GFM
  // tables, quotes and rules. Still closed nodes — a cell is inline text.
  | { kind: 'table'; align: TableAlign[]; header: InlineNode[][]; rows: InlineNode[][][] }
  | { kind: 'blockquote'; children: BlockNode[] }
  | { kind: 'rule' };

/** `` `code` ``, including the multi-backtick form used to quote a backtick. */
function matchCodeSpan(text: string, at: number): { node: InlineNode; length: number } | null {
  let open = 0;
  while (text[at + open] === '`') open += 1;
  let scan = at + open;
  while (scan < text.length) {
    if (text[scan] !== '`') {
      scan += 1;
      continue;
    }
    let close = 0;
    while (text[scan + close] === '`') close += 1;
    if (close === open) {
      let value = text.slice(at + open, scan);
      // CommonMark strips one space from each end when both are present, so a
      // span can quote a backtick without swallowing the padding.
      if (value.length > 2 && value.startsWith(' ') && value.endsWith(' ') && value.trim() !== '') {
        value = value.slice(1, -1);
      }
      return { node: { kind: 'code', value }, length: scan + close - at };
    }
    scan += close;
  }
  return null;
}

/** The `[label](target)` shape, shared by links and (rejected) images. */
function matchLinkParts(
  text: string,
  at: number,
): { label: string; target: string; length: number } | null {
  let depth = 0;
  let close = at;
  for (; close < text.length; close += 1) {
    if (text[close] === '[') depth += 1;
    else if (text[close] === ']') {
      depth -= 1;
      if (depth === 0) break;
    }
  }
  if (close >= text.length || text[close + 1] !== '(') return null;

  let parens = 1;
  let end = close + 2;
  for (; end < text.length; end += 1) {
    if (text[end] === '(') parens += 1;
    else if (text[end] === ')') {
      parens -= 1;
      if (parens === 0) break;
    }
  }
  if (end >= text.length) return null;

  return {
    label: text.slice(at + 1, close),
    target: text.slice(close + 2, end),
    length: end + 1 - at,
  };
}

/** `**strong**` / `*emphasis*`, and the `_` spellings of both. */
function matchEmphasis(
  text: string,
  at: number,
): { content: string; length: number; double: boolean } | null {
  const marker = text[at];
  if (marker !== '*' && marker !== '_') return null;
  // `snake_case_name` is one word, not an emphasis run. CommonMark says the
  // same, and READMEs are full of identifiers.
  if (marker === '_' && at > 0 && /\w/.test(text[at - 1])) return null;

  const double = text[at + 1] === marker;
  const delim = double ? marker + marker : marker;
  const start = at + delim.length;
  if (start >= text.length || /\s/.test(text[start])) return null;

  let scan = start;
  while (scan < text.length) {
    const found = text.indexOf(delim, scan);
    if (found === -1) return null;
    const isRunOfMore = !double && text[found + 1] === marker;
    const closesInsideWord = marker === '_' && /\w/.test(text[found + delim.length] ?? '');
    if (isRunOfMore || closesInsideWord || found === start || /\s/.test(text[found - 1])) {
      scan = found + delim.length;
      continue;
    }
    return { content: text.slice(start, found), length: found + delim.length - at, double };
  }
  return null;
}

/**
 * One line (or joined run of lines) of markdown, as inline nodes.
 *
 * Anything that does not match a supported construct accumulates into a text
 * node verbatim — an unclosed `**`, a stray `<img src=x onerror=...>`, an
 * `![alt](url)` image — so it reaches the reader as characters.
 */
export function parseInline(text: string): InlineNode[] {
  const out: InlineNode[] = [];
  let buffer = '';
  const flush = () => {
    if (buffer !== '') {
      out.push({ kind: 'text', value: buffer });
      buffer = '';
    }
  };

  let at = 0;
  while (at < text.length) {
    const char = text[at];

    // Images are the one construct matched only so it can be refused: consume
    // the whole `![alt](url)` into the text buffer so it renders as source
    // rather than half-parsing into a stray link.
    if (char === '!' && text[at + 1] === '[') {
      const parts = matchLinkParts(text, at + 1);
      if (parts) {
        buffer += text.slice(at, at + 1 + parts.length);
        at += 1 + parts.length;
        continue;
      }
    }

    if (char === '[') {
      const parts = matchLinkParts(text, at);
      if (parts) {
        const href = safeHref(parts.target);
        flush();
        const children = parseInline(parts.label);
        // A refused scheme keeps the words and loses the anchor.
        if (href) out.push({ kind: 'link', href, children });
        else out.push(...children);
        at += parts.length;
        continue;
      }
    }

    if (char === '`') {
      const span = matchCodeSpan(text, at);
      if (span) {
        flush();
        out.push(span.node);
        at += span.length;
        continue;
      }
    }

    if (char === '*' || char === '_') {
      const run = matchEmphasis(text, at);
      if (run) {
        flush();
        out.push({
          kind: run.double ? 'strong' : 'emphasis',
          children: parseInline(run.content),
        });
        at += run.length;
        continue;
      }
    }

    buffer += char;
    at += 1;
  }

  flush();
  return out;
}

const HEADING = /^(#{1,6})\s+(.*)$/;
const FENCE = /^(```+|~~~+)\s*([^\s`]*)\s*$/;
const BULLET = /^[ \t]{0,3}[-*+][ \t]+(.*)$/;
const ORDERED = /^[ \t]{0,3}(\d{1,9})[.)][ \t]+(.*)$/;

const RULE = /^[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const QUOTE = /^[ \t]{0,3}>[ \t]?(.*)$/;
const TABLE_DELIMITER = /^[ \t]*\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;

/** A row's cells: split on pipes not escaped with `\`, outer pipes dropped. */
function tableCells(line: string): string[] {
  const cells: string[] = [];
  let cell = '';
  for (let at = 0; at < line.length; at += 1) {
    const char = line[at];
    if (char === '\\' && line[at + 1] === '|') {
      cell += '|';
      at += 1;
    } else if (char === '|') {
      cells.push(cell);
      cell = '';
    } else {
      cell += char;
    }
  }
  cells.push(cell);
  const trimmed = cells.map((value) => value.trim());
  if (line.trim().startsWith('|')) trimmed.shift();
  if (line.trim().endsWith('|') && !line.trim().endsWith('\\|')) trimmed.pop();
  return trimmed;
}

/** A GFM table starts at `at`: a row with a pipe, then a delimiter row. */
function startsTable(lines: string[], at: number): boolean {
  const head = lines[at];
  const delimiter = lines[at + 1];
  return (
    head !== undefined &&
    delimiter !== undefined &&
    head.includes('|') &&
    delimiter.includes('-') &&
    TABLE_DELIMITER.test(delimiter) &&
    tableCells(delimiter).length === tableCells(head).length
  );
}

function tableAlign(cell: string): TableAlign {
  const left = cell.startsWith(':');
  const right = cell.endsWith(':');
  if (left && right) return 'center';
  if (right) return 'right';
  if (left) return 'left';
  return null;
}

const startsBlock = (line: string) =>
  HEADING.test(line) ||
  FENCE.test(line) ||
  RULE.test(line) ||
  QUOTE.test(line) ||
  BULLET.test(line) ||
  ORDERED.test(line);

/** A README, as blocks. Never throws: unparseable input is prose. */
export function parseReadme(source: string): BlockNode[] {
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  const blocks: BlockNode[] = [];
  let at = 0;

  while (at < lines.length) {
    const line = lines[at];

    if (line.trim() === '') {
      at += 1;
      continue;
    }

    const fence = FENCE.exec(line);
    if (fence) {
      const [, open, language] = fence;
      const body: string[] = [];
      at += 1;
      while (at < lines.length) {
        const current = lines[at];
        const trimmed = current.trim();
        const isClose =
          trimmed.length >= open.length && [...trimmed].every((char) => char === open[0]);
        at += 1;
        if (isClose) break;
        body.push(current);
      }
      // An unclosed fence runs to the end of the file rather than swallowing
      // the rest as prose — the author's intent is legible either way.
      blocks.push({ kind: 'codeBlock', language: language || null, value: body.join('\n') });
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({
        kind: 'heading',
        level: heading[1].length as HeadingLevel,
        children: parseInline(heading[2].replace(/\s+#+\s*$/, '')),
      });
      at += 1;
      continue;
    }

    // Before lists: `* * *` and `- - -` are rules, not bullets.
    if (RULE.test(line)) {
      blocks.push({ kind: 'rule' });
      at += 1;
      continue;
    }

    if (QUOTE.test(line)) {
      const inner: string[] = [];
      while (at < lines.length) {
        const quoted = QUOTE.exec(lines[at]);
        if (!quoted) break;
        inner.push(quoted[1]);
        at += 1;
      }
      blocks.push({ kind: 'blockquote', children: parseReadme(inner.join('\n')) });
      continue;
    }

    if (startsTable(lines, at)) {
      const header = tableCells(line);
      const align = tableCells(lines[at + 1]).map(tableAlign);
      const rows: InlineNode[][][] = [];
      at += 2;
      while (at < lines.length && lines[at].trim() !== '' && lines[at].includes('|')) {
        const cells = tableCells(lines[at]);
        // A short row is padded and a long one cut, as GFM does.
        rows.push(header.map((_, index) => parseInline(cells[index] ?? '')));
        at += 1;
      }
      blocks.push({ kind: 'table', align, header: header.map(parseInline), rows });
      continue;
    }

    const bullet = BULLET.exec(line);
    const ordered = ORDERED.exec(line);
    if (bullet || ordered) {
      const isOrdered = !bullet;
      const start = ordered ? Number(ordered[1]) : 1;
      const items: string[] = [];
      while (at < lines.length) {
        const current = lines[at];
        if (current.trim() === '') {
          // A loose list (a blank line between items, as models write them)
          // is still one list, so its numbering runs on.
          const next = lines[at + 1];
          if (next !== undefined && (isOrdered ? ORDERED : BULLET).test(next)) {
            at += 1;
            continue;
          }
          break;
        }
        const nextBullet = BULLET.exec(current);
        const nextOrdered = ORDERED.exec(current);
        const match = isOrdered ? nextOrdered : nextBullet;
        if (match) {
          items.push(isOrdered ? match[2] : match[1]);
          at += 1;
          continue;
        }
        // The other marker starts a new list rather than joining this one.
        if (nextBullet || nextOrdered || items.length === 0) break;
        items[items.length - 1] += ` ${current.trim()}`;
        at += 1;
      }
      blocks.push({
        kind: 'list',
        ordered: isOrdered,
        ...(isOrdered && start !== 1 ? { start } : {}),
        items: items.map(parseInline),
      });
      continue;
    }

    const paragraph: string[] = [];
    while (at < lines.length) {
      const current = lines[at];
      if (current.trim() === '' || startsBlock(current) || startsTable(lines, at)) break;
      paragraph.push(current.trim());
      at += 1;
    }
    if (paragraph.length > 0) {
      blocks.push({ kind: 'paragraph', children: parseInline(paragraph.join(' ')) });
    }
  }

  return blocks;
}
