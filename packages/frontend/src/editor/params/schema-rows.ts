/**
 * The correctness core of the Schema Builder: JSON Schema ⇄ editable
 * rows, and a schema generated from a pasted sample.
 *
 * The builder exists because the alternative is what shipped before it: a
 * `json` param whose label says "Fields this trigger sends" and whose control
 * is a textarea you hand-write JSON Schema into. Power Automate's
 * generate-from-sample makes the same mistake from the other end — it writes
 * the schema for you and then shows you the raw JSON Schema to edit. Make's
 * typed row editor is the one good answer in the market, and this is that,
 * with the JSON kept as a synced escape hatch rather than the primary surface.
 *
 * Pure by design (no React): the round trip is a law, and a law wants a unit
 * test, not a rendering harness.
 *
 * **Round-trip law:** `rowsFromSchema(schemaFromRows(rows))` preserves every
 * row's name, type, required flag, example and children. It holds by
 * construction — `schemaFromRows` writes only what `rowsFromSchema` reads — and
 * is asserted directly in the tests, because the moment it fails the builder
 * silently eats fields on save.
 *
 * The dialect is the server's (`tamtree_kernel.contract`): `type`, `properties`,
 * `items`, `required`, plus JSON Schema's own `examples` for the sample value
 * an author types. Nothing else survives a round trip, which is exactly why
 * `validate_schema` refuses `$ref` and friends at the other end.
 */

/** The types a row can take. `any` is an honest unknown — the row exists, the
 *  type does not, which is what a null in a sample means (rule 2 in
 *  `tamtree_kernel.contract`). It serializes to a schema with no `type`. */
export const ROW_TYPES = [
  'string',
  'number',
  'integer',
  'boolean',
  'object',
  'array',
  'any',
] as const;

export type RowType = (typeof ROW_TYPES)[number];

export interface SchemaRow {
  /** Stable identity for React keys and edits — never serialized. */
  id: string;
  name: string;
  type: RowType;
  required: boolean;
  /** What the author typed as an example, kept as raw text so a half-typed
   *  number is not thrown away mid-keystroke. Coerced on serialization. */
  example: string;
  /** An object's fields, or — for `array` — the fields of one element. An
   *  array with no children is an array of anything. */
  children: SchemaRow[];
  /** UI-only, like `id`: never serialized. A group row loaded from a
   *  schema or a sample starts collapsed (it's a 6-field payload, not
   *  something to skim expanded); one just added starts open, because adding
   *  it *is* the reason to fill it in. */
  collapsed: boolean;
  /** Serialized as JSON Schema `description`. Already admissible to
   *  the contract validator (`sdk/contract.py` rejects only `$ref` and the
   *  combinators), so no backend change is needed to carry it. */
  description: string;
  /** UI-only, like `collapsed`: never serialized. "Add description"
   *  reveals the third line before anything has been typed into it; once
   *  `description` itself holds text the line stays regardless of this flag. */
  descriptionOpen: boolean;
}

type JsonObject = Record<string, unknown>;

let counter = 0;

/** Row ids are local and disposable: they exist so React can key a list whose
 *  rows are reordered and renamed, and they never reach the saved schema. */
export function newRowId(): string {
  counter += 1;
  return `row-${counter}`;
}

export function emptyRow(overrides: Partial<SchemaRow> = {}): SchemaRow {
  return {
    id: newRowId(),
    name: '',
    type: 'string',
    required: false,
    example: '',
    children: [],
    collapsed: false,
    description: '',
    descriptionOpen: false,
    ...overrides,
  };
}

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Parse a schema that may arrive as an object or as text (a `json` param
 *  holds the raw string while it is mid-edit). Anything else yields null. */
export function asSchemaObject(value: unknown): JsonObject | null {
  if (typeof value === 'string') {
    if (!value.trim()) return null;
    try {
      const parsed: unknown = JSON.parse(value);
      return isObject(parsed) ? parsed : null;
    } catch {
      return null;
    }
  }
  return isObject(value) ? value : null;
}

function rowTypeOf(schema: JsonObject): RowType {
  const declared = schema['type'];
  // A union (`["string", "null"]`) has no single row to sit in; `any` is the
  // honest rendering, and the JSON view still shows what it really is.
  const name = typeof declared === 'string' ? declared : undefined;
  if (name && (ROW_TYPES as readonly string[]).includes(name)) return name as RowType;
  if (!name && isObject(schema['properties'])) return 'object';
  return 'any';
}

function exampleOf(schema: JsonObject): string {
  const examples = schema['examples'];
  const first = Array.isArray(examples) && examples.length > 0 ? examples[0] : undefined;
  if (first === undefined) return '';
  return typeof first === 'string' ? first : JSON.stringify(first);
}

function descriptionOf(schema: JsonObject): string {
  const description = schema['description'];
  return typeof description === 'string' ? description : '';
}

/** A schema → the rows the builder edits. Reads only what `schemaFromRows`
 *  writes; anything else in the document is left to the JSON view. */
export function rowsFromSchema(value: unknown, depth = 0): SchemaRow[] {
  const schema = asSchemaObject(value);
  if (!schema || depth > 6) return [];
  const properties = schema['properties'];
  if (!isObject(properties)) return [];
  const required = new Set(
    Array.isArray(schema['required'])
      ? (schema['required'] as unknown[]).filter((name): name is string => typeof name === 'string')
      : [],
  );
  return Object.entries(properties).map(([name, child]) => {
    const childSchema = isObject(child) ? child : {};
    const type = rowTypeOf(childSchema);
    return {
      id: newRowId(),
      name,
      type,
      required: required.has(name),
      example: exampleOf(childSchema),
      children:
        type === 'array'
          ? rowsFromSchema(childSchema['items'], depth + 1)
          : rowsFromSchema(childSchema, depth + 1),
      // A schema loaded from storage is read, not authored right now —
      // a 10-field payload rendered fully expanded is the screenshot this plan
      // exists to fix.
      collapsed: type === 'object' || type === 'array',
      description: descriptionOf(childSchema),
      descriptionOpen: false,
    };
  });
}

/** Coerce the example text to the row's type. Unparseable text is dropped
 *  rather than saved as a string of the wrong type: an example is a hint, and
 *  a wrong one is worse than none. */
export function coerceExample(text: string, type: RowType): unknown {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  switch (type) {
    case 'string':
      return text;
    case 'number':
    case 'integer': {
      const parsed = Number(trimmed);
      return Number.isFinite(parsed) ? parsed : undefined;
    }
    case 'boolean':
      if (trimmed === 'true') return true;
      if (trimmed === 'false') return false;
      return undefined;
    case 'object':
    case 'array':
      try {
        return JSON.parse(trimmed) as unknown;
      } catch {
        return undefined;
      }
    default:
      // `any`: whatever it parses as, else the text itself.
      try {
        return JSON.parse(trimmed) as unknown;
      } catch {
        return text;
      }
  }
}

function schemaForRow(row: SchemaRow): JsonObject {
  const schema: JsonObject = {};
  if (row.type !== 'any') schema['type'] = row.type;
  if (row.description.trim() !== '') schema['description'] = row.description;
  if (row.type === 'object' && row.children.length > 0) {
    Object.assign(schema, propertiesOf(row.children));
  }
  if (row.type === 'array' && row.children.length > 0) {
    schema['items'] = { type: 'object', ...propertiesOf(row.children) };
  }
  const example = coerceExample(row.example, row.type);
  if (example !== undefined) schema['examples'] = [example];
  return schema;
}

function propertiesOf(rows: SchemaRow[]): JsonObject {
  const properties: JsonObject = {};
  const required: string[] = [];
  for (const row of rows) {
    const name = row.name.trim();
    // An unnamed row is a row someone is still typing — it is not a field yet,
    // and writing `"": {}` into the schema would make it one.
    if (!name) continue;
    properties[name] = schemaForRow(row);
    if (row.required) required.push(name);
  }
  const out: JsonObject = {};
  if (Object.keys(properties).length > 0) out['properties'] = properties;
  if (required.length > 0) out['required'] = required;
  return out;
}

/** Rows → the schema saved on the param. An empty builder yields `undefined`
 *  (clear the param) rather than `{"type": "object"}` — "I described nothing"
 *  and "I described an object with no fields" mean different things to the
 *  contract endpoint, and only the first is true here. */
export function schemaFromRows(rows: SchemaRow[]): JsonObject | undefined {
  const body = propertiesOf(rows);
  if (!body['properties']) return undefined;
  return { type: 'object', ...body };
}

/** A pasted JSON sample → rows, with the traps named.
 *
 * Power Automate's generator drops null fields entirely and marks everything
 * else required; both are wrong in the same direction — they make a guess and
 * present it as a promise. Here a null becomes an `any` row (the field exists,
 * its type is unknown) and **nothing is marked required**: the author ticks
 * what is actually guaranteed, on rows they can see, before it is a promise.
 */
export function rowsFromSample(value: unknown, depth = 0): SchemaRow[] {
  if (!isObject(value) || depth > 6) return [];
  return Object.entries(value).map(([name, child]) => {
    const type = sampleType(child);
    const nested =
      type === 'object'
        ? rowsFromSample(child, depth + 1)
        : type === 'array'
          ? rowsFromSample(firstObject(child), depth + 1)
          : [];
    return {
      id: newRowId(),
      name,
      type,
      required: false,
      example: nested.length > 0 || child === null ? '' : exampleText(child),
      children: nested,
      collapsed: type === 'object' || type === 'array',
      description: '',
      descriptionOpen: false,
    };
  });
}

function firstObject(value: unknown): unknown {
  return Array.isArray(value) ? value.find((element) => isObject(element)) : undefined;
}

function sampleType(value: unknown): RowType {
  if (value === null) return 'any'; // rule 2: unknown, not absent
  if (typeof value === 'boolean') return 'boolean';
  if (typeof value === 'number') return Number.isInteger(value) ? 'integer' : 'number';
  if (typeof value === 'string') return 'string';
  if (Array.isArray(value)) return 'array';
  if (isObject(value)) return 'object';
  return 'any';
}

function exampleText(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return '';
  }
}

/**
 * A second pass over the sample importer. `SchemaBuilder` used to
 * hand a freshly generated sample straight to `commit`, replacing every row
 * that was already there with no merge, no confirm, no undo: data loss, not
 * a styling problem (plan3.4). This is the merge half of the fix — the
 * review step that offers Replace/Merge lives in the component.
 *
 * Existing rows win on type, required and example: a field the author has
 * already reviewed and corrected does not get silently reset by a new
 * sample that happens to type it differently. A name the existing rows don't
 * have is new information and appends. Nothing already present is ever
 * removed — that is what makes this the non-destructive half of the choice.
 */
export function mergeImported(existing: SchemaRow[], incoming: SchemaRow[]): SchemaRow[] {
  const merged = existing.map((row) => {
    if (!row.name.trim()) return row;
    const match = incoming.find((candidate) => candidate.name === row.name);
    if (!match) return row;
    const nests = row.type === 'object' || row.type === 'array';
    return nests ? { ...row, children: mergeImported(row.children, match.children) } : row;
  });
  const known = new Set(existing.map((row) => row.name));
  for (const row of incoming) {
    if (!known.has(row.name)) merged.push(row);
  }
  return merged;
}

/** The schema as text for the JSON view — pretty-printed, empty for nothing. */
export function schemaText(value: unknown): string {
  const schema = asSchemaObject(value);
  if (!schema) return typeof value === 'string' ? value : '';
  return JSON.stringify(schema, null, 2);
}

/**
 * The items a Code node just returned → rows, merged across all of
 * them.
 *
 * Every item, not just the first: a step whose second item carries a field the
 * first did not is a step that produces that field, and a contract built from
 * item one breaks on the next run. Mirrors the server's
 * `infer_schema_from_items` deliberately — same merge, same "a null is an
 * untyped field", same "nothing is required" — because the promoted schema has
 * to be the one the drift check will later compare against.
 *
 * Types that disagree across items widen to `any` rather than picking a
 * winner: "sometimes a number, sometimes a string" is a fact, and a row that
 * claimed one of them would be a lie the author has no reason to doubt.
 */
export function rowsFromItems(items: readonly unknown[]): SchemaRow[] {
  const merged: SchemaRow[] = [];
  const byName = new Map<string, SchemaRow>();
  for (const item of items.slice(0, 20)) {
    const payload = isObject(item) ? item['json'] : undefined;
    for (const row of rowsFromSample(isObject(payload) ? payload : item)) {
      const seen = byName.get(row.name);
      if (!seen) {
        byName.set(row.name, row);
        merged.push(row);
        continue;
      }
      if (seen.type !== row.type && row.type !== 'any') {
        seen.type = seen.type === 'any' ? row.type : 'any';
      }
      if (!seen.example) seen.example = row.example;
      seen.children = mergeRows(seen.children, row.children);
    }
  }
  return merged;
}

function mergeRows(left: SchemaRow[], right: SchemaRow[]): SchemaRow[] {
  const out = [...left];
  const byName = new Map(out.map((row) => [row.name, row]));
  for (const row of right) {
    const seen = byName.get(row.name);
    if (!seen) {
      out.push(row);
      byName.set(row.name, row);
      continue;
    }
    if (seen.type !== row.type && row.type !== 'any') {
      seen.type = seen.type === 'any' ? row.type : 'any';
    }
    if (!seen.example) seen.example = row.example;
    seen.children = mergeRows(seen.children, row.children);
  }
  return out;
}

/** The one-click promotion: run output → the schema saved on the step. */
export function schemaFromItems(items: readonly unknown[]): JsonObject | undefined {
  return schemaFromRows(rowsFromItems(items));
}
