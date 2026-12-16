import { describe, expect, it } from 'vitest';

import {
  coerceExample,
  emptyRow,
  mergeImported,
  rowsFromItems,
  rowsFromSample,
  rowsFromSchema,
  schemaFromItems,
  schemaFromRows,
  schemaText,
  type SchemaRow,
} from './schema-rows';

/** Rows without their disposable ids — what the round-trip law is about. */
function shape(rows: SchemaRow[]): unknown[] {
  return rows.map(({ name, type, required, example, children }) => ({
    name,
    type,
    required,
    example,
    children: shape(children),
  }));
}

function row(overrides: Partial<SchemaRow>): SchemaRow {
  return emptyRow(overrides);
}

describe('rows ⇄ schema', () => {
  it('reads a schema into typed rows', () => {
    const rows = rowsFromSchema({
      type: 'object',
      properties: {
        email: { type: 'string', examples: ['ada@example.com'] },
        seats: { type: 'integer' },
      },
      required: ['email'],
    });
    expect(shape(rows)).toEqual([
      { name: 'email', type: 'string', required: true, example: 'ada@example.com', children: [] },
      { name: 'seats', type: 'integer', required: false, example: '', children: [] },
    ]);
  });

  it('round-trips rows → schema → rows', () => {
    // The law the builder rests on: anything it can show, it can save and
    // read back. The moment it fails, saving silently eats fields.
    const rows = [
      row({ name: 'email', type: 'string', required: true, example: 'ada@example.com' }),
      row({
        name: 'customer',
        type: 'object',
        children: [row({ name: 'name', type: 'string', example: 'Ada' })],
      }),
      row({
        name: 'lines',
        type: 'array',
        children: [
          row({ name: 'sku', type: 'string', example: 'A-1' }),
          row({ name: 'qty', type: 'integer', required: true, example: '2' }),
        ],
      }),
      row({ name: 'tag', type: 'any' }),
    ];
    expect(shape(rowsFromSchema(schemaFromRows(rows)))).toEqual(shape(rows));
  });

  it('writes the dialect the server validates', () => {
    const schema = schemaFromRows([
      row({ name: 'email', type: 'string', required: true }),
      row({ name: 'lines', type: 'array', children: [row({ name: 'sku', type: 'string' })] }),
    ]);
    expect(schema).toEqual({
      type: 'object',
      properties: {
        email: { type: 'string' },
        lines: { type: 'array', items: { type: 'object', properties: { sku: { type: 'string' } } } },
      },
      required: ['email'],
    });
  });

  it('leaves an unnamed row out — it is not a field yet', () => {
    const schema = schemaFromRows([row({ name: 'ok', type: 'string' }), row({ name: '  ' })]);
    expect(Object.keys((schema?.properties ?? {}) as object)).toEqual(['ok']);
  });

  it('describes nothing as nothing, not as an empty object', () => {
    // `undefined` clears the param. `{"type": "object"}` would tell the
    // contract endpoint "this trigger sends an object with no fields".
    expect(schemaFromRows([])).toBeUndefined();
    expect(schemaFromRows([row({ name: '' })])).toBeUndefined();
  });

  it('renders `any` as a row with no type', () => {
    expect(schemaFromRows([row({ name: 'tag', type: 'any' })])).toEqual({
      type: 'object',
      properties: { tag: {} },
    });
  });

  it('accepts a schema still stored as text', () => {
    const rows = rowsFromSchema('{"type":"object","properties":{"a":{"type":"string"}}}');
    expect(rows.map((r) => r.name)).toEqual(['a']);
  });

  it('yields no rows for something that is not a schema', () => {
    expect(rowsFromSchema('{{ $json["schema"] }}')).toEqual([]);
    expect(rowsFromSchema(null)).toEqual([]);
    expect(rowsFromSchema({ type: 'object' })).toEqual([]);
  });
});

describe('property order', () => {
  // Reorder without drag rests entirely on `propertiesOf` writing a plain
  // object in the rows' own array order, and `Object.entries` reading it back
  // the same way. Both are load-bearing JS guarantees (insertion order for
  // string keys), not an accident — pinned here rather than trusted.
  it('serializes properties in the rows’ own order, not alphabetically', () => {
    const rows = [row({ name: 'b', type: 'string' }), row({ name: 'a', type: 'string' })];
    const schema = schemaFromRows(rows);
    expect(Object.keys(schema?.properties as object)).toEqual(['b', 'a']);
  });

  it('reads that order back the same way, all the way through a save', () => {
    const reordered = [
      row({ name: 'c', type: 'string' }),
      row({ name: 'a', type: 'string' }),
      row({ name: 'b', type: 'string' }),
    ];
    const roundTripped = rowsFromSchema(schemaFromRows(reordered));
    expect(roundTripped.map((r) => r.name)).toEqual(['c', 'a', 'b']);
  });
});

describe('field descriptions', () => {
  it('round-trips a description through the schema', () => {
    const rows = [row({ name: 'email', type: 'string', description: 'Login address' })];
    const schema = schemaFromRows(rows);
    expect(schema).toEqual({
      type: 'object',
      properties: { email: { type: 'string', description: 'Login address' } },
    });
    expect(rowsFromSchema(schema)[0].description).toBe('Login address');
  });

  it('writes nothing for a blank description', () => {
    const schema = schemaFromRows([row({ name: 'email', type: 'string', description: '  ' })]);
    expect(schema).toEqual({ type: 'object', properties: { email: { type: 'string' } } });
  });

  it('is admissible to the contract dialect — no `$ref` or combinator involved', () => {
    // sdk/contract.py's `_validate` rejects only `$ref`/`oneOf`/`anyOf`/`allOf`/`not`;
    // `description` was already legal JSON Schema before this task, so nothing
    // on the backend needs to change to carry it.
    const schema = schemaFromRows([
      row({ name: 'notes', type: 'string', description: 'Free text left by the agent' }),
    ]);
    expect(schema?.properties).toEqual({
      notes: { type: 'string', description: 'Free text left by the agent' },
    });
  });
});

describe('coerceExample', () => {
  it('types the example by the row', () => {
    expect(coerceExample('3', 'integer')).toBe(3);
    expect(coerceExample('true', 'boolean')).toBe(true);
    expect(coerceExample('{"a":1}', 'object')).toEqual({ a: 1 });
    expect(coerceExample('  spaced  ', 'string')).toBe('  spaced  ');
  });

  it('drops an example that does not match its type', () => {
    // A wrong example is worse than none: it is the value the test-input form
    // will seed, and the one a reader takes as fact.
    expect(coerceExample('lots', 'number')).toBeUndefined();
    expect(coerceExample('yes', 'boolean')).toBeUndefined();
    expect(coerceExample('not json', 'object')).toBeUndefined();
    expect(coerceExample('', 'string')).toBeUndefined();
  });
});

describe('rowsFromSample', () => {
  it('types every field from one pasted payload', () => {
    const rows = rowsFromSample({
      email: 'ada@example.com',
      seats: 3,
      ratio: 0.5,
      active: true,
      customer: { name: 'Ada' },
      lines: [{ sku: 'A-1' }],
    });
    expect(shape(rows)).toEqual([
      { name: 'email', type: 'string', required: false, example: 'ada@example.com', children: [] },
      { name: 'seats', type: 'integer', required: false, example: '3', children: [] },
      { name: 'ratio', type: 'number', required: false, example: '0.5', children: [] },
      { name: 'active', type: 'boolean', required: false, example: 'true', children: [] },
      {
        name: 'customer',
        type: 'object',
        required: false,
        example: '',
        children: [
          { name: 'name', type: 'string', required: false, example: 'Ada', children: [] },
        ],
      },
      {
        name: 'lines',
        type: 'array',
        required: false,
        example: '',
        children: [{ name: 'sku', type: 'string', required: false, example: 'A-1', children: [] }],
      },
    ]);
  });

  it('keeps a null field as an untyped row', () => {
    // Power Automate's generator drops it, and the author is then mapping a
    // field their own schema denies exists.
    expect(shape(rowsFromSample({ nickname: null }))).toEqual([
      { name: 'nickname', type: 'any', required: false, example: '', children: [] },
    ]);
  });

  it('marks nothing required', () => {
    // One payload is not a promise — the author ticks what is guaranteed.
    const rows = rowsFromSample({ a: 1, b: 'x', c: { d: true } });
    expect(rows.every((r) => !r.required)).toBe(true);
    expect(rows[2].children.every((r) => !r.required)).toBe(true);
  });
});

describe('mergeImported', () => {
  it('keeps every existing row — nothing is removed', () => {
    const existing = [row({ name: 'email', type: 'string', required: true, example: 'a@b.com' })];
    const merged = mergeImported(existing, []);
    expect(shape(merged)).toEqual(shape(existing));
  });

  it('lets the existing row win on type, required and example', () => {
    const existing = [row({ name: 'seats', type: 'integer', required: true, example: '3' })];
    const incoming = rowsFromSample({ seats: 'a lot' }); // sampled as a string
    const merged = mergeImported(existing, incoming);
    expect(shape(merged)).toEqual([
      { name: 'seats', type: 'integer', required: true, example: '3', children: [] },
    ]);
  });

  it('appends a name the existing rows do not have', () => {
    const existing = [row({ name: 'email', type: 'string' })];
    const incoming = rowsFromSample({ email: 'x', seats: 3 });
    const merged = mergeImported(existing, incoming);
    expect(merged.map((r) => r.name)).toEqual(['email', 'seats']);
  });

  it('merges nested children the same way, by name', () => {
    const existing = [
      row({
        name: 'customer',
        type: 'object',
        children: [row({ name: 'name', type: 'string', example: 'Ada', required: true })],
      }),
    ];
    const incoming = rowsFromSample({ customer: { name: 'someone else', email: 'x@y.com' } });
    const merged = mergeImported(existing, incoming);
    expect(shape(merged)).toEqual([
      {
        name: 'customer',
        type: 'object',
        required: false,
        example: '',
        children: [
          // existing child wins
          { name: 'name', type: 'string', required: true, example: 'Ada', children: [] },
          // new child appends
          { name: 'email', type: 'string', required: false, example: 'x@y.com', children: [] },
        ],
      },
    ]);
  });

  it('round-trips through a schema — the merge output is still a valid schema', () => {
    const existing = rowsFromSample({ a: 1 });
    const incoming = rowsFromSample({ a: 2, b: 'x' });
    const merged = mergeImported(existing, incoming);
    expect(schemaFromRows(merged)).toEqual({
      type: 'object',
      properties: { a: { type: 'integer', examples: [1] }, b: { type: 'string', examples: ['x'] } },
    });
  });
});

describe('schemaText', () => {
  it('pretty-prints a schema and passes text through', () => {
    expect(schemaText({ type: 'object' })).toBe('{\n  "type": "object"\n}');
    expect(schemaText('half typed {')).toBe('half typed {');
    expect(schemaText(null)).toBe('');
  });
});

describe('rowsFromItems', () => {
  const items = [
    { json: { id: 1, note: 'first' } },
    { json: { id: 2, note: null, extra: true } },
  ];

  it('merges every item, not just the first', () => {
    // A field the second item carries is a field the step produces; a contract
    // built from item one breaks on the next run.
    expect(rowsFromItems(items).map((row) => row.name)).toEqual(['id', 'note', 'extra']);
  });

  it('widens a type that disagrees across items rather than picking one', () => {
    const [row] = rowsFromItems([{ json: { v: 1 } }, { json: { v: 'x' } }]);
    expect(row.type).toBe('any');
  });

  it('keeps a type when the other sighting was a null', () => {
    const rows = rowsFromItems(items);
    expect(rows.find((row) => row.name === 'note')?.type).toBe('string');
  });

  it('promotes nothing to required', () => {
    expect(rowsFromItems(items).every((row) => !row.required)).toBe(true);
  });

  it('produces the dialect the drift check compares against', () => {
    expect(schemaFromItems([{ json: { id: 1 } }])).toEqual({
      type: 'object',
      properties: { id: { type: 'integer', examples: [1] } },
    });
  });

  it('accepts bare payloads as well as {json} items', () => {
    expect(schemaFromItems([{ id: 'x' }])).toEqual({
      type: 'object',
      properties: { id: { type: 'string', examples: ['x'] } },
    });
  });

  it('describes nothing when the run returned nothing', () => {
    expect(schemaFromItems([])).toBeUndefined();
  });
});
