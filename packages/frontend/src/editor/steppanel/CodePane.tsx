/**
 * The Code step's editor, in the panel: a surface you can size, and a
 * status bar that says where you are in it.
 *
 * What was here before was `CodeEditor` dropped into a field row with a 340px
 * scroll cap baked into its theme. Three things followed from that, and all
 * three are what this frame exists to fix:
 *
 * - **No way to make it bigger.** The cap was in the editor's own theme, so the
 *   answer to "I need to see more than twenty lines" was to scroll, forever.
 *   The grip drags 120–620px and the height is remembered (per user, not per
 *   step — see `editor-prefs.ts`).
 * - **No idea where you were.** A traceback says `line 14`; a wrapped editor
 *   with no gutter readout leaves you counting. Wrap is now **off** by default
 *   and the status bar prints `Ln, Col`.
 * - **Nowhere bigger to go.** For anything past a screenful the answer is the
 *   workspace (⌘E), and a mode nobody can find is a mode nobody has. The
 *   button for it is in the status bar, next to the size controls, which is
 *   where someone who has just run out of room is already looking.
 *
 * The editor's own undo stack stays separate from the flow document's — that is
 * `keyboard.ts`'s `isEditableTarget` rule, and it is why ⌘Z inside the code
 * never reverts a canvas change.
 */

import { Code2, Maximize2, Play, WrapText } from 'lucide-react';
import {
  forwardRef,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from 'react';

import {
  Button,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui';
import { CodeEditor, type CodeCaret, type CodeEditorHandle, type CodeLanguage } from '../code/CodeEditor';
import { resolveFieldDragKeyLoose, type Catalog } from '../insertpicker/catalog';
import { useInsertTargetClaim } from './insert-target';
import { codeInsertStrategy, commitField } from '../insertpicker/insert-strategy';
import { InsertPicker, type InsertPickerProps } from '../insertpicker/InsertPicker';
import { AccessorChip } from './AccessorChip';
import { inputAccessor } from './code-accessors';
import type { CodeDataSources } from './code-data';
import { clearCodeHeight, readCodeHeight, useLayoutReset, writeCodeHeight } from '../editor-prefs';
import { cn } from '../../lib/ui/utils';
import { CODE_DEFAULT_PX, clampCodeHeight, codeHeightFromDrag } from './code-layout';
import { chipContextFromCatalog, computeUses, type ReferenceChip } from './reference-chips';
import { UsesLine } from './UsesLine';

/** Named values this code reads as `inputs["name"]`, as chips under the editor.
 *  Click-to-insert handles only — the binding itself is edited in the Inputs
 *  rows below, so this row does not restate the expression. */
export function CodeArgs({
  data,
  onInsert,
}: {
  data: CodeDataSources;
  onInsert?: (text: string) => void;
}) {
  const names = data.args?.map((row) => row.name) ?? data.inputs;
  if (names.length === 0) return null;
  return (
    <div
      className="flex flex-wrap items-center gap-1.5 px-0.5 pt-2 text-xs text-ink-3"
      aria-label="Inputs this code can read"
    >
      {names.map((name) => (
        <AccessorChip key={name} code={inputAccessor(name)} onInsert={onInsert} />
      ))}
    </div>
  );
}

/** The remembered editor height, and the drag that sets it. Mirrors
 *  `useRunDrawer`'s resize down to the pointer capture — one grip, one drag,
 *  one write on release rather than one per pixel — because it is the same
 *  gesture and a second dialect of it would be a second thing to get right. */
function useCodeHeight() {
  const [height, setHeight] = useState(() => clampCodeHeight(readCodeHeight() ?? CODE_DEFAULT_PX));
  const [resizing, setResizing] = useState(false);
  const drag = useRef<{ startY: number; startHeight: number } | null>(null);
  const latest = useRef(height);
  latest.current = height;

  const startResize = useCallback((event: React.PointerEvent) => {
    drag.current = { startY: event.clientY, startHeight: latest.current };
    setResizing(true);
    const target = event.currentTarget as HTMLElement;
    target.setPointerCapture(event.pointerId);

    const onMove = (move: PointerEvent) => {
      const origin = drag.current;
      if (!origin) return;
      setHeight(codeHeightFromDrag(origin.startHeight, origin.startY, move.clientY));
    };
    const onUp = () => {
      drag.current = null;
      setResizing(false);
      target.removeEventListener('pointermove', onMove);
      target.removeEventListener('pointerup', onUp);
      writeCodeHeight(latest.current);
    };
    target.addEventListener('pointermove', onMove);
    target.addEventListener('pointerup', onUp);
  }, []);

  // Double-click the grip, and **Reset layout** — back to "never dragged"
  // rather than to the default written down a second time.
  const reset = useCallback(() => {
    clearCodeHeight();
    setHeight(CODE_DEFAULT_PX);
  }, []);
  useLayoutReset(reset);

  return { height, resizing, startResize, reset };
}

export interface CodePaneProps {
  language: CodeLanguage;
  value: string;
  onChange: (value: string) => void;
  /** `Cmd/Ctrl-Enter` inside the editor. The visible `▶ Run code` trigger
   *  lives on the Code card's title bar (`CodeRunButton` in `ParamPanel`),
   *  not in this pane's field row. */
  onRun?: () => void;
  readOnly?: boolean;
  placeholder?: string;
  /** The last run of *this code*, in a few words. Rendered at the right of the
   *  status bar, which is the one line always visible under the editor. */
  lastRun?: string;
  /** Open the code workspace (⌘E). Omitted where there is no workspace to open
   *  — a non-canvas caller — and then the button is not rendered rather than
   *  rendered dead. */
  onOpenWorkspace?: () => void;
  /** What this step's code can see: the incoming items' fields, for the
   *  argument chips under the editor and the `@`/`items[0][` completion
   *  sources. Omitted by a caller with no draft to read it from — a
   *  non-canvas caller, a test. */
  data?: CodeDataSources;
  /** Design spec: the picker's own data — every upstream step, direct and
   *  indirect. Separate from `data` because `InsertPicker` is the
   *  reusable core and does not know `CodeDataSources` exists; `data` still
   *  drives `CodeArgs` and the editor's completion sources. Omitted the same
   *  way `data` is — then `{ } Insert data` is absent rather than empty. */
  catalog?: Catalog;
  /** Scopes the picker's recents/favourites (`field-prefs.ts`). */
  flowId?: string;
  /** Option 2: an indirect pick asks the caller to create the visible
   *  Input Data row that makes the read real. */
  onIndirectInsert?: InsertPickerProps['onIndirectInsert'];
  /** Fired when the picker opens — the panel's contract fetch is lazy. */
  onWantData?: () => void;
  /** Design spec: where the picker's `dock` frame portals to — the editor
   *  grid's own mount point (`FlowCanvas`'s `overlayHost`). The Code step is
   *  one of the two callers the dock frame is opt-in for; omitted (a
   *  non-canvas caller, a test) the picker degrades to `popover`. */
  overlayHost?: HTMLElement | null;
  /** Told when the picker's `dock` frame opens or closes, so the canvas can
   *  reserve the width it costs (`insertPickerDockInsetPx`,
   *  `inspector-layout.ts`) when framing a selected step. */
  onInsertDockOpenChange?: (open: boolean) => void;
  /** The field's own label/required mark and its "Generate with AI" action —
   *  design spec the Code field row (`CODE` label, the language select
   *  beside it, `{ } Insert data`, `✦ Generate`). Rendered here, not by the
   *  caller, because the picker's insert has to reach this pane's own editor
   *  ref, and because the language control drawn by the caller as an ordinary
   *  field (its own label, full width, below the editor) is a second row
   *  wearing the first row's clothes, not the same control moved. `▶ Run
   *  code` is not in this row — it sits on the card title bar. */
  label?: string;
  required?: boolean;
  onGenerate?: () => void;
  /** The Generate-with-AI prompt box. Drawn between the toolbar row that opens
   *  it and the editor it writes into, so the cause and the result are one
   *  glance apart instead of a panel apart. */
  generateSlot?: ReactNode;
  /** The prompt box is open: the Generate button reads as pressed. */
  generateOpen?: boolean;
  /** Right end of the header row (`▶ Run code`), level with the label and
   *  the language select. */
  headerAccessory?: ReactNode;
  /** Design spec: the compact language toggle in the card header.
   *  Omitted, the header has no language control at all — a non-Code caller,
   *  a test — rather than one that does nothing. */
  onLanguageChange?: (language: CodeLanguage) => void;
  /** Design spec: clicking a name on the `Uses` line selects that step on
   *  the canvas. Omitted, the names render as plain text — the same
   *  degrade `StepPanelNav`'s own `onSelectStep` takes. */
  onSelectStep?: (id: string) => void;
  /** The line this code last broke on, for the editor to paint until the next
   *  edit — `CodeEditor`'s `errorMarker`, passed straight through. */
  errorMarker?: { line: number } | null;
  /** Filled with "scroll this pane's editor to line N", for a control outside
   *  the pane — the Run Code result's `line N` — that has no editor handle of
   *  its own. Nulled on unmount. */
  revealLineRef?: MutableRefObject<((line: number) => void) | null>;
}

/** `Ln 4, Col 12` — one space-free readout so the bar does not reflow as the
 *  numbers grow. Exported for the test that pins the 1-based counting. */
export function caretLabel(caret: CodeCaret): string {
  return `Ln ${caret.line}, Col ${caret.col}`;
}

/** Escape hatch off the default pills view. Pills stay on until you ask to
 *  see the code; `{ }` is Insert data's glyph, so this uses `</>`. The word is
 *  visible — a tablet has no hover title. Double-clicking one chip still
 *  expands just that accessor; this control is the whole-editor toggle. */
export function ChipsToggle({ on, onToggle }: { on: boolean; onToggle: () => void }) {
  const showingCode = !on;
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={showingCode}
      title={on ? 'Show the code those pills hide' : 'Show names as pills'}
      className={cn(
        'touch-target inline-flex items-center gap-1 rounded-sm px-1.5 py-0.5 text-xs font-semibold hover:bg-hover',
        showingCode ? 'text-brand-ink' : 'text-ink-3',
      )}
    >
      <Code2 className="size-3.5" aria-hidden />
      As code
    </button>
  );
}

/** The Code card title-bar `▶ Run code` trigger. Lives on `StepCard`'s
 *  accessory, not in `CodePane`'s field row, so the primary action sits where
 *  the eye lands on the card — top right — and the field row can keep
 *  language + Insert + Generate on one line. */
export const CodeRunButton = forwardRef<
  HTMLButtonElement,
  {
    onRun: () => void;
    running?: boolean;
    disabled?: boolean;
  }
>(function CodeRunButton({ onRun, running, disabled }, ref) {
  return (
    <Button
      ref={ref}
      variant="run"
      size="sm"
      icon={<Play className="size-3" aria-hidden />}
      onClick={onRun}
      disabled={running || disabled}
      title={disabled ? 'Save this workflow first' : 'Run this step’s code (Cmd/Ctrl-Enter)'}
    >
      {running ? 'Running…' : 'Run code'}
    </Button>
  );
});

export function CodePane({
  language,
  value,
  onChange,
  onRun,
  readOnly,
  placeholder,
  lastRun,
  onOpenWorkspace,
  data,
  catalog,
  flowId,
  onIndirectInsert,
  onWantData,
  overlayHost,
  onInsertDockOpenChange,
  label,
  required,
  onGenerate,
  generateSlot,
  generateOpen,
  headerAccessory,
  onLanguageChange,
  onSelectStep,
  errorMarker,
  revealLineRef,
}: CodePaneProps) {
  const { height, resizing, startResize, reset } = useCodeHeight();
  // Wrap is per surface and per session, not a stored preference: it is a thing
  // you turn on to read one long line and turn off again, and remembering it
  // would hand the next step an editor whose line numbers no longer line up
  // with its traceback for reasons nobody could see.
  const [wrap, setWrap] = useState(false);
  // Design spec rule 5: chips are on everywhere by default; this is the
  // same per-surface-per-session toggle as `wrap`, not a stored preference.
  const [chips, setChips] = useState(true);
  const [caret, setCaret] = useState<CodeCaret>({ line: 1, col: 1 });
  const [references, setReferences] = useState<readonly ReferenceChip[]>([]);
  const editor = useRef<CodeEditorHandle | null>(null);

  const insert = (text: string) => editor.current?.insertAtCursor(text);
  useEffect(() => {
    if (!revealLineRef) return;
    revealLineRef.current = (line) => editor.current?.revealLine(line);
    return () => {
      revealLineRef.current = null;
    };
  }, [revealLineRef]);
  /* The rows already on this step, so an indirect pick reuses one instead of
     appending a duplicate — `data.args` is `inputArgs(input_data)`, the same
     read the argument chips below use, so the picker and the chips cannot
     disagree about which rows exist. */
  const strategy = useMemo(() => codeInsertStrategy(data?.args ?? []), [data?.args]);
  const chipContext = useMemo(
    () => chipContextFromCatalog(catalog, data?.args),
    [catalog, data?.args],
  );
  const uses = useMemo(() => computeUses(references), [references]);

  // Design spec: the drop side of drag-and-drop. `CodeEditor` resolved the
  // drop point already (`view.posAtCoords`) and hands back the raw
  // `stepId::fieldId` key — resolving it against the catalogue and spelling
  // the text through `commitField` is what keeps this identical to a tap or
  // an `⏎` on the same field, including the side effect for an
  // indirect pick.
  const onFieldDrop = ({ key, pos }: { key: string; pos: number }) => {
    if (!catalog) return;
    const resolved = resolveFieldDragKeyLoose(catalog, key);
    if (!resolved) return;
    const result = commitField(resolved.step, resolved.field, strategy);
    if (!result) return;
    editor.current?.insertAt(pos, result.text);
    if (result.sideEffect) {
      onIndirectInsert?.({ field: resolved.field, step: resolved.step, sideEffect: result.sideEffect });
    }
  };

  /* The workbench's Input pane inserts into the field that last held the
     caret. With the caret here, a picked field is resolved in Code's own
     catalogue and spelled as code (adding an Inputs row when it must),
     exactly as this pane's own Insert data would — never as `{{ }}`. */
  const insertKey = (key: string) => {
    const resolved = catalog ? resolveFieldDragKeyLoose(catalog, key) : null;
    const result = resolved && commitField(resolved.step, resolved.field, strategy);
    if (!resolved || !result) return false;
    insert(result.text);
    if (result.sideEffect) {
      onIndirectInsert?.({ field: resolved.field, step: resolved.step, sideEffect: result.sideEffect });
    }
    return true;
  };
  const insertClaim = useInsertTargetClaim(
    `code:${label ?? 'Code'}`,
    'Code',
    () => undefined,
    undefined,
    insertKey,
  );

  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="flex min-w-0 items-center gap-1.5">
            {label && (
              <Label>
                {label}
                {required && <span className="ml-0.5 text-danger-ink">*</span>}
              </Label>
            )}
            {/* Design spec: the language toggle sits next to the CODE
             *  label — not as its own full-width field below the editor, and
             *  not trailing on the right of this row. */}
            {onLanguageChange && (
              <Select
                value={language}
                onValueChange={(next) => onLanguageChange(next === 'javascript' ? 'javascript' : 'python')}
              >
                <SelectTrigger
                  aria-label="Language"
                  className="h-auto w-auto shrink-0 gap-1 rounded-sm border-line-2 px-2 py-1 text-xs font-semibold"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="python">Python</SelectItem>
                  <SelectItem value="javascript">JavaScript</SelectItem>
                </SelectContent>
              </Select>
            )}
          </span>
        {headerAccessory && <span className="ml-auto shrink-0">{headerAccessory}</span>}
      </div>
      <div className="flex flex-col overflow-hidden rounded-md border border-line-2">
      {(
        // The editor card's toolbar: Insert data · Generate on the left, the
        // editor's own view controls on the right. Everything that writes code
        // lives on this one bar; the header row above it (CODE * · language ·
        // Run code) is only the field's name and its run trigger.
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 border-b border-line-2 bg-surface-2 px-2.5 py-2">
          {catalog && (
            <InsertPicker
              flowId={flowId ?? ''}
              catalog={catalog}
              strategy={strategy}
              onInsert={insert}
              onIndirectInsert={onIndirectInsert}
              onWantData={onWantData}
              onReturnFocus={() => editor.current?.focus()}
              // Design spec: the Code step is one of the two dock
              // callers. `overlayHost` gates whether that opt-in actually
              // reaches a `dock` frame or degrades to `popover` — see
              // `InsertPickerProps.overlayHost`'s own comment.
              wantsDock
              overlayHost={overlayHost}
              onDockOpenChange={onInsertDockOpenChange}
            />
          )}
          {onGenerate && (
            <button
              type="button"
              onClick={onGenerate}
              aria-label="Generate with AI"
              aria-expanded={generateOpen ?? false}
              className={cn(
                'touch-target flex items-center gap-1 rounded-btn border px-2 py-1 text-xs font-semibold text-compose-ink hover:bg-compose-soft',
                generateOpen ? 'border-compose-ink bg-compose-soft' : 'border-compose-ink/30 bg-surface',
              )}
            >
              ✦ Generate
              <span className="rounded-sm bg-compose-soft px-1 text-xs font-bold tracking-wide uppercase">
                Beta
              </span>
            </button>
          )}
        <span className="ml-auto flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            onClick={() => setWrap((current) => !current)}
            aria-pressed={wrap}
            title={wrap ? 'Turn off soft wrap' : 'Soft-wrap long lines'}
            className={cn(
              'touch-target rounded-sm p-1 hover:bg-hover',
              wrap ? 'text-brand-ink' : 'text-ink-3',
            )}
          >
            <WrapText className="size-3.5" aria-hidden />
            <span className="sr-only">Soft wrap</span>
          </button>
          <ChipsToggle on={chips} onToggle={() => setChips((current) => !current)} />
          {onOpenWorkspace && (
            <button
              type="button"
              onClick={onOpenWorkspace}
              title="Open the code workspace (⌘E)"
              className="touch-target rounded-sm p-1 text-ink-3 hover:bg-hover hover:text-ink-2"
            >
              <Maximize2 className="size-3.5" aria-hidden />
              <span className="sr-only">Open the code workspace</span>
            </button>
          )}
        </span>
        </div>
      )}
      {generateSlot}
      <div
        style={{ height }}
        className={cn(!resizing && 'transition-[height] duration-short ease-standard')}
        onFocus={insertClaim.onFocus}
      >
        <CodeEditor
          className="h-full"
          language={language}
          value={value}
          onChange={onChange}
          onRun={onRun}
          readOnly={readOnly}
          placeholder={placeholder}
          wrap={wrap}
          onCaret={setCaret}
          completion={data}
          chips={chips}
          chipContext={chipContext}
          onReferences={setReferences}
          onFieldDrop={onFieldDrop}
          // The mock's Code card is one continuous box — a hairline between
          // its header/editor/status-bar rows, never a second border nested
          // inside the card's own. `StepCard` already draws the outer frame.
          bordered={false}
          handleRef={editor}
          errorMarker={errorMarker}
        />
      </div>

      {/* The grip. 5px of hit area over the editor's own bottom edge — the run
          drawer's argument, unchanged: a 1px drag target is a target you miss.
          Double-click resets, which is the universal splitter gesture and the
          cheapest way out of a drag gone wrong. */}
      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label="Resize the code editor"
        title="Drag to resize · double-click to reset"
        onPointerDown={startResize}
        onDoubleClick={reset}
        className={cn(
          '-mt-[3px] h-[7px] shrink-0 cursor-row-resize',
          'before:mx-auto before:mt-[3px] before:block before:h-[3px] before:w-8 before:rounded-full before:bg-line-2',
          'hover:before:bg-ink-3',
        )}
      />

      {data && <CodeArgs data={data} onInsert={insert} />}

      {/* The status bar. Everything on it answers a question you have *while*
          looking at the editor, which is why it is under the editor and not in
          the card header. A hairline above it, matching the mock's own — the
          editor itself draws no border (`bordered={false}` above), so this is
          what still tells the reader "the editor ended, this is new". Language
          doesn't repeat here: the header's own select is now the one
          place it's said. */}
      <div className="flex items-center gap-2 border-t border-line-2 bg-surface-2 px-2.5 py-1.5 text-xs text-ink-3">
        <span className="shrink-0 font-mono tabular-nums" data-testid="code-caret">
          {caretLabel(caret)}
        </span>
        {/* Design spec: what this step's code depends on, in the same
         *  breath as where the caret is — the answer today requires reading
         *  the code. Takes the flexible middle slot `lastRun` used to have
         *  alone; `lastRun` still shows when there is nothing to report,
         *  rather than the two fighting for one line. */}
        <span className="min-w-0 flex-1 truncate" data-testid="code-uses">
          {uses.length > 0 ? (
            <UsesLine steps={uses} onSelectStep={onSelectStep} />
          ) : lastRun ? (
            <span title={lastRun}>{lastRun}</span>
          ) : null}
        </span>
      </div>
      </div>
    </div>
  );
}
