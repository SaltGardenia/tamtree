/**
 * The Schema Builder: typed field rows where a raw JSON Schema
 * textarea used to be.
 *
 * The param behind it (`input_schema`, "Fields this trigger sends") has always
 * been the highest-value thing in the editor and the worst-served: it is what
 * lets every later step offer this trigger's fields *before it has ever
 * fired*, and the way to fill it in was to hand-write JSON Schema into a
 * textarea. Almost nobody does that, so almost nobody gets the payoff.
 *
 * Three surfaces, one value:
 * - **Fields** — name, type, required, example; nested fields for objects and
 *   for the elements of an array. Make's editor is the only good one in the
 *   market and this is that shape.
 * - **JSON** — the same schema as text, synced both ways. The escape hatch
 *   stays, because a developer pasting a schema they already have is a real
 *   path; it is just not the *primary* one, which is where Power Automate
 *   goes wrong.
 * - **Generate from sample** — paste a payload, get rows to review.
 *   Nulls become `any` rows and nothing is auto-required, which is the
 *   difference between a generated schema and a generated *guess presented as
 *   a promise* (`schema-rows.ts` carries the reasoning).
 *
 * Conversion lives in `schema-rows.ts` and is pure; this file is the surface.
 */

import { ArrowDown, ArrowUp, ChevronRight, Copy, CornerDownRight, MoreHorizontal, Text, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

import {
  ROW_TYPES,
  asSchemaObject,
  emptyRow,
  mergeImported,
  newRowId,
  rowsFromSample,
  rowsFromSchema,
  schemaFromRows,
  schemaText,
  type RowType,
  type SchemaRow,
} from './schema-rows';
import { SCHEMA_GHOST_INPUT_CLASS, TYPE_META, TypeGlyph } from './schema-types';
import {
  Button,
  CountChip,
  Input,
  Label,
  Menu,
  MenuCheckboxItem,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Textarea,
  Tooltip,
} from '../../components/ui';
import { cn } from '../../lib/ui/utils';

type Mode = 'fields' | 'json';

export interface SchemaBuilderProps {
  label: string;
  description?: string | null;
  /** The stored param value: a schema object, or raw text mid-edit. */
  value: unknown;
  /** Called with the schema object, or `undefined` when nothing is described. */
  onChange: (value: unknown) => void;
  /** Marks the param required in the label, as `FieldRow` does. */
  required?: boolean;
  /** The trigger's test data, by field name. When a field has a value here the
   *  example column shows *that*, read-only and labelled — because "example"
   *  and "test data" looked like two ways to do one thing, and only one of them
   *  ever reached a run. The free-text example stays editable only where there
   *  is no fixture to show. Top level only: a fixture's nested values are shown
   *  by the Test data card itself. */
  fixtureValues?: Record<string, unknown>;
  /** The paste-a-sample copy, for a schema that is not a trigger's payload —
   *  a crew's answer is something you want back, not something a sender
   *  sends. Omitted, the trigger wording stays. */
  sample?: SampleCopy;
  /** The answer layout: no label row of its own (the card above names it),
   *  the description first, the rows in a frame whose footer holds Add field,
   *  the paste-a-sample action and the JSON switch, and a dashed "No fields
   *  yet" in place of an open paste box — for an optional schema whose card
   *  should stay short until asked. */
  framed?: boolean;
}

export interface SampleCopy {
  prompt: string;
  placeholder: string;
  /** The button that opens the paste box. */
  action: string;
}

const TRIGGER_SAMPLE: SampleCopy = {
  prompt:
    'Paste one payload this trigger sends. Nothing is marked “always” for you — tick the fields you can count on after you’ve read the rows.',
  placeholder: '{\n  "email": "ada@example.com",\n  "seats": 3\n}',
  action: 'Generate from sample',
};

export function SchemaBuilder({
  label,
  description,
  value,
  onChange,
  required = false,
  fixtureValues,
  sample = TRIGGER_SAMPLE,
  framed = false,
}: SchemaBuilderProps) {
  const [mode, setMode] = useState<Mode>('fields');
  const [rows, setRows] = useState<SchemaRow[]>(() => rowsFromSchema(value));
  const [sampleOpen, setSampleOpen] = useState(false);
  // A sample that parsed but hasn't been applied yet — set once the
  // author clicks "Use these fields" with existing rows already in place, so
  // Replace/Merge can be asked instead of silently overwriting.
  const [pendingImport, setPendingImport] = useState<SchemaRow[] | null>(null);
  // What we last wrote out, so an external change (undo, a Composer edit, a
  // save round-trip) resyncs the rows but our own keystroke does not — that
  // would rebuild every row id mid-edit and steal focus.
  const ours = useRef<string>(JSON.stringify(asSchemaObject(value) ?? null));

  useEffect(() => {
    const incoming = JSON.stringify(asSchemaObject(value) ?? null);
    if (incoming === ours.current) return;
    ours.current = incoming;
    setRows(rowsFromSchema(value));
  }, [value]);

  const commit = (next: SchemaRow[]) => {
    setRows(next);
    const schema = schemaFromRows(next);
    ours.current = JSON.stringify(schema ?? null);
    onChange(schema);
  };

  const fieldCount = useMemo(() => countFields(rows), [rows]);
  const groupCount = useMemo(() => countGroups(rows), [rows]);

  const closeSample = () => {
    setSampleOpen(false);
    setPendingImport(null);
  };

  if (framed) {
    const addField = () => commit([...rows, emptyRow()]);
    const sampleToggle = (
      <button
        type="button"
        className="touch-target rounded-btn px-2 py-1.5 text-sm font-semibold text-brand-ink hover:bg-brand-soft"
        onClick={() => (sampleOpen ? closeSample() : setSampleOpen(true))}
      >
        {sampleOpen ? 'Cancel' : sample.action}
      </button>
    );
    const addButton = (
      <button
        type="button"
        className="touch-target rounded-btn border border-line-2 bg-surface px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
        onClick={addField}
      >
        + Add field
      </button>
    );
    const sampleBox =
      sampleOpen &&
      (pendingImport ? (
        <ImportReview
          existing={rows}
          incoming={pendingImport}
          onReplace={() => {
            commit(pendingImport);
            closeSample();
          }}
          onMerge={() => {
            commit(mergeImported(rows, pendingImport));
            closeSample();
          }}
          onBack={() => setPendingImport(null)}
        />
      ) : (
        <SampleImport
          copy={sample}
          onCancel={closeSample}
          onUseFields={(generated) => {
            if (rows.length === 0) {
              commit(generated);
              closeSample();
            } else {
              setPendingImport(generated);
            }
          }}
        />
      ));
    return (
      <div className="flex flex-col gap-2.5">
        {description && <p className="text-sm leading-relaxed text-ink-2">{description}</p>}
        {mode === 'json' ? (
          <>
            <JsonView value={value} onChange={onChange} />
            <button
              type="button"
              className="touch-target self-start rounded-btn px-2 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
              onClick={() => setMode('fields')}
            >
              Edit as fields
            </button>
          </>
        ) : rows.length === 0 ? (
          <div className="flex flex-col items-center gap-2.5 rounded-md border border-dashed border-line-2 bg-surface-2 p-4">
            <p className="text-sm text-ink-2">No fields yet.</p>
            <div className="flex flex-wrap justify-center gap-2">
              {addButton}
              {sampleToggle}
            </div>
            {sampleBox && <div className="w-full">{sampleBox}</div>}
          </div>
        ) : (
          <div className="flex flex-col overflow-hidden rounded-md border border-line">
            <div className="p-2.5">
              <RowList
                rows={rows}
                onChange={commit}
                depth={0}
                path=""
                fixtureValues={fixtureValues}
              />
            </div>
            <div className="flex flex-wrap items-center gap-2 border-t border-line bg-surface-2 px-2.5 py-2">
              {addButton}
              {sampleToggle}
              <button
                type="button"
                className="touch-target ml-auto rounded-btn px-2 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface"
                onClick={() => setMode('json')}
              >
                Edit as JSON
              </button>
            </div>
            {sampleBox && <div className="border-t border-line p-2.5">{sampleBox}</div>}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Label>
            {label}
            {required && <span className="ml-0.5 text-danger-ink">*</span>}
          </Label>
          {fieldCount > 0 && (
            <CountChip
              count={fieldCount}
              label={
                groupCount > 0
                  ? `field${fieldCount === 1 ? '' : 's'} · ${groupCount} group${groupCount === 1 ? '' : 's'}`
                  : `field${fieldCount === 1 ? '' : 's'}`
              }
            />
          )}
        </div>
        <div className="flex items-center gap-1" role="group" aria-label="Schema view">
          <ModeTab active={mode === 'fields'} onClick={() => setMode('fields')}>
            Fields
          </ModeTab>
          <ModeTab active={mode === 'json'} onClick={() => setMode('json')}>
            JSON
          </ModeTab>
        </div>
      </div>

      {mode === 'fields' ? (
        <div className="flex flex-col gap-2">
          {rows.length === 0 ? (
            <EmptySampleImport
              copy={sample}
              onUseFields={(generated) => commit(generated)}
              onAddManually={() => commit([...rows, emptyRow()])}
            />
          ) : (
            <>
              <RowList
                rows={rows}
                onChange={commit}
                depth={0}
                path=""
                fixtureValues={fixtureValues}
              />
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="touch-target rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
                  onClick={() => commit([...rows, emptyRow()])}
                >
                  + Add field
                </button>
                <button
                  type="button"
                  className="touch-target rounded-btn px-2 py-1.5 text-sm font-semibold text-brand-ink hover:bg-brand-soft"
                  onClick={() => (sampleOpen ? closeSample() : setSampleOpen(true))}
                >
                  {sampleOpen ? 'Cancel' : sample.action}
                </button>
              </div>
              {sampleOpen &&
                (pendingImport ? (
                  <ImportReview
                    existing={rows}
                    incoming={pendingImport}
                    onReplace={() => {
                      commit(pendingImport);
                      closeSample();
                    }}
                    onMerge={() => {
                      commit(mergeImported(rows, pendingImport));
                      closeSample();
                    }}
                    onBack={() => setPendingImport(null)}
                  />
                ) : (
                  <SampleImport
                    copy={sample}
                    onCancel={closeSample}
                    onUseFields={setPendingImport}
                  />
                ))}
            </>
          )}
        </div>
      ) : (
        <JsonView value={value} onChange={onChange} />
      )}

      {description && <p className="text-sm text-ink-3">{description}</p>}
    </div>
  );
}

function ModeTab({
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
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        'touch-target rounded-sm border px-2 py-1 text-sm font-semibold transition-colors',
        active
          ? 'border-brand-soft-2 bg-brand-soft text-brand-ink'
          : 'border-transparent text-ink-3 hover:bg-surface-2',
      )}
    >
      {children}
    </button>
  );
}

/** One level of rows, as field cards rather than the old
 *  five-controls-on-one-line. Top-level rows are individual cards; a group's
 *  children share one bordered box with dividers instead (the target
 *  render), so nesting reads as "these belong to the row above" rather than
 *  as ten more identical cards. */
function RowList({
  rows,
  onChange,
  depth,
  path,
  fixtureValues,
}: {
  fixtureValues?: Record<string, unknown>;
  rows: SchemaRow[];
  onChange: (rows: SchemaRow[]) => void;
  depth: number;
  path: string;
}) {
  const duplicates = duplicateNames(rows);

  const items = rows.map((row, index) => (
    <FieldRow
      key={row.id}
      row={row}
      fixture={fixtureValues ? fixtureValues[row.name.trim()] : undefined}
      clash={row.name.trim() !== '' && duplicates.has(row.name.trim())}
      depth={depth}
      path={path}
      index={index}
      isFirst={index === 0}
      isLast={index === rows.length - 1}
      onPatch={(next) => onChange(rows.map((r, i) => (i === index ? { ...r, ...next } : r)))}
      onDuplicate={() => {
        const clone = cloneRow(row);
        onChange([...rows.slice(0, index + 1), clone, ...rows.slice(index + 1)]);
      }}
      onRemove={() => onChange(rows.filter((_, i) => i !== index))}
      onMove={(direction) => {
        // Property order is `propertiesOf`'s plain-object insertion
        // order — swapping here is what a save then has to preserve, pinned
        // down in `schema-rows.test.ts` rather than trusted.
        const target = direction === 'up' ? index - 1 : index + 1;
        if (target < 0 || target >= rows.length) return;
        const next = [...rows];
        [next[index], next[target]] = [next[target], next[index]];
        onChange(next);
      }}
    />
  ));

  if (depth === 0) {
    // One bordered list — same shape as CompactSettingsList and the agent
    // attachment rows — not a stack of identical cards with a gap between each.
    return (
      <div className="divide-y divide-line overflow-hidden rounded-btn border border-line bg-surface">
        {items}
      </div>
    );
  }
  // Depth 3+: indentation stops growing — each level costs ~12px of a
  // 320px panel — and the group header above this list already carries the
  // breadcrumb `FieldRow` shows in its place.
  return <div className="divide-y divide-line rounded-btn border border-line bg-surface-2">{items}</div>;
}

/** One schema field row. Leaf fields pack name, example, type and actions onto
 *  one line; groups keep a second line for the collapsed summary. Top-level rows
 *  sit in the shared list box (`RowList`); nested rows divide inside their
 *  parent group. */
function FieldRow({
  row,
  fixture,
  clash,
  depth,
  path,
  index,
  isFirst,
  isLast,
  onPatch,
  onDuplicate,
  onRemove,
  onMove,
}: {
  row: SchemaRow;
  /** This field's value in the trigger's test data, when it has one. */
  fixture?: unknown;
  clash: boolean;
  depth: number;
  path: string;
  index: number;
  isFirst: boolean;
  isLast: boolean;
  onPatch: (next: Partial<SchemaRow>) => void;
  onDuplicate: () => void;
  onRemove: () => void;
  onMove: (direction: 'up' | 'down') => void;
}) {
  const label = path ? `${path} › ${row.name || index + 1}` : row.name || `${index + 1}`;
  const nests = row.type === 'object' || row.type === 'array';
  const expanded = nests && !row.collapsed;
  // Past depth 2 the card no longer indents further — the breadcrumb
  // says what indentation used to.
  const showBreadcrumb = depth > 2 && path !== '';

  const rowPad = depth === 0 ? 'px-3 py-2' : 'px-2 py-1.5';
  const summaryPad = 'pl-[30px]';

  return (
    <div className={cn('flex flex-col gap-0.5', rowPad)}>
      {showBreadcrumb && <p className="truncate text-xs text-ink-3">{path} ›</p>}
      <div className="flex min-w-0 items-center gap-1.5">
        <TypePicker
          type={row.type}
          label={label}
          onChange={(type) => onPatch({ type, collapsed: false })}
        />
        <Input
          aria-label={`Field name ${label}`}
          placeholder="name"
          className={cn(SCHEMA_GHOST_INPUT_CLASS, 'min-w-0 flex-1')}
          value={row.name}
          spellCheck={false}
          onChange={(event) => onPatch({ name: event.target.value })}
        />
        {!nests &&
          (fixture === undefined ? (
            <Input
              aria-label={`Example for ${label}`}
              placeholder="example"
              className={cn(SCHEMA_GHOST_INPUT_CLASS, 'min-w-0 flex-1 text-ink-3')}
              value={row.example}
              spellCheck={false}
              onChange={(event) => onPatch({ example: event.target.value })}
            />
          ) : (
            /* The fixture wins the column, muted and labelled. Two editable
               boxes that both look like "a value for this field", only one of
               which any run ever reads, is the confusion this whole card
               exists to end. */
            <span
              title={`from test data: ${JSON.stringify(fixture)}`}
              className="flex min-w-0 flex-1 items-center gap-1.5 truncate font-mono text-xs text-ink-3"
            >
              <span className="truncate">{JSON.stringify(fixture)}</span>
              <span className="shrink-0 whitespace-nowrap rounded-full bg-surface-2 px-1.5 py-0.5 font-sans text-xs text-ink-3">
                from test data
              </span>
            </span>
          ))}
        {row.required && (
          <span className="shrink-0 whitespace-nowrap rounded-full bg-brand-soft px-1.5 py-0.5 text-xs font-semibold text-brand-ink">
            always
          </span>
        )}
        {nests && (
          <button
            type="button"
            aria-label={row.collapsed ? `Expand ${label}` : `Collapse ${label}`}
            className="touch-target shrink-0 rounded-sm p-1 text-ink-3 hover:bg-surface-2 hover:text-ink"
            onClick={() => onPatch({ collapsed: !row.collapsed })}
          >
            <ChevronRight
              size={14}
              aria-hidden
              className={cn('transition-transform duration-150', expanded && 'rotate-90')}
            />
          </button>
        )}
        <RowMenu
          row={row}
          label={label}
          nests={nests}
          isFirst={isFirst}
          isLast={isLast}
          onToggleRequired={(required) => onPatch({ required })}
          onAddNested={() =>
            onPatch({ collapsed: false, children: [...row.children, emptyRow()] })
          }
          onToggleDescription={() =>
            row.description.trim() !== '' || row.descriptionOpen
              ? onPatch({ description: '', descriptionOpen: false })
              : onPatch({ descriptionOpen: true })
          }
          onDuplicate={onDuplicate}
          onRemove={onRemove}
          onMove={onMove}
        />
      </div>
      {nests && row.collapsed && (
        <p className={cn(summaryPad, 'truncate text-xs text-ink-3')}>{summaryOf(row.children)}</p>
      )}
      {(row.description.trim() !== '' || row.descriptionOpen) && (
        <Input
          aria-label={`Description for ${label}`}
          placeholder="description"
          className={cn(SCHEMA_GHOST_INPUT_CLASS, summaryPad, 'font-sans')}
          value={row.description}
          onChange={(event) => onPatch({ description: event.target.value })}
        />
      )}
      {clash && <p className="text-sm text-danger-ink">Two fields can’t share a name.</p>}
      {expanded && (
        // Indentation stops growing past depth 2 — a row whose children
        // land at depth 3 renders them flush, and those children's own
        // breadcrumb (above, in this same component) carries the nesting
        // instead of one more 34px of indent a 320px panel doesn't have.
        <div className={cn('flex flex-col gap-1', depth < 2 && 'ml-[30px]')}>
          <RowList
            rows={row.children}
            onChange={(children) => onPatch({ children })}
            depth={depth + 1}
            path={label}
          />
          <button
            type="button"
            className="touch-target self-start rounded-btn border border-line-2 px-2 py-1 text-sm font-semibold text-ink-2 hover:bg-surface-2"
            onClick={() => onPatch({ children: [...row.children, emptyRow()] })}
          >
            {row.type === 'array'
              ? '+ Add field to each item'
              : row.name.trim()
                ? `+ Add field inside ${row.name.trim()}`
                : '+ Add field'}
          </button>
        </div>
      )}
    </div>
  );
}

/** Opens the type menu from the leading glyph — one affordance, not glyph plus
 *  a second text chip repeating the same type (plan3.4). */
export function TypePicker({
  type,
  label,
  onChange,
}: {
  type: RowType;
  label: string;
  onChange: (type: RowType) => void;
}) {
  return (
    <Menu>
      <Tooltip content={TYPE_META[type].label}>
        <MenuTrigger asChild>
          <button
            type="button"
            aria-label={`Type of ${label}`}
            className="touch-target shrink-0 rounded-md hover:brightness-95 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
          >
            <TypeGlyph type={type} compact picker />
          </button>
        </MenuTrigger>
      </Tooltip>
      <MenuContent align="end">
        {ROW_TYPES.map((candidate) => (
          <MenuItem
            key={candidate}
            className="touch-row"
            icon={<TypeGlyph type={candidate} />}
            onSelect={() => onChange(candidate)}
          >
            <span className="flex flex-1 items-center justify-between gap-3">
              <span>{TYPE_META[candidate].label}</span>
              <span className="font-mono text-xs text-ink-3">{TYPE_META[candidate].schemaName}</span>
            </span>
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}

/** The `⋯` row menu: everything that used to sit on the resting row (the
 *  always-sent checkbox, the armed `✕`) lives behind a tap here instead,
 *  alongside reorder and the description toggle. */
function RowMenu({
  row,
  label,
  nests,
  isFirst,
  isLast,
  onToggleRequired,
  onAddNested,
  onToggleDescription,
  onDuplicate,
  onRemove,
  onMove,
}: {
  row: SchemaRow;
  label: string;
  nests: boolean;
  isFirst: boolean;
  isLast: boolean;
  onToggleRequired: (required: boolean) => void;
  onAddNested: () => void;
  onToggleDescription: () => void;
  onDuplicate: () => void;
  onRemove: () => void;
  onMove: (direction: 'up' | 'down') => void;
}) {
  const hasDescription = row.description.trim() !== '' || row.descriptionOpen;
  return (
    <Menu>
      <Tooltip content={`More actions for ${label}`}>
        <MenuTrigger asChild>
          <button
            type="button"
            aria-label={`More actions for ${label}`}
            className="touch-target shrink-0 rounded-sm p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink"
          >
            <MoreHorizontal size={16} aria-hidden />
          </button>
        </MenuTrigger>
      </Tooltip>
      <MenuContent align="end">
        <MenuCheckboxItem
          className="touch-row"
          checked={row.required}
          onCheckedChange={onToggleRequired}
        >
          Always sent
        </MenuCheckboxItem>
        {nests && (
          <MenuItem className="touch-row" icon={<CornerDownRight className="h-4 w-4" aria-hidden />} onSelect={onAddNested}>
            Add nested field
          </MenuItem>
        )}
        <MenuItem className="touch-row" icon={<Text className="h-4 w-4" aria-hidden />} onSelect={onToggleDescription}>
          {hasDescription ? 'Remove description' : 'Add description'}
        </MenuItem>
        <MenuSeparator />
        <MenuItem className="touch-row" icon={<ArrowUp className="h-4 w-4" aria-hidden />} disabled={isFirst} onSelect={() => onMove('up')}>
          Move up
        </MenuItem>
        <MenuItem className="touch-row" icon={<ArrowDown className="h-4 w-4" aria-hidden />} disabled={isLast} onSelect={() => onMove('down')}>
          Move down
        </MenuItem>
        <MenuItem className="touch-row" icon={<Copy className="h-4 w-4" aria-hidden />} onSelect={onDuplicate}>
          Duplicate
        </MenuItem>
        <MenuSeparator />
        <MenuItem className="touch-row" danger icon={<Trash2 className="h-4 w-4" aria-hidden />} onSelect={onRemove}>
          Remove
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}

/** Deep clone for Duplicate — fresh ids throughout, so React keys and any
 *  further edit to the copy never touch the original. */
function cloneRow(row: SchemaRow): SchemaRow {
  return {
    ...row,
    id: newRowId(),
    name: row.name.trim() ? `${row.name} copy` : row.name,
    children: row.children.map(cloneRow),
  };
}

/** A collapsed group's second line: "3 fields · model, max_tokens, temperature". */
function summaryOf(children: SchemaRow[]): string {
  const named = children.filter((child) => child.name.trim());
  if (named.length === 0) return 'No fields yet';
  const names = named
    .slice(0, 4)
    .map((child) => child.name)
    .join(', ');
  return `${named.length} field${named.length === 1 ? '' : 's'} · ${names}${named.length > 4 ? '…' : ''}`;
}

/** Paste a payload, and hand the rows it produced up to the caller —
 *  which decides what happens next. Never commits by itself: a generator that
 *  writes straight into the saved schema is how a wrong guess becomes a
 *  promise nobody checked. */
function SampleImport({
  copy,
  onUseFields,
  onCancel,
}: {
  copy: SampleCopy;
  onUseFields: (rows: SchemaRow[]) => void;
  onCancel?: () => void;
}) {
  const [text, setText] = useState('');
  const parsed = useMemo(() => parseSample(text), [text]);

  return (
    <div className="flex flex-col gap-2 rounded-btn border border-line bg-surface-2 p-2.5">
      <p className="text-sm text-ink-2">{copy.prompt}</p>
      <Textarea
        autoFocus
        aria-label="Sample payload"
        rows={6}
        spellCheck={false}
        placeholder={copy.placeholder}
        className="font-mono text-sm leading-relaxed"
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      {text.trim() !== '' && parsed.problem && (
        <p className="text-sm text-warn-ink">{parsed.problem}</p>
      )}
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          disabled={!parsed.value}
          onClick={() => parsed.value && onUseFields(rowsFromSample(parsed.value))}
        >
          Use these fields
        </Button>
        {onCancel && (
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </div>
  );
}

/** The zero-row empty state *is* the paste box, not a button that
 *  reveals one — there is nothing else competing for the space, and nothing
 *  yet to lose, so there is no review step here: the first import always
 *  merges cleanly with "nothing". */
function EmptySampleImport({
  copy,
  onUseFields,
  onAddManually,
}: {
  copy: SampleCopy;
  onUseFields: (rows: SchemaRow[]) => void;
  onAddManually: () => void;
}) {
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm text-ink-3">
        No fields described yet. Paste a sample payload and let it work them out — later steps
        can then offer these fields before this has ever run.
      </p>
      <SampleImport copy={copy} onUseFields={onUseFields} />
      <button
        type="button"
        className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
        onClick={onAddManually}
      >
        + Add field
      </button>
    </div>
  );
}

/**  / plan3.4: the review step that fixes the data-loss bug. A sample
 *  that parsed while rows already existed doesn't get to overwrite them
 *  silently — the author picks Replace or Merge, and Merge never removes or
 *  overrides anything already reviewed (`mergeImported` in `schema-rows.ts`). */
function ImportReview({
  existing,
  incoming,
  onReplace,
  onMerge,
  onBack,
}: {
  existing: SchemaRow[];
  incoming: SchemaRow[];
  onReplace: () => void;
  onMerge: () => void;
  onBack: () => void;
}) {
  const existingCount = countFields(existing);
  const incomingCount = countFields(incoming);
  const newCount = countFields(mergeImported(existing, incoming)) - existingCount;

  return (
    <div className="flex flex-col gap-2 rounded-btn border border-line bg-surface-2 p-2.5">
      <p className="text-sm text-ink-2">
        This payload describes {incomingCount} field{incomingCount === 1 ? '' : 's'}. You already
        have {existingCount}. Nothing changes until you choose.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="danger" onClick={onReplace}>
          Replace all {existingCount}
        </Button>
        <Button size="sm" variant="secondary" disabled={newCount === 0} onClick={onMerge}>
          {newCount > 0
            ? `Add the ${newCount} new one${newCount === 1 ? '' : 's'}`
            : 'No new fields to add'}
        </Button>
        <Button size="sm" variant="ghost" onClick={onBack}>
          Back
        </Button>
      </div>
    </div>
  );
}

function parseSample(text: string): { value?: Record<string, unknown>; problem?: string } {
  if (!text.trim()) return {};
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { problem: 'This isn’t valid JSON yet.' };
  }
  if (Array.isArray(parsed) && parsed.length > 0 && isRecord(parsed[0])) {
    // A pasted list of items is the common case (a copied API response); the
    // first element is the payload whose shape we are describing.
    return { value: parsed[0] };
  }
  if (!isRecord(parsed)) {
    return { problem: 'Paste one JSON object — the payload itself, not a value.' };
  }
  return { value: parsed };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The escape hatch: the same schema as text. Commits whatever parses, so
 *  pasting a schema you already have is one action. */
function JsonView({ value, onChange }: { value: unknown; onChange: (value: unknown) => void }) {
  const [text, setText] = useState(() => schemaText(value));
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (focused) return;
    setText(schemaText(value));
  }, [value, focused]);

  const schema = asSchemaObject(text);
  const invalid = text.trim() !== '' && schema === null;
  const status = jsonStatus(text, schema);

  return (
    <div className="flex flex-col gap-1">
      <Textarea
        aria-label="Schema as JSON"
        rows={10}
        spellCheck={false}
        className="font-mono text-sm leading-relaxed"
        value={text}
        onFocus={() => setFocused(true)}
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          const parsed = asSchemaObject(next);
          if (parsed) onChange(parsed);
          else if (!next.trim()) onChange(undefined);
        }}
        onBlur={() => setFocused(false)}
      />
      {status && <p className={cn('text-sm', invalid ? 'text-warn-ink' : 'text-ink-3')}>{status}</p>}
    </div>
  );
}

/** The JSON tab's status line: `Valid · 412 bytes · 6 fields` while it
 *  parses, the parse problem while it doesn't. Replaces the old bare "not
 *  valid yet" hint with something that says *something* even when it's fine —
 *  the two-pane live preview both reviews wanted doesn't fit a
 *  320–640px panel, but a size a reader can sanity-check against what they
 *  pasted does. */
function jsonStatus(text: string, schema: ReturnType<typeof asSchemaObject>): string | null {
  if (!text.trim()) return null;
  if (!schema) {
    return 'Not valid JSON yet — the fields view still has your last saved schema.';
  }
  const bytes = new TextEncoder().encode(text).length;
  const fields = countFields(rowsFromSchema(schema));
  return `Valid · ${bytes} byte${bytes === 1 ? '' : 's'} · ${fields} field${fields === 1 ? '' : 's'}`;
}

function duplicateNames(rows: SchemaRow[]): Set<string> {
  const seen = new Set<string>();
  const duplicate = new Set<string>();
  for (const row of rows) {
    const name = row.name.trim();
    if (!name) continue;
    if (seen.has(name)) duplicate.add(name);
    seen.add(name);
  }
  return duplicate;
}

function countFields(rows: SchemaRow[]): number {
  return rows.reduce(
    (total, row) => total + (row.name.trim() ? 1 : 0) + countFields(row.children),
    0,
  );
}

/** The header's "6 fields · 2 groups": how many of the named rows are
 *  themselves object/array groups, at any depth. */
function countGroups(rows: SchemaRow[]): number {
  return rows.reduce((total, row) => {
    const isGroup = row.name.trim() !== '' && (row.type === 'object' || row.type === 'array');
    return total + (isGroup ? 1 : 0) + countGroups(row.children);
  }, 0);
}
