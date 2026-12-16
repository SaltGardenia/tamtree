/**
 * CodeEditor — the rich code editor for the Code node (`code` params).
 *
 * A controlled wrapper over CodeMirror 6: line numbers, active-line highlight,
 * bracket matching, 2-space indent, and `Cmd/Ctrl-F` search. It owns the
 * `EditorView` imperatively (React never re-renders the doc) and reconciles the
 * `value` / `language` / `readOnly` props into the view through compartments.
 *
 * Undo-batching (contract): every doc edit fires `onChange` live, exactly
 * like the old textarea did; the single history entry is recorded by the
 * ParamPanel FieldRow's `onBlur` boundary (focusout bubbles out of the editor).
 *
 * Theme: no bundled CodeMirror theme CSS — the view theme and the syntax
 * highlight map reference tamtree design tokens (`--surface`, `--ink*`,
 * `--code-*`), so light/dark follow the panel chrome with no JS theme switch.
 */

import { autocompletion, closeBrackets } from '@codemirror/autocomplete';
import { history, historyKeymap, indentWithTab, standardKeymap } from '@codemirror/commands';
import { javascript } from '@codemirror/lang-javascript';
import { python } from '@codemirror/lang-python';
import {
  HighlightStyle,
  bracketMatching,
  indentUnit,
  syntaxHighlighting,
} from '@codemirror/language';
import { search, searchKeymap } from '@codemirror/search';
import { Compartment, EditorState } from '@codemirror/state';
import {
  EditorView,
  drawSelection,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  placeholder as placeholderExt,
} from '@codemirror/view';
import { tags as t } from '@lezer/highlight';
import { useEffect, useRef, useState, type MutableRefObject } from 'react';

import { cn } from '../../lib/ui/utils';
import { errorLineExtension, setErrorLine } from '../error-line';
import { FIELD_DRAG_MIME } from '../insertpicker/catalog';
import { useReadOnly } from '../steppanel/read-only';
import {
  chipsExtension,
  type ChipContext,
  type ReferenceChip,
} from '../steppanel/reference-chips';
import {
  codeCompletion,
  itemFieldCompletion,
  type CodeCompletionSources,
} from '../steppanel/variable-completion';

export type CodeLanguage = 'python' | 'javascript';

/** Where the caret is, 1-based — what a status bar means by `Ln 4, Col 12`. */
export interface CodeCaret {
  line: number;
  col: number;
}

interface CodeEditorProps {
  language: CodeLanguage;
  value: string;
  onChange: (value: string) => void;
  readOnly?: boolean;
  placeholder?: string;
  /** `Cmd/Ctrl-Enter` handler (Run code); returns true when it handled it. */
  onRun?: () => void;
  /** Soft wrap. **Off by default** — a wrapped line renumbers nothing but
   *  reflows everything, and a stack trace's "line 14" has to still be the
   *  fourteenth line you can count. The toggle is one click away in the status
   *  bar for the long-string case that wants it. */
  wrap?: boolean;
  /** The caret, for the status bar. Fires on every selection change, so the
   *  caller holds it in state near the readout and nowhere else. */
  onCaret?: (caret: CodeCaret) => void;
  /** Classes for the host element. The editor fills it, so this is how a caller
   *  sizes the surface — a fixed height in the panel, the column in the
   *  workspace. */
  className?: string;
  /** What `@` completes: the incoming items' fields, this step's inputs, and
   *  the flow's variables. Live-swapped through a compartment like `language`,
   *  because declaring a variable in Flow settings — or running the step once —
   *  should make its names completable without remounting the editor.
   *
   *  One prop rather than three: the three groups are one answer to one
   *  question ("what can this code see"), computed once by `useCodeData` and
   *  handed to the popup and the picker together so they cannot disagree. */
  completion?: CodeCompletionSources;
  /** Design spec rule 5: whether a matched accessor is drawn as a chip.
   *  **Default true** — chips are on everywhere, including read-only
   *  surfaces; this is the per-surface-per-session toggle the status bar
   *  offers, the same shape as `wrap`. Matches are still found and reported
   *  to `onReferences` when this is `false` — only the decoration is gated. */
  chips?: boolean;
  /** What a chipped accessor is attributed to — the direct step for
   *  `items`/`item` reads, the resolved origin step for `inputs` reads. See
   *  `reference-chips.ts`'s `chipContextFromCatalog`. */
  chipContext?: ChipContext;
  /** Every accessor `reference-chips.ts` found in the current doc, outside
   *  strings and comments — `UsesLine`'s data source. Fires on mount and on
   *  every doc change, independent of `chips`. */
  onReferences?: (chips: readonly ReferenceChip[]) => void;
  /** Design spec: fired when a field dragged from `InsertPicker` (fine
   *  pointers only) is dropped on the editor. `key` is `FIELD_DRAG_MIME`'s
   *  payload (`stepId::fieldId`, `catalog.ts`'s `fieldDragKey`) — this
   *  component knows nothing about `Catalog`, so resolving it and spelling
   *  the actual text is the caller's job (`CodePane`/`CodeWorkspace`,
   *  `insert-strategy.ts`'s `commitField` — the same function `InsertPicker`
   *  itself commits through, so a drop and a tap can never spell differently).
   *  `pos` is already `view.posAtCoords(drop point)` — dropping where you are
   *  pointing, not at the caret, per the design spec. Non-field drags (a text
   *  selection, a file) are left alone for CodeMirror's own default handling
   *  and never reach here. */
  onFieldDrop?: (args: { key: string; pos: number }) => void;
  /** Whether the editor draws its own border and rounded corners. **Default
   *  true.** `CodePane` passes `false` — its own `StepCard` already frames
   *  the Code card as one continuous box, and the editor drawing a second,
   *  nested border inside it is the "boxes inside boxes" mismatch the design
   *  doesn't have. `CodeWorkspace` (no outer card) keeps the default. */
  bordered?: boolean;
  /** Filled with the imperative handle on mount and nulled on unmount, so
   *  the Code card's picker can write at the caret.
   *
   *  A ref the caller owns rather than `forwardRef`: the editor already manages
   *  its `EditorView` imperatively and has no DOM node worth forwarding, and a
   *  named prop keeps the one escape hatch visible at every call site instead
   *  of hidden in a wrapper's second argument. */
  handleRef?: MutableRefObject<CodeEditorHandle | null>;
  /** The line this code broke on, painted until the first edit (`error-line.ts`).
   * An object rather than a bare number so a fresh report re-marks even
   *  when it names the same line as the one an edit just cleared — the caller
   *  builds one per result, and identity is what this effect watches. `null`
   *  or absent clears it. */
  errorMarker?: { line: number } | null;
}

/** The imperative affordances the editor exposes. */
export interface CodeEditorHandle {
  /** Splice text in at the cursor, replacing any selection, and leave the
   *  caret after it with focus in the editor — a picker click has to end with
   *  you able to keep typing, or the affordance costs more than it saves. */
  insertAtCursor: (text: string) => void;
  /** Design spec: splice text in at a specific document position rather
   *  than the caret — a field dropped where the pointer landed, not wherever
   *  the caret happened to be sitting. */
  insertAt: (pos: number, text: string) => void;
  /** Puts focus back in the editor without moving the caret — what a picker's
   *  `Esc` needs (design spec: "focus returns to the editor caret on
   *  close"), where there is no insert to carry the focus call along. */
  focus: () => void;
  /** Scroll `line` (1-based) into the middle of the view, put the caret at its
   *  start and focus the editor — where the result pane's "line N" lands you.
   *  A line past the end of the doc does nothing. */
  revealLine: (line: number) => void;
}

/** The editor's two completion sources, in the order CodeMirror consults them.
 *
 *  Two rather than one because they answer different questions at different
 *  moments: `@` asks *what can I read*, and `items[0]['` asks *what is in it* —
 *  by which point the binding is already chosen. Each declines (returns `null`)
 *  wherever the other applies, so they never both open. */
function completionSources(sources: CodeCompletionSources | undefined) {
  return [codeCompletion(sources ?? {}), itemFieldCompletion(sources?.itemFields)];
}

const languageExtension = (language: CodeLanguage) =>
  language === 'javascript' ? javascript() : python();

/** Token-mapped syntax colors — `var(--code-*)` keeps highlighting theme-aware
 *  without a second CodeMirror theme for dark mode. */
const highlightStyle = HighlightStyle.define([
  { tag: [t.keyword, t.operatorKeyword, t.modifier], color: 'var(--code-kw)' },
  { tag: [t.controlKeyword, t.moduleKeyword], color: 'var(--code-kw)' },
  { tag: [t.string, t.special(t.string), t.regexp], color: 'var(--code-str)' },
  { tag: [t.number, t.bool, t.null], color: 'var(--code-num)' },
  { tag: [t.lineComment, t.blockComment, t.comment], color: 'var(--code-com)', fontStyle: 'italic' },
  { tag: [t.function(t.variableName), t.function(t.propertyName)], color: 'var(--code-fn)' },
  { tag: [t.definitionKeyword], color: 'var(--code-kw)' },
  { tag: [t.className, t.typeName, t.namespace], color: 'var(--code-type)' },
  { tag: [t.propertyName, t.attributeName], color: 'var(--ink)' },
  { tag: [t.variableName, t.name], color: 'var(--ink)' },
  { tag: [t.operator, t.punctuation, t.separator, t.bracket], color: 'var(--ink-2)' },
  { tag: [t.invalid], color: 'var(--danger-ink)' },
]);

/** Editor chrome bound to tamtree tokens (surface / ink / brand / hairline).
 *
 *  `bordered` is a function argument, not a compartment: no caller flips it
 *  at runtime today, so it is read once at mount rather than threaded
 *  through a reconfigure like `wrap`/`language` are. **Off** for `CodePane`
 *  — its own `StepCard` already draws the frame the mock's Code card is one
 *  continuous box, and the editor drawing a *second*, nested border/radius
 *  inside that frame is exactly the "boxes inside boxes" the design does not
 *  have. **On** (the default) for `CodeWorkspace` and any bare caller, which
 *  have no outer card of their own to lean on. */
function buildTheme(bordered: boolean) {
  return EditorView.theme({
  '&': {
    fontSize: '12.5px',
    backgroundColor: 'var(--surface)',
    color: 'var(--ink)',
    borderRadius: bordered ? '8px' : '0px',
    border: bordered ? '1px solid var(--line-2)' : 'none',
    // The editor fills whatever the host is sized to, and the scroller
    // scrolls inside it. It used to cap itself at 340px of scroller no matter
    // what surrounded it, which is why the editor could not be dragged taller
    // and could not fill the workspace.
    height: '100%',
  },
  '&.cm-focused': {
    outline: '2px solid var(--brand)',
    outlineOffset: '1px',
  },
  '.cm-scroller': {
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
    lineHeight: '1.6',
    overflow: 'auto',
  },
  '.cm-content': { padding: '8px 0', caretColor: 'var(--ink)' },
  '.cm-gutters': {
    backgroundColor: 'var(--surface)',
    color: 'var(--ink-3)',
    border: 'none',
    borderRight: '1px solid var(--line)',
  },
  '.cm-activeLineGutter': { backgroundColor: 'var(--surface-2)', color: 'var(--ink-2)' },
  '.cm-activeLine': { backgroundColor: 'color-mix(in srgb, var(--surface-2) 55%, transparent)' },
  '.cm-cursor, .cm-dropCursor': { borderLeftColor: 'var(--ink)' },
  '&.cm-focused .cm-matchingBracket': {
    backgroundColor: 'var(--brand-soft)',
    outline: '1px solid var(--brand-soft-2)',
  },
  '.cm-selectionBackground, &.cm-focused .cm-selectionBackground, .cm-content ::selection': {
    backgroundColor: 'var(--brand-soft-2)',
  },
  '.cm-searchMatch': { backgroundColor: 'var(--brand-soft-2)' },
  '.cm-searchMatch.cm-searchMatch-selected': { backgroundColor: 'var(--brand-soft)' },
  '.cm-panels': { backgroundColor: 'var(--surface-2)', color: 'var(--ink)' },
  '.cm-panel input': {
    backgroundColor: 'var(--surface)',
    color: 'var(--ink)',
    border: '1px solid var(--line-2)',
  },
  '.cm-placeholder': { color: 'var(--ink-3)' },
  // The completion popup and its side info panel: CodeMirror renders these as
  // floating tooltips, unstyled by anything above, so without this they fall
  // back to the library's own light-only default (a white box even in dark
  // mode — found live).
  '.cm-tooltip': {
    backgroundColor: 'var(--surface)',
    color: 'var(--ink)',
    border: '1px solid var(--line-2)',
    borderRadius: '8px',
    boxShadow: 'var(--shadow-pop)',
  },
  '.cm-tooltip-autocomplete ul': {
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
    maxHeight: '18em',
  },
  '.cm-tooltip-autocomplete ul li': { color: 'var(--ink)' },
  '.cm-tooltip-autocomplete ul li[aria-selected]': {
    backgroundColor: 'var(--brand-soft)',
    color: 'var(--brand-ink)',
  },
  '.cm-tooltip-autocomplete ul li:hover': { backgroundColor: 'var(--surface-2)' },
  '.cm-completionLabel': { color: 'var(--ink)' },
  '.cm-completionDetail': { color: 'var(--ink-3)', fontStyle: 'normal' },
  '.cm-completionMatchedText': { color: 'var(--brand)', textDecoration: 'none' },
  '.cm-completionInfo': {
    backgroundColor: 'var(--surface)',
    color: 'var(--ink-2)',
    border: '1px solid var(--line-2)',
    borderRadius: '8px',
    padding: '6px 8px',
  },
  '.cm-completionSection': {
    color: 'var(--ink-3)',
    borderBottom: '1px solid var(--line)',
  },
  });
}

export function CodeEditor({
  language,
  value,
  onChange,
  readOnly: readOnlyProp = false,
  placeholder,
  onRun,
  wrap = false,
  onCaret,
  className,
  completion,
  chips = true,
  chipContext,
  onReferences,
  onFieldDrop,
  bordered = true,
  handleRef,
  errorMarker,
}: CodeEditorProps) {
  // A read-only step panel reaches here by context, portals included.
  const panelReadOnly = useReadOnly();
  const readOnly = readOnlyProp || panelReadOnly;
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const languageCompartment = useRef(new Compartment());
  const readOnlyCompartment = useRef(new Compartment());
  const wrapCompartment = useRef(new Compartment());
  const completionCompartment = useRef(new Compartment());
  const chipsCompartment = useRef(new Compartment());
  // Design spec: the drop overlay's on/off state — not whether a drag is
  // in progress anywhere, only whether one carrying `FIELD_DRAG_MIME` is
  // currently over *this* editor.
  const [dragging, setDragging] = useState(false);
  // Latest callbacks without recreating the editor when they change identity.
  const onChangeRef = useRef(onChange);
  const onRunRef = useRef(onRun);
  const onCaretRef = useRef(onCaret);
  const onReferencesRef = useRef(onReferences);
  const onFieldDropRef = useRef(onFieldDrop);
  onChangeRef.current = onChange;
  onRunRef.current = onRun;
  onCaretRef.current = onCaret;
  onReferencesRef.current = onReferences;
  onFieldDropRef.current = onFieldDrop;

  // Create the view once; the mount effect runs a single time.
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const runKeymap = keymap.of([
      {
        key: 'Mod-Enter',
        run: () => {
          onRunRef.current?.();
          return true;
        },
      },
    ]);
    const state = EditorState.create({
      doc: value,
      extensions: [
        lineNumbers(),
        // Wrapping is now the caller's call, and its default flipped. The
        // panel is narrow, which is the argument this line used to make for
        // wrapping always — but a reflowed line breaks the one thing a
        // traceback gives you ("line 14"), and the panel is no longer the only
        // place this editor is mounted.
        wrapCompartment.current.of(wrap ? EditorView.lineWrapping : []),
        highlightActiveLine(),
        highlightActiveLineGutter(),
        history(),
        drawSelection(),
        bracketMatching(),
        closeBrackets(),
        completionCompartment.current.of(
          autocompletion({ override: completionSources(completion) }),
        ),
        chipsCompartment.current.of(
          chipsExtension(chips, chipContext ?? {}, (found) => onReferencesRef.current?.(found)),
        ),
        search({ top: true }),
        errorLineExtension(),
        indentUnit.of('  '),
        EditorState.tabSize.of(2),
        languageCompartment.current.of(languageExtension(language)),
        readOnlyCompartment.current.of([
          EditorState.readOnly.of(readOnly),
          EditorView.editable.of(!readOnly),
        ]),
        syntaxHighlighting(highlightStyle),
        buildTheme(bordered),
        placeholder ? placeholderExt(placeholder) : [],
        runKeymap,
        keymap.of([...standardKeymap, ...historyKeymap, ...searchKeymap, indentWithTab]),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) onChangeRef.current(update.state.doc.toString());
          // Selection moves without the doc changing (arrow keys, a click), and
          // the doc changes without the selection being reported as moved — so
          // the caret is read on either.
          if (update.docChanged || update.selectionSet) {
            const head = update.state.selection.main.head;
            const line = update.state.doc.lineAt(head);
            onCaretRef.current?.({ line: line.number, col: head - line.from + 1 });
          }
        }),
      ],
    });
    const view = new EditorView({ state, parent: host });
    viewRef.current = view;
    return () => {
      view.destroy();
      viewRef.current = null;
    };
    // Mount-only: prop changes are reconciled by the effects below. (The mount
    // effect reads the initial props by design; later prop changes flow through
    // the dedicated value/language/readOnly effects.)
  }, []);

  // External value → editor: replace the doc only when it actually diverged
  // (guards the onChange → setState → value round-trip from looping).
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (current !== value) {
      view.dispatch({ changes: { from: 0, to: current.length, insert: value } });
    }
  }, [value]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: languageCompartment.current.reconfigure(languageExtension(language)),
    });
  }, [language]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: readOnlyCompartment.current.reconfigure([
        EditorState.readOnly.of(readOnly),
        EditorView.editable.of(!readOnly),
      ]),
    });
  }, [readOnly]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: wrapCompartment.current.reconfigure(wrap ? EditorView.lineWrapping : []),
    });
  }, [wrap]);

  // Rebuilt on every `completion` identity change rather than read through a
  // ref, because `override` is captured when the extension is constructed —
  // a stale closure here would complete yesterday's data forever. `useCodeData`
  // memoizes the object, so this is one reconfigure per real change.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: completionCompartment.current.reconfigure(
        autocompletion({ override: completionSources(completion) }),
      ),
    });
  }, [completion]);

  // Same reasoning as `completion`'s effect just above: `chipContext` is
  // rebuilt (by the caller) only when the catalogue or the Input rows
  // actually change, so this is one reconfigure per real change, not one per
  // keystroke.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: chipsCompartment.current.reconfigure(
        chipsExtension(chips, chipContext ?? {}, (found) => onReferencesRef.current?.(found)),
      ),
    });
  }, [chips, chipContext]);

  // After the value effect above, so a doc replaced in the same render clears
  // the old marker first and this one lands on the new text.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({ effects: setErrorLine.of(errorMarker?.line ?? null) });
  }, [errorMarker]);

  useEffect(() => {
    if (!handleRef) return;
    handleRef.current = {
      insertAtCursor: (text: string) => {
        const view = viewRef.current;
        if (!view) return;
        const { from, to } = view.state.selection.main;
        view.dispatch({
          changes: { from, to, insert: text },
          selection: { anchor: from + text.length },
          // The insert is one undo entry of its own rather than merging into
          // the surrounding typing: a click is a discrete act, and undoing it
          // should not also swallow the line you typed before it.
          userEvent: 'input.paste',
        });
        view.focus();
      },
      insertAt: (pos: number, text: string) => {
        const view = viewRef.current;
        if (!view) return;
        view.dispatch({
          changes: { from: pos, to: pos, insert: text },
          selection: { anchor: pos + text.length },
          userEvent: 'input.drop',
        });
        view.focus();
      },
      focus: () => {
        viewRef.current?.focus();
      },
      revealLine: (line: number) => {
        const view = viewRef.current;
        if (!view || line < 1 || line > view.state.doc.lines) return;
        const pos = view.state.doc.line(line).from;
        view.dispatch({
          selection: { anchor: pos },
          effects: EditorView.scrollIntoView(pos, { y: 'center' }),
        });
        view.focus();
      },
    };
    const ref = handleRef;
    return () => {
      ref.current = null;
    };
  }, [handleRef]);

  // Design spec: only a drag carrying `FIELD_DRAG_MIME` is ours — anything
  // else (a text selection dragged within the editor, a file) is left with
  // `preventDefault` never called, so CodeMirror's own default drop handling
  // still runs exactly as it did before this file knew about field drags.
  const isFieldDrag = (event: React.DragEvent) => event.dataTransfer.types.includes(FIELD_DRAG_MIME);

  const onDragOver = (event: React.DragEvent) => {
    if (!isFieldDrag(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  };
  const onDragEnter = (event: React.DragEvent) => {
    if (!isFieldDrag(event)) return;
    event.preventDefault();
    setDragging(true);
  };
  const onDragLeave = (event: React.DragEvent) => {
    // `relatedTarget` is where the pointer went — still somewhere inside this
    // wrapper (a child element mid-drag) is not a leave, or the overlay would
    // flicker on every pixel crossed between the host and its own children.
    const related = event.relatedTarget;
    if (related instanceof Node && event.currentTarget.contains(related)) return;
    setDragging(false);
  };
  const onDrop = (event: React.DragEvent) => {
    if (!isFieldDrag(event)) return;
    // Capture phase, and stopped: CodeMirror's own drop handler would
    // otherwise paste the drag's `text/plain` fallback — a `{{ }}` expression,
    // which is not code — before this ran, whether or not the key resolves.
    event.preventDefault();
    event.stopPropagation();
    setDragging(false);
    const view = viewRef.current;
    if (!view) return;
    const key = event.dataTransfer.getData(FIELD_DRAG_MIME);
    // Design spec: dropping where you are pointing, not at the caret.
    // `posAtCoords` both *returns* `null` (a coordinate it cannot resolve,
    // e.g. below the last line) and, in an environment with no real layout
    // (jsdom, `CodeEditor.test.tsx`'s own drop tests — never a real browser),
    // *throws* trying to measure one — both fall back to the document's end
    // rather than silently dropping the field.
    let pos: number;
    try {
      pos = view.posAtCoords({ x: event.clientX, y: event.clientY }) ?? view.state.doc.length;
    } catch {
      pos = view.state.doc.length;
    }
    onFieldDropRef.current?.({ key, pos });
  };

  return (
    <div
      data-testid="code-editor"
      className={cn('relative', className)}
      onDragEnter={onDragEnter}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDropCapture={onDrop}
    >
      <div ref={hostRef} className="absolute inset-0" />
      {dragging && (
        <div
          aria-hidden
          data-testid="code-editor-drop-overlay"
          className="pointer-events-none absolute inset-0 rounded-btn border-2 border-dashed border-brand-ring bg-brand-soft"
        />
      )}
    </div>
  );
}
