/**
 * TriggerDataTable — what the trigger sends to later steps, as one payload with
 * two views: a table of fields and values, and the whole thing as JSON.
 *
 * ## The Set Fields layout, not a dialect of it
 *
 * The rows are `KeyValueEditor`'s rows: the same bordered table with a `Name |
 * Value` header, the name and the value each in a bordered box, a ⋯ menu, and
 * "+ Add field" as the table's last line; the card header carries the count
 * and the shared `KvModeTabs` switch. It is not `KeyValueEditor` itself because
 * that value box is an expression field — ƒx and the Insert data picker — and a
 * trigger's values are literal test data at the very start of the flow, with
 * nothing upstream to insert. So the markup and tokens are borrowed exactly and
 * the value box is a plain input. Keep the two in step.
 *
 * A row *is* a field: it also carries what the old field editor did, in its ⋯
 * menu (type, "Always sent", description, remove), and the name renames in
 * place, as a Set field's does.
 *
 * ## Where the values come from, and where an edit goes (A)
 *
 * - **A test case from this flow's tests is picked**: its trigger items, and an
 *   edit saves to that case — the same write Pin output → Edit makes.
 * - **A case from another flow's tests, or a past run, is picked**: read-only.
 * - **Nothing is picked**: the values typed here, kept as the trigger's pin
 *   (`pinned_data[triggerId]`, draft only). A run with no case sends them; a
 *   picked case always wins over them on the server.
 *
 * The caller decides by passing `onChange` or not. The fields are the
 * workflow's (`input_schema`), editable whenever `onSchemaChange` is passed,
 * whatever the values' source. Every box commits on blur, not per keystroke.
 *
 * ## JSON (B)
 *
 * The JSON view is the table as one object: every field is a key, with `null`
 * where it has no value. It commits on blur like a field input, so each view
 * shows the other's changes at once. A new key is added to the fields, typed
 * from its value; `null` or "" means no value. A key dropped from the JSON
 * only drops its value: removing a *field* is the row menu's decision, so a
 * test case cannot quietly empty the trigger's field list.
 */

import { FlaskConical, History, Maximize2, Minimize2, MoreHorizontal, Trash2, X } from 'lucide-react';
import { useState, type FocusEvent, type ReactNode } from 'react';
import { Link } from 'react-router';

import {
  Checkbox,
  CountChip,
  Input,
  Menu,
  MenuCheckboxItem,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Textarea,
} from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { KvModeTabs, type KvMode } from '../params/KeyValueEditor';
import { TypePicker } from '../params/SchemaBuilder';
import {
  coerceExample,
  emptyRow,
  mergeImported,
  rowsFromSample,
  rowsFromSchema,
  schemaFromRows,
  type RowType,
  type SchemaRow,
} from '../params/schema-rows';
import { TypeGlyph } from '../params/schema-types';
import { parseTestData } from '../test-data/test-data';
import type { PinnedItem } from '../types';
import { StepCard } from './StepCard';
import { sampleText } from './InputCard';
import type { SchemaFieldSpec, TestDataOrigin } from './DataStrip';

export interface TriggerDataTableProps {
  /** What a run starts with: the picked case's or run's items, or the typed
   *  values when nothing is picked. */
  items: PinnedItem[];
  /** Where they come from. `shared` marks a case from another flow's tests. */
  origin: TestDataOrigin & { shared?: boolean };
  /** The trigger's declared `input_schema`, which names the rows. */
  schema?: Record<string, unknown>;
  /** Present when the trigger has an `input_schema` param to edit. */
  schemaField?: SchemaFieldSpec;
  onSchemaChange?: (next: unknown) => void;
  /** Save the values to wherever `origin` says they live; `null` clears them.
   *  Omitted when they can't be edited here, and then the values are a display. */
  onChange?: (items: PinnedItem[] | null) => void;
  /** Save the typed values as a new test case (nothing picked only). */
  onSaveAsCase?: () => void;
  saving?: boolean;
  /** Why the last save failed. */
  saveError?: string | null;
}

interface Row {
  name: string;
  type: RowType;
  value: unknown;
  /** The declared field, or undefined for a key only the payload carries. */
  field?: SchemaRow;
}

/** `KeyValueEditor`'s boxes, so a trigger row and a Set row are one look. */
const NAME_BOX =
  'touch-target min-h-[34px] min-w-0 flex-1 px-2 py-1 font-mono text-sm font-semibold focus:shadow-none @[480px]/kv:w-[30%] @[480px]/kv:max-w-56 @[480px]/kv:flex-none';
const VALUE_BOX = 'touch-target min-h-[34px] min-w-0 flex-1 px-2 py-1 text-sm focus:shadow-none';
const STATIC_BOX =
  'flex min-h-[34px] items-center truncate rounded-sm border border-line-2 bg-surface-2/50 px-2 py-1 text-sm';
const MENU_BUTTON =
  'touch-target flex size-7 shrink-0 items-center justify-center rounded-sm text-ink-3 hover:bg-surface-2 hover:text-ink';

/** The declared fields first, in their order, then any key the payload carries
 *  that the declaration never mentions — a declaration describes, it does not
 *  restrict, so an undeclared key still reaches later steps. */
function tableRows(declared: SchemaRow[], values: Record<string, unknown>): Row[] {
  const rows: Row[] = declared
    .filter((field) => field.name.trim() !== '')
    .map((field) => ({ name: field.name, type: field.type, value: values[field.name], field }));
  const names = new Set(rows.map((row) => row.name));
  for (const [name, value] of Object.entries(values)) {
    if (!names.has(name)) rows.push({ name, type: typeOf(value), value });
  }
  return rows;
}

function typeOf(value: unknown): RowType {
  if (typeof value === 'boolean') return 'boolean';
  if (typeof value === 'number') return 'number';
  if (Array.isArray(value)) return 'array';
  if (value !== null && typeof value === 'object') return 'object';
  return 'string';
}

/** The chip's words: where the values come from. */
function originChip(origin: TestDataOrigin): string {
  if (origin.kind === 'case') return `Test case: ${origin.caseName ?? '…'}`;
  if (origin.kind === 'run') return `Run #${(origin.runId ?? '').slice(-6)}`;
  return 'Your values';
}

export function TriggerDataTable({
  items,
  origin,
  schema,
  schemaField,
  onSchemaChange,
  onChange,
  onSaveAsCase,
  saving,
  saveError,
}: TriggerDataTableProps) {
  const [mode, setMode] = useState<KvMode>('rows');
  const [adding, setAdding] = useState(false);
  const valuesEditable = Boolean(onChange);
  const fieldsEditable = Boolean(schemaField && onSchemaChange);
  const values = (items[0]?.json ?? {}) as Record<string, unknown>;
  const declared = rowsFromSchema(schema);
  const rows = tableRows(declared, values);
  const hasValues = Object.keys(values).length > 0;
  const names = new Set(rows.map((row) => row.name));

  const writeValues = (next: Record<string, unknown>) =>
    onChange?.(Object.keys(next).length > 0 ? [{ json: next }] : null);
  const writeValue = (name: string, value: unknown) => {
    const next = { ...values };
    if (value === undefined) delete next[name];
    else next[name] = value;
    writeValues(next);
  };
  const writeFields = (next: SchemaRow[]) => onSchemaChange?.(schemaFromRows(next));

  const patchField = (name: string, patch: Partial<SchemaRow>) => {
    writeFields(declared.map((field) => (field.name === name ? { ...field, ...patch } : field)));
    // A rename carries the value with it, so the row keeps what it held.
    if (patch.name && patch.name !== name && valuesEditable && name in values) {
      const next: Record<string, unknown> = {};
      for (const [key, value] of Object.entries(values)) next[key === name ? patch.name : key] = value;
      writeValues(next);
    }
  };
  const removeField = (name: string) => {
    if (declared.some((field) => field.name === name)) {
      writeFields(declared.filter((field) => field.name !== name));
    }
    if (valuesEditable && name in values) writeValue(name, undefined);
  };
  const describe = (row: Row, type: RowType = row.type) =>
    writeFields([...declared, emptyRow({ name: row.name, type })]);
  const addField = (name: string, value: unknown) => {
    writeFields([...declared, emptyRow({ name })]);
    if (value !== undefined) writeValue(name, value);
    setAdding(false);
  };

  /** The JSON view committed: every key is a field (new ones are described),
   *  and every non-null value is a value. A key set to `null` or "" has no
   *  value, as a cleared input has none; a field is removed from its row menu,
   *  never by leaving it out of the JSON. */
  const commitJson = (payload: Record<string, unknown>) => {
    const next = Object.fromEntries(
      Object.entries(payload).filter(([, value]) => value !== null && value !== ''),
    );
    writeValues(next);
    if (!fieldsEditable) return;
    const known = new Set(declared.map((field) => field.name));
    const added = Object.keys(payload).filter((name) => !known.has(name));
    if (added.length === 0) return;
    const typed = rowsFromSample(Object.fromEntries(added.map((name) => [name, payload[name] ?? ''])));
    writeFields(mergeImported(declared, typed));
  };

  const emptyHint =
    origin.kind === 'case'
      ? `“${origin.caseName ?? 'This test case'}” starts with no data.`
      : origin.kind === 'run'
        ? 'This run started with no data.'
        : 'No fields yet — add one to send it to later steps.';

  return (
    <StepCard
      title="Data it sends"
      description={
        <span
          className={cn(
            'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium',
            origin.kind === 'none' ? 'bg-surface-2 text-ink-2' : 'bg-brand-soft text-brand-ink',
          )}
        >
          {/* The flask is for test cases; a run wears History. */}
          {origin.kind === 'case' && <FlaskConical className="size-3" aria-hidden />}
          {origin.kind === 'run' && <History className="size-3" aria-hidden />}
          {originChip(origin)}
        </span>
      }
      accessory={
        <span className="flex items-center gap-2">
          <CountChip count={rows.length} label={rows.length === 1 ? 'field' : 'fields'} />
          <KvModeTabs mode={mode} onModeChange={setMode} rowsLabel="Fields" ariaLabel="Data view" />
        </span>
      }
    >
      {/* A past run's values can't change; the panel says so in its read-only
          band under the header (ParamPanel), not here. */}
      {mode === 'json' ? (
        <JsonView
          /* Re-seed when the table changes under it: a field added, a value
             committed, a case refetched. */
          key={rowsAsJson(rows)}
          rows={rows}
          editable={valuesEditable}
          onCommit={commitJson}
        />
      ) : (
        <div className="@container/kv overflow-hidden rounded-lg border border-line bg-surface">
          {rows.length === 0 && !adding ? (
            <p className="border-b border-line px-3 py-2.5 text-sm text-ink-3">{emptyHint}</p>
          ) : (
            <>
              <div
                aria-hidden
                className="hidden gap-1.5 bg-surface-2/50 px-2 py-1 text-xs font-semibold text-ink-3 @[480px]/kv:flex"
              >
                <span className="w-[30%] max-w-56 font-mono">Name</span>
                <span>Value</span>
              </div>
              {rows.map((row) => (
                <FieldRow
                  key={row.name}
                  row={row}
                  takenNames={names}
                  valueEditable={valuesEditable}
                  fieldEditable={fieldsEditable}
                  onValue={(value) => writeValue(row.name, value)}
                  onPatch={(patch) => patchField(row.name, patch)}
                  onRemove={() => removeField(row.name)}
                  onDescribe={(type) => describe(row, type)}
                />
              ))}
              {adding && (
                <NewFieldRow
                  takenNames={names}
                  withValue={valuesEditable}
                  onAdd={addField}
                  onCancel={() => setAdding(false)}
                />
              )}
            </>
          )}
          {fieldsEditable && !adding && (
            <button
              type="button"
              className="touch-row flex w-full items-center px-3 py-2 text-left text-sm font-semibold text-brand-ink hover:bg-brand-soft/40"
              onClick={() => setAdding(true)}
            >
              + Add field
            </button>
          )}
        </div>
      )}

      {items.length > 1 && (
        <p className="text-xs leading-snug text-warn-ink">
          This data holds {items.length} items. A test run starts with the first one.
        </p>
      )}

      {saveError && <p className="text-xs leading-snug text-warn-ink">{saveError}</p>}
      <Footer
        origin={origin}
        editable={valuesEditable}
        hasValues={hasValues}
        onSaveAsCase={onSaveAsCase}
        saving={saving}
      />
    </StepCard>
  );
}

/** One field, as a Set Fields row: name box, value box, ⋯. */
function FieldRow({
  row,
  takenNames,
  valueEditable,
  fieldEditable,
  onValue,
  onPatch,
  onRemove,
  onDescribe,
}: {
  row: Row;
  takenNames: ReadonlySet<string>;
  valueEditable: boolean;
  fieldEditable: boolean;
  onValue: (value: unknown) => void;
  onPatch: (patch: Partial<SchemaRow>) => void;
  onRemove: () => void;
  onDescribe: (type?: RowType) => void;
}) {
  const field = row.field;
  const [describing, setDescribing] = useState(false);
  /* The type button at the end of the value box, as ƒx sits on a Set row. A
     key only the payload carries is described by picking a type for it. */
  const typeControl = fieldEditable ? (
    <TypePicker
      type={row.type}
      label={row.name}
      onChange={(type) => (field ? onPatch({ type }) : onDescribe(type))}
    />
  ) : (
    <span className="flex size-7 items-center justify-center" title={row.type}>
      <TypeGlyph type={row.type} compact />
    </span>
  );

  return (
    <div className="group/kvrow border-b border-line">
      <div className="flex flex-wrap items-start gap-x-1.5 gap-y-1 px-2 py-1.5 @[480px]/kv:flex-nowrap">
        {field && fieldEditable ? (
          <NameInput
            key={row.name}
            name={row.name}
            takenNames={takenNames}
            onRename={(name) => onPatch({ name })}
          />
        ) : (
          <code className={cn(STATIC_BOX, 'font-mono font-semibold text-ink', NAME_BOX)} title={row.name}>
            {row.name}
          </code>
        )}
        <div className="order-last flex min-w-0 basis-full flex-col gap-0.5 @[480px]/kv:order-none @[480px]/kv:flex-1 @[480px]/kv:basis-auto">
          {valueEditable ? (
            <ValueInput
              /* Re-seed the draft when the stored value changes under it (undo,
                 another tab, a case refetched), not on every render. */
              key={`${row.type}:${JSON.stringify(row.value) ?? ''}`}
              row={row}
              onCommit={onValue}
              typeControl={typeControl}
            />
          ) : (
            <ValueBox typeControl={typeControl}>
              <span
                className="flex min-h-[32px] items-center truncate px-2 font-mono text-xs text-ink-2"
                title={typeof row.value === 'string' ? row.value : undefined}
              >
                {sampleText(row.value)}
              </span>
            </ValueBox>
          )}
          {field?.description && !describing && (
            <p className="px-0.5 text-xs leading-snug text-ink-3">{field.description}</p>
          )}
          {describing && field && (
            <DescriptionInput
              value={field.description}
              onDone={(description) => {
                if (description !== field.description) onPatch({ description });
                setDescribing(false);
              }}
            />
          )}
        </div>
        {(fieldEditable || valueEditable) && (
          <span className="flex min-h-[34px] items-center">
            <Menu>
              <MenuTrigger asChild>
                <button type="button" aria-label={`More actions for ${row.name}`} className={MENU_BUTTON}>
                  <MoreHorizontal className="size-4" aria-hidden />
                </button>
              </MenuTrigger>
              <MenuContent align="end">
                {field && fieldEditable && (
                  <>
                    <MenuCheckboxItem
                      className="touch-row"
                      checked={field.required}
                      onCheckedChange={(checked) => onPatch({ required: checked })}
                    >
                      Always sent
                    </MenuCheckboxItem>
                    <MenuItem className="touch-row" onSelect={() => setDescribing(true)}>
                      {field.description ? 'Edit description' : 'Add description'}
                    </MenuItem>
                    <MenuSeparator />
                  </>
                )}
                {!field && fieldEditable && (
                  <MenuItem className="touch-row" onSelect={() => onDescribe()}>
                    Add to fields
                  </MenuItem>
                )}
                {(field ? fieldEditable : valueEditable) && (
                  <MenuItem
                    className="touch-row"
                    danger
                    icon={<Trash2 className="size-4" aria-hidden />}
                    onSelect={onRemove}
                  >
                    {field ? 'Remove field' : 'Remove value'}
                  </MenuItem>
                )}
              </MenuContent>
            </Menu>
          </span>
        )}
      </div>
    </div>
  );
}

/** The name, renamed in place. A clash or an empty name is refused and the
 *  box goes back to the name it had. */
function NameInput({
  name,
  takenNames,
  onRename,
}: {
  name: string;
  takenNames: ReadonlySet<string>;
  onRename: (name: string) => void;
}) {
  const [text, setText] = useState(name);
  const trimmed = text.trim();
  const clash = trimmed !== name && takenNames.has(trimmed);
  const commit = () => {
    if (!trimmed || clash) return setText(name);
    if (trimmed !== name) onRename(trimmed);
  };
  return (
    <span className="flex min-w-0 flex-1 flex-col gap-0.5 @[480px]/kv:w-[30%] @[480px]/kv:max-w-56 @[480px]/kv:flex-none">
      <Input
        aria-label={`Name of ${name}`}
        className={cn(NAME_BOX, '@[480px]/kv:w-full @[480px]/kv:max-w-none')}
        value={text}
        spellCheck={false}
        aria-invalid={clash || undefined}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === 'Enter') event.currentTarget.blur();
        }}
      />
      {clash && <span className="text-xs text-danger-ink">Another field has that name.</span>}
    </span>
  );
}

function DescriptionInput({ value, onDone }: { value: string; onDone: (value: string) => void }) {
  const [text, setText] = useState(value);
  return (
    <Input
      autoFocus
      aria-label="Field description"
      placeholder="What it holds"
      className="touch-target min-h-[30px] px-2 py-1 text-xs focus:shadow-none"
      value={text}
      onChange={(event) => setText(event.target.value)}
      onBlur={() => onDone(text.trim())}
      onKeyDown={(event) => {
        if (event.key === 'Enter') event.currentTarget.blur();
        if (event.key === 'Escape') onDone(value);
      }}
    />
  );
}

/** "+ Add field": a row in the table with the name focused, as a Set field's.
 *  It is written once focus leaves the row with a name in it (or on Enter), so
 *  a nameless field never half-exists; leaving it empty drops it. */
function NewFieldRow({
  takenNames,
  withValue,
  onAdd,
  onCancel,
}: {
  takenNames: ReadonlySet<string>;
  withValue: boolean;
  onAdd: (name: string, value: unknown) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState('');
  const [value, setValue] = useState('');
  const trimmed = name.trim();
  const clash = takenNames.has(trimmed);
  const finish = () => {
    if (trimmed && !clash) onAdd(trimmed, withValue && value !== '' ? value : undefined);
    else if (!trimmed && value === '') onCancel();
  };
  const onRowBlur = (event: FocusEvent<HTMLDivElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) finish();
  };
  const keys = (event: React.KeyboardEvent) => {
    if (event.key === 'Enter') finish();
    if (event.key === 'Escape') onCancel();
  };

  return (
    <div className="group/kvrow border-b border-line" onBlur={onRowBlur}>
      <div className="flex flex-wrap items-start gap-x-1.5 gap-y-1 px-2 py-1.5 @[480px]/kv:flex-nowrap">
        <Input
          autoFocus
          aria-label="New field name"
          placeholder="field name"
          className={NAME_BOX}
          value={name}
          spellCheck={false}
          aria-invalid={clash || undefined}
          onChange={(event) => setName(event.target.value)}
          onKeyDown={keys}
        />
        <div className="order-last flex min-w-0 basis-full @[480px]/kv:order-none @[480px]/kv:flex-1 @[480px]/kv:basis-auto">
          {withValue && (
            <Input
              aria-label="New field value"
              placeholder="Type a value"
              className={VALUE_BOX}
              value={value}
              onChange={(event) => setValue(event.target.value)}
              onKeyDown={keys}
            />
          )}
        </div>
        <span className="flex min-h-[34px] items-center">
          <button type="button" aria-label="Cancel new field" className={MENU_BUTTON} onClick={onCancel}>
            <X className="size-4" aria-hidden />
          </button>
        </span>
      </div>
      {clash && <p className="px-2.5 pb-1.5 text-sm text-danger-ink">Another field has that name.</p>}
    </div>
  );
}

/** The table as JSON: every field, with `null` where it has no value yet. */
function rowsAsJson(rows: Row[]): string {
  if (rows.length === 0) return '';
  return JSON.stringify(
    Object.fromEntries(rows.map((row) => [row.name, row.value === undefined ? null : row.value])),
    null,
    2,
  );
}

/** The same table, as one JSON object: a field is a key, its value the value.
 *  It commits when the box loses focus, as a field input does, so switching
 *  views always shows the other one up to date. A half-typed object is kept in
 *  the box and not committed. */
function JsonView({
  rows,
  editable,
  onCommit,
}: {
  rows: Row[];
  editable: boolean;
  onCommit: (payload: Record<string, unknown>) => void;
}) {
  const stored = rowsAsJson(rows);
  const [text, setText] = useState(stored);
  const parsed = parseTestData(text);
  const commit = () => {
    if (!parsed.ok || text === stored) return;
    onCommit(parsed.items[0]?.json ?? {});
  };

  return (
    <div className="flex flex-col gap-1.5">
      <Textarea
        aria-label="Data as JSON"
        rows={Math.min(14, Math.max(5, text.split('\n').length + 1))}
        spellCheck={false}
        readOnly={!editable}
        className="font-mono text-xs leading-relaxed"
        placeholder={editable ? '{\n  "topic": "group chats"\n}' : undefined}
        value={text}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
      />
      {editable && !parsed.ok && (
        <p className="text-xs leading-snug text-warn-ink">{parsed.problem} It isn’t saved yet.</p>
      )}
    </div>
  );
}

/** One sentence on where the values live, and the one thing to do about it. */
function Footer({
  origin,
  editable,
  hasValues,
  onSaveAsCase,
  saving,
}: {
  origin: TestDataOrigin & { shared?: boolean };
  editable: boolean;
  hasValues: boolean;
  onSaveAsCase?: () => void;
  saving?: boolean;
}) {
  const line = 'flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs leading-snug text-ink-3';
  const evals = origin.editHref && (
    <Link to={origin.editHref} className="font-medium text-brand-ink hover:underline">
      Open in Evals
    </Link>
  );
  if (origin.kind === 'case') {
    return (
      <p className={line}>
        <span>
          {editable
            ? 'Changes save to this test case.'
            : origin.shared
              ? 'This test case belongs to another flow’s tests. Edit it there.'
              : 'From the test case picked in Tests.'}
        </span>
        {evals}
      </p>
    );
  }
  // A past run's values are explained by the panel's read-only band.
  if (origin.kind === 'run') return null;
  if (!editable) return null;
  return (
    <p className={line}>
      <span>No test case picked in Tests, so runs use these values.</span>
      {onSaveAsCase && hasValues && (
        <button
          type="button"
          disabled={saving}
          onClick={onSaveAsCase}
          className="touch-target font-medium text-brand-ink hover:underline disabled:opacity-60"
        >
          {saving ? 'Saving…' : 'Save as test case'}
        </button>
      )}
    </p>
  );
}

/** The value box: `KeyValueEditor`'s bordered box, with its end strip — here
 *  the type button and expand where a Set row has ƒx and Insert data. */
function ValueBox({
  typeControl,
  expand,
  children,
}: {
  typeControl: ReactNode;
  expand?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 overflow-hidden rounded-sm border border-line-2 bg-surface transition-[border-color] hover:border-line-strong focus-within:border-focus">
      <div className="min-w-0 flex-1">{children}</div>
      {/* Pinned to the first line in every height, as on a Set row: 2px
          centres a 28px button in this box's 32px line. */}
      <div className="flex shrink-0 items-start gap-0.5 border-l border-line bg-surface-2/60 px-0.5 pt-[2px]">
        {typeControl}
        {expand}
      </div>
    </div>
  );
}

/** One field's value, typed. Clearing it removes the key rather than sending an
 *  empty string — "I left this out" is the usual intent. Objects and arrays are
 *  typed as JSON; a half-typed one is kept in the box and not committed. One
 *  line until expanded, like a Set value; Enter commits a one-line value. */
function ValueInput({
  row,
  onCommit,
  typeControl,
}: {
  row: Row;
  onCommit: (value: unknown) => void;
  typeControl: ReactNode;
}) {
  const nested = row.type === 'object' || row.type === 'array' || row.type === 'any';
  const [text, setText] = useState(() =>
    row.value === undefined
      ? ''
      : nested || typeof row.value !== 'string'
        ? JSON.stringify(row.value, null, nested ? 2 : undefined)
        : row.value,
  );
  const [invalid, setInvalid] = useState(false);
  const [expanded, setExpanded] = useState(false);

  if (row.type === 'boolean') {
    return (
      <ValueBox typeControl={typeControl}>
        <span className="touch-check flex min-h-[32px] items-center px-2">
          <Checkbox
            aria-label={row.name}
            checked={row.value === true}
            onChange={(event) => onCommit(event.target.checked ? true : undefined)}
          />
        </span>
      </ValueBox>
    );
  }

  const numeric = row.type === 'number' || row.type === 'integer';
  const commit = () => {
    if (text.trim() === '') {
      setInvalid(false);
      if (row.value !== undefined) onCommit(undefined);
      return;
    }
    let next: unknown = text;
    if (numeric) next = coerceExample(text, row.type);
    if (nested) {
      try {
        next = JSON.parse(text);
      } catch {
        setInvalid(true);
        return;
      }
    }
    setInvalid(false);
    if (JSON.stringify(next) !== JSON.stringify(row.value)) onCommit(next);
  };

  const expand = (
    <button
      type="button"
      aria-pressed={expanded}
      aria-label={expanded ? 'Collapse to one line' : 'Expand to edit more'}
      title={expanded ? 'Collapse to one line' : 'Expand to edit more'}
      onClick={() => setExpanded(!expanded)}
      className="touch-target flex size-7 items-center justify-center rounded-sm text-ink-3 hover:bg-surface-2 hover:text-ink"
    >
      {expanded ? <Minimize2 className="size-3.5" aria-hidden /> : <Maximize2 className="size-3.5" aria-hidden />}
    </button>
  );

  return (
    <>
      <ValueBox typeControl={typeControl} expand={expand}>
        <Textarea
          aria-label={row.name}
          rows={expanded ? 6 : 1}
          spellCheck={false}
          inputMode={numeric ? 'decimal' : undefined}
          className={cn(
            // One 20px line plus 6px padding a side: the 32px line the name box
            // beside it has.
            'block min-h-[32px] resize-none border-0 bg-transparent py-1.5 text-sm leading-5 shadow-none focus:border-transparent focus:shadow-none focus:outline-none',
            // A one-row textarea is taller than its row in Chrome; pin it.
            !expanded && 'h-8 overflow-hidden',
            (nested || numeric) && 'font-mono',
            nested && 'text-xs',
          )}
          placeholder={nested ? (row.type === 'array' ? '[]' : '{}') : 'Type a value'}
          value={text}
          aria-invalid={invalid || undefined}
          onChange={(event) => setText(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !expanded && !event.shiftKey) {
              event.preventDefault();
              event.currentTarget.blur();
            }
          }}
        />
      </ValueBox>
      {invalid && <span className="text-xs text-warn-ink">Not JSON yet, so this field isn’t set.</span>}
    </>
  );
}
