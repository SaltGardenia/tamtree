/**
 * Renaming a step, and everything that has to move with the name.
 *
 * A step's id *is* its name here: the canvas captions a tile with it, the pill
 * menu groups fields under it, and `$node("id")` in an expression is how one
 * step reads another's output. So a rename is not a label edit — it is a
 * refactor across every param in the flow, and a rename that misses one
 * expression turns a working flow into one that fails at run time with
 * "unknown node". n8n renames inline in its node header and rewrites the
 * references behind it; this is that, done as a pure function so the rewrite
 * is testable without a canvas.
 *
 * Pure by design (no React), like `schema-rows.ts` and `upstream-steps.ts`.
 */

import { makePathRef, parseSegments, serializeSegments, type Segment } from '../params/expression-pills';

/** Ids are minted as `set_1`, `http_request_2` — a word and a suffix. A rename
 *  is allowed to be freer than the minter (people name steps `refund`, `send
 *  receipt`), but not free enough to break `$node("…")`, which is a double-
 *  quoted string literal in the engine's expression grammar. Quotes and
 *  backslashes are the two characters that would need escaping to survive it,
 *  and a name that has to be escaped to be read back is not a good name. */
const FORBIDDEN = /["\\]/;

/** Why this name cannot be used, in the words the panel shows — or `null` when
 *  it can. Returning the sentence rather than a code keeps the reason and the
 *  rule in one place; there is exactly one caller. */
export function nodeIdProblem(
  next: string,
  existingIds: ReadonlySet<string>,
  currentId: string,
): string | null {
  const name = next.trim();
  if (name === '') return 'A step needs a name.';
  if (name === currentId) return null;
  if (existingIds.has(name)) return 'Another step already has this name.';
  if (FORBIDDEN.test(name)) return 'A step name can’t contain a quote or a backslash.';
  return null;
}

/** Rewrite `$node("from")` → `$node("to")` in one stored string.
 *
 *  Reference segments are rebuilt through the tokenizer rather than string-
 *  replaced, so a pill keeps its exact canonical form. Expression segments —
 *  anything the pill grammar does not recognize, `$node('x').json['a']` with
 *  single quotes, arithmetic over two steps — are patched by a targeted regex
 *  on the raw text, because they have no structure to rebuild from. Plain text
 *  is never touched: a step named `refund` must not rewrite the word "refund"
 *  in somebody's email body.
 *
 *  **A reference's port survives the rename, on both paths.** This is the one
 *  sharp edge in multi-output references: a ref segment is re-emitted from its
 *  parts, so a rewrite that rebuilt it from `nodeId` alone would quietly
 *  *drop* `"true"` and re-point the reference at a `main` output an If does
 *  not have; and the raw-text regex below used to run to the closing paren, so
 *  a reference carrying a port would simply stop matching and a renamed step
 *  would orphan every branch reference to it. Neither failure says anything at
 *  edit time — the flow fails at run, one branch short. Re-emission goes
 *  through `makePathRef` rather than spelling the reference a second time
 *  here, which is what keeps the two from drifting apart again.
 */
export function renameRefsInText(text: string, from: string, to: string): string {
  if (!text.includes('$node(')) return text;
  const segments = parseSegments(text).map((segment): Segment => {
    if (segment.kind === 'ref') {
      if (segment.nodeId !== from) return segment;
      return makePathRef(to, segment.expression, segment.port);
    }
    if (segment.kind === 'expr') {
      return { ...segment, raw: replaceNodeCalls(segment.raw, from, to) };
    }
    return segment;
  });
  return serializeSegments(segments);
}

/** The same rewrite through a whole param value: strings are rewritten, objects
 *  and arrays are walked. `json`/`collection` params hold real objects whose
 *  *values* are expressions (Set's fields, an HTTP body), so a walk that only
 *  looked at top-level strings would miss most references in a real flow. */
export function renameRefsInValue(value: unknown, from: string, to: string): unknown {
  if (typeof value === 'string') return renameRefsInText(value, from, to);
  if (Array.isArray(value)) return value.map((entry) => renameRefsInValue(entry, from, to));
  if (value !== null && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [key, entry] of Object.entries(value as Record<string, unknown>)) {
      out[key] = renameRefsInValue(entry, from, to);
    }
    return out;
  }
  return value;
}

/** Every param of one step, rewritten. */
export function renameRefsInParams(
  params: Record<string, unknown>,
  from: string,
  to: string,
): Record<string, unknown> {
  return renameRefsInValue(params, from, to) as Record<string, unknown>;
}

function escapeLiteral(text: string): string {
  return text.replace(/[\\"]/g, '\\$&');
}

/** `$node("from")` in raw expression text, both quote styles, whitespace
 *  tolerant — the forms the engine accepts and a hand-typed expression uses.
 *
 *  The trailing `(\s*,[^()]*)?` is the port argument, matched so the call can
 *  still be found and **re-emitted verbatim** so whatever it named survives:
 *  only the node's own name changes. Parentheses are excluded from it rather
 *  than matching to the first `)`, so a second argument that is itself a call
 *  cannot be mis-spanned — such a reference goes unrewritten, exactly as it
 *  did before ports existed. */
function replaceNodeCalls(raw: string, from: string, to: string): string {
  const quoted = escapeRegExp(from);
  const pattern = new RegExp(`\\$node\\(\\s*(["'])${quoted}\\1(\\s*,[^()]*)?\\s*\\)`, 'g');
  return raw.replace(pattern, (_match, quote: string, rest: string | undefined) =>
    `$node(${quote}${quote === '"' ? escapeLiteral(to) : to.replace(/[\\']/g, '\\$&')}${quote}${rest ?? ''})`,
  );
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}
