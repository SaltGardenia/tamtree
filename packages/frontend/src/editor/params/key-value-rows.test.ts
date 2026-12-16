import { describe, expect, it } from 'vitest';

import {
  duplicateKvNames,
  emptyKvRow,
  isKvEditable,
  kvRowsFromText,
  kvRowsFromValue,
  kvRowsLabel,
  kvRowsText,
  kvValueFromRows,
  newKvId,
  type KvRow,
} from './key-value-rows';

const row = (name: string, value: string, json = false): KvRow => ({
  id: newKvId(),
  name,
  value,
  json,
});

describe('kvRowsFromValue / kvValueFromRows', () => {
  it('reads a map param into rows in property order', () => {
    const rows = kvRowsFromValue({ email: '{{ $json["email"] }}', status: 'new' }, 'map');
    expect(rows.map((r) => [r.name, r.value, r.json])).toEqual([
      ['email', '{{ $json["email"] }}', false],
      ['status', 'new', false],
    ]);
  });

  it('reads a rows param (the Code node’s input_data) into rows', () => {
    const rows = kvRowsFromValue([{ key: 'who', value: '{{ $json["name"] }}' }], 'rows');
    expect(rows.map((r) => [r.name, r.value])).toEqual([['who', '{{ $json["name"] }}']]);
  });

  it('carries a structured value as JSON text and marks the row', () => {
    const rows = kvRowsFromValue({ total: { field: 'amount', op: 'sum' } }, 'map');
    expect(rows[0].json).toBe(true);
    expect(JSON.parse(rows[0].value)).toEqual({ field: 'amount', op: 'sum' });
  });

  it('round-trips: rows → value → rows preserves every named row, in order', () => {
    const rows = [
      row('email', '{{ $json["email"] }}'),
      row('total', '{"field":"amount","op":"sum"}', true),
      row('status', 'new'),
    ];
    for (const shape of ['map', 'rows'] as const) {
      const back = kvRowsFromValue(kvValueFromRows(rows, shape), shape);
      expect(back.map((r) => [r.name, r.json])).toEqual([
        ['email', false],
        ['total', true],
        ['status', false],
      ]);
      expect(JSON.parse(back[1].value)).toEqual({ field: 'amount', op: 'sum' });
    }
  });

  it('drops a row that has no name yet — it is a row in progress, not a pair', () => {
    const rows = [row('', 'orphan'), row('kept', '1')];
    expect(kvValueFromRows(rows, 'map')).toEqual({ kept: '1' });
    expect(kvValueFromRows(rows, 'rows')).toEqual([{ key: 'kept', value: '1' }]);
  });

  it('keeps unparseable JSON as the author’s text rather than throwing it away', () => {
    const rows = [row('total', '{"field": "amo', true)];
    expect(kvValueFromRows(rows, 'map')).toEqual({ total: '{"field": "amo' });
  });

  it('trims the name it writes, so a stray space is not a second field', () => {
    expect(kvValueFromRows([row('  email  ', 'x')], 'map')).toEqual({ email: 'x' });
  });

  it('reads a list param into one nameless row per cell, in order', () => {
    const rows = kvRowsFromValue(['a', 2, '{{ $json["email"] }}'], 'list');
    expect(rows.map((r) => [r.name, r.value, r.json])).toEqual([
      ['', 'a', false],
      ['', '2', true],
      ['', '{{ $json["email"] }}', false],
    ]);
  });

  it('a list keeps its blank cells — dropping one would shift every column after it', () => {
    const rows = [row('', 'Ada'), row('', ''), row('', '{{ $json["total"] }}')];
    expect(kvValueFromRows(rows, 'list')).toEqual(['Ada', '', '{{ $json["total"] }}']);
  });

  it('round-trips a list: values and their order, blanks included', () => {
    const rows = [row('', 'Ada'), row('', ''), row('', '{"n":1}', true)];
    const back = kvRowsFromValue(kvValueFromRows(rows, 'list'), 'list');
    expect(back.map((r) => [r.value, r.json])).toEqual([
      ['Ada', false],
      ['', false],
      ['{\n  "n": 1\n}', true],
    ]);
  });

  it('an empty row starts blank and not JSON', () => {
    const blank = emptyKvRow();
    expect(blank).toMatchObject({ name: '', value: '', json: false });
  });
});

describe('isKvEditable', () => {
  it('accepts an empty value and a plain object for a map', () => {
    expect(isKvEditable(null, 'map')).toBe(true);
    expect(isKvEditable({}, 'map')).toBe(true);
    expect(isKvEditable({ a: 1 }, 'map')).toBe(true);
  });

  it('refuses a whole-param expression — rows would silently drop it', () => {
    expect(isKvEditable('{{ $json["everything"] }}', 'map')).toBe(false);
  });

  it('refuses a list where a map belongs, and a scalar anywhere', () => {
    expect(isKvEditable([1, 2], 'map')).toBe(false);
    expect(isKvEditable(7, 'rows')).toBe(false);
  });

  it('accepts a list of objects for the rows shape', () => {
    expect(isKvEditable([{ key: 'a', value: 'b' }], 'rows')).toBe(true);
  });

  it('accepts any array for the list shape, and nothing else', () => {
    expect(isKvEditable([], 'list')).toBe(true);
    expect(isKvEditable(['a', 2, null, true], 'list')).toBe(true);
    // Structure in a cell is edited as JSON text in its row, as a map's value
    // is — refusing it here would make the row's own JSON toggle empty the
    // editor.
    expect(isKvEditable([{ a: 1 }], 'list')).toBe(true);
    expect(isKvEditable({ a: 1 }, 'list')).toBe(false);
    expect(isKvEditable('{{ $json["row"] }}', 'list')).toBe(false);
  });
});

describe('kvRowsLabel', () => {
  it('names a list’s rows after its own noun, and leaves the other two shapes alone', () => {
    expect(kvRowsLabel('cell', 'list')).toBe('Cells');
    expect(kvRowsLabel('field', 'map')).toBe('Fields');
    expect(kvRowsLabel('header', 'map')).toBe('Rows');
    expect(kvRowsLabel('input', 'rows')).toBe('Rows');
  });
});

describe('the JSON escape hatch', () => {
  it('serializes the rows as the value the engine reads', () => {
    expect(JSON.parse(kvRowsText([row('a', '1')], 'map'))).toEqual({ a: '1' });
    expect(JSON.parse(kvRowsText([row('a', '1')], 'rows'))).toEqual([{ key: 'a', value: '1' }]);
  });

  it('parses text back into rows', () => {
    expect(kvRowsFromText('{"a": "1"}', 'map')?.map((r) => [r.name, r.value])).toEqual([
      ['a', '1'],
    ]);
  });

  it('is null for invalid JSON and for valid JSON of the wrong container', () => {
    expect(kvRowsFromText('{"a": ', 'map')).toBeNull();
    expect(kvRowsFromText('[1, 2]', 'map')).toBeNull();
  });

  it('treats empty text as no rows rather than as a parse failure', () => {
    expect(kvRowsFromText('   ', 'map')).toEqual([]);
  });
});

describe('duplicateKvNames', () => {
  it('names what is used twice, ignoring blanks and surrounding space', () => {
    const names = duplicateKvNames([row('x', '1'), row(' x ', '2'), row('', '3'), row('y', '4')]);
    expect([...names]).toEqual(['x']);
  });
});
