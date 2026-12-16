/**
 * InsertPicker — the reusable core (design spec): one popover that turns
 * a `Catalog` and an `InsertStrategy` into a searchable, keyboard-complete,
 * starrable field list. Today's caller is the Code step's `{ } Insert data`
 * trigger; an expression field or a mapping table adopts it by writing
 * a `Catalog` and an `InsertStrategy` of their own — nothing in here knows
 * Code exists.
 *
 * **Three frames, one body**. `usePickerFrame` (`frame.ts`)
 * decides which, from the viewport width and the caller's own `wantsDock`
 * opt-in: `sheet` under 1024px (`InsertDataMenu`'s pattern, verbatim),
 * `dock` at 1280px and above when the caller opts in (Code step, ⌘E
 * workspace), `popover` everywhere else — including a 1280px window that
 * never opted in, which falls back to `popover` rather than sitting one frame
 * short of one it never asked for. All three wrap the same `PickerBody`: the
 * header/search/tabs/body/footer anatomy, the keyboard contract and the a11y
 * contract live there once, and only the chrome around it differs.
 *
 * **Samples and field names are rendered as text, never `innerHTML`** — they
 * carry run data, which is hostile input. Stated here because this is the
 * product's data picker and several other surfaces cite the rule by pointing at
 * it; it moved with the job when `InsertDataMenu` was retired.
 *
 *  (decided, option 2): a step the sandbox cannot read directly (`items`
 * only ever binds the immediate ancestor) still appears, dimmed, under a
 * "needs a row" label. Picking one of its fields inserts the same way and
 * also asks the caller (`onIndirectInsert`) to create the Input Data row that
 * makes the read real — visibly, with an Undo, never silently (`00-overview
 * .md`'s Route B objection is exactly a picker that writes `inputs['x']`
 * behind the author's back).
 */

import { ChevronRight, Copy, Ellipsis, MousePointerClick, Plus, Search, Star, X } from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { Button, Input, Menu, MenuContent, MenuItem, MenuTrigger, Popover, PopoverContent, PopoverTrigger, Skeleton, Tabs, TabsList, TabsTrigger } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { DOCK_WIDTH_PX, FLOAT_BOTTOM_CLASS, FLOAT_TOP_CLASS } from '../steppanel/inspector-layout';
import { NodeIcon } from '../canvas/node-icons';
import { tileFor, tileStyle } from '../canvas/tiles';
import { FIELD_DRAG_MIME, fieldDragKey, type Catalog, type CatalogField, type CatalogStep } from './catalog';
import {
  pushRecentField,
  readFavoriteFields,
  readRecentFields,
  toggleFavoriteField,
  type FieldRef,
} from './field-prefs';
import { useDockSlot } from './dock-slot';
import { useMediaMatches, usePickerFrame } from './frame';
import type { RowType } from '../params/schema-rows';
import { TYPE_META, TypeGlyph } from '../params/schema-types';
import { commitField, type InsertSideEffect, type InsertStrategy } from './insert-strategy';

/** Over this many fields, a step's group starts collapsed (the design spec's
 *  `autoCollapse` prop, the mock's own default). */
const AUTO_COLLAPSE_DEFAULT = 5;

/** Three tabs in a popover's width — see the note at the `TabsList` below. */
const PICKER_TAB_CLASS =
  'min-w-0 flex-1 justify-center gap-1 px-1.5 py-1.5 text-xs font-semibold whitespace-nowrap';

type PickerTab = 'all' | 'recent' | 'saved';

interface Row {
  step: CatalogStep;
  field: CatalogField;
}

function fieldRef(row: Row): FieldRef {
  return { stepId: row.step.id, fieldId: row.field.id };
}

function fieldRefKey(ref: FieldRef): string {
  return `${ref.stepId}::${ref.fieldId}`;
}

/** Every (step, field) pair in catalogue order — the "All" tab's rows before
 *  search or collapse are applied. */
function flattenCatalog(catalog: Catalog): Row[] {
  const rows: Row[] = [];
  for (const step of catalog.steps) {
    for (const field of step.fields) rows.push({ step, field });
  }
  return rows;
}

/** Field label, path **and step name** — the mock's filter does all three,
 *  and keeping it is why searching "email" finds `set_1.email` and
 *  `trigger.body.email` together (design spec, search). */
function matchesQuery(row: Row, needle: string): boolean {
  if (!needle) return true;
  return (
    row.field.label.toLowerCase().includes(needle) ||
    row.field.path.toLowerCase().includes(needle) ||
    row.step.name.toLowerCase().includes(needle)
  );
}

export interface InsertPickerProps {
  /** Scopes recents/favourites (`field-prefs.ts`) — a per-flow, not per-user,
   *  preference. */
  flowId: string;
  catalog: Catalog;
  strategy: InsertStrategy;
  /** What lands at the caret. The picker never formats the text itself — see
   *  `insert-strategy.ts`'s header. */
  onInsert: (text: string) => void;
  /** Option 2: fired alongside `onInsert` when the picked field came
   *  from a step the sandbox cannot read directly. The caller creates the
   *  visible Input Data row (and its own Undo) — the picker only names what
   *  the row should carry. */
  onIndirectInsert?: (args: { field: CatalogField; step: CatalogStep; sideEffect: InsertSideEffect }) => void;
  /** Fired the first time the popover opens — the panel's contract fetch is
   *  lazy, so this is what makes an unfetched step's fields arrive at all. */
  onWantData?: () => void;
  /** Puts focus back in the editor caret after a pick, and on close.
   *  `insertAtCursor` already focuses during `onInsert`, but a dock/sheet
   *  click leaves focus on the picker row, and an indirect insert re-renders
   *  Inputs — both would otherwise steal the caret the author is typing at. */
  onReturnFocus?: () => void;
  /** The trigger's own wording and shape. Defaults are the product's one
   *  `{ } Insert data` chip — Code and every expression field share them.
   *
   *  `bare` drops the border for a toolbar that already draws its own box;
   *  `icon` keeps the glyph alone for a one-line row, with the label in
   *  `aria-label`. */
  /** True while the catalogue's fields are still being fetched. An empty group
   *  otherwise says "nothing is known about this step's output yet", which is
   *  a *lie* for the two seconds a contract is in flight — and the fetch is
   *  lazy (it starts when the picker opens), so those two seconds are exactly
   *  when someone is looking at it. */
  loading?: boolean;
  triggerLabel?: string;
  triggerGlyph?: string;
  triggerVariant?: 'chip' | 'bare' | 'icon';
  /** What the insert lands in — "Field value 1", "URL", the row's own name.
   *  Printed in the header ("Drops into **Field value 1**") in place of the
   *  strategy's generic verb.
   *
   *  Load-bearing rather than decoration, and `insert-target.tsx` already
   *  argues why for the Input card: the failure mode a picker opened from a
   *  card has is *silent insertion* — text appearing in a field you were not
   *  looking at. Naming the destination before you commit makes it a choice.
   *  Omitted by a caller whose target is unambiguous because the picker is
   *  inside it (the Code editor), which keeps the verb. */
  targetLabel?: string;
  /** The mock's `autoCollapse` prop. */
  autoCollapseOver?: number;
  /** Design spec: opt into the `dock` frame at ≥1280px — "Code step and
   *  the ⌘E workspace only." Every other caller omits this (or passes
   *  `false`) and stays on `popover`/`sheet` whatever the window is. Off by
   *  default, per the plan's Risks note: shipping the popover and sheet does
   *  not depend on this ever being `true`. */
  wantsDock?: boolean;
  /** Where the `dock` frame portals to — the editor grid's own mount point
   *  (`FlowCanvas`'s `overlayHost`), so the dock inherits `--inspector-w` and
   *  positions against the same box the inspector card floats in. Without one
   *  the `dock` frame is unreachable: `wantsDock` is ignored and the picker
   *  renders as a popover instead, so a caller that opts in before wiring
   *  this up degrades rather than breaking. */
  overlayHost?: HTMLElement | null;
  /** Told whenever the `dock` frame's own open/closed state changes — never
   *  fired by `popover`/`sheet`. The canvas offset the dock costs
   *  (`insertPickerDockInsetPx`, `inspector-layout.ts`) only applies while the
   *  dock is actually open, and only the picker knows that. */
  onDockOpenChange?: (open: boolean) => void;
  /** Controlled open. Omit both this and `onOpenChange` and the trigger owns
   *  the state, which is every caller that only has the `{ } Insert data`
   *  chip. Expression fields pass these so typing `@` can open the same pane
   *  the chip does, without a second picker. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
}

/** A group heading with its binding beside it, styled by category. Reused
 *  across `PickerBody`'s three tabs — Recent/Saved are the same accordions,
 *  just over a smaller row set. */
function StepGroup({
  step,
  fields,
  expanded,
  onToggle,
  searching,
  highlightedId,
  activeDescendantId,
  favSet,
  strategy,
  onPick,
  onToggleFavorite,
  pointerFine,
  onRequestClose,
  loading,
  flat,
}: {
  step: CatalogStep;
  fields: CatalogField[];
  expanded: boolean;
  onToggle: () => void;
  searching: boolean;
  highlightedId: string | null;
  activeDescendantId: (row: Row) => string;
  favSet: Set<string>;
  strategy: InsertStrategy;
  onPick: (row: Row, keepOpen: boolean) => void;
  onToggleFavorite: (row: Row) => void;
  pointerFine: boolean;
  onRequestClose: () => void;
  loading: boolean;
  /** The picker laid flat in the workbench's Input pane. */
  flat?: FlatRows;
}) {
  const tile = tileFor(step.manifest);
  return (
    <div role="group" aria-label={step.name} className="border-t border-line first:border-t-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        disabled={searching}
        title={!step.direct ? `${step.name} — needs an Input Data row to reach` : undefined}
        style={{ borderLeftColor: tile.ink, backgroundColor: tile.soft }}
        className={cn(
          'touch-row flex w-full items-center gap-2 border-l-4 px-2.5 py-1.5 text-left',
          !step.direct && 'opacity-70',
        )}
      >
        <span
          style={tileStyle(tile)}
          className="flex size-[26px] shrink-0 items-center justify-center rounded-md"
        >
          {/* `CatalogStep.manifest` is `Pick<NodeManifest, 'category' | 'kind'>`
              (catalog.ts's own documented correction) — no `name` to look up a
              per-type icon by, so this always resolves through the category
              fallback `NodeIcon` already has. Category is what the tile's
              colour carries too, so the two read as one picture. */}
          <NodeIcon type="" manifest={step.manifest} size={16} />
        </span>
        {/* The name is what tells two groups apart — `find · main` and
            `find · none` are one step's two ports — so it keeps its width and
            the kind label gives way first. */}
        <span
          title={step.name}
          className="max-w-full shrink-0 truncate font-mono text-sm font-semibold text-ink"
        >
          {step.name}
        </span>
        {!step.direct && (
          <span className="shrink-0 rounded-full bg-surface px-1.5 py-0.5 text-xs font-bold tracking-wide text-ink-3 uppercase">
            needs a row
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-right text-xs text-ink-3" title={step.kindLabel}>
          {step.kindLabel}
        </span>
        <span className="shrink-0 text-xs tabular-nums text-ink-3">{fields.length}</span>
        <ChevronRight
          aria-hidden
          className={cn('size-3.5 shrink-0 text-ink-3 transition-transform', expanded && 'rotate-90')}
        />
      </button>
      {expanded &&
        /* A group carrying its own `emptyState` has a final answer already —
           it is not waiting on a fetch (the flow's variables are read from the
           draft), so a skeleton over it would be a spinner for something that
           will never arrive. */
        (fields.length === 0 && loading && !step.emptyState ? (
          <div className="flex flex-col gap-1.5 px-3 py-2.5" aria-label={`Loading ${step.name}'s fields`}>
            <Skeleton className="h-3 w-2/3" />
            <Skeleton className="h-3 w-1/2" />
          </div>
        ) : fields.length === 0 ? (
          // A step with nothing to search only renders at all outside a
          // search (`PickerBody`'s `stepsForTab`) — while searching, a step
          // with no *matching* field is dropped rather than shown empty, so
          // this is always the "genuinely nothing known" case.
          step.emptyState?.card ? (
            <div className="mx-3 my-2 flex flex-col items-start gap-2 rounded-md border border-dashed border-line-2 px-3 py-3 text-sm text-ink-2">
              <span>{step.emptyState.text}</span>
              {step.emptyState.action && (
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    onRequestClose();
                    step.emptyState!.action!.onSelect();
                  }}
                  icon={<Plus className="size-4" aria-hidden />}
                >
                  {step.emptyState.action.label}
                </Button>
              )}
            </div>
          ) : (
          <PickerEmpty>
            {step.emptyState?.text ??
              `Nothing is known about ${step.name}'s output yet. Run the flow, pin some data, or describe its shape.`}
            {step.emptyState?.action && (
              <button
                type="button"
                onClick={() => {
                  onRequestClose();
                  step.emptyState!.action!.onSelect();
                }}
                className="touch-target mt-1 block font-semibold text-brand-ink underline underline-offset-2"
              >
                {step.emptyState.action.label}
              </button>
            )}
          </PickerEmpty>
          )
        ) : (
          fields.map((field) => {
            const row: Row = { step, field };
            const id = activeDescendantId(row);
            return (
              <FieldRow
                key={field.id}
                id={id}
                row={row}
                highlighted={highlightedId === id}
                favorite={favSet.has(fieldRefKey(fieldRef(row)))}
                strategy={strategy}
                onPick={() => onPick(row, false)}
                onToggleFavorite={() => onToggleFavorite(row)}
                pointerFine={pointerFine}
                flat={flat}
              />
            );
          })
        ))}
    </div>
  );
}

/** A catalogue type as the schema glyph reads it: the same marker the Output
 *  pane and the schema editor draw, so a field looks alike on both sides. */
function rowType(type: string): RowType {
  return type in TYPE_META ? (type as RowType) : 'any';
}

/** One insertable row: drag dot (fine pointers only), type glyph, label at
 *  `depth × 16px`, type word, sample (only when `step.live`), star. */
function FieldRow({
  id,
  row,
  highlighted,
  favorite,
  strategy,
  onPick,
  onToggleFavorite,
  pointerFine,
  flat,
}: {
  id: string;
  row: Row;
  highlighted: boolean;
  favorite: boolean;
  strategy: InsertStrategy;
  onPick: () => void;
  onToggleFavorite: () => void;
  pointerFine: boolean;
  flat?: FlatRows;
}) {
  const { step, field } = row;
  const committed = commitField(step, field, strategy);
  const spelled = committed?.text ?? strategy.spell(field, step);
  // Design spec: `draggable` only under `(pointer: fine)` — no feature is
  // drag-only, so a coarse pointer simply never sees the attribute rather
  // than seeing a drag it cannot start. `dataTransfer` carries the same
  // `stepId::fieldId` key `resolveFieldDragKey` reads back, plus `spelled` —
  // the exact string `commitField` gave `onPick` too — as the `text/plain`
  // fallback for a drop outside the editor.
  const onDragStart = (event: React.DragEvent) => {
    event.dataTransfer.setData(FIELD_DRAG_MIME, fieldDragKey(step.id, field.id));
    event.dataTransfer.setData('text/plain', spelled);
    event.dataTransfer.effectAllowed = 'copy';
  };
  return (
    <div
      id={id}
      role="option"
      aria-selected={highlighted}
      draggable={pointerFine}
      onDragStart={pointerFine ? onDragStart : undefined}
      className={cn(
        'touch-row group flex w-full items-center gap-2 py-[7px] pr-1.5 pl-2.5 text-left',
        highlighted ? 'bg-brand-soft' : 'hover:bg-surface-2',
      )}
    >
      <span aria-hidden className="fine-pointer-flex size-3 shrink-0 items-center justify-center text-ink-3">
        ⠿
      </span>
      {flat ? (
        <FlatFieldRow
          field={field}
          live={step.live}
          spelled={spelled}
          favorite={favorite}
          targetLabel={flat.targetLabel}
          onPick={onPick}
          onToggleFavorite={onToggleFavorite}
        />
      ) : (
      <>
      <button
        type="button"
        onClick={onPick}
        title={`Insert ${spelled}`}
        style={{ paddingLeft: field.depth * 16 }}
        className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 text-left"
      >
        {/* The type glyph: decorative shorthand, `aria-hidden` — the
            full type word right after it is what carries the meaning. */}
        <TypeGlyph type={rowType(field.type)} compact className="self-center" />
        <span className="min-w-0 truncate font-mono text-sm font-medium text-ink">{field.label}</span>
        <span className="shrink-0 text-xs text-ink-3">{field.type}</span>
        {step.live && field.sample != null && field.sample !== '' && (
          <span className="ml-auto max-w-[40%] truncate font-mono text-xs text-ink-3">
            {field.sample}
          </span>
        )}
      </button>
      <button
        type="button"
        onClick={(event) => {
          event.stopPropagation();
          onToggleFavorite();
        }}
        title={favorite ? 'Remove from Saved' : 'Save this field'}
        aria-label={favorite ? `Remove ${field.label} from Saved` : `Save ${field.label}`}
        aria-pressed={favorite}
        className="touch-target shrink-0 rounded-sm p-1 text-ink-3 hover:bg-surface-2 hover:text-ink-2"
      >
        <Star className={cn('size-3.5', favorite && 'fill-brand-ink text-brand-ink')} aria-hidden />
      </button>
      </>
      )}
    </div>
  );
}

/** What the flat picker needs to fill its rows' menus. */
interface FlatRows {
  /** The Settings field a click inserts into, when one holds the caret. */
  targetLabel?: string;
}

/** Workbench redesign: one field on one line — glyph, name, the type in
 *  words ("Text"), the value — with its verbs behind ⋯ (Save, Copy reference,
 *  Insert into the focused field) instead of a star on every row. A saved
 *  field still shows a filled star beside its name. The row itself still
 *  inserts (or copies) on click and still drags. */
function FlatFieldRow({
  field,
  live,
  spelled,
  favorite,
  targetLabel,
  onPick,
  onToggleFavorite,
}: {
  field: CatalogField;
  live?: boolean;
  spelled: string;
  favorite: boolean;
  targetLabel?: string;
  onPick: () => void;
  onToggleFavorite: () => void;
}) {
  const type = rowType(field.type);
  return (
    <>
      <button
        type="button"
        onClick={onPick}
        title={targetLabel ? `Insert ${spelled} into ${targetLabel}` : `Copy ${spelled}`}
        style={{ paddingLeft: field.depth * 16 }}
        className="flex min-w-0 flex-1 items-center gap-2 whitespace-nowrap text-left"
      >
        <TypeGlyph type={type} compact className="self-center" />
        <span className="min-w-0 shrink truncate font-mono text-sm font-medium text-ink">{field.label}</span>
        {favorite && (
          <Star className="size-3.5 shrink-0 fill-brand-ink text-brand-ink" aria-label="Saved" />
        )}
        <span className="shrink-0 text-sm text-ink-3">{TYPE_META[type].label}</span>
        {live && field.sample != null && field.sample !== '' && (
          <span className="ml-auto min-w-0 max-w-[40%] truncate font-mono text-sm text-ink-3">
            {field.sample}
          </span>
        )}
      </button>
      <Menu>
        <MenuTrigger asChild>
          <button
            type="button"
            aria-label={`More for ${field.label}`}
            className="touch-target shrink-0 rounded-sm p-1 text-ink-3 hover:bg-surface-2 hover:text-ink-2"
            onClick={(event) => event.stopPropagation()}
          >
            <Ellipsis className="size-4" aria-hidden />
          </button>
        </MenuTrigger>
        <MenuContent align="end">
          <MenuItem
            icon={<Star className={cn('size-4', favorite && 'fill-current')} aria-hidden />}
            onSelect={onToggleFavorite}
          >
            {favorite ? 'Remove from Saved' : 'Save this field'}
          </MenuItem>
          <MenuItem
            icon={<Copy className="size-4" aria-hidden />}
            onSelect={() => void navigator.clipboard?.writeText(spelled)}
          >
            Copy reference
          </MenuItem>
          <MenuItem
            icon={<MousePointerClick className="size-4" aria-hidden />}
            disabled={!targetLabel}
            onSelect={onPick}
          >
            {targetLabel ? `Insert into ${targetLabel}` : 'Insert into a field (click one in Settings first)'}
          </MenuItem>
        </MenuContent>
      </Menu>
    </>
  );
}

/** Warn, don't hide (the rule, carried into every empty state here): each
 *  one names the way out, never just the absence. */
function PickerEmpty({ children }: { children: React.ReactNode }) {
  return <p className="px-3 py-2 text-sm text-ink-3">{children}</p>;
}

function PickerBody({
  flowId,
  catalog,
  strategy,
  onInsert,
  onIndirectInsert,
  onReturnFocus,
  targetLabel,
  loading,
  autoCollapseOver,
  searchRef,
  onRequestClose,
  pointerFine,
  fillHeight,
  hideHeader = false,
  onPickField,
}: {
  flowId: string;
  catalog: Catalog;
  strategy: InsertStrategy;
  onInsert: (text: string) => void;
  onIndirectInsert?: InsertPickerProps['onIndirectInsert'];
  onReturnFocus?: InsertPickerProps['onReturnFocus'];
  targetLabel?: string;
  loading: boolean;
  autoCollapseOver: number;
  searchRef: React.RefObject<HTMLInputElement | null>;
  onRequestClose: () => void;
  pointerFine: boolean;
  /** The dock (and sheet) give the body a definite height. Without this the
   *  list caps itself at 360px — sized for the popover — and the snippet
   *  footer sits in the middle of a tall empty column. */
  fillHeight: boolean;
  /** The inline frame: its host pane already says what it is and is never
   *  closed, so the "Insert data · ✕" row would be chrome about nothing. */
  hideHeader?: boolean;
  /** Offered the picked field first; true means it was inserted, spelled by
   *  the receiving field's own catalogue, and `onInsert` is skipped. */
  onPickField?: (step: CatalogStep, field: CatalogField) => boolean;
}) {
  const [query, setQuery] = useState('');
  const [tab, setTab] = useState<PickerTab>('all');
  const [highlight, setHighlight] = useState(0);
  const [manualExpanded, setManualExpanded] = useState<Record<string, boolean>>({});
  const [recents, setRecents] = useState<FieldRef[]>(() => readRecentFields(flowId));
  const [favs, setFavs] = useState<FieldRef[]>(() => readFavoriteFields(flowId));

  const needle = query.trim().toLowerCase();
  const searching = needle.length > 0;

  const allRows = useMemo(() => flattenCatalog(catalog), [catalog]);
  const favSet = useMemo(() => new Set(favs.map(fieldRefKey)), [favs]);
  const totalFieldCount = allRows.length;

  const recentRows = useMemo(
    () =>
      recents
        .map((ref) => allRows.find((row) => row.step.id === ref.stepId && row.field.id === ref.fieldId))
        .filter((row): row is Row => row !== undefined),
    [recents, allRows],
  );
  const savedRows = useMemo(
    () => allRows.filter((row) => favSet.has(fieldRefKey(fieldRef(row)))),
    [allRows, favSet],
  );

  const rowsForTab = tab === 'recent' ? recentRows : tab === 'saved' ? savedRows : allRows;
  const filteredRows = useMemo(
    () => rowsForTab.filter((row) => matchesQuery(row, needle)),
    [rowsForTab, needle],
  );

  const fieldsByStep = useMemo(() => {
    const map = new Map<string, CatalogField[]>();
    for (const row of filteredRows) {
      const list = map.get(row.step.id);
      if (list) list.push(row.field);
      else map.set(row.step.id, [row.field]);
    }
    return map;
  }, [filteredRows]);

  // Step order preserved from the catalogue (recency order inside Recent is
  // carried by the *rows* the caller resolves elsewhere if it ever needs the
  // flat form — the accordion itself always reads top to bottom by step, the
  // same shape as All and Saved, so one component draws all three tabs).
  const stepsForTab = useMemo(() => {
    const present = new Set(filteredRows.map((row) => row.step.id));
    return catalog.steps.filter((step) => present.has(step.id) || (tab === 'all' && !searching));
  }, [catalog.steps, filteredRows, tab, searching]);

  // A picker that opens with every group shut reads as empty, not organized
  // — the failure mode is real once a step's fields outnumber
  // `autoCollapseOver` for *every* step in the tab (a flow talking to real
  // APIs, not the toy fixtures `autoCollapseOver` was sized against). When
  // that happens, the first oversized group opens anyway: one *field list*
  // visible is the floor.
  //
  // Empty groups (0 fields) still expand so their warn-don't-hide copy is
  // on screen, but they do not count as that floor. A flow with no
  // variables yet would otherwise "already be open" and keep every real
  // API group collapsed — the picker then looks like it only contains
  // "This flow declares no variables yet."
  //
  // `autoCollapseOver={0}` opts out of the floor: the Input pane asks for
  // every group to start shut, a list of step names to pick from.
  const anySmallOpen = useMemo(
    () =>
      stepsForTab.some((step) => {
        const n = (fieldsByStep.get(step.id) ?? []).length;
        return n > 0 && n <= autoCollapseOver;
      }),
    [stepsForTab, fieldsByStep, autoCollapseOver],
  );
  const firstOversizedId = useMemo(() => {
    if (anySmallOpen || autoCollapseOver === 0) return null;
    return (
      stepsForTab.find((step) => (fieldsByStep.get(step.id) ?? []).length > autoCollapseOver)?.id ??
      null
    );
  }, [anySmallOpen, stepsForTab, fieldsByStep, autoCollapseOver]);

  const isExpanded = (step: CatalogStep, fieldCount: number): boolean => {
    if (searching) return true;
    if (manualExpanded[step.id] !== undefined) return manualExpanded[step.id]!;
    if (fieldCount <= autoCollapseOver) return true;
    return step.id === firstOversizedId;
  };

  const visibleRows = useMemo(() => {
    const out: Row[] = [];
    for (const step of stepsForTab) {
      const fields = fieldsByStep.get(step.id) ?? [];
      if (!isExpanded(step, fields.length)) continue;
      out.push(...fields.map((field) => ({ step, field })));
    }
    return out;
  }, [stepsForTab, fieldsByStep, manualExpanded, searching, autoCollapseOver, firstOversizedId]);

  useEffect(() => {
    setHighlight(0);
  }, [query, tab]);

  const rowId = (row: Row) => `insert-picker-row-${row.step.id}::${row.field.id}`;
  // A popover opens with the search focused, so its keyboard row is live and
  // shown. Laid flat in a pane (no header), nothing has focus until you reach
  // in, and a lit first row there reads as a choice nobody made: the row is
  // shown while the search box (whose arrows move it) has focus.
  const [focusWithin, setFocusWithin] = useState(false);
  const highlightedRow = visibleRows[highlight] ?? null;
  const highlightedId =
    highlightedRow && (!hideHeader || focusWithin) ? rowId(highlightedRow) : null;

  const commit = (row: Row) => {
    if (onPickField?.(row.step, row.field)) {
      setRecents(pushRecentField(flowId, fieldRef(row)));
      return;
    }
    const result = commitField(row.step, row.field, strategy);
    if (!result) return;
    onInsert(result.text);
    if (result.sideEffect) {
      onIndirectInsert?.({ field: row.field, step: row.step, sideEffect: result.sideEffect });
    }
    setRecents(pushRecentField(flowId, fieldRef(row)));
    // The click that committed this lived in the picker (dock, sheet, or
    // popover), so the caret is no longer in the editor. `insertAtCursor`
    // focuses during `onInsert`, but an indirect row then re-renders Inputs
    // and that paint can steal it back — restore after the frame.
    requestAnimationFrame(() => onReturnFocus?.());
  };

  const pick = (row: Row, keepOpen: boolean) => {
    commit(row);
    if (!keepOpen) onRequestClose();
  };

  const toggleFavorite = (row: Row) => {
    toggleFavoriteField(flowId, fieldRef(row));
    setFavs(readFavoriteFields(flowId));
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === '/' && document.activeElement !== searchRef.current) {
      event.preventDefault();
      searchRef.current?.focus();
      return;
    }
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setHighlight((current) => Math.min(current + 1, Math.max(visibleRows.length - 1, 0)));
      return;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      setHighlight((current) => Math.max(current - 1, 0));
      return;
    }
    if (event.key === 'Enter') {
      if (!highlightedRow) return;
      event.preventDefault();
      pick(highlightedRow, event.metaKey || event.ctrlKey);
    }
  };

  const tabCount = (rows: Row[]) => rows.length;

  return (
    <div
      onKeyDown={onKeyDown}
      onFocus={(event) => setFocusWithin(event.target === searchRef.current)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocusWithin(false);
      }}
      className={cn('flex min-h-0 flex-col', fillHeight && 'flex-1')}
    >
      {!hideHeader && (
      <div className="flex shrink-0 items-center gap-2 border-b border-line px-3 py-2">
        <span className="flex size-6 shrink-0 items-center justify-center rounded-sm bg-surface-2 font-mono text-xs font-bold text-ink-2" aria-hidden>
          {'{ }'}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-ink">Insert data</p>
          <p className="truncate text-xs text-ink-3">
            {targetLabel ? (
              <>
                Drops into <span className="font-semibold text-ink-2">{targetLabel}</span>
              </>
            ) : (
              strategy.verb
            )}
          </p>
        </div>
        <button
          type="button"
          onClick={onRequestClose}
          aria-label="Close"
          className="touch-target shrink-0 rounded-sm p-1 text-ink-3 hover:bg-surface-2 hover:text-ink"
        >
          <X className="size-4" aria-hidden />
        </button>
      </div>
      )}

      {totalFieldCount > 0 && (
        <div className="shrink-0 border-b border-line px-2 py-2">
          <div className="relative">
            <Search
              aria-hidden
              className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-ink-3"
            />
            <Input
              ref={searchRef}
              aria-label="Search fields"
              placeholder="Search fields"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              className="touch-target h-11 pr-8 pl-8 text-sm"
            />
            <kbd
              aria-hidden
              className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 rounded-sm border border-line-2 bg-surface-2 px-1 text-xs text-ink-3"
            >
              /
            </kbd>
          </div>
        </div>
      )}

      <div className="shrink-0 px-2 pt-2">
        <Tabs value={tab} onValueChange={(next) => setTab(next as PickerTab)}>
          {/* The segmented primitive is sized for a page: `min-w-[186px]` per
              trigger, which is right for two wide pills on a settings screen
              and impossible for three inside a 380px popover — or the 320px
              dock. Left alone they overflow into the list's `overflow-x-auto`
              and `★ Saved` simply is not there, with no scrollbar to suggest
              otherwise. Overridden here rather than in the primitive: the pages
              that want 186px are not wrong, this surface is just narrow. */}
          <TabsList variant="segmented" className="gap-1 p-1">
            <TabsTrigger value="all" className={PICKER_TAB_CLASS}>
              All {tabCount(allRows)}
            </TabsTrigger>
            <TabsTrigger value="recent" className={PICKER_TAB_CLASS}>
              Recent {tabCount(recentRows)}
            </TabsTrigger>
            <TabsTrigger value="saved" className={PICKER_TAB_CLASS}>
              ★ Saved {tabCount(savedRows)}
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </div>

      <div
        role="listbox"
        aria-label="Insertable fields"
        aria-activedescendant={highlightedId ?? undefined}
        className={cn(
          'min-h-0 overflow-y-auto py-1',
          fillHeight ? 'flex-1' : 'max-h-[360px]',
        )}
      >
        {tab === 'all' && catalog.steps.length === 0 ? (
          <PickerEmpty>Nothing is wired into this step yet, so it receives no items.</PickerEmpty>
        ) : tab === 'recent' && recentRows.length === 0 ? (
          <PickerEmpty>Fields you insert show up here.</PickerEmpty>
        ) : tab === 'saved' && savedRows.length === 0 ? (
          <PickerEmpty>Tap the star on any field to pin it.</PickerEmpty>
        ) : stepsForTab.length === 0 ? (
          <PickerEmpty>No matches for “{query}”.</PickerEmpty>
        ) : (
          stepsForTab.map((step) => (
            <StepGroup
              key={step.id}
              flat={hideHeader ? { targetLabel } : undefined}
              step={step}
              fields={fieldsByStep.get(step.id) ?? []}
              expanded={isExpanded(step, (fieldsByStep.get(step.id) ?? []).length)}
              onToggle={() =>
                setManualExpanded((current) => ({
                  ...current,
                  [step.id]: !isExpanded(step, (fieldsByStep.get(step.id) ?? []).length),
                }))
              }
              searching={searching}
              highlightedId={highlightedId}
              activeDescendantId={rowId}
              favSet={favSet}
              strategy={strategy}
              onPick={pick}
              onToggleFavorite={toggleFavorite}
              pointerFine={pointerFine}
              onRequestClose={onRequestClose}
              loading={loading}
            />
          ))
        )}
      </div>

      {catalog.snippets && catalog.snippets.length > 0 && (
        <div className="shrink-0 border-t border-line py-1">
          {catalog.snippets.map((snippet) => (
            <button
              key={snippet.id}
              type="button"
              onClick={() => {
                if (snippet.onSelect) {
                  onRequestClose();
                  snippet.onSelect();
                  return;
                }
                if (snippet.text != null) {
                  onInsert(snippet.text);
                  onRequestClose();
                }
              }}
              className="touch-row flex w-full items-center gap-1.5 px-3 py-[7px] text-left text-xs font-semibold text-brand-ink hover:bg-surface-2"
            >
              <span className="min-w-0 flex-1 truncate">{snippet.label}</span>
              <ChevronRight className="size-3.5 shrink-0" aria-hidden />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** The one trigger button, shared by all three frames — only what wraps it
 *  (`PopoverTrigger`, a sheet's own `onClick`, a dock's own `onClick`)
 *  differs. */
/**
 * The button that opens the picker.
 *
 * **Everything it does not name, it forwards.** In the `popover` frame this is
 * rendered inside Radix's `PopoverTrigger asChild`, which clones it with a ref
 * and a set of props (`aria-expanded`, `aria-haspopup`, `data-state`, its own
 * `onClick`) and expects them to land on a real element. A component that
 * destructures only what it recognizes drops the rest silently, and the failure
 * is quiet in exactly the wrong way: `onClick` happened to be a named prop, so
 * the popover still *opened*, while the ref Radix anchors and returns focus to,
 * and every attribute a screen reader needs to say the button controls a
 * popup, went nowhere. Found by probing the rendered DOM, not by a failing
 * test — no test asserted attributes nobody had noticed were missing.
 */
function PickerTrigger({
  open,
  verb,
  label,
  glyph,
  variant,
  className,
  ref,
  ...rest
}: {
  open: boolean;
  verb: string;
  label: string;
  glyph: string;
  variant: NonNullable<InsertPickerProps['triggerVariant']>;
  className?: string;
} & React.ComponentPropsWithRef<'button'>) {
  const icon = variant === 'icon';
  return (
    <button
      type="button"
      ref={ref}
      aria-label={label}
      title={verb}
      {...rest}
      className={cn(
        'touch-target inline-flex items-center gap-1 rounded-sm text-xs font-semibold',
        icon
          ? 'size-7 justify-center text-brand-ink hover:bg-brand-soft/60'
          : variant === 'bare'
            ? 'px-2 py-1 text-brand-ink hover:bg-brand-soft/60'
            : 'border px-1.5 py-0.5',
        variant === 'chip' &&
          (open
            ? 'border-transparent bg-brand-soft text-brand-ink'
            : 'border-line-2 text-brand-ink hover:bg-brand-soft/60'),
        variant !== 'chip' && open && 'bg-brand-soft',
        className,
      )}
    >
      <span aria-hidden>{glyph}</span>
      {!icon && label}
    </button>
  );
}

/**
 * The picker laid flat — no trigger, no popover, never closed. The Step
 * Workbench's Input pane is this: the same catalogue, search, Recent / Saved
 * tabs and draggable rows an `{ } Insert data` chip opens, so what a step can
 * read is on screen beside the fields that read it (n8n's input panel).
 * `onInsert` decides where a picked field goes; the pane routes it to the
 * Settings field that last held the caret.
 */
export function InsertPanel({
  flowId,
  catalog,
  strategy,
  onInsert,
  loading = false,
  targetLabel,
  onPickField,
}: Pick<InsertPickerProps, 'flowId' | 'catalog' | 'strategy' | 'onInsert' | 'loading' | 'targetLabel'> & {
  onPickField?: (step: CatalogStep, field: CatalogField) => boolean;
}) {
  const searchRef = useRef<HTMLInputElement | null>(null);
  const pointerFine = useMediaMatches('(pointer: fine)');
  return (
    <PickerBody
      flowId={flowId}
      catalog={catalog}
      strategy={strategy}
      onInsert={onInsert}
      targetLabel={targetLabel}
      loading={loading}
      autoCollapseOver={0}
      searchRef={searchRef}
      onRequestClose={() => undefined}
      pointerFine={pointerFine}
      fillHeight
      hideHeader
      onPickField={onPickField}
    />
  );
}

export function InsertPicker({
  flowId,
  catalog,
  strategy,
  onInsert,
  onIndirectInsert,
  onWantData,
  onReturnFocus,
  targetLabel,
  loading = false,
  triggerLabel = 'Insert data',
  triggerGlyph = '{ }',
  triggerVariant = 'chip',
  autoCollapseOver = AUTO_COLLAPSE_DEFAULT,
  wantsDock = false,
  overlayHost,
  onDockOpenChange,
  open: openProp,
  onOpenChange,
  className,
}: InsertPickerProps) {
  const controlled = openProp !== undefined;
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = controlled ? openProp : uncontrolledOpen;
  const searchRef = useRef<HTMLInputElement | null>(null);
  // Design spec: computed once here rather than per row — every
  // `FieldRow` in the tree reads the same answer, and one `matchMedia`
  // listener for the whole picker is cheaper than one per field.
  const pointerFine = useMediaMatches('(pointer: fine)');
  // A `dock` frame with nowhere to portal to degrades to `popover` rather
  // than rendering unreachable (see `overlayHost`'s own doc comment) — a
  // caller can opt in with `wantsDock` before it has threaded `overlayHost`
  // through and nothing breaks, it just doesn't dock yet.
  const resolvedFrame = usePickerFrame(wantsDock);
  const frame = resolvedFrame === 'dock' && !overlayHost ? 'popover' : resolvedFrame;
  /* Every dock lands in the same column, so two open at once are two identical
     panels stacked on each other. One holder at a time — see `dock-slot.tsx`.
     Keyed by `targetLabel` where there is one, because that is already required
     to be unique within a panel (`insert-target.tsx`: "two fields in one panel
     cannot share a label without already being ambiguous to a screen reader"),
     and by the flow otherwise, which is the single-trigger case. */
  const dockSlot = useDockSlot(targetLabel ?? flowId);

  const change = (next: boolean) => {
    // Claim in the same click as open, so the next render has `owned` already
    // — the original pattern, before `@` moved the claim into a layout effect.
    // The layout effect still covers the `@` path, which sets `open` from
    // outside without going through `change`.
    if (frame === 'dock') {
      if (next) dockSlot.claim();
      else dockSlot.release();
    }
    if (!controlled) setUncontrolledOpen(next);
    onOpenChange?.(next);
  };

  const wasOpen = useRef(false);
  useEffect(() => {
    if (open && !wasOpen.current) onWantData?.();
    wasOpen.current = open;
  }, [open, onWantData]);

  /* Claim in layout, before paint: an effect that claimed *after* paint would
     leave one frame where `open && !owned`, and the eviction effect below
     would fold this picker shut the moment `@` opened it. Uncontrolled clicks
     used to claim inside `change` for the same reason — one tick too late is
     a close, not a dock.
     `dockSlot` is a new object every render, so it must not be a dependency —
     cleanup would release and the next body would claim, forever, inside a
     provider. The functions live on refs; this effect only runs when `open`
     or `frame` actually changes. */
  const claimRef = useRef(dockSlot.claim);
  const releaseRef = useRef(dockSlot.release);
  claimRef.current = dockSlot.claim;
  releaseRef.current = dockSlot.release;
  useLayoutEffect(() => {
    if (frame !== 'dock') return;
    if (open) {
      claimRef.current();
      return () => releaseRef.current();
    }
    releaseRef.current();
  }, [open, frame]);

  /* Evicted: another trigger claimed the dock while this one was showing. Fold
     `open` back so this picker's trigger stops reading as pressed and a later
     click reopens it rather than toggling it shut. Controlled callers hear
     `onOpenChange(false)` — leaving `open` true would keep portalling a second
     dock on top of the one that just claimed.
     Vacant is not eviction. The frame between "open" and "claim" is `!owned`
     with nobody else holding the slot; closing on that would make every
     `{ } Insert data` click a no-op inside the panel's dock provider. */
  useEffect(() => {
    if (open && frame === 'dock' && !dockSlot.owned && !dockSlot.vacant) {
      if (!controlled) setUncontrolledOpen(false);
      onOpenChange?.(false);
    }
  }, [open, frame, dockSlot.owned, dockSlot.vacant, controlled, onOpenChange]);

  // Only the `dock` frame ever fires this — `popover`/`sheet` callers never
  // asked, and telling them "dock closed" on every mount would be a lie
  // about a frame they are not in.
  useEffect(() => {
    if (frame !== 'dock') return;
    onDockOpenChange?.(open);
    return () => onDockOpenChange?.(false);
  }, [frame, open, onDockOpenChange]);

  const body = (
    <PickerBody
      flowId={flowId}
      catalog={catalog}
      strategy={strategy}
      onInsert={onInsert}
      onIndirectInsert={onIndirectInsert}
      onReturnFocus={onReturnFocus}
      targetLabel={targetLabel}
      loading={loading}
      autoCollapseOver={autoCollapseOver}
      searchRef={searchRef}
      onRequestClose={() => change(false)}
      pointerFine={pointerFine}
      fillHeight={frame === 'dock' || frame === 'sheet'}
    />
  );

  if (frame === 'sheet') {
    // `InsertDataMenu`'s pattern, verbatim: a fixed backdrop-and-sheet
    // pair rendered inline (not through Radix), because the frame is the only
    // thing that differs and Radix's own anchoring is exactly what a tablet
    // cannot use here (design spec).
    return (
      <>
        <PickerTrigger
          open={open}
          verb={strategy.verb}
          label={triggerLabel}
          glyph={triggerGlyph}
          variant={triggerVariant}
          className={className}
          onClick={() => change(!open)}
        />
        {open && (
          <div className="fixed inset-0 z-50 flex flex-col justify-end">
            <button
              type="button"
              aria-label="Close the data picker"
              className="flex-1 bg-black/30"
              onClick={() => change(false)}
            />
            <div
              role="dialog"
              aria-label="Insert data"
              className="flex max-h-[70vh] flex-col overflow-hidden rounded-t-[16px] border-t border-line-2 bg-popover shadow-pop motion-safe:animate-[slideUp_200ms_ease-out]"
            >
              <div className="flex shrink-0 justify-center py-2">
                <span aria-hidden className="h-1 w-10 rounded-full bg-line-2" />
              </div>
              {body}
            </div>
          </div>
        )}
      </>
    );
  }

  if (frame === 'dock' && overlayHost) {
    // Portalled into the editor grid's own mount point (`FlowCanvas`'s
    // `overlayHost`), not `document.body`: `--inspector-w` is a custom
    // property set on the grid, and CSS custom properties inherit down the
    // DOM tree, not up it — a `document.body` portal would sit outside the
    // subtree that declares it and could never read it. `right:
    // var(--inspector-w)` lands the dock's own right edge exactly where the
    // inspector's floating *box* begins, which already leaves that box's own
    // `FLOAT_INSET_PX` of clear ground before the visible card starts — the
    // same gutter the card keeps on every other side, shared rather than
    // added to a second time (design spec: "sharing the `--inspector-w`
    // gutter logic"). `z-[70]`, one above the code workspace's own `z-[60]`
    // full-grid overlay (`CodeWorkspace.tsx`): the workspace is the other
    // opt-in caller, and while it is open its own `absolute inset-0` would
    // otherwise sit on top of the dock rather than under it.
    return (
      <>
        <PickerTrigger
          open={open}
          verb={strategy.verb}
          label={triggerLabel}
          glyph={triggerGlyph}
          variant={triggerVariant}
          className={className}
          onClick={() => change(!open)}
        />
        {open &&
          createPortal(
            <div
              role="region"
              aria-label="Insert data"
              className={cn(
                'pointer-events-auto absolute z-[70] flex min-h-0 flex-col overflow-hidden rounded-md border border-line-2 bg-popover shadow-pop',
                FLOAT_TOP_CLASS,
                FLOAT_BOTTOM_CLASS,
              )}
              style={{ right: 'var(--inspector-w)', width: DOCK_WIDTH_PX }}
            >
              {body}
            </div>,
            overlayHost,
          )}
      </>
    );
  }

  return (
    <Popover open={open} onOpenChange={change}>
      <PopoverTrigger asChild>
        <PickerTrigger
          open={open}
          verb={strategy.verb}
          label={triggerLabel}
          glyph={triggerGlyph}
          variant={triggerVariant}
          className={className}
        />
      </PopoverTrigger>
      <PopoverContent
        aria-label="Insert data"
        className="w-[380px] p-0"
        onCloseAutoFocus={(event) => {
          // No current caller supplies `onReturnFocus` (grep confirms it),
          // so unconditionally calling `preventDefault` here suppressed
          // Radix's own focus-restore-to-trigger behavior and replaced it
          // with a no-op — closing the popover dropped focus to `<body>`
          // instead of returning it to the trigger button. Only override
          // Radix's default when a caller actually wants to; otherwise let
          // it do what it already does correctly.
          if (onReturnFocus) {
            event.preventDefault();
            onReturnFocus();
          }
        }}
      >
        {body}
      </PopoverContent>
    </Popover>
  );
}
