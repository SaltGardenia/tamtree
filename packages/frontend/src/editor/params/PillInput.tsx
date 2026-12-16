/** Data-pill editor — a constrained `contentEditable` that renders
 *  `{{ $node(...).json[...] }}` references as atomic pills mixed with free text,
 *  and serializes back to the exact stored string via `expression-pills.ts`.
 *
 *  The DOM is managed imperatively (React renders only the empty editable root)
 *  so React reconciliation never clobbers the caret. `expression-pills.ts` is
 *  the correctness core; this file is rendering + input constraints around it.
 *  Real-browser caret precision (adjacent pills, backspace-atomic) is proven by
 *  the Playwright e2e — jsdom's contentEditable is only partial.
 */
import { useEffect, useImperativeHandle, useRef, type Ref } from 'react';

import { cn } from '../../lib/ui/utils';
import { CONTROL_CLASS } from './controls';
import { parseSegments, type Segment } from './expression-pills';
import { useReadOnly } from '../steppanel/read-only';
import { mentionRange, mentionStillAt, replaceMention, type MentionRange } from './mention';
import { segmentFor, stepSource, type RefLookup, type RefSource } from './pill-types';
import { KIND_TILE, tileFor, type Tile } from '../canvas/tiles';
import type { NodeManifest } from '../types';

export interface PillInputHandle {
  /** Insert a reference pill at the caret (or append if the caret is elsewhere).
   *  Inserts exactly the pill — no surrounding spaces (invariant). `expression`
   *  is the subscript path a contract carries: `["customer"]["name"]`. */
  /** Source-shaped (`RefSource`), not a node id — the handle is what the
   *  picker's chosen row lands through, and not every source is a step. */
  insertRef: (source: RefSource, expression: string) => void;
  /** Insert already-written text at the caret, pilling whatever in it parses
   *  as a reference.
   *
   *  The picker's contract is **text** — it hands its caller the string its
   *  `InsertStrategy` spelled and knows nothing about `RefSource`, which is
   *  what lets one picker serve a code editor and an expression field. So the
   *  handle needs a text door, and `insertRef` becomes the thin one: it spells
   *  through `segmentFor` and calls this. Safe by the round-trip law
   *  (`serializeSegments(parseSegments(s)) === s`), which this now exercises on
   *  every insert rather than only on every edit. */
  insertRaw: (raw: string) => void;
  /** Drop a stored `@` mention without inserting. The picker closed from
   *  outside (Esc, click-away) and the leftover `@` must stay a character,
   *  not a pending replace on the next insert. */
  clearMention: () => void;
  focus: () => void;
}

interface PillInputProps {
  value: string;
  onChange: (value: string) => void;
  multiline?: boolean;
  ariaLabel: string;
  /** id → display name for the current graph; unknown ids still render as pills
   *  showing the raw id, styled as a warning. */
  nodeNames: Record<string, string>;
  /** What each referenced path is, from the upstream contracts. Absent
   *  (or answering `undefined`) leaves every pill in its plain state — knowing
   *  nothing must look different from knowing the field is wrong. */
  lookup?: RefLookup;
  /** Per-step manifests, so a resolved pill can carry its step's own hue —
   *  the same colour its tile has on the canvas and its group has in the
   *  picker. Absent draws neutral chips. */
  stepManifests?: StepManifests;
  /** Undecorated: no border/radius of its own. `ExpressionModeField` docks
   *  this inside a wrapper that already draws the box and the ƒx/Insert-data
   *  toolbar under it, so a second border here would nest two boxes. */
  bare?: boolean;
  /** Shorter padding for Key/Value rows and other inline slots. */
  compact?: boolean;
  /** Fired when a whitespace-bounded `@` mention starts or ends at the caret.
   *  The parent opens Insert data; this field only reports the gesture. */
  onMentionChange?: (active: boolean) => void;
  ref?: Ref<PillInputHandle>;
}

const PILL_BASE =
  'inline-block align-baseline select-none rounded-sm border px-[7px] text-sm mx-[1px] max-w-[240px] overflow-hidden text-ellipsis whitespace-nowrap';
const REF_PILL = cn(PILL_BASE, 'bg-brand-soft text-brand-ink border-brand-soft-2 font-semibold');
const REF_PILL_UNKNOWN = cn(
  PILL_BASE,
  'bg-warn-soft text-warn-ink border-warn font-semibold',
);
const EXPR_PILL = cn(PILL_BASE, 'bg-neutral-soft text-ink-2 border-line-2 font-mono');
/** The resolved reference chip — the same anatomy `reference-chips.ts` draws in
 *  the code editor, so one reference looks like itself on both surfaces. */
const REF_CHIP =
  'mx-px inline-flex max-w-[12rem] items-center gap-1 rounded-sm border px-1 align-middle font-mono text-xs select-none';

/** Manifests by node id, for a pill's step colour. Optional everywhere: a
 *  caller with none draws neutral chips rather than none. */
export type StepManifests = Record<string, Pick<NodeManifest, 'category' | 'kind'> | undefined>;

function setPillTitle(span: HTMLSpanElement, title: string): void {
  span.title = `${title}\nDouble-click to edit`;
}

/** The inner text of a `{{ … }}` expr chip, braces stripped and trimmed. */
function exprInner(raw: string): string {
  return raw.slice(2, -2).trim();
}

/** Paint one ref pill: its label, its state and its tooltip.
 *
 *  Two ways a ref can be wrong, and they read differently on purpose. A pill
 *  naming a step that is not in the graph has lost its target — the step was
 *  deleted or the flow was pasted in from elsewhere. A pill naming a *field*
 *  the step's contract does not mention is pointed at the right step and the
 *  wrong data, which is the far commoner mistake and the one that used to
 *  surface only as a null at run time. Both warn; the tooltip says which.
 *
 *  The type rides in the label when we know it: a mapping is a
 *  type-matching exercise, and every competitor makes you remember. */
function paintRef(
  span: HTMLSpanElement,
  seg: Extract<Segment, { kind: 'ref' }>,
  nodeNames: Record<string, string>,
  lookup?: RefLookup,
  stepManifests?: StepManifests,
): void {
  const name = nodeNames[seg.nodeId];
  const stepKnown = name !== undefined;
  const info = lookup?.(stepSource(seg.nodeId, seg.port), seg.expression);
  const fieldMissing = info?.known === false;
  const type = info?.known ? info.type : undefined;
  const title = !stepKnown
    ? `Unknown step "${seg.nodeId}" — ${seg.raw}`
    : fieldMissing
      ? `${name} doesn't produce ${seg.field} — ${seg.raw}`
      : `${seg.field}${type ? ` · ${type}` : ''} · ${name}${
          // What it held last time, so a mapping is
          // checked against data, not remembered.
          info?.sample != null ? `\ne.g. ${info.sample}` : ''
        }\n${seg.raw}`;

  span.replaceChildren();
  if (!stepKnown || fieldMissing) {
    // Warn state keeps the flat warning pill and the *full* label. This is the
    // one case where brevity would cost the reader the thing they need: a pill
    // that cannot be resolved has to say which step and which field it was
    // looking for, because that is the whole of the problem.
    span.className = REF_PILL_UNKNOWN;
    span.textContent = `${stepKnown ? name : seg.nodeId} · ${seg.field}${type ? ` · ${type}` : ''}`;
    setPillTitle(span, title);
    return;
  }

  /* Resolved: the Code editor's reference chip, in a param field. Step colour
     as a dot, the field alone as the label, and an `×`.
     `steppanel/reference-chips.ts` draws exactly this in CodeMirror, and the
     two surfaces showing the same reference two different ways — a long
     `step · field · type` here, `● field ×` there — was a difference with no
     meaning behind it.
     The step's *name* moves into the title. That follows the rule
     ("colour groups, names identify"), with one honest caveat: two steps of
     the same category share a hue, so two same-named fields from two such
     steps read alike until you hover. The full text is one keystroke away in
     ƒx mode, and the alternative — a step prefix on every pill — is the long
     label this replaces. */
  const tile = tileForNode(seg.nodeId, stepManifests);
  span.className = REF_CHIP;
  span.style.background = tile.soft;
  span.style.borderColor = tile.line;
  span.style.color = 'var(--ink)';
  setPillTitle(span, title);

  const doc = span.ownerDocument;
  const dot = doc.createElement('span');
  dot.className = 'size-1.5 shrink-0 rounded-full';
  dot.style.background = tile.ink;
  dot.setAttribute('aria-hidden', 'true');
  span.append(dot);

  const label = doc.createElement('span');
  label.className = 'truncate';
  label.textContent = seg.field;
  span.append(label);

  const remove = doc.createElement('button');
  remove.type = 'button';
  remove.textContent = '×';
  remove.dataset.pillRemove = '';
  remove.className = 'shrink-0 leading-none text-ink-3 hover:text-danger-ink';
  remove.setAttribute('aria-label', `Remove ${seg.field}`);
  remove.title = `Remove ${seg.raw}`;
  span.append(remove);
}

/** A step's tile, for the pill's dot and wash. Falls back exactly as
 *  `reference-chips.ts` does — a step whose manifest this surface never
 *  received still draws a chip, in the neutral action hue, rather than
 *  vanishing or throwing. */
function tileForNode(nodeId: string, manifests?: StepManifests): Tile {
  const manifest = manifests?.[nodeId];
  return manifest ? tileFor(manifest) : KIND_TILE.action;
}

/** Paint one `$vars` pill.
 *
 *  Same two-state rule as a ref, one state shorter: there is no "unknown
 *  source" case, because `$vars` always exists. **Known** is a name the flow
 *  declares, and carries its type; **unknown** is a name it does not, which is
 *  a typo rather than a variable — a flow cannot write an undeclared name
 *  (refuses that at save), so nothing else could have put it there.
 *  Warned, never blocked, like everything else in `pill-types`. */
function paintVars(
  span: HTMLSpanElement,
  seg: Extract<Segment, { kind: 'vars' }>,
  lookup?: RefLookup,
): void {
  const info = lookup?.({ kind: 'vars' }, seg.name);
  const missing = info?.known === false;
  // `REF_PILL`, not a colour of its own. Every one of these is a reference
  // resolved at run time, and a third pill colour would be claiming a
  // distinction the reader does not need to act on — the *label* already
  // carries it (a bare variable name, against a step pill's `Step · field`).
  // The tokens that would have been available are spoken for: `compose-*` is
  // the Composer's violet and would read as "AI", and there is no neutral
  // accent ramp to take.
  span.className = missing ? REF_PILL_UNKNOWN : REF_PILL;
  const type = info?.known ? info.type : undefined;
  span.textContent = `${seg.name}${type ? ` · ${type}` : ''}`;
  span.title = missing
    ? `This flow declares no variable called "${seg.name}" — ${seg.raw}`
    : seg.raw;
  setPillTitle(span, span.title);
}

/** Paint one `$json` pill — the item this step receives.
 *
 *  Labelled **Input**, the same word the panel's own card uses, because that is
 *  what `$json` is on every step. On a trigger it is the payload the run starts
 *  with, and there it is the only reference form available: a trigger has no
 *  upstream, so `$node("…")` has nothing to name. */
function paintJson(
  span: HTMLSpanElement,
  seg: Extract<Segment, { kind: 'json' }>,
  lookup?: RefLookup,
): void {
  const info = lookup?.({ kind: 'trigger-payload' }, seg.expression);
  const missing = info?.known === false;
  span.className = missing ? REF_PILL_UNKNOWN : REF_PILL;
  const type = info?.known ? info.type : undefined;
  span.textContent = `Input · ${seg.field}${type ? ` · ${type}` : ''}`;
  span.title = missing ? `Nothing here produces ${seg.field} — ${seg.raw}` : seg.raw;
  setPillTitle(span, span.title);
}

/** Build the atomic pill element for any non-text segment. Labels are set via
 *  `textContent` (never innerHTML): step/field names come from user + run data
 *  and are treated as hostile. `data-raw` carries the verbatim source so
 *  serialization never reconstructs from the (possibly renamed) label. */
function buildPill(
  doc: Document,
  seg: Exclude<Segment, { kind: 'text' }>,
  nodeNames: Record<string, string>,
  lookup?: RefLookup,
  stepManifests?: StepManifests,
): HTMLSpanElement {
  const span = doc.createElement('span');
  span.setAttribute('contenteditable', 'false');
  span.setAttribute('data-raw', seg.raw);
  span.setAttribute('data-kind', seg.kind);
  if (seg.kind === 'ref') {
    paintRef(span, seg, nodeNames, lookup, stepManifests);
  } else if (seg.kind === 'vars') {
    paintVars(span, seg, lookup);
  } else if (seg.kind === 'json') {
    paintJson(span, seg, lookup);
  } else {
    span.className = EXPR_PILL;
    span.textContent = `ƒx ${exprInner(seg.raw)}`;
    setPillTitle(span, seg.raw);
  }
  return span;
}

/** Replace the editable root's children with the rendered segments of `value`.
 *  Allowed to reset the caret to the end — only runs on external changes. */
function buildDom(
  el: HTMLElement,
  value: string,
  nodeNames: Record<string, string>,
  lookup?: RefLookup,
  stepManifests?: StepManifests,
): void {
  const doc = el.ownerDocument;
  el.replaceChildren();
  for (const seg of parseSegments(value)) {
    el.append(
      seg.kind === 'text'
        ? doc.createTextNode(seg.text)
        : buildPill(doc, seg, nodeNames, lookup, stepManifests),
    );
  }
}

/** Update ref pills' visible labels (and known/unknown styling) after a step
 *  rename — labels only; `data-raw` is untouched, so serialization is unchanged
 *  and no `onChange` fires. The nodeId/field come from `data-raw` (the canonical
 *  source), so relabeling is idempotent regardless of what the label shows. */
function relabelPills(
  el: HTMLElement,
  nodeNames: Record<string, string>,
  lookup?: RefLookup,
  stepManifests?: StepManifests,
): void {
  el.querySelectorAll<HTMLSpanElement>(
    'span[data-kind="ref"], span[data-kind="vars"], span[data-kind="json"]',
  ).forEach((span) => {
    const raw = span.getAttribute('data-raw') ?? '';
    const seg = parseSegments(raw)[0];
    if (!seg) return;
    if (seg.kind === 'ref') paintRef(span, seg, nodeNames, lookup, stepManifests);
    else if (seg.kind === 'vars') paintVars(span, seg, lookup);
    else if (seg.kind === 'json') paintJson(span, seg, lookup);
  });
}

/** Serialize the DOM back to the stored string. Text nodes contribute their
 *  text; pills contribute `data-raw`; browser-inserted `<br>`/block wrappers
 *  (from Enter in multiline) normalize to `\n` (or `""` when single-line). */
function serialize(root: HTMLElement, multiline: boolean): string {
  const parts: string[] = [];
  const walk = (node: Node): void => {
    node.childNodes.forEach((child) => {
      if (child.nodeType === Node.TEXT_NODE) {
        parts.push(child.textContent ?? '');
        return;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) return;
      const el = child as HTMLElement;
      const raw = el.getAttribute('data-raw');
      if (raw !== null) {
        parts.push(raw);
        return;
      }
      if (el.tagName === 'BR') {
        if (multiline) parts.push('\n');
        return;
      }
      // Block wrapper (Chromium wraps each Enter line in a <div>): its content
      // starts a new line.
      if ((el.tagName === 'DIV' || el.tagName === 'P') && multiline && parts.length > 0) {
        parts.push('\n');
      }
      walk(el);
    });
  };
  walk(root);
  return parts.join('');
}

/** Serialized caret, using the same walk `serialize` does so a chip counts as
 *  its `data-raw` and a typed `@` after a pill still lines up with
 *  `mentionRange`. `null` when the selection is not in this editor — the
 *  mention stored from the last in-field caret is what a picker click uses. */
function serializedOffsetAtCaret(root: HTMLElement, multiline: boolean): number | null {
  const sel = root.ownerDocument.getSelection();
  if (!sel || sel.rangeCount === 0) return null;
  const { anchorNode, anchorOffset } = sel;
  if (!anchorNode || !root.contains(anchorNode)) return null;

  let offset = 0;
  let found = false;

  const walk = (node: Node): void => {
    if (found) return;
    const children = node.childNodes;
    for (let i = 0; i < children.length; i++) {
      if (found) return;
      if (node === anchorNode && i === anchorOffset) {
        found = true;
        return;
      }
      const child = children[i]!;
      if (child === anchorNode && child.nodeType === Node.TEXT_NODE) {
        offset += anchorOffset;
        found = true;
        return;
      }
      if (child.nodeType === Node.TEXT_NODE) {
        offset += child.textContent?.length ?? 0;
        continue;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      const el = child as HTMLElement;
      const raw = el.getAttribute('data-raw');
      if (raw !== null) {
        if (el === anchorNode || el.contains(anchorNode)) {
          offset += raw.length;
          found = true;
          return;
        }
        offset += raw.length;
        continue;
      }
      if (el.tagName === 'BR') {
        if (multiline) offset += 1;
        continue;
      }
      if ((el.tagName === 'DIV' || el.tagName === 'P') && multiline && offset > 0) {
        offset += 1;
      }
      walk(el);
    }
    if (node === anchorNode && anchorOffset >= children.length) found = true;
  };

  walk(root);
  return found ? offset : null;
}

function setCaretAtSerializedOffset(root: HTMLElement, target: number, multiline: boolean): void {
  const sel = root.ownerDocument.getSelection();
  if (!sel) return;
  const range = root.ownerDocument.createRange();
  let remaining = target;
  let placed = false;

  const place = (node: Node, offset: number) => {
    range.setStart(node, offset);
    range.collapse(true);
    placed = true;
  };

  const walk = (node: Node): void => {
    if (placed) return;
    for (const child of node.childNodes) {
      if (placed) return;
      if (child.nodeType === Node.TEXT_NODE) {
        const len = child.textContent?.length ?? 0;
        if (remaining <= len) {
          place(child, remaining);
          return;
        }
        remaining -= len;
        continue;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      const el = child as HTMLElement;
      const raw = el.getAttribute('data-raw');
      if (raw !== null) {
        if (remaining <= raw.length) {
          place(el, 0);
          range.setStartAfter(el);
          range.collapse(true);
          return;
        }
        remaining -= raw.length;
        continue;
      }
      if (el.tagName === 'BR') {
        if (multiline) {
          if (remaining <= 1) {
            place(el, 0);
            range.setStartAfter(el);
            range.collapse(true);
            return;
          }
          remaining -= 1;
        }
        continue;
      }
      if ((el.tagName === 'DIV' || el.tagName === 'P') && multiline && remaining > 0) {
        remaining -= 1;
      }
      walk(el);
    }
  };

  walk(root);
  if (!placed) {
    range.selectNodeContents(root);
    range.collapse(false);
  }
  sel.removeAllRanges();
  sel.addRange(range);
}

const ALLOWED_INPUT_TYPES = new Set([
  'insertText',
  'insertReplacementText',
  'insertFromPaste',
  'insertCompositionText',
  'historyUndo',
  'historyRedo',
]);

export function PillInput({
  value,
  onChange,
  multiline = false,
  ariaLabel,
  nodeNames,
  lookup,
  stepManifests,
  bare,
  compact = false,
  onMentionChange,
  ref,
}: PillInputProps) {
  const editorRef = useRef<HTMLDivElement>(null);
  const readOnly = useReadOnly();
  const lastEmittedRef = useRef<string | null>(null);
  const composingRef = useRef(false);
  const mentionRef = useRef<MentionRange | null>(null);
  const mentionActiveRef = useRef(false);
  // Latest props, read by the once-attached native listeners.
  const onChangeRef = useRef(onChange);
  const onMentionChangeRef = useRef(onMentionChange);
  const multilineRef = useRef(multiline);
  const nodeNamesRef = useRef(nodeNames);
  const lookupRef = useRef(lookup);
  const manifestsRef = useRef(stepManifests);
  onChangeRef.current = onChange;
  onMentionChangeRef.current = onMentionChange;
  multilineRef.current = multiline;
  nodeNamesRef.current = nodeNames;
  lookupRef.current = lookup;
  manifestsRef.current = stepManifests;

  const reportMention = (next: MentionRange | null) => {
    mentionRef.current = next;
    const active = next !== null;
    if (active === mentionActiveRef.current) return;
    mentionActiveRef.current = active;
    onMentionChangeRef.current?.(active);
  };

  const syncMention = () => {
    const el = editorRef.current;
    if (!el || composingRef.current) return;
    const serialized = serialize(el, multilineRef.current);
    const caret =
      serializedOffsetAtCaret(el, multilineRef.current) ??
      (el.ownerDocument.activeElement === el ? serialized.length : null);
    if (caret == null) return;
    reportMention(mentionRange(serialized, caret));
  };

  const syncMentionRef = useRef(syncMention);
  syncMentionRef.current = syncMention;

  const clearMention = () => {
    mentionRef.current = null;
    if (!mentionActiveRef.current) return;
    mentionActiveRef.current = false;
  };

  const emitChange = () => {
    const el = editorRef.current;
    if (!el) return;
    const serialized = serialize(el, multilineRef.current);
    lastEmittedRef.current = serialized;
    onChangeRef.current(serialized);
  };

  // Controlled sync: rebuild only when `value` differs from what we last
  // emitted (external change — node switch, ƒx toggle, undo from parent).
  // Initial `lastEmittedRef` is null, so this also does the first render.
  useEffect(() => {
    const el = editorRef.current;
    if (!el) return;
    if (value !== lastEmittedRef.current) {
      buildDom(el, value, nodeNamesRef.current, lookupRef.current, manifestsRef.current);
      lastEmittedRef.current = value;
    }
  }, [value]);

  // Step rename, or contracts arriving: relabel pills in place (never rebuild,
  // never emit). A pill that gains its type the moment the contract lands must
  // not cost the caret, and must not look like an edit to the parent.
  useEffect(() => {
    const el = editorRef.current;
    if (el) relabelPills(el, nodeNames, lookup, stepManifests);
  }, [nodeNames, lookup, stepManifests]);

  /* Insert at the caret, or append when the caret is elsewhere — exactly the
     inserted text and no surrounding spaces (invariant). A run of segments
     rather than one pill, because the text handed in is arbitrary: today's
     callers pass a single reference, but a plain-text drop or a paste is the
     same gesture and must not silently lose its literal parts. */
  const insertRawAt = (raw: string) => {
    const el = editorRef.current;
    if (!el) return;
    const mention = mentionRef.current;
    const current = serialize(el, multilineRef.current);
    if (mention && mentionStillAt(current, mention)) {
      const next = replaceMention(current, mention, raw);
      buildDom(el, next, nodeNamesRef.current, lookupRef.current, manifestsRef.current);
      lastEmittedRef.current = next;
      clearMention();
      onChangeRef.current(next);
      el.focus();
      setCaretAtSerializedOffset(el, mention.from + raw.length, multilineRef.current);
      return;
    }
    // A box holding only whitespace — a space left behind when it was cleared
    // — is replaced, not added to: " {{ … }}" is text to the engine, while
    // "{{ … }}" keeps the value's type (gate, 2026-10-02).
    if (current !== '' && current.trim() === '') {
      buildDom(el, raw, nodeNamesRef.current, lookupRef.current, manifestsRef.current);
      lastEmittedRef.current = raw;
      onChangeRef.current(raw);
      el.focus();
      setCaretAtSerializedOffset(el, raw.length, multilineRef.current);
      return;
    }
    const doc = el.ownerDocument;
    const fragment = doc.createDocumentFragment();
    for (const seg of parseSegments(raw)) {
      fragment.append(
        seg.kind === 'text'
          ? doc.createTextNode(seg.text)
          : buildPill(doc, seg, nodeNamesRef.current, lookupRef.current, manifestsRef.current),
      );
    }
    // Held before insertion: a fragment is emptied by `insertNode`, so this is
    // the only moment its last node can be named to put the caret after it.
    const last = fragment.lastChild;
    const sel = doc.getSelection();
    if (sel && sel.rangeCount > 0 && el.contains(sel.anchorNode)) {
      const range = sel.getRangeAt(0);
      range.deleteContents();
      range.insertNode(fragment);
      if (last) {
        range.setStartAfter(last);
        range.collapse(true);
      }
      sel.removeAllRanges();
      sel.addRange(range);
    } else {
      el.append(fragment);
    }
    emitChange();
  };

  useImperativeHandle(
    ref,
    (): PillInputHandle => ({
      insertRef: (source, expression) => insertRawAt(segmentFor(source, expression).raw),
      insertRaw: insertRawAt,
      clearMention,
      focus: () => editorRef.current?.focus(),
    }),
  );

  // All contentEditable input handling is native (React's synthetic events are
  // unreliable for contentEditable). Attached once; handlers read latest props
  // from refs.
  useEffect(() => {
    const el = editorRef.current;
    if (!el) return;

    /* The chip's `×`. Delegated from the root rather than bound per pill,
       because pills are rebuilt on every external change and a per-element
       listener would have to be re-attached each time — and one that was
       missed would be a dead button. `mousedown`, and `preventDefault` before
       anything else: a `contentEditable` moves the caret on mousedown, and the
       button is inside a `contenteditable=false` island, so letting the default
       run would blur out of the field on the way to removing a pill in it. */
    const onRemoveMouseDown = (event: MouseEvent) => {
      const target = event.target as Element | null;
      const button = target?.closest?.('[data-pill-remove]');
      if (!button) return;
      event.preventDefault();
      event.stopPropagation();
      button.closest('span[data-kind]')?.remove();
      el.focus();
      emitChange();
    };
    el.addEventListener('mousedown', onRemoveMouseDown);

    const onBeforeInput = (event: Event) => {
      const e = event as InputEvent;
      const t = e.inputType;
      const allowed =
        ALLOWED_INPUT_TYPES.has(t) ||
        t.startsWith('delete') ||
        ((t === 'insertParagraph' || t === 'insertLineBreak') && multilineRef.current);
      if (!allowed) e.preventDefault();
    };

    const onInput = () => {
      if (composingRef.current) return;
      emitChange();
      syncMentionRef.current();
    };

    const onCompositionStart = () => {
      composingRef.current = true;
    };
    const onCompositionEnd = () => {
      composingRef.current = false;
      emitChange();
      syncMentionRef.current();
    };

    const onPaste = (event: Event) => {
      const e = event as ClipboardEvent;
      e.preventDefault();
      const text = e.clipboardData?.getData('text/plain') ?? '';
      if (!text) return;
      const doc = el.ownerDocument;
      // execCommand is still the only reliable caret-preserving insert path.
      const inserted = doc.execCommand?.('insertText', false, text) ?? false;
      if (!inserted) {
        const sel = doc.getSelection();
        if (sel && sel.rangeCount > 0 && el.contains(sel.anchorNode)) {
          const range = sel.getRangeAt(0);
          range.deleteContents();
          range.insertNode(doc.createTextNode(text));
          range.collapse(false);
          sel.removeAllRanges();
          sel.addRange(range);
        } else {
          el.append(doc.createTextNode(text));
        }
        emitChange();
      }
    };

    // Atomic-delete fallback: contentEditable=false children are usually atomic,
    // but browsers differ — explicitly remove a pill when Backspace lands right
    // after it (or Delete right before it).
    const removeAdjacentPill = (forward: boolean): boolean => {
      const sel = el.ownerDocument.getSelection();
      if (!sel || sel.rangeCount === 0 || !sel.isCollapsed) return false;
      const range = sel.getRangeAt(0);
      let target: Node | null = null;
      const { startContainer: node, startOffset: offset } = range;
      if (node === el) {
        target = forward ? el.childNodes[offset] ?? null : el.childNodes[offset - 1] ?? null;
      } else if (node.nodeType === Node.TEXT_NODE) {
        const atEdge = forward ? offset === (node.textContent?.length ?? 0) : offset === 0;
        if (atEdge) target = forward ? node.nextSibling : node.previousSibling;
      }
      if (target && (target as HTMLElement).getAttribute?.('data-raw') !== null) {
        (target as HTMLElement).remove();
        return true;
      }
      return false;
    };

    const onKeyDown = (event: Event) => {
      const e = event as KeyboardEvent;
      if (e.key === 'Enter' && !multilineRef.current) {
        e.preventDefault();
        return;
      }
      if ((e.key === 'Backspace' && removeAdjacentPill(false)) || (e.key === 'Delete' && removeAdjacentPill(true))) {
        e.preventDefault();
        emitChange();
        syncMentionRef.current();
      }
    };

    const onKeyUp = () => syncMentionRef.current();
    const onClick = () => syncMentionRef.current();

    // Pasted `{{ }}` text stays raw until blur, then becomes pills. Rebuild only
    // if the DOM's pill count disagrees with what the string parses to.
    const onBlur = () => {
      const s = serialize(el, multilineRef.current);
      const parsedPills = parseSegments(s).filter((seg) => seg.kind !== 'text').length;
      const domPills = el.querySelectorAll('[data-raw]').length;
      if (parsedPills !== domPills) {
        buildDom(el, s, nodeNamesRef.current, lookupRef.current, manifestsRef.current);
        lastEmittedRef.current = s;
      }
    };

    // Short edit while pill view is on: unwrap this one pill to its stored
    // `{{ … }}` so it can be typed. `onBlur` above re-pills whatever still
    // parses. Serialize is unchanged until they type, so this is not an edit.
    const onDblClick = (event: Event) => {
      const target = event.target as Node | null;
      const from = target instanceof Element ? target : target?.parentElement;
      const pill = from?.closest?.('[data-raw]');
      if (!pill || !el.contains(pill) || pill === el) return;
      event.preventDefault();
      const raw = pill.getAttribute('data-raw') ?? '';
      const text = el.ownerDocument.createTextNode(raw);
      pill.replaceWith(text);
      const sel = el.ownerDocument.getSelection();
      if (!sel) return;
      const range = el.ownerDocument.createRange();
      range.setStart(text, raw.length);
      range.collapse(true);
      sel.removeAllRanges();
      sel.addRange(range);
    };

    el.addEventListener('beforeinput', onBeforeInput);
    el.addEventListener('input', onInput);
    el.addEventListener('compositionstart', onCompositionStart);
    el.addEventListener('compositionend', onCompositionEnd);
    el.addEventListener('paste', onPaste);
    el.addEventListener('keydown', onKeyDown);
    el.addEventListener('keyup', onKeyUp);
    el.addEventListener('click', onClick);
    el.addEventListener('blur', onBlur);
    el.addEventListener('dblclick', onDblClick);
    return () => {
      el.removeEventListener('beforeinput', onBeforeInput);
      el.removeEventListener('input', onInput);
      el.removeEventListener('compositionstart', onCompositionStart);
      el.removeEventListener('compositionend', onCompositionEnd);
      el.removeEventListener('paste', onPaste);
      el.removeEventListener('keydown', onKeyDown);
      el.removeEventListener('keyup', onKeyUp);
      el.removeEventListener('click', onClick);
      el.removeEventListener('blur', onBlur);
      el.removeEventListener('dblclick', onDblClick);
      el.removeEventListener('mousedown', onRemoveMouseDown);
    };
  }, []);

  return (
    <div
      ref={editorRef}
      contentEditable={!readOnly}
      aria-readonly={readOnly || undefined}
      suppressContentEditableWarning
      role="textbox"
      aria-multiline={multiline}
      aria-label={ariaLabel}
      spellCheck={false}
      className={cn(
        bare
          ? cn(
              'w-full bg-transparent text-sm text-ink placeholder:text-ink-3 focus-visible:outline-none',
              compact ? 'px-2 py-1.5' : 'px-3 py-2.5',
            )
          : CONTROL_CLASS,
        'whitespace-pre-wrap break-words caret-brand',
        multiline && !compact && 'min-h-[72px] leading-relaxed',
        compact && 'min-h-[34px]',
      )}
    />
  );
}
