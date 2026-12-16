/** ExpressionModeField — a `string` param that toggles between the
 *   pill view and a raw `ƒx` expression editor. The stored value is the
 *  single source of truth; the toggle changes *rendering only* (PillInput already
 *  emits the serialized string on every edit, so pill↔ƒx is lossless by the
 *   round-trip law — no separate parse/serialize step). Mode is transient
 *  component state (never persisted, invariant); the parent's per-node key
 *  resets it. Frontend-only.
 *
 *  Then came the checking layer: with the upstream contracts in hand, a pill
 *  can say what type it carries, a pill pointing at a field nobody produces can
 *  say so, and a string path feeding a number param can warn before the run
 *  does. All three are hints — nothing here blocks an edit or a save. A
 *  contract is descriptive and can be wrong or stale; refusing an
 *  expression on its word would make the editor's guess authoritative over the
 *  author's intent. */
import { Maximize2, Minimize2 } from 'lucide-react';
import { forwardRef, useEffect, useId, useMemo, useRef, useState, type DragEvent as ReactDragEvent } from 'react';

import { Label, Switch, Textarea } from '../../components/ui';
import type { StepContract } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { toText } from './controls';
import { parseSegments } from './expression-pills';
import {
  FIELD_DRAG_MIME,
  resolveFieldDragKeyLoose,
  type Catalog,
} from '../insertpicker/catalog';
import { buildExpressionCatalog, VARIABLES_GROUP_ID } from '../insertpicker/expression-adapter';
import {
  commitField,
  expressionInsertStrategy,
  type InsertStrategy,
} from '../insertpicker/insert-strategy';
import { InsertPicker } from '../insertpicker/InsertPicker';
import { mentionRange, mentionStillAt, replaceMention, type MentionRange } from './mention';
import type { UpstreamRef } from './upstream-ref';
import type { VariableSpec } from '../types';
import { PillInput, type PillInputHandle } from './PillInput';
import { fieldLookup, mismatchHint, segmentFor, type RefLookup } from './pill-types';
import { useInsertTargetClaim, type InsertRef } from '../steppanel/insert-target';

interface ExpressionModeFieldProps {
  ariaLabel: string;
  value: unknown;
  onChange: (value: string) => void;
  /** ƒx (raw expression) vs pill view — owned by the parent (per-node state,
   *  invariant); this field renders the toggle itself, docked in the same
   *  box as the value, rather than leaving the caller to place it beside a
   *  label. */
  fxMode: boolean;
  onToggleFx: () => void;
  /** The param's declared type, for the mismatch hint. */
  paramType?: string;
  nodeNames?: Record<string, string>;
  upstreamSteps?: UpstreamRef[];
  /** Display names of upstream steps — the ƒx-mode `{{ }}` hint line. */
  upstreamNames: string[];
  /** Resolved contracts by node id (the panel fetches them once). */
  contracts?: Record<string, StepContract | undefined>;
  contractsLoading?: boolean;
  /** The flow's variables, from the draft. Undefined for a caller
   *  with no draft in hand (tests, the crew inspector) — which is not the same
   *  as `[]`, and the menu renders the two differently. */
  variables?: readonly VariableSpec[];
  /** Open Flow settings from the menu's empty state. */
  onEditVariables?: () => void;
  /** This step's own payload contract, offered when the step is a trigger
   *  and its fields are what `$json` reads. */
  payload?: StepContract;
  onWantContracts?: () => void;
  /** Shorter box for inline contexts (Key/Value rows). Default keeps the
   *  agent-prompt height. */
  compact?: boolean;
  /** Where the ƒx / Insert-data affordances live. `bottom` is the rich-input
   *  pattern (Agent prompt, If condition). `inline-end` puts icon buttons on
   *  the value's right edge — for table-like rows where a footer per line is
   *  too tall. */
  toolbarPlacement?: 'bottom' | 'inline-end';
  /** When `inline-end`: show mapping controls only on focus, unless the value
   *  already carries an expression or ƒx mode is on. */
  toolbarReveal?: 'always' | 'focus';
  /** `bare` drops this control's own border, radius and focus ring, for a
   *  caller whose surrounding card is already the box — the Key/Value row.
   *
   *  The Code arc found the same defect live and fixed it the same way
   *  (`CodeEditor`'s `bordered` prop, "the editor drew a box inside a box"):
   *  a control that always frames itself is a redundant nested frame inside
   *  anything that frames it too, and the two borders sit a pixel apart. */
  frame?: 'boxed' | 'bare';
  /** What an empty value says. The pill view is a `contentEditable`, which has
   *  no native placeholder, so an empty mapping row read as a blank grey box
   *  with no hint that a field could be dropped into it. */
  placeholder?: string;
  /** Scopes the picker's Recent and ★ Saved lists, which are per-flow rather
   *  than per-user (`field-prefs.ts`). Optional so the surfaces with no flow
   *  around them — the crew member inspector, an extension's config form —
   *  keep working; they simply share the unscoped bucket. */
  flowId?: string;
  /** Design spec the `dock` frame: at 1280px and above the picker becomes a
   *  column beside the inspector instead of a popover over it, so the fields
   *  and the value you are mapping them into are on screen together. Needs
   *  both of these — `overlayHost` is the editor grid's own mount point, and
   *  without one the picker degrades to a popover rather than rendering
   *  somewhere unreachable. */
  wantsDock?: boolean;
  overlayHost?: HTMLElement | null;
  /** Told when the dock opens or closes, so the canvas can subtract its width
   *  exactly once (`insertPickerDockInsetPx`, `inspector-layout.ts`). */
  onDockOpenChange?: (open: boolean) => void;
  /** Per-step manifests, for the picker's group colours. `UpstreamRef` already
   *  carries one; this is the override for a caller that resolved better ones. */
  stepManifests?: Record<string, UpstreamRef['manifest']>;
}

/** Dragged taller than this, a one-line row turns multi-line. */
const DRAG_TALL_PX = 48;

/** What an empty ƒx box says: text is literal, `{{ }}` is evaluated. */
const FX_PLACEHOLDER = 'Text, with code inside {{ }}, e.g. {{ 40 + 2 }}';

export function ExpressionModeField({
  ariaLabel,
  value,
  onChange,
  fxMode,
  onToggleFx,
  paramType,
  nodeNames = {},
  upstreamSteps = [],
  upstreamNames,
  contracts = {},
  contractsLoading = false,
  variables,
  onEditVariables,
  payload,
  onWantContracts,
  compact: compactProp = false,
  toolbarPlacement = 'bottom',
  toolbarReveal = 'always',
  flowId = '',
  stepManifests,
  frame = 'boxed',
  placeholder,
  wantsDock,
  overlayHost,
  onDockOpenChange,
}: ExpressionModeFieldProps) {
  const pillRef = useRef<PillInputHandle>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  /* A compact row is one line tall, which is right for `{{ $json.id }}` and
     wrong for a paragraph — the JSON view has a resize grip, the rows had
     nothing. Expanded, the row is the tall multi-line editor in place. */
  const [expanded, setExpanded] = useState(false);
  /* The other way in: the box's own resize grip, as the JSON view's textarea
     has. Dragged past one line, the row turns multi-line at whatever height
     the author dragged to; dragged back down, it is one line again. */
  const valueRef = useRef<HTMLDivElement>(null);
  const [dragTall, setDragTall] = useState(false);
  useEffect(() => {
    const el = valueRef.current;
    if (!compactProp || !el || typeof ResizeObserver === 'undefined') return;
    // Only a drag sets an inline height; content growing on its own does not.
    const observer = new ResizeObserver(() =>
      setDragTall(el.style.height !== '' && el.offsetHeight > DRAG_TALL_PX),
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [compactProp]);
  const tall = expanded || dragTall;
  const compact = compactProp && !tall;
  const highlightRef = useRef<HTMLDivElement>(null);
  const lastFxMode = useRef(fxMode);
  const [focused, setFocused] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  /* Not "is a drag happening" — only whether one carrying a field is over
     *this* value, which is what the dashed outline is telling the author. */
  const [dropping, setDropping] = useState(false);
  const mentionOpenedRef = useRef(false);
  const fxMentionRef = useRef<MentionRange | null>(null);
  const text = toText(value);
  const lookup: RefLookup = useMemo(
    () => fieldLookup(contracts, { variables, payload }),
    [contracts, variables, payload],
  );
  /* A resolved pill takes its step's own hue, the same one that step's tile has
     on the canvas and its group has in the picker. Built from what the caller
     already threads rather than a second source: `UpstreamRef.manifest` is on
     hand wherever `upstreamSteps` is. */
  const pillManifests = useMemo(
    () =>
      Object.fromEntries(
        upstreamSteps.map((step) => [step.id, stepManifests?.[step.id] ?? step.manifest]),
      ),
    [upstreamSteps, stepManifests],
  );
  const hint = useMemo(
    () => mismatchHint(parseSegments(text), lookup, paramType, nodeNames),
    [text, lookup, paramType, nodeNames],
  );
  /* One catalogue per field, built here rather than in the toolbar because
     two things now read it: the picker, and the value's own drop target. A
     dropped `stepId::fieldId` key resolved against a *second* catalogue is
     how a drop and a tap start spelling different things. The inputs are the
     memoized objects `ParamPanel` already holds, so a panel of twenty fields
     recomputes none of them on a keystroke — and building it here rather than
     threading a `Catalog` prop is what lets every existing caller of this
     component (the crew inspector, an extension's config form) get the picker
     without being changed at all. */
  const catalog = useMemo(
    () =>
      buildExpressionCatalog({
        upstreamSteps,
        contracts,
        manifests: stepManifests,
        variables,
        payload,
      }),
    [upstreamSteps, contracts, stepManifests, variables, payload],
  );
  /* An empty Variables group says the true thing in the list (the
     adapter already set that copy) and offers the one way out as a *footer*
     — the same chrome Code uses for "Loop over every item…". The action is a
     callback, so it is attached here rather than in the pure adapter. It is
     the picker's copy of the catalogue only: a snippet is something to click,
     never something a drag can resolve to. */
  const pickerCatalog = useMemo(() => {
    if (!onEditVariables) return catalog;
    const varsEmpty = catalog.steps.some(
      (step) => step.id === VARIABLES_GROUP_ID && step.fields.length === 0,
    );
    if (!varsEmpty) return catalog;
    return {
      ...catalog,
      snippets: [
        ...(catalog.snippets ?? []),
        {
          id: 'declare-variable',
          label: 'Declare one in Flow settings',
          onSelect: onEditVariables,
        },
      ],
    };
  }, [catalog, onEditVariables]);
  const strategy = useMemo(() => expressionInsertStrategy(), []);
  /* Whether the picker has anything to offer at all. An icon-only row hides
     it when it has not; a full-width toolbar keeps the chip, because opening
     it is also how an author finds out no upstream data exists yet. */
  const hasPickerData = upstreamSteps.length > 0 || variables !== undefined || Boolean(payload);

  // On a mode switch (not initial mount), move focus into the newly shown editor.
  // Compared with the last mode seen, not a "first render" flag: React re-runs
  // effects on a kept tree (StrictMode, a rail move), and a flag spent on the
  // first run let the re-run focus every field in turn — the panel opened
  // scrolled to its last field, which also claimed the insert target.
  useEffect(() => {
    if (lastFxMode.current === fxMode) return;
    lastFxMode.current = fxMode;
    if (fxMode) {
      const el = textareaRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      }
    } else {
      pillRef.current?.focus();
    }
  }, [fxMode]);

  /** Insert already-written text. In pill mode `PillInput` owns the caret; in
   *  ƒx mode splice it at the textarea selection (exactly the text, no
   *  surrounding spaces) and return focus after it.
   *
   *  Text, not a `RefSource`, because that is the picker's contract — its
   *  `InsertStrategy` has already spelled the reference, and teaching the
   *  reusable picker about `RefSource` is exactly what would stop it serving a
   *  code editor and an expression field at once.
   *
   *  A live `@` mention is consumed rather than left in front of the insert —
   *  the same replace Code's `applyPastAt` does for the triggering `@`. */
  const insertText = (raw: string) => {
    if (!fxMode) {
      pillRef.current?.insertRaw(raw);
      return;
    }
    const el = textareaRef.current;
    const current = el?.value ?? text;
    const mention = fxMentionRef.current;
    if (el && mention && mentionStillAt(current, mention)) {
      const next = replaceMention(current, mention, raw);
      fxMentionRef.current = null;
      onChange(next);
      const pos = mention.from + raw.length;
      requestAnimationFrame(() => {
        el.focus();
        el.setSelectionRange(pos, pos);
      });
      return;
    }
    // Only whitespace in the box: replace it, as the pill view does, so the
    // value is exactly one `{{ … }}` and keeps its type.
    if (current !== '' && current.trim() === '') {
      onChange(raw);
      if (el) {
        requestAnimationFrame(() => {
          el.focus();
          el.setSelectionRange(raw.length, raw.length);
        });
      }
      return;
    }
    if (!el) {
      onChange(text + raw);
      return;
    }
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    onChange(el.value.slice(0, start) + raw + el.value.slice(end));
    const pos = start + raw.length;
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(pos, pos);
    });
  };

  /** Where a dropped field lands: at the caret when this value is holding it,
   *  at the end otherwise. Deliberately not `posAtCoords` — `CodeEditor` drops
   *  into a laid-out document where every coordinate is a position, while this
   *  is one short value with a single honest answer once it is not focused.
   *  The end and not the start, because dragging out of the picker takes focus
   *  with it on mousedown, and a textarea that has not been focused since
   *  reports `selectionStart` 0 — which would silently prepend the reference
   *  to whatever was already written. Pill mode needs no such guard: the
   *  handle appends when the document selection is not inside it. */
  const insertDropped = (raw: string) => {
    const el = textareaRef.current;
    if (fxMode && el && el.ownerDocument.activeElement !== el) {
      onChange(text + raw);
      const pos = text.length + raw.length;
      requestAnimationFrame(() => {
        el.focus();
        el.setSelectionRange(pos, pos);
      });
      return;
    }
    insertText(raw);
  };

  /* Design spec, the expression side of it. `CodeEditor` has taken a
     dropped field since the Code arc; this is the second target, and it
     resolves through the same `resolveFieldDragKey` + `commitField` pair, so
     a drop and a tap on one row can never spell differently. Additive, and
     fine-pointer by construction: `FieldRow` sets `draggable` only
     under `(pointer: fine)`, so on a touch device no drag ever starts and
     nothing here is a gesture the author cannot perform. */
  const isFieldDrag = (event: ReactDragEvent) => event.dataTransfer.types.includes(FIELD_DRAG_MIME);

  const onDragEnter = (event: ReactDragEvent) => {
    if (!isFieldDrag(event)) return;
    event.preventDefault();
    setDropping(true);
  };
  const onDragOver = (event: ReactDragEvent) => {
    if (!isFieldDrag(event)) return;
    // Both halves of this matter. `preventDefault` is what makes the box a
    // drop target at all — and it is also what stops the browser dropping the
    // drag's own `text/plain` fallback into the `contentEditable` (or the
    // textarea) underneath, which would write the reference a second time,
    // unpilled, next to the one we inserted.
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  };
  const onDragLeave = (event: ReactDragEvent<HTMLElement>) => {
    // Where the pointer went: still inside this box (onto a pill, the
    // placeholder, the overlay) is not a leave, or the outline would flicker
    // on every pixel crossed between the box and its own children.
    const related = event.relatedTarget;
    if (related instanceof Node && event.currentTarget.contains(related)) return;
    setDropping(false);
  };
  const onDrop = (event: ReactDragEvent) => {
    if (!isFieldDrag(event)) return;
    event.preventDefault();
    setDropping(false);
    const resolved = resolveFieldDragKeyLoose(catalog, event.dataTransfer.getData(FIELD_DRAG_MIME));
    // A key from a stale catalogue (the step or field it names is gone) is the
    // same no-op a click on a row that has since vanished would be — unless the
    // drag spelled its own reference: the workbench's Input pane (3.4) drags
    // fields seen in the data, which the step's contract may not declare.
    if (!resolved) {
      const spelled = event.dataTransfer.getData('text/plain');
      if (/^\{\{[\s\S]*\}\}$/.test(spelled)) insertDropped(spelled);
      return;
    }
    const result = commitField(resolved.step, resolved.field, strategy);
    if (!result) return;
    insertDropped(result.text);
  };

  const onMentionChange = (active: boolean) => {
    if (active) {
      mentionOpenedRef.current = true;
      setPickerOpen(true);
      return;
    }
    if (mentionOpenedRef.current) {
      mentionOpenedRef.current = false;
      setPickerOpen(false);
    }
  };

  const onPickerOpenChange = (open: boolean) => {
    if (!open) {
      mentionOpenedRef.current = false;
      pillRef.current?.clearMention();
      fxMentionRef.current = null;
    }
    setPickerOpen(open);
  };

  const syncFxMention = (el: HTMLTextAreaElement) => {
    const next = mentionRange(el.value, el.selectionStart ?? 0);
    fxMentionRef.current = next;
    onMentionChange(next !== null);
  };

  /* The door, unchanged: the Input card writes through a `RefSource`, because
     what it hands over is a field of a step and not a written string. It spells
     through the same one function everything else does and lands in the same
     place. */
  const insertRef: InsertRef = (source, expression) =>
    insertText(segmentFor(source, expression).raw);

  /* While the caret is in this field, it is where the Input card's
     click-to-insert writes. `ariaLabel` is both the identity and the name the
     card prints — two fields in one panel cannot share a label without already
     being ambiguous to a screen reader. */
  const insertKey = (key: string) => {
    const resolved = resolveFieldDragKeyLoose(catalog, key);
    const result = resolved && commitField(resolved.step, resolved.field, strategy);
    if (!result) return false;
    insertText(result.text);
    return true;
  };
  const insertClaim = useInsertTargetClaim(ariaLabel, ariaLabel, insertRef, insertText, insertKey);

  const hasMapping = fxMode || text.includes('{{');
  const showInlineToolbar = toolbarReveal !== 'focus' || hasMapping || focused;
  const inlineToolbar =
    toolbarPlacement === 'inline-end' && showInlineToolbar ? (
      // Pinned to the first line in every height: centred on a one-line row
      // but top-aligned on a tall one moved the buttons under the cursor that
      // had just clicked expand. 3px centres a 28px button in the 34px line.
      <div className="flex shrink-0 items-start gap-0.5 border-l border-line bg-surface-2/60 px-0.5 pt-[3px]">
        <ToolbarButtons
          fxMode={fxMode}
          onToggleFx={onToggleFx}
          catalog={pickerCatalog}
          strategy={strategy}
          hasPickerData={hasPickerData}
          contractsLoading={contractsLoading}
          onWantContracts={onWantContracts}
          onInsert={insertText}
          targetLabel={ariaLabel}
          flowId={flowId}
          wantsDock={wantsDock}
          overlayHost={overlayHost}
          onDockOpenChange={onDockOpenChange}
          pickerOpen={pickerOpen}
          onPickerOpenChange={onPickerOpenChange}
          iconOnly
        />
        {compactProp && (
          <button
            type="button"
            aria-pressed={tall}
            aria-label={tall ? 'Collapse to one line' : 'Expand to edit more'}
            title={tall ? 'Collapse to one line' : 'Expand to edit more'}
            onClick={() => {
              // The button's sizes win over a dragged one, in both directions.
              if (valueRef.current) valueRef.current.style.height = '';
              setDragTall(false);
              setExpanded(!tall);
            }}
            className="touch-target flex size-7 items-center justify-center rounded-sm text-ink-3 hover:bg-surface-2 hover:text-ink"
          >
            {tall ? (
              <Minimize2 className="size-3.5" aria-hidden />
            ) : (
              <Maximize2 className="size-3.5" aria-hidden />
            )}
          </button>
        )}
      </div>
    ) : null;

  const bottomToolbar =
    toolbarPlacement === 'bottom' ? (
      <div
        className={cn(
          'flex items-center gap-1 border-t border-line bg-surface-2/60 px-1.5',
          compact ? 'py-0.5' : 'py-1',
        )}
      >
        <ToolbarButtons
          fxMode={fxMode}
          onToggleFx={onToggleFx}
          catalog={pickerCatalog}
          strategy={strategy}
          hasPickerData={hasPickerData}
          contractsLoading={contractsLoading}
          onWantContracts={onWantContracts}
          onInsert={insertText}
          targetLabel={ariaLabel}
          flowId={flowId}
          wantsDock={wantsDock}
          overlayHost={overlayHost}
          onDockOpenChange={onDockOpenChange}
          pickerOpen={pickerOpen}
          onPickerOpenChange={onPickerOpenChange}
        />
      </div>
    ) : null;

  return (
    <div className={cn('flex flex-col', compact ? 'gap-1' : 'gap-1.5')}>
      {/* Rich params: value on top, toolbar docked below (design mock 1a).
       *  Table-like rows: value + optional inline-end icons, one line tall. */}
      <div
        className={cn(
          'overflow-hidden',
          frame === 'boxed' &&
            'rounded-btn border border-line-2 bg-surface transition-[border-color,box-shadow] focus-within:border-focus focus-within:shadow-[0_0_0_3px_var(--focus-ring)]',
          toolbarPlacement === 'inline-end' && 'flex min-w-0 items-stretch',
        )}
        onFocus={() => {
          setFocused(true);
          insertClaim.onFocus();
        }}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
            setFocused(false);
            // The insert claim deliberately survives this — clicking the Input
            // card blurs the field it is about to write into.
          }
        }}
      >
        {/* The drop target is the value, not the whole control: the toolbar
            under it is buttons, and a field released over the ƒx switch has
            not been dropped into anything. */}
        <div
          ref={valueRef}
          data-testid="expression-value"
          className={cn(
            'relative min-w-0 overflow-y-auto',
            toolbarPlacement === 'inline-end' ? 'flex-1' : 'w-full',
            // A drag sets an inline height, which the cap below still bounds.
            compactProp && 'resize-y',
            dragTall
              ? 'max-h-[480px] min-h-[34px]'
              : expanded
                ? 'max-h-[480px] min-h-[120px]'
                : compact
                  ? 'max-h-[72px] min-h-[34px]'
                  : 'max-h-[112px] min-h-[72px]',
          )}
          onDragEnter={onDragEnter}
          onDragOver={onDragOver}
          onDragLeave={onDragLeave}
          onDrop={onDrop}
        >
          {/* Not the input's own `placeholder`: the pill view is a
              `contentEditable`, which has none. An overlay covers both modes
              with one rule and cannot be typed over — `pointer-events-none`
              leaves every click going to the editor underneath. */}
          {(fxMode || placeholder) && text === '' && (
            <span
              aria-hidden
              className="pointer-events-none absolute top-2 right-2.5 left-2.5 truncate font-mono text-sm text-ink-3"
            >
              {/* ƒx is raw text where only `{{ }}` is evaluated, and nothing
                  else on screen says so — the caller's "insert a field"
                  placeholder describes the pill view, not this one. */}
              {fxMode ? FX_PLACEHOLDER : placeholder}
            </span>
          )}
          {/* `pointer-events-none`, so the box under it keeps receiving the
              dragover events that are the only thing keeping this visible. */}
          {dropping && (
            <div
              aria-hidden
              data-testid="expression-drop-target"
              className="pointer-events-none absolute inset-0 rounded-btn border-2 border-dashed border-brand-ring bg-brand-soft"
            />
          )}
          {fxMode && (
            <FxHighlight ref={highlightRef} text={text} className={compact ? 'py-2' : 'py-[7px]'} />
          )}
          {fxMode ? (
            <Textarea
              ref={textareaRef}
              rows={dragTall ? 1 : expanded ? 6 : compact ? 1 : 3}
              className={cn(
                'relative resize-none border-0 bg-transparent font-mono text-sm leading-relaxed shadow-none focus:border-transparent focus:shadow-none focus:outline-none',
                compact ? 'min-h-[34px] py-2' : 'min-h-[72px]',
                // Fill a dragged height rather than sit at six rows inside it.
                dragTall && 'h-full min-h-[34px]',
              )}
              onScroll={(event) => {
                if (highlightRef.current) highlightRef.current.scrollTop = event.currentTarget.scrollTop;
              }}
              aria-label={ariaLabel}
              spellCheck={false}
              value={text}
              onChange={(event) => {
                onChange(event.target.value);
                syncFxMention(event.target);
              }}
              onKeyUp={(event) => syncFxMention(event.currentTarget)}
              onClick={(event) => syncFxMention(event.currentTarget)}
              onSelect={(event) => syncFxMention(event.currentTarget)}
            />
          ) : (
            <PillInput
              ref={pillRef}
              value={text}
              onChange={onChange}
              onMentionChange={onMentionChange}
              ariaLabel={ariaLabel}
              nodeNames={nodeNames}
              lookup={lookup}
              stepManifests={pillManifests}
              bare
              compact={compact}
              multiline={!compact}
            />
          )}
        </div>
        {inlineToolbar}
        {bottomToolbar}
      </div>
      {hint && <p className="text-sm text-warn-ink">{hint}</p>}
      {fxMode && text.trim() !== '' && !text.includes('{{') && (
        // Typed code with no braces is sent as those characters: `40 + 2`
        // arrives as the text "40 + 2". Said where it happens, with the fix.
        <p
          className={cn(
            'flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-ink-3',
            frame === 'bare' && 'border-t border-line px-2.5 py-1',
          )}
        >
          <span>
            No <code className="font-mono text-ink-2">{'{{ }}'}</code>, so this is sent as plain
            text.
          </span>
          <button
            type="button"
            className="touch-target font-semibold text-brand-ink underline-offset-2 hover:underline"
            onClick={() => onChange(`{{ ${text.trim()} }}`)}
          >
            Wrap in {'{{ }}'}
          </button>
        </p>
      )}
      {!compact && fxMode && upstreamNames.length > 0 && (
        <p className="text-sm text-ink-3">
          Use data with <code className="font-mono text-ink-2">{'{{ }}'}</code> from{' '}
          {upstreamNames.join(' · ')}
        </p>
      )}
    </div>
  );
}

function ToolbarButtons({
  fxMode,
  onToggleFx,
  catalog,
  strategy,
  hasPickerData,
  contractsLoading,
  onWantContracts,
  onInsert,
  targetLabel,
  flowId,
  wantsDock,
  overlayHost,
  onDockOpenChange,
  pickerOpen,
  onPickerOpenChange,
  iconOnly = false,
}: {
  fxMode: boolean;
  onToggleFx: () => void;
  /** Already carrying the picker's own empty-state footer — see
   *  `pickerCatalog`. The raw one stays with the drop target. */
  catalog: Catalog;
  strategy: InsertStrategy;
  hasPickerData: boolean;
  contractsLoading: boolean;
  onWantContracts?: () => void;
  onInsert: (text: string) => void;
  targetLabel: string;
  flowId: string;
  wantsDock?: boolean;
  overlayHost?: HTMLElement | null;
  onDockOpenChange?: (open: boolean) => void;
  pickerOpen: boolean;
  onPickerOpenChange: (open: boolean) => void;
  iconOnly?: boolean;
}) {
  const fxSwitchId = useId();

  return (
    <>
      {/* The word, not just the glyph. This is the control that swaps a
          labelled reference pill for the raw engine dialect
          (`{{ $node("id").json["x"] }}`), which is exactly the text a Code
          author then can't reconcile with `inputs["x"]` — and a tablet has no
          hover title to explain it. Same argument, same shape as `CodePane`'s
          "As code" toggle. Icon-only rows (inline-end toolbars, one line tall)
          have no room for it and keep the glyph plus its `aria-label`. */}
      {iconOnly ? (
        <button
          type="button"
          aria-pressed={fxMode}
          aria-label="Edit as expression"
          title="Edit as expression — code goes inside {{ }}"
          onClick={onToggleFx}
          className={cn(
            'touch-target flex size-7 items-center justify-center rounded-sm font-mono text-xs font-semibold italic',
            fxMode ? 'bg-brand-soft text-brand-ink' : 'text-ink-2 hover:bg-surface-2',
          )}
        >
          ƒx
        </button>
      ) : (
        /* A switch, not a pressed button — this is a two-state view mode that
           stays on until you turn it off, and the mock draws it as one. The
           icon-only row above keeps the button: a switch needs its label to
           mean anything, and that row is one line tall with no room for one. */
        <span className="flex items-center gap-1.5 px-1 py-0.5">
          <Switch
            id={fxSwitchId}
            checked={fxMode}
            onCheckedChange={onToggleFx}
            aria-label="Edit as expression"
          />
          {/* `Label variant="row"`, not a hand-rolled label element: the
              words are the proposition the switch turns on, and the design
              system has exactly one treatment for that. */}
          <Label
            variant="row"
            htmlFor={fxSwitchId}
            className={cn(
              'cursor-pointer font-mono text-xs font-semibold',
              fxMode ? 'text-brand-ink' : 'text-ink-2',
            )}
          >
            <span className="italic">ƒx</span> As expression
          </Label>
        </span>
      )}
      {/* One picker, one name: `{ } Insert data`, the Code step's chip. The
          retired menu said "Use data from…" so a tap would not read as
          capturing the sample; the picker docks a catalogue of fields, which
          is the same act as inserting into code, so the wording is the same
          too. Icon-only rows keep the glyph and put the label in aria-label. */}
      {hasPickerData || !iconOnly ? (
        <InsertPicker
          flowId={flowId}
          catalog={catalog}
          strategy={strategy}
          onInsert={onInsert}
          onWantData={onWantContracts}
          loading={contractsLoading}
          targetLabel={targetLabel}
          triggerVariant={iconOnly ? 'icon' : 'chip'}
          wantsDock={wantsDock}
          overlayHost={overlayHost}
          onDockOpenChange={onDockOpenChange}
          open={pickerOpen}
          onOpenChange={onPickerOpenChange}
        />
      ) : null}
    </>
  );
}

/** `{{ … }}` spans, and a trailing `{{` that never closes. */
const FX_SEGMENT = /(\{\{[\s\S]*?\}\}|\{\{[\s\S]*$)/;

/**
 * What ƒx mode evaluates, tinted behind the raw text: a `{{ }}` span is code,
 * everything else is sent as written, and the box used to draw both alike.
 *
 * A backdrop under a transparent textarea, laid out with the textarea's own
 * font, padding and wrapping. Its text is transparent too — it only paints
 * the tint — so the characters on screen are always the textarea's, and a
 * pixel of drift costs a misplaced tint, never unreadable text. An unclosed
 * `{{` tints to the end in the warning colour: that is the typo this catches.
 */
const FxHighlight = forwardRef<HTMLDivElement, { text: string; className?: string }>(
  function FxHighlight({ text, className }, ref) {
    const parts = text.split(FX_SEGMENT);
    return (
      <div
        ref={ref}
        aria-hidden
        data-testid="fx-highlight"
        className={cn(
          'pointer-events-none absolute inset-0 overflow-hidden px-2.5 font-mono text-sm leading-relaxed break-words whitespace-pre-wrap text-transparent',
          className,
        )}
      >
        {parts.map((part, index) =>
          part.startsWith('{{') ? (
            <mark
              key={index}
              data-unclosed={part.endsWith('}}') ? undefined : true}
              className={cn(
                'rounded-sm text-transparent',
                part.endsWith('}}') ? 'bg-brand-soft' : 'bg-warn-soft',
              )}
            >
              {part}
            </mark>
          ) : (
            part
          ),
        )}
        {/* A trailing newline in a textarea opens a line; in a div it does not. */}
        {text.endsWith('\n') && ' '}
      </div>
    );
  },
);
