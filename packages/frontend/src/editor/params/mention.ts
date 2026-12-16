/**
 * `@` as a mention gesture in expression fields.
 *
 * The stored dialect is still `{{ $node(…).json[…] }}` — `segmentFor` is the
 * one speller, and nothing here writes a reference. `@` is typed, then consumed
 * on pick, the same contract Code's completion source has for the same
 * character (`variable-completion.ts`).
 *
 * **Why a mention rule, not Code's `/@\w*$/`.** Set-field values are where
 * people type `ada@example.com`. Completing on every `@` would open the data
 * picker in the middle of an email. The trigger fires only when `@` is at the
 * start of the value, or the character before it is not a word character —
 * whitespace, punctuation, or the `}` a pill serializes to. `ada@` stays an
 * email; ` @email` and a lone `@` open the picker.
 */

export interface MentionRange {
  /** Index of the triggering `@`. */
  from: number;
  /** Caret — exclusive end of `@` plus any partial name. */
  to: number;
  /** The `\w*` typed after `@`, possibly empty. */
  query: string;
}

const MENTION = /@(\w*)$/;
const WORD = /[A-Za-z0-9_]/;

/** The mention covering the caret, or `null` when `@` is not a mention there.
 *
 *  `caret` is a serialized offset — in the ƒx textarea that is
 *  `selectionStart`; in the pill view it is the same offset after walking the
 *  DOM the way `serialize` does, so a chip counts as its `data-raw` and a typed
 *  `@` after a pill still matches. */
export function mentionRange(text: string, caret: number): MentionRange | null {
  if (caret < 0 || caret > text.length) return null;
  const before = text.slice(0, caret);
  const match = MENTION.exec(before);
  if (!match) return null;
  const from = caret - match[0].length;
  if (from > 0 && WORD.test(text[from - 1]!)) return null;
  return { from, to: caret, query: match[1]! };
}

/** True when `text[from..to)` is still the mention we stored — the field was
 *  not edited out from under the picker while focus lived in the pane. */
export function mentionStillAt(text: string, mention: MentionRange): boolean {
  return text.slice(mention.from, mention.to) === `@${mention.query}`;
}

/** Splice `raw` over the mention. The picker's contract is the spelled
 *  reference, so this is a string replace and not a second speller. */
export function replaceMention(text: string, mention: MentionRange, raw: string): string {
  return text.slice(0, mention.from) + raw + text.slice(mention.to);
}
