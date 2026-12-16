/**
 * FilterBuilder — metadata filters as rows, not as JSON.
 *
 * The filter machinery has existed since 0021 and, until recently, had nothing to
 * filter on: chunk metadata was written `{}`. Now that it carries headings,
 * pages, tags and whatever fields a structured file was mapped with,
 * the remaining gap is that the only way to express a filter was to type a JSON
 * object into a read-only summary line.
 *
 * **Equality only, and the helper text says so.** That is not a simplification
 * of a richer thing: it is exactly what jsonb `@>` does and exactly what the
 * remote stores' match values do, so an operator dropdown would be offering
 * comparisons the retrieval path cannot run. Ranges and negation are a real
 * feature when the storage layer grows them, not a UI affordance to fake now.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { listMetadataKeys, type FilterValue } from '../../lib/api/knowledge';
import { Button, Combobox, Input, Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../ui';

export type FilterMap = Record<string, FilterValue>;

/** The three value kinds the API accepts (`_FilterScalar`). Floats are absent
 *  deliberately — one store's match value rejects them, and float equality on
 *  metadata is fragile wherever it is allowed. */
const VALUE_KINDS = ['text', 'number', 'yesno'] as const;
type ValueKind = (typeof VALUE_KINDS)[number];

const VALUE_KIND_LABEL: Record<ValueKind, string> = {
  text: 'Text',
  number: 'Number',
  yesno: 'Yes / no',
};

interface Row {
  /** Stable across edits, including edits to the key — a React key derived from
   *  the field name would remount the input on every keystroke. */
  id: number;
  key: string;
  kind: ValueKind;
  text: string;
}

function kindOf(value: FilterValue): ValueKind {
  if (typeof value === 'boolean') return 'yesno';
  if (typeof value === 'number') return 'number';
  return 'text';
}

function rowsFrom(filters: FilterMap): Row[] {
  return Object.entries(filters).map(([key, value], index) => ({
    id: index,
    key,
    kind: kindOf(value),
    text: String(value),
  }));
}

function toFilters(rows: Row[]): FilterMap {
  const filters: FilterMap = {};
  for (const row of rows) {
    const key = row.key.trim();
    // A row mid-edit — a key with no value yet, or the reverse — is not a
    // filter. Emitting it would narrow the search to nothing while the user is
    // still typing the thing that was supposed to widen it.
    if (key === '' || row.text === '') continue;
    if (row.kind === 'yesno') filters[key] = row.text === 'true';
    else if (row.kind === 'number' && row.text.trim() !== '' && !Number.isNaN(Number(row.text)))
      filters[key] = Number(row.text);
    else filters[key] = row.text;
  }
  return filters;
}

export function FilterBuilder({
  value,
  onChange,
  kbId,
  idPrefix = 'filter',
}: {
  value: FilterMap;
  onChange: (value: FilterMap) => void;
  /** Whose keys to suggest. Omitted (a node with no KB chosen yet) still gives
   *  a working builder — the key box just has nothing to offer. */
  kbId?: string | null;
  idPrefix?: string;
}) {
  // Seeded once: the rows are the editing state from here on, and re-deriving
  // them from `value` would delete a half-typed key the moment it round-trips.
  const [rows, setRows] = useState<Row[]>(() => rowsFrom(value));
  const [nextId, setNextId] = useState(() => rowsFrom(value).length);

  const keys = useQuery({
    queryKey: ['kb-metadata-keys', kbId],
    queryFn: () => listMetadataKeys(kbId as string),
    enabled: Boolean(kbId),
    // The vocabulary changes only when documents are ingested, so refetching it
    // per filter row would be a request per keystroke's worth of nothing.
    staleTime: 60_000,
  });
  // `?? []` at every hop rather than only on `data`: a suggestion list is a
  // convenience, and a server that answers with a shape this build does not
  // know must cost the user their suggestions, never their filter row.
  const options = (keys.data?.keys ?? []).map((key) => ({
    value: key.name,
    hint: key.sample_values.slice(0, 3).join(' · '),
  }));
  const samplesFor = (name: string) =>
    (keys.data?.keys ?? []).find((key) => key.name === name)?.sample_values ?? [];

  const apply = (next: Row[]) => {
    setRows(next);
    onChange(toFilters(next));
  };
  const edit = (id: number, patch: Partial<Row>) =>
    apply(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));

  return (
    <div className="flex flex-col gap-2">
      {rows.map((row) => (
        <div key={row.id} className="flex items-center gap-2">
          <div className="min-w-0 flex-1">
            <Combobox
              id={`${idPrefix}-key-${row.id}`}
              aria-label="Field"
              placeholder="Field"
              value={row.key}
              options={options}
              onChange={(key) => edit(row.id, { key })}
            />
          </div>
          <div className="w-[7.5rem] shrink-0">
            <Select
              value={row.kind}
              onValueChange={(kind) =>
                edit(row.id, {
                  kind: kind as ValueKind,
                  // Switching to yes/no from free text cannot keep the text: a
                  // half-typed word is not a boolean, and `false` is a safer
                  // landing than silently reading it as `true`.
                  text: kind === 'yesno' && row.text !== 'true' ? 'false' : row.text,
                })
              }
            >
              <SelectTrigger aria-label="Value type">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {VALUE_KINDS.map((kind) => (
                  <SelectItem key={kind} value={kind}>
                    {VALUE_KIND_LABEL[kind]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="min-w-0 flex-1">
            {row.kind === 'yesno' ? (
              <Select value={row.text} onValueChange={(text) => edit(row.id, { text })}>
                <SelectTrigger aria-label="Value">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="true">Yes</SelectItem>
                  <SelectItem value="false">No</SelectItem>
                </SelectContent>
              </Select>
            ) : row.kind === 'number' ? (
              <Input
                aria-label="Value"
                type="number"
                value={row.text}
                onChange={(event) => edit(row.id, { text: event.target.value })}
              />
            ) : (
              <Input
                aria-label="Value"
                list={`${idPrefix}-values-${row.id}`}
                value={row.text}
                onChange={(event) => edit(row.id, { text: event.target.value })}
              />
            )}
            {row.kind === 'text' && (
              // A datalist rather than a second combobox: the values are a hint
              // over a free-text box, and turning the box into a picker would
              // imply the sampled values are the only ones that exist.
              <datalist id={`${idPrefix}-values-${row.id}`}>
                {samplesFor(row.key).map((sample) => (
                  <option key={sample} value={sample} />
                ))}
              </datalist>
            )}
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={`Remove filter ${row.key || row.id + 1}`}
            onClick={() => apply(rows.filter((entry) => entry.id !== row.id))}
          >
            Remove
          </Button>
        </div>
      ))}
      <div className="flex items-center gap-3">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          onClick={() => {
            setNextId(nextId + 1);
            apply([...rows, { id: nextId, key: '', kind: 'text', text: '' }]);
          }}
        >
          Add filter
        </Button>
        {rows.length > 0 && (
          <span className="text-xs text-ink-3">
            Documents match when the field equals this value.
          </span>
        )}
      </div>
    </div>
  );
}
