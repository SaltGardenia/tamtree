import { describe, expect, it } from 'vitest';

import {
  MAIN_PORT,
  makePathRef,
  makeRef,
  normalizePort,
  parseSegments,
  readablePath,
  serializeSegments,
  type Segment,
} from './expression-pills';

describe('parseSegments — classification', () => {
  it('1. plain text with no tokens is one text segment', () => {
    expect(parseSegments('just some prose')).toEqual([{ kind: 'text', text: 'just some prose' }]);
  });

  it('2a. one canonical ref', () => {
    const segs = parseSegments('{{ $node("n1").json["email_body"] }}');
    expect(segs).toEqual([
      {
        kind: 'ref',
        nodeId: 'n1',
        field: 'email_body',
        expression: '["email_body"]',
        raw: '{{ $node("n1").json["email_body"] }}',
      },
    ]);
  });

  it('2b. ref with extra internal whitespace is still a ref, raw preserved', () => {
    const raw = '{{   $node("n1").json["x"]   }}';
    const segs = parseSegments(raw);
    expect(segs).toEqual([{ kind: 'ref', nodeId: 'n1', field: 'x', expression: '["x"]', raw }]);
  });

  /* Changed this one. `$json["field"]` used to be an `expr` chip on the
     argument that a *reference* meant `$node("…")` — which was true while that
     was the only reference form there was. It now has a kind of its own: it is
     the item this step receives, and on a trigger it is the payload the run
     starts with, which is the only reference a trigger's own fields can make. */
  it('3. $json["field"] is its own kind — the item this step receives', () => {
    const raw = '{{ $json["field"] }}';
    expect(parseSegments(raw)).toEqual([
      { kind: 'json', field: 'field', expression: '["field"]', raw },
    ]);
  });

  it('3b. anything doing more than reading a path stays an expr', () => {
    // The rule is unchanged for everything else: a `json` segment is exactly a
    // `$json` and a subscript chain. Arithmetic, comparison and attribute
    // access are expressions, and a pill would be claiming to name a field.
    for (const raw of [
      '{{ $json["a"] + 1 }}',
      '{{ $json["a"] == "b" }}',
      '{{ $json }}',
      '{{ $json.a }}',
    ]) {
      expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
    }
  });

  it('3c. a single-quoted path is read, because that is what the docs show', () => {
    // Every manifest example is single-quoted (`$json['body']['status']`), so
    // a hand-typed path must render as the pill it is rather than as ƒx text.
    const raw = "{{ $json['body']['status'] }}";
    expect(parseSegments(raw)).toEqual([
      { kind: 'json', field: 'body.status', expression: "['body']['status']", raw },
    ]);
  });

  it('3d. $vars is its own kind, in either quote style', () => {
    for (const raw of ["{{ $vars['retries'] }}", '{{ $vars["retries"] }}']) {
      expect(parseSegments(raw)).toEqual([{ kind: 'vars', name: 'retries', raw }]);
    }
    // A subscript into a variable is an expression: this layer knows nothing
    // about paths within one, and a `vars` pill claims to name the whole thing.
    expect(parseSegments("{{ $vars['a']['b'] }}")).toEqual([
      { kind: 'expr', raw: "{{ $vars['a']['b'] }}" },
    ]);
  });

  it("4. $node('id') single quotes is an expr chip", () => {
    const raw = "{{ $node('id').json['x'] }}";
    expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
  });

  it('5. $node("id").json.field attribute access is an expr chip', () => {
    const raw = '{{ $node("id").json.field }}';
    expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
  });

  it('5b. a nested subscript is a ref (widened, was an expr chip)', () => {
    // The contract offers `customer.name`; a pill vocabulary that stopped at
    // top-level keys would render every nested insert as an anonymous ƒx chip.
    const raw = '{{ $node("id").json["a"]["b"] }}';
    expect(parseSegments(raw)).toEqual([
      { kind: 'ref', nodeId: 'id', field: 'a.b', expression: '["a"]["b"]', raw },
    ]);
  });

  it('5c. arithmetic around a ref is an expr chip', () => {
    const raw = '{{ $node("id").json["n"] + 1 }}';
    expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
  });

  it('6a. two refs separated by text', () => {
    const segs = parseSegments('{{ $node("a").json["x"] }} and {{ $node("b").json["y"] }}');
    expect(segs.map((s) => s.kind)).toEqual(['ref', 'text', 'ref']);
    expect((segs[1] as { text: string }).text).toBe(' and ');
  });

  it('6b. adjacent refs with no separator', () => {
    const segs = parseSegments('{{ $node("a").json["x"] }}{{ $node("b").json["y"] }}');
    expect(segs.map((s) => s.kind)).toEqual(['ref', 'ref']);
  });

  it('7. token with "}}" inside a string literal closes at the real }}', () => {
    const raw = '{{ $json["k"] + "}}" }}';
    const segs = parseSegments(raw);
    expect(segs).toEqual([{ kind: 'expr', raw }]);
    expect(serializeSegments(segs)).toBe(raw);
  });

  it('8. unterminated {{ stays literal (matches engine)', () => {
    expect(parseSegments('a {{ b')).toEqual([{ kind: 'text', text: 'a {{ b' }]);
  });

  it('8b. valid ref followed by an unterminated {{ — tail is one literal', () => {
    const segs = parseSegments('{{ $node("a").json["x"] }} tail {{ oops');
    expect(segs.map((s) => s.kind)).toEqual(['ref', 'text']);
    expect((segs[1] as { text: string }).text).toBe(' tail {{ oops');
  });

  it('9. whole-string single ref serializes with no added whitespace', () => {
    const raw = '{{ $node("a").json["x"] }}';
    expect(serializeSegments(parseSegments(raw))).toBe(raw);
  });

  it('10. empty string is no segments', () => {
    expect(parseSegments('')).toEqual([]);
    expect(serializeSegments([])).toBe('');
  });

  it('11. singleton { and } braces are literal text', () => {
    expect(parseSegments('a { b } c }} {')).toEqual([{ kind: 'text', text: 'a { b } c }} {' }]);
  });

  it('14. nodeId containing an escaped quote round-trips and decodes', () => {
    const raw = '{{ $node("a\\"b").json["f"] }}';
    const segs = parseSegments(raw);
    expect(segs).toEqual([
      { kind: 'ref', nodeId: 'a"b', field: 'f', expression: '["f"]', raw },
    ]);
    expect(serializeSegments(segs)).toBe(raw);
  });
});

describe('nested paths', () => {
  it('a chained subscript is a ref, not an expression chip', () => {
    const raw = '{{ $node("n1").json["customer"]["name"] }}';
    expect(parseSegments(raw)).toEqual([
      {
        kind: 'ref',
        nodeId: 'n1',
        field: 'customer.name',
        expression: '["customer"]["name"]',
        raw,
      },
    ]);
  });

  it('an array index reads as one', () => {
    expect(readablePath('["items"][0]["sku"]')).toBe('items[0].sku');
  });

  it('builds a pill from the path a contract carries', () => {
    const seg = makePathRef('n1', '["customer"]["name"]');
    expect(seg.raw).toBe('{{ $node("n1").json["customer"]["name"] }}');
    expect(parseSegments(seg.raw)).toEqual([seg]);
  });

  it('leaves anything outside the shape as an expression chip', () => {
    // Slices, calls and attribute access are expressions, and rendering one as
    // a named field would claim we know which field it is.
    for (const raw of [
      '{{ $node("n1").json["a"]["b"].c }}',
      '{{ $node("n1").json["a"][1:2] }}',
      '{{ $node("n1").json[$json["k"]] }}',
    ]) {
      expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
    }
  });
});

describe('makeRef', () => {
  it('13. output parses back to a ref with the same nodeId/field', () => {
    const seg = makeRef('node-123', 'email_body') as Extract<Segment, { kind: 'ref' }>;
    expect(seg.raw).toBe('{{ $node("node-123").json["email_body"] }}');
    const round = parseSegments(seg.raw);
    expect(round).toEqual([seg]);
  });

  it('13b. canonical form has single spaces and double quotes', () => {
    const seg = makeRef('n', 'f') as Extract<Segment, { kind: 'ref' }>;
    expect(seg.raw).toBe('{{ $node("n").json["f"] }}');
  });

  it('13c. escapes quotes/backslashes in a field key so it stays a valid ref', () => {
    const seg = makeRef('n', 'a"b\\c') as Extract<Segment, { kind: 'ref' }>;
    expect(seg.raw).toBe('{{ $node("n").json["a\\"b\\\\c"] }}');
    const round = parseSegments(seg.raw);
    expect(round).toEqual([seg]);
    expect((round[0] as { field: string }).field).toBe('a"b\\c');
  });
});

describe('ports — $node("id", "port") (multi-output step references)', () => {
  it('14. a second string argument is the port, and the pill still names its field', () => {
    const raw = '{{ $node("if_1", "true").json["email"] }}';
    expect(parseSegments(raw)).toEqual([
      { kind: 'ref', nodeId: 'if_1', port: 'true', field: 'email', expression: '["email"]', raw },
    ]);
  });

  it('14b. whitespace around the comma is tolerated, raw preserved', () => {
    const raw = '{{ $node("if_1" ,  "false").json["a"]["b"] }}';
    const segs = parseSegments(raw);
    expect(segs).toEqual([
      { kind: 'ref', nodeId: 'if_1', port: 'false', field: 'a.b', expression: '["a"]["b"]', raw },
    ]);
    expect(serializeSegments(segs)).toBe(raw);
  });

  it('14c. an explicitly written "main" normalizes to no port at all', () => {
    // One output, one representation. `$node("a", "main")` and `$node("a")`
    // are the same read, and a segment that carried both spellings would key
    // a contract cache twice and compare unequal to itself.
    const segs = parseSegments('{{ $node("a", "main").json["x"] }}');
    expect((segs[0] as { port?: string }).port).toBeUndefined();
    // …and the string is still returned byte-for-byte.
    expect(serializeSegments(segs)).toBe('{{ $node("a", "main").json["x"] }}');
  });

  it('14d. a single-quoted port is an expr chip, same as a single-quoted id', () => {
    for (const raw of [
      "{{ $node('if_1', 'true').json[\"x\"] }}",
      '{{ $node("if_1", \'true\').json["x"] }}',
    ]) {
      expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
    }
  });

  it('14e. a third argument is not a reference this layer can name', () => {
    const raw = '{{ $node("if_1", "true", "extra").json["x"] }}';
    expect(parseSegments(raw)).toEqual([{ kind: 'expr', raw }]);
  });

  it('15. makePathRef writes the port only when it is not main', () => {
    expect(makePathRef('if_1', '["x"]', 'true').raw).toBe('{{ $node("if_1", "true").json["x"] }}');
    // The whole compatibility argument in one assertion: an ordinary step's
    // reference is byte-identical before and after this feature, so no stored
    // flow is rewritten by opening and saving it.
    expect(makePathRef('a', '["x"]', 'main').raw).toBe('{{ $node("a").json["x"] }}');
    expect(makePathRef('a', '["x"]').raw).toBe('{{ $node("a").json["x"] }}');
    expect(makePathRef('a', '["x"]', 'main').port).toBeUndefined();
  });

  it('15b. makeRef takes a port too, and what it writes parses back to itself', () => {
    const seg = makeRef('if_1', 'email', 'false');
    expect(seg.raw).toBe('{{ $node("if_1", "false").json["email"] }}');
    expect(parseSegments(seg.raw)).toEqual([seg]);
  });

  it('15c. a port carrying a quote or backslash is escaped and reads back whole', () => {
    const seg = makeRef('n', 'f', 'a"b\\c');
    const round = parseSegments(seg.raw);
    expect(round).toEqual([seg]);
    expect((round[0] as { port?: string }).port).toBe('a"b\\c');
  });

  it('15d. normalizePort is the single rule both halves read', () => {
    expect(normalizePort(undefined)).toBeUndefined();
    expect(normalizePort(MAIN_PORT)).toBeUndefined();
    expect(normalizePort('true')).toBe('true');
    expect(normalizePort('0')).toBe('0'); // a Switch's ports are digits, not falsy
  });
});

describe('round-trip law: serialize(parse(s)) === s', () => {
  const fixtures: string[] = [
    // classification fixtures above
    'just some prose',
    '{{ $node("n1").json["email_body"] }}',
    '{{   $node("n1").json["x"]   }}',
    '{{ $json["field"] }}',
    "{{ $node('id').json['x'] }}",
    '{{ $node("id").json.field }}',
    '{{ $node("id").json["a"]["b"] }}',
    '{{ $node("a").json["x"] }} and {{ $node("b").json["y"] }}',
    '{{ $node("a").json["x"] }}{{ $node("b").json["y"] }}',
    '{{ $json["k"] + "}}" }}',
    'a {{ b',
    '{{ $node("a").json["x"] }} tail {{ oops',
    '',
    'a { b } c }} {',
    '{{ $node("a\\"b").json["f"] }}',
    // 20 adversarial strings
    '{{}}',
    '{{ }}',
    '{{{{ }}}}',
    'Summarize {{ $node("n").json["body"] }} in {{ $json["n"] }} words',
    '}}{{',
    '{{ "a{{b}}c" }}',
    "{{ '}}' }}",
    '{{ $node("a").json["x with spaces"] }}',
    '{{ $node("dash-id_9").json["field.with.dots"] }}',
    'trailing text after ref {{ $node("z").json["q"] }}',
    '{{ $node("z").json["q"] }} leading is gone',
    'newlines\nin\ntext {{ $node("z").json["q"] }}',
    'emoji 🎉 {{ $node("z").json["q"] }} 🎉',
    '{{ $node("a").json["x"] }}{{ text between? no }}',
    '{{ 1 + 2 * 3 }}',
    '{{ $node("a").json["x"]}}no-space-before-close',
    'no-space-after-open{{$node("a").json["x"] }}',
    '{{ unterminated with "quote',
    '{{ $node("a").json["x"] }} }} extra close',
    'braces {{{ triple open',
    '\\{{ escaped-looking but backslash is literal }}',
    '{{ $node("a").json["x"] }}\t{{ $node("b").json["y"] }}',
    // ports
    '{{ $node("if_1", "true").json["x"] }}',
    '{{ $node("if_1" ,  "false").json["a"]["b"] }}',
    '{{ $node("a", "main").json["x"] }}',
    '{{ $node("switch_1", "0").json["x"] }}',
    "{{ $node('if_1', 'true').json['x'] }}",
    '{{ $node("if_1", "true", "extra").json["x"] }}',
    '{{ $node("if_1",).json["x"] }}',
  ];

  for (const s of fixtures) {
    it(`round-trips ${JSON.stringify(s)}`, () => {
      expect(serializeSegments(parseSegments(s))).toBe(s);
    });
  }

  it('every segment source is contiguous and covers the input', () => {
    for (const s of fixtures) {
      const segs = parseSegments(s);
      const rebuilt = segs.map((seg) => (seg.kind === 'text' ? seg.text : seg.raw)).join('');
      expect(rebuilt).toBe(s);
    }
  });
});
