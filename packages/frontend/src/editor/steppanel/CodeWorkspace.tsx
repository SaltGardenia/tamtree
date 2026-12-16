/**
 * The code workspace: write, run and inspect in one place.
 *
 * The Code step is the one step whose authoring loop does not fit the panel.
 * Everywhere else the loop is "fill a field, run the flow, read the drawer";
 * here it is "write ten lines, run them, read what came back, change three
 * characters, run again" — and until now that loop crossed three surfaces (the
 * panel's editor, the panel's result strip, the run drawer) with the code
 * scrolled off the top by the time the output was on screen.
 *
 * So: `⌘E` gives the whole editor over to one step. Code on the left, and on
 * the right the three things you check it against — **Input** (what arrives),
 * **Output** (what came back), **Logs** (what it printed). `Esc` closes it, via
 * the editor's one Escape chain rather than a listener of its own.
 *
 * Three decisions worth keeping:
 *
 * - **It is transient and per step.** Nothing about being open is remembered.
 *   You enter it to do a thing and leave when it is done — the same rule the
 *   run drawer's expanded mode is held to (`editor-prefs.ts`). The *split* is
 *   remembered, because that is a layout preference rather than a mode.
 * - **It edits the same param, live.** There is no draft copy of the code and
 *   no Apply button: `onChange` is the panel's own, so closing the workspace
 *   cannot lose an edit and undo history is one history.
 * - **It is mounted against the editor grid**, not the panel — which is what
 *   lets it cover the canvas as well, and is the same reason the run drawer's
 *   expanded mode is mounted there. The host comes in as a prop; without one
 *   (tests, a non-canvas caller) it falls back to a fixed overlay so the
 *   surface still works rather than rendering inside a 360px dock.
 */

import { MousePointerClick, Play, X } from 'lucide-react';
import { useCallback, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { CodeEditor, type CodeCaret, type CodeEditorHandle, type CodeLanguage } from '../code/CodeEditor';
import { clearCodeSplit, readCodeSplit, useLayoutReset, writeCodeSplit } from '../editor-prefs';
import { cn } from '../../lib/ui/utils';
import type { CodeRunState } from '../code/CodeRunSection';
import type { UpstreamRef } from '../params/upstream-ref';
import { resolveFieldDragKeyLoose, type Catalog } from '../insertpicker/catalog';
import { codeInsertStrategy, commitField } from '../insertpicker/insert-strategy';
import { InsertPicker, type InsertPickerProps } from '../insertpicker/InsertPicker';
import type { PinnedData, PinnedItem } from '../types';
import { itemAccessor, subscriptKey } from './code-accessors';
import type { CodeDataSources } from './code-data';
import { ItemRecords } from '../../components/runs/runtree/ItemRecords';
import { SPLIT_DEFAULT_PCT, clampSplit, splitFromDrag } from './code-layout';
import { caretLabel, ChipsToggle, CodeArgs } from './CodePane';
import { useStepInput } from './InputCard';
import { chipContextFromCatalog, computeUses, type ReferenceChip } from './reference-chips';
import { UsesLine } from './UsesLine';

type Pane = 'input' | 'output' | 'logs';

/**
 * A Code step's returned items as the table wants them.
 *
 * `items` comes back from the sandbox exactly as the code assigned it, and code
 * assigns it both ways: `items = [{"json": {...}}]` (what a real run
 * emits) and `items = [{...}]` (the bare dict people write when they are
 * thinking about their data rather than the item envelope). Both are legal, and
 * the server passes either through unchanged.
 *
 * So the same rule `rowsFromItems` already applies: an object with a `json`
 * object on it *is* the item; anything else is the payload of one. Wrapping
 * unconditionally would print a table with a single column called `json`.
 */
export function toItems(raw: readonly Record<string, unknown>[]): PinnedItem[] {
  return raw.map((entry) => {
    const payload = entry?.json;
    return payload != null && typeof payload === 'object' && !Array.isArray(payload)
      ? (entry as unknown as PinnedItem)
      : { json: entry };
  });
}

/** The divider's position, remembered. Same gesture as every other dock in the
 *  editor — drag, double-click to reset, cleared by **Reset layout**. */
function useCodeSplit() {
  const [pct, setPct] = useState(() => clampSplit(readCodeSplit() ?? SPLIT_DEFAULT_PCT));
  const [resizing, setResizing] = useState(false);
  const latest = useRef(pct);
  latest.current = pct;

  const startResize = useCallback((event: React.PointerEvent) => {
    const frame = event.currentTarget.parentElement;
    if (!frame) return;
    setResizing(true);
    const target = event.currentTarget as HTMLElement;
    target.setPointerCapture(event.pointerId);

    const onMove = (move: PointerEvent) => {
      // Measured per move rather than captured on pointer-down: the workspace
      // can be resized under the drag (the window, the drawer), and a stale
      // origin would put the divider somewhere the cursor is not.
      const box = frame.getBoundingClientRect();
      setPct(splitFromDrag(move.clientX, box.left, box.width));
    };
    const onUp = () => {
      setResizing(false);
      target.removeEventListener('pointermove', onMove);
      target.removeEventListener('pointerup', onUp);
      writeCodeSplit(latest.current);
    };
    target.addEventListener('pointermove', onMove);
    target.addEventListener('pointerup', onUp);
  }, []);

  const reset = useCallback(() => {
    clearCodeSplit();
    setPct(SPLIT_DEFAULT_PCT);
  }, []);
  useLayoutReset(reset);

  return { pct, resizing, startResize, reset };
}

export interface CodeWorkspaceProps {
  /** The step being written, by name — the workspace covers the canvas, so the
   *  title bar is the only thing left saying which step this is. */
  stepName: string;
  language: CodeLanguage;
  value: string;
  onChange: (value: string) => void;
  /** The panel's own commit boundary: one undo entry per editing
   *  session, recorded when the code surface loses focus. */
  onCommit?: () => void;
  readOnly?: boolean;
  /** The run, shared with the panel — the same `useCodeRun` instance, so a
   *  run fired here is the run the panel shows when this closes. */
  codeRun: CodeRunState;
  /** The line to paint in this editor — the panel's own marker, so the panel
   *  and the workspace agree on it (`CodeEditor`'s `errorMarker`). */
  errorMarker?: { line: number } | null;
  /** For the Input pane: the same answer the Input card gives. */
  upstreamSteps: UpstreamRef[];
  runId?: string;
  pinnedData?: PinnedData;
  /** What this step's code can see: the argument chips and completion
   *  sources. Threaded here as well as into `CodePane` so ⌘E is not the
   *  surface where the feature quietly disappears — the workspace exists for
   *  the long editing session, which is exactly when you need it. */
  data?: CodeDataSources;
  /** The picker's own data (design spec). See `CodePane`'s `catalog` prop. */
  catalog?: Catalog;
  flowId?: string;
  onIndirectInsert?: InsertPickerProps['onIndirectInsert'];
  onWantData?: () => void;
  onClose: () => void;
  /** Where to mount. The editor grid, in the product. Also the insert-data
   *  picker's own dock frame's mount point (design spec: the ⌘E
   *  workspace is the dock's other opt-in caller) — the workspace's own
   *  `z-[60]` full-grid overlay (above the step workbench drawer, which is `z-50`) covers whatever else is portalled here, which
   *  is why the dock renders one layer above it (`InsertPicker.tsx`'s own
   *  comment on its `z-[70]`). */
  host?: HTMLElement | null;
  /** Told when the picker's `dock` frame opens or closes — see
   *  `CodePaneProps.onInsertDockOpenChange`. */
  onInsertDockOpenChange?: (open: boolean) => void;
  /** Design spec: see `CodePaneProps.onSelectStep`. */
  onSelectStep?: (id: string) => void;
}

function PaneButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={cn(
        'rounded-sm px-2 py-[3px] text-sm font-semibold',
        active ? 'bg-brand-soft text-brand-ink' : 'text-ink-3 hover:bg-surface-2',
      )}
    >
      {children}
    </button>
  );
}

export function CodeWorkspace({
  stepName,
  language,
  value,
  onChange,
  onCommit,
  readOnly,
  codeRun,
  errorMarker,
  upstreamSteps,
  runId,
  pinnedData,
  data,
  catalog,
  flowId,
  onIndirectInsert,
  onWantData,
  onClose,
  host,
  onInsertDockOpenChange,
  onSelectStep,
}: CodeWorkspaceProps) {
  const { pct, resizing, startResize, reset } = useCodeSplit();
  const [caret, setCaret] = useState<CodeCaret>({ line: 1, col: 1 });
  const [chips, setChips] = useState(true);
  const [references, setReferences] = useState<readonly ReferenceChip[]>([]);
  const input = useStepInput({ upstreamSteps, runId, pinnedData });
  const editor = useRef<CodeEditorHandle | null>(null);
  const insert = (text: string) => editor.current?.insertAtCursor(text);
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
  // See `CodePane`'s own `onFieldDrop` for the reasoning — identical here.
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
  // Which pane the reader picked; until they pick one the run decides, so the
  // pane worth looking at is in front after every run — a failure opens on
  // Logs, where the traceback is, and a success on Output.
  const [picked, setPicked] = useState<Pane | null>(null);
  const result = codeRun.result;
  const active: Pane = picked ?? (result ? (result.ok ? 'output' : 'logs') : 'input');
  const logs = result?.logs ?? [];
  /* Whether the step ran at all. The server sends a `logs` list on every path
     that reached the sandbox — empty when the code printed nothing — and none
     at all when it failed before the sandbox existed (a bad Inputs expression,
     a duplicate row name). Keyed on the list's absence rather than on
     `duration_ms === 0`, which a fast failure *inside* the sandbox also
     satisfies and which would then get the wrong copy. */
  const neverRan = result != null && !result.ok && result.logs == null;
  const outputItems = toItems(result?.items ?? []);

  const body = (
    <section
      aria-label={`Code workspace for ${stepName}`}
      className={cn(
        'z-[60] flex flex-col bg-surface',
        // Against the editor grid when there is one, over the window when there
        // is not. `absolute` deliberately: the grid is the positioned ancestor
        // and clips to the editor, which is what "below the toolbar" means.
        host ? 'absolute inset-0' : 'fixed inset-0',
      )}
    >
      <header className="flex shrink-0 items-center gap-2 border-b border-line px-3 py-2">
        <button
          type="button"
          onClick={codeRun.run}
          disabled={codeRun.running || codeRun.disabled || readOnly}
          title={
            codeRun.disabled ? 'Save this workflow first' : 'Run this step’s code (Cmd/Ctrl-Enter)'
          }
          className="flex items-center gap-1.5 rounded-btn bg-brand px-3 py-1.5 text-sm font-semibold text-white hover:bg-brand-hover disabled:opacity-50"
        >
          <Play className="size-3.5" aria-hidden />
          {/* **"Run code", not "Run step".** This button and the panel's are
              the same `codeRun.run` — literally the same `useCodeRun`
              instance, threaded from `ParamPanel` so they cannot diverge — and
              they were shipping under two names. Worse, the other name is
              taken: "Run from here" in the panel footer is a real partial run
              through the engine, with a run id and a drawer to read. One
              sandbox probe, one word for it; the real run keeps its own. */}
          {codeRun.running ? 'Running…' : 'Run code'}
        </button>
        <span className="min-w-0 flex-1 truncate text-sm font-[650] text-ink">
          {stepName} — code
        </span>
        <button
          type="button"
          onClick={onClose}
          title="Close the workspace (Esc)"
          className="touch-target rounded-sm p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
        >
          <X className="size-4" aria-hidden />
          <span className="sr-only">Close the code workspace</span>
        </button>
      </header>

      <div className="flex min-h-0 flex-1">
        {/* The code. `onBlur` here rather than on the editor: focusout bubbles
            out of CodeMirror, and this is the same boundary the panel's
            field rows keep — one undo entry per editing session. */}
        <div
          className="flex min-w-0 flex-col gap-1 p-3"
          style={{ width: `${pct}%` }}
          onBlur={onCommit}
        >
          <CodeEditor
            className="min-h-0 flex-1"
            language={language}
            value={value}
            onChange={onChange}
            onRun={codeRun.run}
            readOnly={readOnly}
            onCaret={setCaret}
            completion={data}
            chips={chips}
            chipContext={chipContext}
            onReferences={setReferences}
            onFieldDrop={onFieldDrop}
            handleRef={editor}
            errorMarker={errorMarker}
          />
          {data && <CodeArgs data={data} onInsert={insert} />}
          <span className="flex shrink-0 items-center gap-1 px-0.5 text-xs text-ink-3">
            <span className="shrink-0 font-mono tabular-nums">{caretLabel(caret)}</span>
            <span className="min-w-0 flex-1 truncate" data-testid="code-uses">
              <UsesLine steps={uses} onSelectStep={onSelectStep} />
            </span>
            <ChipsToggle on={chips} onToggle={() => setChips((current) => !current)} />
            {catalog && (
              <InsertPicker
                className="ml-auto"
                flowId={flowId ?? ''}
                catalog={catalog}
                strategy={strategy}
                onInsert={insert}
                onIndirectInsert={onIndirectInsert}
                onWantData={onWantData}
                onReturnFocus={() => editor.current?.focus()}
                wantsDock
                overlayHost={host}
                onDockOpenChange={onInsertDockOpenChange}
              />
            )}
          </span>
        </div>

        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize the code column"
          title="Drag to resize · double-click to reset"
          onPointerDown={startResize}
          onDoubleClick={reset}
          className={cn(
            'w-[7px] shrink-0 cursor-col-resize border-x border-line',
            resizing ? 'bg-brand-soft' : 'hover:bg-hover',
          )}
        />

        <div className="flex min-w-0 flex-1 flex-col gap-2 p-3">
          <div role="tablist" className="flex shrink-0 items-center gap-1">
            <PaneButton active={active === 'input'} onClick={() => setPicked('input')}>
              Input{input.items.length > 0 ? ` (${input.items.length})` : ''}
            </PaneButton>
            <PaneButton active={active === 'output'} onClick={() => setPicked('output')}>
              Output{outputItems.length > 0 ? ` (${outputItems.length})` : ''}
            </PaneButton>
            <PaneButton active={active === 'logs'} onClick={() => setPicked('logs')}>
              Logs{logs.length > 0 ? ` (${logs.length})` : ''}
            </PaneButton>
            {/* The run's *shape* — how long, how many, or that it failed. The
                failure's reason belongs to the Logs pane and is printed there
                in full: the panel had this exact bug in the panel header, where a
                truncated copy of the reason sat above the real one. */}
            {result &&
              !codeRun.running &&
              (!result.ok && result.error_line != null ? (
                /* Where it broke, as a way there: the line is already painted
                   in the editor beside this, and this puts the caret on it. */
                <button
                  type="button"
                  onClick={() => editor.current?.revealLine(result.error_line as number)}
                  className="ml-auto rounded-sm px-1 text-xs text-danger-ink underline underline-offset-2 hover:bg-danger-soft"
                >
                  Failed on line {result.error_line} after {result.duration_ms} ms
                </button>
              ) : (
                <span
                  className={cn('ml-auto text-xs', result.ok ? 'text-ink-3' : 'text-danger-ink')}
                >
                  {result.ok
                    ? `Finished in ${result.duration_ms} ms`
                    : `Failed after ${result.duration_ms} ms`}
                </span>
              ))}
          </div>

          <div className="min-h-0 flex-1 overflow-auto">
            {active === 'input' &&
              (input.items.length > 0 ? (
                <div className="flex flex-col gap-1.5">
                  {/* The destination, said before the click rather than
                      discovered after it — `InputCard`'s rule, and the reason
                      its rows announce where they write. A clickable row that
                      says nothing is a click nobody makes. */}
                  <p className="flex items-center gap-1.5 text-xs text-ink-2">
                    <MousePointerClick className="size-3.5 shrink-0" aria-hidden />
                    <span>Click a field to insert a read of it into your code</span>
                  </p>
                  {/* The competitive win, and it costs almost
                      nothing because everything it needs already exists. The
                      author is looking at the value they want; clicking it puts
                      a read of the field holding it at the caret, spelled by
                      the same function the picker and the `@` popup use. This
                      is n8n's drag-a-field-into-code minus the drag, plus a
                      spelling that survives a field name with a space in it.

                      Only the Input pane. The Output pane's items are what the
                      code *produced*, and a read of those is not a thing code
                      can write. */}
                  <ItemRecords
                    items={input.items}
                    label={`What ${input.source?.name ?? 'the previous step'} sends this step`}
                    onInsertField={(field, index) =>
                      insert(itemAccessor(subscriptKey(field), index))
                    }
                    insertLabel="Insert into your code"
                  />
                </div>
              ) : (
                <p className="text-sm text-ink-3">
                  {input.source
                    ? `Run the flow to see what ${input.source.name} sends this step.`
                    : // A Code node is never a trigger, so this can only be a
                      // step with nothing wired into it — the same correction
                      // `InputCard` takes.
                      'Nothing is wired into this step yet, so it receives no data.'}
                </p>
              ))}

            {active === 'output' &&
              (outputItems.length > 0 ? (
                <ItemRecords items={outputItems} label="What this code produced" />
              ) : (
                <p className="text-sm text-ink-3">
                  {result
                    ? result.ok
                      ? 'This run produced no items.'
                      : 'This run didn’t finish, so there’s no output. See Logs.'
                    : 'Run the step to see what its code produces.'}
                </p>
              ))}

            {active === 'logs' && (
              <div className="flex flex-col gap-2">
                {result && !result.ok && (
                  <p className="text-sm font-[650] text-danger-ink">
                    {result.error ?? 'Something went wrong.'}
                  </p>
                )}
                {/* Rendered as text, never HTML — the server strips control
                    characters and this keeps them inert on the way in. */}
                {logs.length > 0 ? (
                  <pre className="whitespace-pre-wrap break-words rounded-btn border border-line-2 bg-surface-2 p-2.5 font-mono text-sm leading-relaxed text-ink">
                    {logs.join('\n')}
                  </pre>
                ) : neverRan ? (
                  <p className="text-sm text-ink-3">
                    This step failed before your code started, so nothing could be logged. Fix the
                    error above and run again.
                  </p>
                ) : (
                  <p className="text-sm text-ink-3">
                    Nothing logged. Add <code className="font-mono text-ink-2">print()</code> to
                    your code to see output here.
                  </p>
                )}
                {result?.detail && result.detail !== result.error && (
                  <pre className="whitespace-pre-wrap break-words rounded-btn border border-line-2 bg-surface-2 p-2.5 font-mono text-sm leading-relaxed text-ink">
                    {result.detail}
                  </pre>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );

  return host ? createPortal(body, host) : body;
}
