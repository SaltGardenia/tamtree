/**
 * The parser. Link targets go through `safeHref`, whose evasion tests live
 * beside it in `safe-href.test.ts`.
 */

import { describe, expect, it } from 'vitest';

import { parseInline, parseReadme, type InlineNode } from './readme-markdown';

/** The visible characters of an inline run, links flattened to their label. */
function textOf(nodes: InlineNode[]): string {
  return nodes
    .map((node) => {
      switch (node.kind) {
        case 'text':
          return node.value;
        case 'code':
          return node.value;
        default:
          return textOf(node.children);
      }
    })
    .join('');
}

describe('parseInline', () => {
  it('renders emphasis, strong and code as their own nodes', () => {
    expect(parseInline('*soft* and **hard** and `code`')).toEqual([
      { kind: 'emphasis', children: [{ kind: 'text', value: 'soft' }] },
      { kind: 'text', value: ' and ' },
      { kind: 'strong', children: [{ kind: 'text', value: 'hard' }] },
      { kind: 'text', value: ' and ' },
      { kind: 'code', value: 'code' },
    ]);
  });

  it('leaves an identifier with underscores alone', () => {
    expect(parseInline('call snake_case_name twice')).toEqual([
      { kind: 'text', value: 'call snake_case_name twice' },
    ]);
  });

  it('keeps a refused link as its label, with no link node', () => {
    const nodes = parseInline('see [the docs](javascript:alert(1)) now');
    expect(nodes.some((node) => node.kind === 'link')).toBe(false);
    expect(textOf(nodes)).toBe('see the docs now');
  });

  it('keeps an image as its source text rather than dropping it silently', () => {
    const nodes = parseInline('before ![a cat](https://example.com/cat.png) after');
    expect(nodes.some((node) => node.kind === 'link')).toBe(false);
    expect(textOf(nodes)).toBe('before ![a cat](https://example.com/cat.png) after');
  });

  it('degrades unsupported syntax to visible text', () => {
    expect(textOf(parseInline('an **unclosed run'))).toBe('an **unclosed run');
    expect(textOf(parseInline('<img src=x onerror=alert(1)>'))).toBe(
      '<img src=x onerror=alert(1)>',
    );
  });

  it('parses emphasis inside a link label', () => {
    expect(parseInline('[**bold** link](https://example.com)')).toEqual([
      {
        kind: 'link',
        href: 'https://example.com',
        children: [
          { kind: 'strong', children: [{ kind: 'text', value: 'bold' }] },
          { kind: 'text', value: ' link' },
        ],
      },
    ]);
  });
});

describe('parseReadme', () => {
  it('reads headings, paragraphs, lists and fenced code', () => {
    const blocks = parseReadme(
      ['# Title', '', 'A paragraph', 'wrapped over two lines.', '', '- one', '- two', '', '```py', 'x = 1', '```'].join(
        '\n',
      ),
    );

    expect(blocks).toEqual([
      { kind: 'heading', level: 1, children: [{ kind: 'text', value: 'Title' }] },
      {
        kind: 'paragraph',
        children: [{ kind: 'text', value: 'A paragraph wrapped over two lines.' }],
      },
      {
        kind: 'list',
        ordered: false,
        items: [[{ kind: 'text', value: 'one' }], [{ kind: 'text', value: 'two' }]],
      },
      { kind: 'codeBlock', language: 'py', value: 'x = 1' },
    ]);
  });

  it('reads an ordered list as ordered', () => {
    const [block] = parseReadme('1. first\n2. second');
    expect(block).toEqual({
      kind: 'list',
      ordered: true,
      items: [[{ kind: 'text', value: 'first' }], [{ kind: 'text', value: 'second' }]],
    });
  });

  it('never parses markdown inside a code fence', () => {
    const [block] = parseReadme('```\n# not a heading\n<script>alert(1)</script>\n```');
    expect(block).toEqual({
      kind: 'codeBlock',
      language: null,
      value: '# not a heading\n<script>alert(1)</script>',
    });
  });

  it('runs an unclosed fence to the end rather than losing it', () => {
    const [block] = parseReadme('```\nstill code\nand more');
    expect(block).toEqual({ kind: 'codeBlock', language: null, value: 'still code\nand more' });
  });

  it('handles CRLF input and an empty document', () => {
    expect(parseReadme('# One\r\n\r\nTwo')).toHaveLength(2);
    expect(parseReadme('')).toEqual([]);
    expect(parseReadme('   \n\n  ')).toEqual([]);
  });
});

describe('parseReadme — tables, quotes and rules (crew chat answers)', () => {
  it('reads a GFM table with alignment, escaped pipes and ragged rows', () => {
    const [table] = parseReadme(
      ['| Metric | Base | Note |', '|:--|--:|:-:|', '| Revenue | 1.2m | a \\| b |', '| Margin | 35% |'].join(
        '\n',
      ),
    );
    expect(table).toMatchObject({ kind: 'table', align: ['left', 'right', 'center'] });
    if (table.kind !== 'table') throw new Error('not a table');
    expect(table.header.map((cell) => cell[0])).toEqual([
      { kind: 'text', value: 'Metric' },
      { kind: 'text', value: 'Base' },
      { kind: 'text', value: 'Note' },
    ]);
    expect(table.rows[0][2]).toEqual([{ kind: 'text', value: 'a | b' }]);
    // A short row is padded to the header's width.
    expect(table.rows[1]).toHaveLength(3);
    expect(table.rows[1][2]).toEqual([]);
  });

  it('keeps a line with a pipe as prose when no delimiter row follows', () => {
    expect(parseReadme('Either A | B works.')).toEqual([
      { kind: 'paragraph', children: [{ kind: 'text', value: 'Either A | B works.' }] },
    ]);
  });

  it('ends a paragraph where a table starts', () => {
    const blocks = parseReadme(['Key numbers:', '| a | b |', '|---|---|', '| 1 | 2 |'].join('\n'));
    expect(blocks.map((block) => block.kind)).toEqual(['paragraph', 'table']);
  });

  it('parses a quote as blocks of its own, and a rule before a list', () => {
    const blocks = parseReadme(['> **Call:** go', '> - with conditions', '', '* * *', '---'].join('\n'));
    expect(blocks.map((block) => block.kind)).toEqual(['blockquote', 'rule', 'rule']);
    if (blocks[0].kind !== 'blockquote') throw new Error('not a quote');
    expect(blocks[0].children.map((block) => block.kind)).toEqual(['paragraph', 'list']);
  });
});

describe('parseReadme — loose lists', () => {
  it('keeps numbered items separated by blank lines in one list, and its start', () => {
    const blocks = parseReadme(['3. Third', '', '4. Fourth', '', 'After.'].join('\n'));
    expect(blocks).toEqual([
      {
        kind: 'list',
        ordered: true,
        start: 3,
        items: [[{ kind: 'text', value: 'Third' }], [{ kind: 'text', value: 'Fourth' }]],
      },
      { kind: 'paragraph', children: [{ kind: 'text', value: 'After.' }] },
    ]);
  });
});
