/** Pure serialization core for data pills.
 *
 *  Splits a stored `string` param into segments so the editor can render
 *  `{{ … }}` references as pills while keeping the exact stored string.
 *  No React, no DOM — this is the correctness core; everything else renders
 *  around it.
 *
 *  The tokenizer mirrors the engine's `{{ }}` scanner
 *  (`packages/engine/tamtree_engine/expressions/interpolate.py::_tokenize`
 *  and `_find_close` / `evaluator.py::_scan_string_end`) so the pills the
 *  editor shows match exactly what the engine will execute. The round-trip
 *  law `serializeSegments(parseSegments(s)) === s` holds for EVERY string by
 *  construction: parse slices the input into consecutive, gap-free pieces and
 *  serialize concatenates their verbatim source (`raw` / `text`).
 */

export type Segment =
  | { kind: 'text'; text: string }
  /** `{{ $node("id").json["a"]["b"][0] }}` — a step reference and the path into
   *  its item. `field` is that path as a person reads it (`a.b[0]`, and just
   *  `a` for the single-key case every ref used to be); `expression` is the
   *  subscript chain verbatim, which is what a contract's `ContractField`
   *  carries and what `makePathRef` takes back.
   *
   *  `port` names *which* of the step's outputs is being read — an If's
   *  `true`, a Switch's `"0"` — and is **absent for `main`**, the output every
   *  ordinary step declares. One address, one representation: `normalizePort`
   *  folds an explicitly written `"main"` away at parse time, so nothing
   *  downstream has to treat `undefined` and `'main'` as two keys for the
   *  same thing. */
  | { kind: 'ref'; nodeId: string; port?: string; field: string; expression: string; raw: string }
  /** `{{ $vars['retries'] }}` — run state, by name. No path: a variable is
   *  whole, and a subscript into one is an expression like any other, so it
   *  falls to `expr` rather than pretending to be a named thing. */
  | { kind: 'vars'; name: string; raw: string }
  /** `{{ $json["body"]["status"] }}` — the item *this* step receives, which on
   *  a **trigger** is the payload the run starts with. That is the only form
   *  available there: a trigger has no upstream, so `$node("…")` has nothing to
   *  name, and its own "Only start when" reads `$json`. */
  | { kind: 'json'; field: string; expression: string; raw: string }
  | { kind: 'expr'; raw: string }; // any other {{ … }}

/** Index just past the string literal opening at `text[start]`. Mirrors
 *  `evaluator.py::_scan_string_end`: a backslash escapes the next char, an
 *  unterminated literal runs to end-of-string. */
function scanStringEnd(text: string, start: number): number {
  const quote = text[start];
  let i = start + 1;
  while (i < text.length) {
    if (text[i] === '\\') {
      i += 2;
    } else if (text[i] === quote) {
      return i + 1;
    } else {
      i += 1;
    }
  }
  return text.length; // unterminated
}

/** Index of the closing `}}` from `start`, skipping string literals so a
 *  `"}}"` constant inside the expression does not end the token. Returns -1
 *  when there is no closing `}}`. Mirrors `interpolate.py::_find_close`. */
function findClose(text: string, start: number): number {
  let i = start;
  while (i < text.length - 1) {
    const ch = text[i];
    if (ch === "'" || ch === '"') {
      i = scanStringEnd(text, i);
    } else if (ch === '}' && text[i + 1] === '}') {
      return i;
    } else {
      i += 1;
    }
  }
  return -1;
}

/** A token is a `ref` when its inner text is exactly a `$node("id").json` access
 *  followed by one or more subscripts — `["field"]`, `["a"]["b"]`, `["a"][0]`
 *  (double quotes for keys, bare digits for indexes). Anything else —
 *  `$json[...]`, single quotes, attribute access, arithmetic — is an `expr`.
 *
 *  Nested paths joined the ref family with the schema pipeline: the
 *  contract offers `customer.name`, and a pill menu that can only insert
 *  top-level keys would leave the nested half of every payload unmappable.
 *  The expression language has chained subscripts, so this is only ever about what the *editor*
 *  can show — the engine has always evaluated them.
 *
 *  The **optional second argument** is the port — `$node("if_1", "true")`,
 *  the engine's `NodeAccessor.__call__(name, port)`. It is optional in the
 *  grammar for the same reason it is optional there: every ordinary step
 *  declares one output called `main`, and omitting it means that one. Double
 *  quotes only, matching the node id half — a hand-typed single-quoted form
 *  stays an `expr` pill exactly as `$node('a').json['x']` already does. */
const REF_RE =
  /^\s*\$node\("((?:[^"\\]|\\.)+)"(?:\s*,\s*"((?:[^"\\]|\\.)+)")?\s*\)\.json((?:\[(?:"(?:[^"\\]|\\.)+"|\d+)\])+)\s*$/;

/** The subscript-chain half of a reference, shared by `REF_RE` and `JSON_RE`:
 *  one or more `["key"]` / `['key']` / `[0]` steps and nothing else. */
const CHAIN = `(?:\\[(?:"(?:[^"\\\\]|\\\\.)+"|'(?:[^'\\\\]|\\\\.)+'|\\d+)\\])+`;

/** `{{ $vars['name'] }}` — exactly one subscript, a bare name, nothing else.
 *  A variable's name is `^[A-Za-z_][A-Za-z0-9_]*$` by `VariableSpec`, so it can
 *  never carry a quote or backslash; anything that does is not a variable
 *  reference and belongs in `expr`. */
const VARS_RE = /^\s*\$vars\[(?:'([A-Za-z_][A-Za-z0-9_]*)'|"([A-Za-z_][A-Za-z0-9_]*)")\]\s*$/;

/** `{{ $json["a"]["b"][0] }}` — the current item and a path into it. */
const JSON_RE = new RegExp(`^\\s*\\$json(${CHAIN})\\s*$`);

/** Every `["key"]` / `['key']` / `[0]` step of a subscript chain, in order.
 *
 *  Single quotes are read but never written. The chains this module *emits*
 *  come from `ContractField.expression`, which `contract.py` builds with
 *  `json.dumps` — always double-quoted. Chains a person **types** follow the
 *  product's own examples, which are single-quoted throughout (a manifest's
 *  filter reads `$json['body']['status']`), and accepts either. Reading
 *  only one style would leave every hand-typed path unlabelled. */
const STEP_RE = /\[(?:"((?:[^"\\]|\\.)+)"|'((?:[^'\\]|\\.)+)'|(\d+))\]/g;

/** A subscript chain as a person reads it: `["a"]["b"][0]` → `a.b[0]`. A chain
 *  of one key is just that key, which is what every pill showed before nested
 *  paths existed — so no existing pill's label changes. */
export function readablePath(expression: string): string {
  let out = '';
  for (const match of expression.matchAll(STEP_RE)) {
    const quoted = match[1] ?? match[2];
    if (quoted !== undefined) {
      const key = unescapeLiteral(quoted);
      out += out === '' ? key : `.${key}`;
    } else {
      out += `[${match[3]}]`;
    }
  }
  return out;
}

/** Undo the `\`-escaping inside a matched string-literal group so `nodeId` /
 *  `field` carry their real values (the raw slice stays verbatim for
 *  round-tripping). Mirror of the engine's string-literal decoding for the
 *  chars we ever emit — a backslash escapes the following char. */
function unescapeLiteral(text: string): string {
  return text.replace(/\\(.)/g, '$1');
}

/** The output every ordinary step declares, and the one `$node("x")` means
 *  when no port is named. `_manifest`'s default in the engine is
 *  `outputs=[{"name": "main"}]`; this is the editor's half of that fact. */
export const MAIN_PORT = 'main';

/** One address, one representation: `main` and "no port named" are the same
 *  read, so the second is the only form that is ever stored on a segment or a
 *  `RefSource`. Without this a hand-typed `$node("a", "main")` and the
 *  ordinary `$node("a")` would key a contract cache twice and compare unequal
 *  everywhere a port is matched. */
export function normalizePort(port: string | undefined): string | undefined {
  return port === undefined || port === MAIN_PORT ? undefined : port;
}

/** Escape a value for embedding inside a `"…"` string literal so `makeRef`
 *  always produces engine-valid, round-trippable syntax even when a field key
 *  (from JSON output) contains a quote or backslash. */
function escapeLiteral(text: string): string {
  return text.replace(/[\\"]/g, '\\$&');
}

/** Split a stored param string into ordered segments. The concatenation of
 *  every segment's source equals the input (round-trip law). */
export function parseSegments(value: string): Segment[] {
  const segments: Segment[] = [];
  let literalStart = 0;
  let i = 0;
  for (;;) {
    const opening = value.indexOf('{{', i);
    if (opening === -1) break;
    const closing = findClose(value, opening + 2);
    if (closing === -1) {
      // unmatched "{{" stays literal — keep scanning for a later token, but
      // do not advance literalStart (this "{{" is absorbed into the trailing
      // literal, exactly as the engine does).
      i = opening + 2;
      continue;
    }
    if (opening > literalStart) {
      segments.push({ kind: 'text', text: value.slice(literalStart, opening) });
    }
    const raw = value.slice(opening, closing + 2);
    const inner = value.slice(opening + 2, closing);
    const match = REF_RE.exec(inner);
    const vars = match ? null : VARS_RE.exec(inner);
    const json = match || vars ? null : JSON_RE.exec(inner);
    if (match) {
      segments.push({
        kind: 'ref',
        nodeId: unescapeLiteral(match[1]),
        port: normalizePort(match[2] === undefined ? undefined : unescapeLiteral(match[2])),
        field: readablePath(match[3]),
        expression: match[3],
        raw,
      });
    } else if (vars) {
      segments.push({ kind: 'vars', name: vars[1] ?? vars[2], raw });
    } else if (json) {
      segments.push({ kind: 'json', field: readablePath(json[1]), expression: json[1], raw });
    } else {
      segments.push({ kind: 'expr', raw });
    }
    literalStart = i = closing + 2;
  }
  if (literalStart < value.length) {
    segments.push({ kind: 'text', text: value.slice(literalStart) });
  }
  return segments;
}

/** Concatenate segments back to the stored string. Emits verbatim source
 *  (`raw` for ref/expr, `text` for text) so the result is byte-identical to
 *  the parsed input. */
export function serializeSegments(segments: Segment[]): string {
  let out = '';
  for (const seg of segments) {
    out += seg.kind === 'text' ? seg.text : seg.raw;
  }
  return out;
}

/** The canonical form for a NEWLY inserted reference pill: single spaces
 *  inside the braces, double quotes. A lone ref must serialize to exactly
 *  `{{ $node("<id>").json["<field>"] }}` with no surrounding whitespace
 *  (invariant). Ids/fields are embedded verbatim; the tokenizer's `raw`
 *  slice preserves whatever they contain on the round trip. Ids/fields are
 *  `\`-escaped so the emitted syntax is always a valid engine reference even
 *  when a field key carries a quote or backslash. */
export function makeRef(
  nodeId: string,
  field: string,
  port?: string,
): Extract<Segment, { kind: 'ref' }> {
  return makePathRef(nodeId, `["${escapeLiteral(field)}"]`, port);
}

/** The same, from a subscript chain a contract already wrote — the path
 *  `ContractField.expression` carries (`["customer"]["name"]`). The chain is
 *  emitted verbatim: it came from `contract.py`, which builds it with
 *  `json.dumps` on the key, so it is already valid, already escaped, and
 *  re-escaping it here would double every backslash. A chain this does not
 *  recognize round-trips as an `expr` pill rather than a ref, which is the
 *  honest rendering of "this is an expression we cannot name a field for". */
export function makePathRef(
  nodeId: string,
  expression: string,
  port?: string,
): Extract<Segment, { kind: 'ref' }> {
  const named = normalizePort(port);
  // The port is written **only when it is not `main`**, which is what keeps
  // this feature invisible to every flow already stored: an ordinary step's
  // reference is byte-identical before and after, so opening and saving a flow
  // produces no diff, and nothing has to be migrated.
  const target = named
    ? `"${escapeLiteral(nodeId)}", "${escapeLiteral(named)}"`
    : `"${escapeLiteral(nodeId)}"`;
  const raw = `{{ $node(${target}).json${expression} }}`;
  return { kind: 'ref', nodeId, port: named, field: readablePath(expression), expression, raw };
}

/** The canonical form for a newly inserted `$vars` pill.
 *
 *  **Single quotes, unlike every other emitter here**, and deliberately: this
 *  is the form the product's own documentation and every manifest example use
 *  (`$json['body']['status']`), and it is what an author reading the docs will
 *  type. The double-quoted chains elsewhere are not a style choice — they come
 *  verbatim out of `contract.py`'s `json.dumps` and are left alone rather than
 *  re-escaped. A variable name cannot contain a quote (`VariableSpec` pins the
 *  identifier shape), so there is nothing here to escape either way. */
export function makeVarsRef(name: string): Extract<Segment, { kind: 'vars' }> {
  return { kind: 'vars', name, raw: `{{ $vars['${name}'] }}` };
}

/** The canonical form for a newly inserted `$json` pill — the item this step
 *  receives. Takes a subscript chain a contract already wrote, and emits
 *  it verbatim for the same reason `makePathRef` does: it came from
 *  `contract.py`'s `json.dumps`, so it is already valid and already escaped,
 *  and re-escaping would double every backslash. */
export function makeJsonRef(expression: string): Extract<Segment, { kind: 'json' }> {
  return {
    kind: 'json',
    field: readablePath(expression),
    expression,
    raw: `{{ $json${expression} }}`,
  };
}
