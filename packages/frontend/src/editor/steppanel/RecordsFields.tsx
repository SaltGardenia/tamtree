/**
 * sheet-records — the Records steps' own controls (Find records, Take next
 * record, Update record, Add record).
 *
 * Everything here reads one lookup (`inspectRecords`) so the tab list, the
 * column choices, the condition values and the preview cannot disagree with
 * each other, or with the run: the lookup goes through the same source the
 * step runs, with the step's own connection.
 *
 * A condition's value is a mappable param like any other, so it goes through
 * `ExpressionModeField` (the step-panel rule: one owner per value). Column
 * names and operators are not — they are chosen from the sheet, not mapped.
 */
import { useQuery } from '@tanstack/react-query';
import { ExternalLink, Plus, Sheet, X } from 'lucide-react';
import { useEffect, useMemo, useState, type ComponentProps } from 'react';

import {
  Button,
  Combobox,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui';
import {
  inspectRecords,
  RECORD_SOURCE_CONNECTIONS,
  type RecordColumn,
  type RecordFilter,
  type RecordSort,
  type RecordsInspectRequest,
  type RecordsInspection,
} from '../../lib/api/records';
import { ExpressionModeField } from '../params/ExpressionModeField';
import { PanelField } from '../params/PanelField';

export const RECORDS_NODE_TYPES = new Set([
  'tamtree.records_find',
  'tamtree.records_claim',
  'tamtree.records_update',
  'tamtree.records_add',
  'tamtree.records_trigger',
]);

/** The steps that take records, so their preview says which one is next. */
const TAKING_NODE_TYPES = new Set(['tamtree.records_claim', 'tamtree.records_trigger']);

/** The params that name a column, offered as a list of the sheet's columns. */
export const RECORD_COLUMN_PARAMS = new Set([
  'key_column',
  'claim_column',
  'match_column',
  'error_column',
  'run_link_column',
  'processed_at_column',
]);

/** What `ExpressionModeField` needs from the panel around it — everything but
 *  the value itself and how the row draws it. */
export type ExpressionContext = Omit<
  ComponentProps<typeof ExpressionModeField>,
  | 'ariaLabel'
  | 'value'
  | 'onChange'
  | 'fxMode'
  | 'onToggleFx'
  | 'paramType'
  | 'compact'
  | 'toolbarPlacement'
  | 'toolbarReveal'
  | 'frame'
  | 'placeholder'
>;

const OPERATORS: { value: string; label: string; needsValue: boolean }[] = [
  { value: 'eq', label: 'is', needsValue: true },
  { value: 'ne', label: 'is not', needsValue: true },
  { value: 'contains', label: 'contains', needsValue: true },
  { value: 'not_contains', label: 'does not contain', needsValue: true },
  { value: 'starts_with', label: 'starts with', needsValue: true },
  { value: 'is_empty', label: 'is empty', needsValue: false },
  { value: 'not_empty', label: 'is not empty', needsValue: false },
  { value: 'gt', label: 'is more than', needsValue: true },
  { value: 'gte', label: 'is at least', needsValue: true },
  { value: 'lt', label: 'is less than', needsValue: true },
  { value: 'lte', label: 'is at most', needsValue: true },
  { value: 'in', label: 'is one of', needsValue: true },
  { value: 'not_in', label: 'is none of', needsValue: true },
];

function asObject(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function filtersOf(value: unknown): RecordFilter[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((entry) => entry !== null && typeof entry === 'object')
    .map((entry) => {
      const raw = entry as Record<string, unknown>;
      return {
        column: typeof raw.column === 'string' ? raw.column : '',
        op: typeof raw.op === 'string' ? raw.op : 'eq',
        value: raw.value ?? '',
      };
    });
}

export function sortOf(value: unknown): RecordSort[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) =>
    typeof entry === 'string'
      ? { column: entry, direction: 'asc' as const }
      : {
          column: String((entry as Record<string, unknown>)?.column ?? ''),
          direction: (entry as Record<string, unknown>)?.direction === 'desc' ? 'desc' : 'asc',
        },
  );
}

/** The connection the step has bound for its source, if any. */
export function recordsCredentialId(
  source: string,
  bound: Record<string, string | null | undefined>,
): string | null {
  const types = RECORD_SOURCE_CONNECTIONS[source] ?? [];
  return types.map((type) => bound[type]).find((id): id is string => Boolean(id)) ?? null;
}

/** Waits for the author to stop typing before asking the sheet again. */
function useSettled<T>(value: T, ms = 400): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

/** One lookup per step, shared by every control below it. */
export function useRecordsInspection(
  values: Record<string, unknown>,
  credentialId: string | null,
): { data: RecordsInspection | undefined; isFetching: boolean; enabled: boolean } {
  const source = typeof values.source === 'string' && values.source ? values.source : 'google_sheets';
  // Keyed by content and settled as text, so a new object with the same
  // answer asks nothing, and typing a link asks once when the typing stops.
  const asked = JSON.stringify({
    source,
    credentialId,
    location: asObject(values.location),
    filters: filtersOf(values.filters),
    match: values.match === 'any' ? 'any' : 'all',
    sort: sortOf(values.sort).filter((entry) => entry.column),
    keyColumn: typeof values.key_column === 'string' ? values.key_column : null,
  });
  const settled = useSettled(asked);
  const request = useMemo(() => JSON.parse(settled) as RecordsInspectRequest, [settled]);
  const where = asObject(request.location);
  const enabled =
    Boolean(credentialId) &&
    Object.values(where).some((part) => typeof part === 'string' && part.trim() && !part.includes('{{'));
  const query = useQuery({
    queryKey: ['records-inspect', request],
    queryFn: () => inspectRecords(request),
    enabled,
    staleTime: 10_000,
    placeholderData: (previous) => previous,
  });
  return { data: query.data, isFetching: query.isFetching, enabled };
}

// -- Which list ---------------------------------------------------------------

export function RecordsListRow({
  label,
  value,
  inspection,
  credentialId,
  onChange,
}: {
  label: string;
  value: unknown;
  inspection: RecordsInspection | undefined;
  credentialId: string | null;
  onChange: (next: Record<string, unknown>) => void;
}) {
  const location = asObject(value);
  const spreadsheet = typeof location.spreadsheet === 'string' ? location.spreadsheet : '';
  const sheet = typeof location.sheet === 'string' ? location.sheet : '';
  const tabs = inspection?.lists ?? [];

  let note: string | null = null;
  let warn = false;
  if (!credentialId) {
    note = 'Choose a connection above, then paste the spreadsheet’s link.';
  } else if (!spreadsheet) {
    note = 'Paste the link from your browser’s address bar.';
  } else if (inspection?.error) {
    note = inspection.error;
    warn = true;
  }

  // A link the sheet has answered for (it listed its tabs) is shown
  // as the resource — icon, tab, short link, Open — and the raw link field
  // comes back behind Change. An expression, a refusal or a fresh paste stays
  // in the field.
  const linked =
    Boolean(credentialId) &&
    /^https?:\/\//.test(spreadsheet) &&
    !inspection?.error &&
    tabs.length > 0;
  const [editingLink, setEditingLink] = useState(false);
  const showField = !linked || editingLink;

  return (
    <PanelField label={label} required>
      {showField ? (
        <Input
          aria-label="Spreadsheet link"
          placeholder="https://docs.google.com/spreadsheets/d/…"
          value={spreadsheet}
          autoFocus={editingLink}
          onChange={(event) => onChange({ ...location, spreadsheet: event.target.value })}
          onBlur={() => setEditingLink(false)}
        />
      ) : (
        <div
          className="flex items-center gap-3 rounded-btn border border-line-2 bg-surface px-3 py-2"
          data-testid="linked-spreadsheet"
        >
          <span className="flex size-8 shrink-0 items-center justify-center rounded-sm bg-good-soft text-good-ink" aria-hidden>
            <Sheet className="size-4" />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-semibold text-ink">
              Google Sheet{sheet || inspection?.selected ? ` · ${sheet || inspection?.selected}` : ''}
            </span>
            <span className="block truncate text-sm text-ink-3" title={spreadsheet}>
              {shortLink(spreadsheet)}
            </span>
          </span>
          <a
            href={spreadsheet}
            target="_blank"
            rel="noreferrer"
            className="inline-flex shrink-0 items-center gap-1 text-sm font-semibold text-brand-ink hover:underline"
          >
            Open
            <ExternalLink className="size-3.5" aria-hidden />
          </a>
          <Button variant="ghost" size="sm" onClick={() => setEditingLink(true)}>
            Change
          </Button>
        </div>
      )}
      {tabs.length > 0 && (
        <Select
          value={sheet || inspection?.selected || undefined}
          onValueChange={(next) => onChange({ ...location, sheet: next })}
        >
          <SelectTrigger aria-label="Tab">
            <SelectValue placeholder="Choose a tab" />
          </SelectTrigger>
          <SelectContent>
            {tabs.map((tab) => (
              <SelectItem key={tab} value={tab}>
                {tab}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      {note && (
        <p className={warn ? 'text-xs leading-snug text-warn-ink' : 'text-xs leading-snug text-ink-3'}>
          {note}
        </p>
      )}
    </PanelField>
  );
}

/** "docs.google.com/spreadsheets/d/1AbCdE…" — the link without its scheme,
 *  its id cut, and nothing after it. */
export function shortLink(url: string): string {
  const bare = url.replace(/^https?:\/\//, '').split(/[?#]/)[0] ?? '';
  const match = bare.match(/^(.*\/d\/)([^/]+)/);
  if (!match) return bare;
  const id = match[2]!;
  return `${match[1]}${id.length > 10 ? `${id.slice(0, 10)}…` : id}`;
}

// -- A column -----------------------------------------------------------------

export function RecordColumnRow({
  label,
  description,
  required,
  columns,
  value,
  onChange,
}: {
  label: string;
  description?: string | null;
  required?: boolean;
  columns: RecordColumn[];
  value: unknown;
  onChange: (next: string) => void;
}) {
  return (
    <PanelField label={label} required={required} hint={description}>
      <Combobox
        aria-label={label}
        value={typeof value === 'string' ? value : ''}
        onChange={onChange}
        options={columns.map((column) => ({ value: column.name, label: column.name }))}
        placeholder={columns.length ? 'Choose a column' : 'Type a column name'}
      />
    </PanelField>
  );
}

// -- Conditions ---------------------------------------------------------------

export function RecordConditionsRow({
  label,
  columns,
  value,
  onChange,
  expression,
}: {
  label: string;
  columns: RecordColumn[];
  value: unknown;
  onChange: (next: RecordFilter[]) => void;
  expression: ExpressionContext;
}) {
  const rows = filtersOf(value);
  const [fx, setFx] = useState<Record<number, boolean>>({});
  const patch = (index: number, next: Partial<RecordFilter>) =>
    onChange(rows.map((row, at) => (at === index ? { ...row, ...next } : row)));

  return (
    <PanelField label={label}>
      {rows.length === 0 && (
        <p className="text-xs leading-snug text-ink-3">
          No conditions yet: every record counts. Add one, e.g. Status is TODO.
        </p>
      )}
      <ul className="flex flex-col gap-2">
        {rows.map((row, index) => {
          const operator = OPERATORS.find((op) => op.value === row.op) ?? OPERATORS[0];
          const column = columns.find((entry) => entry.name === row.column);
          const choices = column?.choices ?? [];
          const literal = typeof row.value === 'string' ? row.value : String(row.value ?? '');
          return (
            <li key={index} className="flex flex-col gap-1.5 rounded-btn border border-line p-2">
              <div className="flex items-center gap-1.5">
                <div className="min-w-0 flex-1">
                  <Combobox
                    aria-label={`Condition ${index + 1} column`}
                    value={row.column}
                    onChange={(next) => patch(index, { column: next })}
                    options={columns.map((entry) => ({ value: entry.name, label: entry.name }))}
                    placeholder="Column"
                  />
                </div>
                <Select value={operator.value} onValueChange={(next) => patch(index, { op: next })}>
                  <SelectTrigger aria-label={`Condition ${index + 1} operator`} className="w-auto">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {OPERATORS.map((op) => (
                      <SelectItem key={op.value} value={op.value}>
                        {op.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button
                  variant="icon"
                  size="sm"
                  aria-label={`Remove condition ${index + 1}`}
                  onClick={() => onChange(rows.filter((_, at) => at !== index))}
                >
                  <X size={16} aria-hidden />
                </Button>
              </div>
              {operator.needsValue &&
                (choices.length > 0 && !literal.includes('{{') && !fx[index] ? (
                  <Select value={literal || undefined} onValueChange={(next) => patch(index, { value: next })}>
                    <SelectTrigger aria-label={`Condition ${index + 1} value`}>
                      <SelectValue placeholder="Choose a value" />
                    </SelectTrigger>
                    <SelectContent>
                      {choices.map((choice) => (
                        <SelectItem key={choice} value={choice}>
                          {choice}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                ) : (
                  <ExpressionModeField
                    {...expression}
                    ariaLabel={`Condition ${index + 1} value`}
                    paramType="string"
                    compact
                    toolbarPlacement="inline-end"
                    placeholder="Type a value, or insert a field →"
                    value={literal}
                    onChange={(next) => patch(index, { value: next })}
                    fxMode={Boolean(fx[index])}
                    onToggleFx={() => setFx((current) => ({ ...current, [index]: !current[index] }))}
                  />
                ))}
            </li>
          );
        })}
      </ul>
      <Button
        variant="ghost"
        size="sm"
        className="self-start"
        onClick={() => onChange([...rows, { column: columns[0]?.name ?? '', op: 'eq', value: '' }])}
      >
        <Plus size={14} aria-hidden /> Add a condition
      </Button>
    </PanelField>
  );
}

// -- Order --------------------------------------------------------------------

export function RecordOrderRow({
  label,
  columns,
  value,
  onChange,
}: {
  label: string;
  columns: RecordColumn[];
  value: unknown;
  onChange: (next: RecordSort[]) => void;
}) {
  const rows = sortOf(value);
  const patch = (index: number, next: Partial<RecordSort>) =>
    onChange(rows.map((row, at) => (at === index ? { ...row, ...next } : row)));
  return (
    <PanelField label={label} hint={rows.length ? null : 'Top to bottom, as the sheet has them.'}>
      <ul className="flex flex-col gap-2">
        {rows.map((row, index) => (
          <li key={index} className="flex items-center gap-1.5">
            <div className="min-w-0 flex-1">
              <Combobox
                aria-label={`Order ${index + 1} column`}
                value={row.column}
                onChange={(next) => patch(index, { column: next })}
                options={columns.map((entry) => ({ value: entry.name, label: entry.name }))}
                placeholder="Column"
              />
            </div>
            <Select
              value={row.direction ?? 'asc'}
              onValueChange={(next) => patch(index, { direction: next === 'desc' ? 'desc' : 'asc' })}
            >
              <SelectTrigger aria-label={`Order ${index + 1} direction`} className="w-auto">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="asc">First to last</SelectItem>
                <SelectItem value="desc">Last to first</SelectItem>
              </SelectContent>
            </Select>
            <Button
              variant="icon"
              size="sm"
              aria-label={`Remove order ${index + 1}`}
              onClick={() => onChange(rows.filter((_, at) => at !== index))}
            >
              <X size={16} aria-hidden />
            </Button>
          </li>
        ))}
      </ul>
      <Button
        variant="ghost"
        size="sm"
        className="self-start"
        onClick={() => onChange([...rows, { column: columns[0]?.name ?? '', direction: 'asc' }])}
      >
        <Plus size={14} aria-hidden /> Add an order
      </Button>
    </PanelField>
  );
}

// -- What it would take -------------------------------------------------------

/** "3 records match · next is row 14, Cocoa": the step's answer before it runs. */
export function recordsPreviewSummary(
  inspection: RecordsInspection | undefined,
  nodeType: string,
): string | null {
  if (!inspection || inspection.error || inspection.matched === null) return null;
  const count = inspection.matched;
  const noun = `${count} record${count === 1 ? '' : 's'}`;
  if (count === 0) return 'Nothing matches right now';
  if (!TAKING_NODE_TYPES.has(nodeType)) return `${noun} match`;
  const next = inspection.preview.find((record) => !record.held);
  if (!next) return `${noun} match, all taken by other runs`;
  const first = Object.values(next.fields).find((cell) => String(cell ?? '').trim());
  const row = next.row ? `row ${next.row}` : 'the first';
  return `${noun} match · next is ${row}${first ? `, ${String(first)}` : ''}`;
}

export function RecordsPreview({
  inspection,
  isFetching,
  enabled,
  nodeType,
}: {
  inspection: RecordsInspection | undefined;
  isFetching: boolean;
  enabled: boolean;
  nodeType: string;
}) {
  if (!enabled) {
    return (
      <p className="text-sm text-ink-3">
        Connect Google and paste the spreadsheet’s link to see what this step would read.
      </p>
    );
  }
  if (!inspection) {
    return <p className="text-sm text-ink-3">{isFetching ? 'Reading the sheet…' : 'Nothing read yet.'}</p>;
  }
  if (inspection.error) {
    return <p className="text-sm text-warn-ink">{inspection.error}</p>;
  }
  const headline = recordsPreviewSummary(inspection, nodeType);
  const shown = inspection.columns.slice(0, 3).map((column) => column.name);
  return (
    <div className="flex flex-col gap-2">
      {headline && <p className="text-sm font-medium text-ink">{headline}</p>}
      {inspection.preview.length > 0 && (
        <ul className="flex flex-col gap-1">
          {inspection.preview.map((record, index) => (
            <li
              key={record.row ?? index}
              className="flex items-center gap-2 rounded-btn border border-line px-2 py-1.5 text-sm"
            >
              <span className="shrink-0 font-mono text-xs text-ink-3">
                {record.row ? `row ${record.row}` : '—'}
              </span>
              <span className="min-w-0 flex-1 truncate text-ink-2">
                {shown.map((name) => String(record.fields[name] ?? '')).filter(Boolean).join(' · ')}
              </span>
              {record.held && <span className="shrink-0 text-xs text-warn-ink">taken</span>}
            </li>
          ))}
        </ul>
      )}
      {inspection.skipped_filters > 0 && (
        <p className="text-xs text-ink-3">
          {inspection.skipped_filters === 1 ? 'One condition uses' : `${inspection.skipped_filters} conditions use`}{' '}
          data from the run, so the preview leaves {inspection.skipped_filters === 1 ? 'it' : 'them'} out.
        </p>
      )}
    </div>
  );
}
