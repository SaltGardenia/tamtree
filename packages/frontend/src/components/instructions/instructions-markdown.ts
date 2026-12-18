/**
 * The markdown pipeline behind the instructions editor.
 *
 * Instructions are stored as one opaque markdown string and IA1 keeps it that
 * way — nothing here touches the API. The editor is a *view* over that string,
 * so the one thing that matters is the **round-trip law**:
 *
 *     serialize(parse(value)) === normalizeMarkdown(value)
 *
 * When that holds, opening the WYSIWYG cannot change instructions the user did
 * not touch. When it does not hold, `InstructionsEditor` opens in raw mode and
 * says why rather than silently rewriting them.
 *
 * Two configuration choices are load-bearing for that law, both measured
 * against real markdown rather than assumed:
 *
 * - **`html: false`.** With markdown-it's HTML pass on, `<script>` and `<name>`
 *   parse as unknown tags and are dropped *entirely* — "Never output <script>
 *   tags." serializes back as "Never output tags.". Agent instructions are full
 *   of angle-bracket placeholders and rules about tags, so that is real content
 *   loss. With the pass off, the same text survives as `&lt;script&gt;`: still
 *   a change (so the guard below still routes it to raw mode), but a change
 *   that keeps every word if the user does choose Convert.
 * - **`autolink` / `linkify` off.** A bare URL left as plain text round-trips
 *   exactly; promoted to a link mark it comes back as `<https://…>`. Keeping
 *   URLs as text costs a clickable link inside a textarea-shaped field and buys
 *   byte-identical storage. Markdown links that are already written as
 *   `[docs](url)` still parse, render and serialize unchanged — the Link
 *   extension stays enabled for exactly that.
 */

import { Editor, type Extensions } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import { Markdown, type MarkdownStorage } from 'tiptap-markdown';

export const INSTRUCTIONS_PLACEHOLDER =
  'Describe the job in plain words — what it does, what it must never do, when to ask a human.';

/** StarterKit ships no image or table node, so the "not in v1" list needs
 *  no opt-out — only links need pinning down (see the module note). */
export function instructionsExtensions(): Extensions {
  return [
    StarterKit.configure({
      link: { openOnClick: false, autolink: false },
    }),
    Markdown.configure({ html: false, linkify: false, breaks: false }),
  ];
}

/**
 * The canonical normalization — the *only* differences between the stored
 * string and the serializer's output that this editor treats as no difference
 * at all. Both are invisible characters the serializer drops for every input:
 * it emits `\n` line endings and never a trailing newline.
 *
 * Nothing else belongs here. Trailing spaces, for instance, are a hard break in
 * markdown and are deliberately *not* forgiven — that is a content change and
 * the guard should catch it.
 */
export function normalizeMarkdown(value: string): string {
  return value.replace(/\r\n?/g, '\n').replace(/\n+$/, '');
}

/** The markdown the editor would store right now.
 *
 *  tiptap-markdown never augments TipTap's `Storage` interface, so its slot is
 *  untyped. The cast is confined to this one function — every caller goes
 *  through here — and it is checked against the package's own exported type. */
export function markdownFromEditor(editor: Editor): string {
  return (editor.storage as unknown as { markdown: MarkdownStorage }).markdown.getMarkdown();
}

/** `serialize(parse(value))` through a throwaway editor — the same pipeline the
 *  live one uses, so the guard cannot drift from what actually gets stored. */
export function roundTripMarkdown(value: string): string {
  const editor = new Editor({ extensions: instructionsExtensions(), content: value });
  try {
    return markdownFromEditor(editor);
  } finally {
    editor.destroy();
  }
}

/** Is this string safe to open in the visual editor? */
export function isLosslessMarkdown(value: string): boolean {
  return roundTripMarkdown(value) === normalizeMarkdown(value);
}
