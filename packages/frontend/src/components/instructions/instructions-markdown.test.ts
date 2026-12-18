/** The round-trip law, and the boundary it draws between "the serializer
 *  normalized invisible characters" and "the visual editor would change this".
 *
 *  `LOSSLESS` is the contract: every one of these must open in the WYSIWYG and
 *  come back byte-identical. `LOSSY` is the other half of the contract — these
 *  are the shapes that must route to raw mode, so a regression that started
 *  quietly rewriting them fails here rather than in someone's instructions. */

import { describe, expect, it } from 'vitest';

import {
  isLosslessMarkdown,
  normalizeMarkdown,
  roundTripMarkdown,
} from './instructions-markdown';

/** The server's own default, so the commonest instructions in the product are
 *  covered by name (`_DEFAULT_INSTRUCTIONS`, `agents_api.py`). */
const DEFAULT_INSTRUCTIONS = 'You are the lead agent of this crew.';

const LOSSLESS: Record<string, string> = {
  empty: '',
  'the server default': DEFAULT_INSTRUCTIONS,
  'plain prose': 'Answer refund questions. Never promise a date.',
  'several paragraphs': 'Do this.\n\nNever do that.\n\nAsk a human when unsure.',
  headings: '## Heading\n\n### Sub\n\nBody text.',
  'bulleted list': '- one\n- two',
  'numbered list': '1. one\n2. two',
  'nested list': '- a\n  - b',
  blockquote: '> quoted',
  'inline code': 'run `pnpm test` now',
  'fenced code': '```python\nprint(1)\n```',
  'horizontal rule': 'a\n\n---\n\nb',
  emphasis: 'This is **bold** and *italic* and ~~struck~~.',
  'markdown link': 'See [docs](https://example.com).',
  'bare url stays text': 'See https://example.com for more.',
  'expression braces': 'Use {{ input.text }} carefully.',
  'expression braces in a fence': '```\n{{ x }}\n```',
  'json sample': 'Return {"ok": true} exactly.',
  'underscores inside a word': 'the file_name_here value',
  'escaped punctuation': 'a \\* b \\_ c',
  ampersand: 'Use A & B.',
};

/** Inputs the WYSIWYG genuinely changes. Each must be reported lossy so the
 *  field opens raw — the notice, not a silent rewrite. */
const LOSSY: Record<string, string> = {
  'underscore emphasis is restyled': 'This is _italic_.',
  'star bullets are restyled': '* one\n* two',
  'setext headings are restyled': 'Title\n=====\n\nbody',
  'two-space hard breaks are restyled': 'One.  \nTwo.',
  'lone asterisks get escaped': 'a * b',
  'html tags are escaped': 'Never output <script> tags.',
  'angle placeholders are escaped': 'Reply with <name> replaced.',
  'indented code becomes a fence': '    indented code',
  'blank runs collapse': 'a\n\n\n\nb',
  'tables are flattened': '| a | b |\n| --- | --- |\n| 1 | 2 |',
  'images are dropped': '![alt](https://x/y.png)',
};

describe('normalizeMarkdown', () => {
  it('forgives line endings and a trailing newline — nothing else', () => {
    expect(normalizeMarkdown('One.\r\n\r\nTwo.')).toBe('One.\n\nTwo.');
    expect(normalizeMarkdown('Hello\n')).toBe('Hello');
    expect(normalizeMarkdown('Hello\n\n\n')).toBe('Hello');
    expect(normalizeMarkdown('Hello\r')).toBe('Hello');
    // A trailing space is a hard break in markdown, so it is content.
    expect(normalizeMarkdown('One.  \nTwo.')).toBe('One.  \nTwo.');
  });

  it('is idempotent', () => {
    for (const md of Object.values({ ...LOSSLESS, ...LOSSY })) {
      expect(normalizeMarkdown(normalizeMarkdown(md))).toBe(normalizeMarkdown(md));
    }
  });
});

describe('the round-trip law', () => {
  for (const [name, md] of Object.entries(LOSSLESS)) {
    it(`holds for ${name}`, () => {
      expect(roundTripMarkdown(md)).toBe(normalizeMarkdown(md));
      expect(isLosslessMarkdown(md)).toBe(true);
    });
  }

  it('holds through a trailing newline and CRLF line endings', () => {
    expect(isLosslessMarkdown('- one\n- two\n')).toBe(true);
    expect(isLosslessMarkdown('One.\r\n\r\nTwo.')).toBe(true);
    expect(isLosslessMarkdown('Hello\n')).toBe(true);
  });

  for (const [name, md] of Object.entries(LOSSY)) {
    it(`reports lossy: ${name}`, () => {
      expect(isLosslessMarkdown(md)).toBe(false);
    });
  }

  it('keeps every word when it escapes html rather than dropping it', () => {
    // The `html: false` choice: still lossy, but nothing disappears — with
    // markdown-it's html pass on, this serializes back as "Never output tags."
    expect(roundTripMarkdown('Never output <script> tags.')).toContain('script');
  });

  it('converges — converting a lossy string makes it lossless', () => {
    for (const md of Object.values(LOSSY)) {
      const converted = roundTripMarkdown(md);
      expect(isLosslessMarkdown(converted)).toBe(true);
    }
  });
});
