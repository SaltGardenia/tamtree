/**
 * Which `json`/`collection` params render as key/value rows, and what
 * one row is called in each.
 *
 * A table rather than a heuristic. "It looks like an object, so give it rows"
 * is wrong for half of them: a trigger's `input_schema` is a schema (and
 * already has `SchemaBuilder`), Sort's `keys`, Switch's `cases`,
 * Classify's `categories` and an Agent's `members` are lists of *structured*
 * entries with rules of their own, and a Code node's `packages` /
 * `network_hosts` are name lists settled before the run rather than per item —
 * an expression in one of them would resolve against nothing.
 *
 * What belongs here is a param whose leaves are values resolved **per item**:
 * a name→value map (`map` / `rows`), or — for exactly one param so far — a
 * bare array of cells (`list`). That set is small enough to name.
 *
 * Keyed by node type as well as param name, because `fields` means "the fields
 * to set" on Set and "the aggregations to compute" on Aggregate — the same word
 * for two different things, which is exactly why `alpha` is keyed this way in
 * `ParamPanel` too.
 */

import type { KvShape } from './key-value-rows';

export interface KeyValueParamSpec {
  shape: KvShape;
  /** What one pair is called, singular. Drives the placeholder, the count chip
   *  and the add button. */
  noun: string;
  /** The sentence an empty editor shows. */
  emptyHint?: string;
  /** The values land as data — fields, a body, `inputs` — not as header or
   *  query text, so a plain `0.8` deserves a word: it goes as the text "0.8".
   *  The row then offers "Send as a number" (Value is JSON). Off for headers,
   *  query parameters and metadata, where text is what is wanted. */
  typedValues?: boolean;
}

const PARAMS: Record<string, KeyValueParamSpec> = {
  // Set Fields — the canonical case: every value is a literal or a `{{ }}`
  // expression over an upstream step, and it was a raw JSON textarea.
  'tamtree.set:fields': {
    shape: 'map',
    noun: 'field',
    emptyHint: 'No fields yet — add one to set a value on every item.',
    typedValues: true,
  },
  'tamtree.set_variable:assignments': {
    shape: 'map',
    noun: 'variable',
    emptyHint: 'No variables yet — add one to carry a value through the rest of the run.',
    typedValues: true,
  },
  'tamtree.aggregate:fields': {
    shape: 'map',
    noun: 'aggregation',
    emptyHint:
      'No aggregations yet — add one, e.g. a “total” of {"field": "amount", "op": "sum"}.',
  },
  'tamtree.http_request:query': {
    shape: 'map',
    noun: 'parameter',
    emptyHint: 'No query parameters yet — add one to append it to the URL.',
  },
  'tamtree.http_request:headers': {
    shape: 'map',
    noun: 'header',
    emptyHint: 'No headers yet — add one to send it with the request.',
  },
  'tamtree.http_request:body': {
    shape: 'map',
    noun: 'field',
    emptyHint: 'No body fields yet — add one, or switch to JSON to paste a body you have.',
    typedValues: true,
  },
  'tamtree.respond_to_webhook:body': {
    shape: 'map',
    noun: 'field',
    emptyHint: 'No body fields yet — add one, or switch to JSON to paste a body you have.',
    typedValues: true,
  },
  'tamtree.respond_to_webhook:headers': {
    shape: 'map',
    noun: 'header',
    emptyHint: 'No extra headers yet — Content-Type is set for you unless you name it.',
  },
  'tamtree.save_asset:metadata': {
    shape: 'map',
    noun: 'detail',
    emptyHint: 'No extra details yet — add one to store it alongside the asset.',
  },
  // What a document is described by — the same name→value map
  // `save_asset:metadata` is, and read per item, so "file this chunk under the
  // customer this run is about" is a `{{ }}` expression or it is nothing.
  //
  // Its opposite number, `knowledge_search:filters`, is deliberately NOT here:
  // `ParamPanel` gives it `FilterBuilder`, which offers that knowledge
  // base's real metadata keys — something generic rows cannot do — and carries
  // its own "Use an expression" escape for the whole-object case. An entry here
  // would be dead anyway, since that branch is taken first.
  'tamtree.knowledge_upsert:metadata': {
    shape: 'map',
    noun: 'attribute',
    emptyHint: 'No attributes yet — add one to store it with every piece, so searches can filter on it.',
  },
  // A sub-workflow's own result. Resolved per item, so the values here are
  // exactly where an upstream reference belongs.
  'tamtree.return:data': {
    shape: 'map',
    noun: 'field',
    emptyHint: 'No fields yet — add one to shape what this pass hands back to its caller.',
    typedValues: true,
  },
  // The one list: a sheet row is its cells in order, with no names anywhere.
  'tamtree.google_sheets_append:values': {
    shape: 'list',
    noun: 'cell',
    emptyHint: 'No cells yet — add one per column, in the order they appear in the sheet.',
  },
  // The Code node's inputs are a *collection* of `{key, value}` rows, and the
  // order is what the author reads back, so the stored shape stays a list.
  'tamtree.code:input_data': {
    shape: 'rows',
    noun: 'input',
    emptyHint: 'No inputs yet — add one to pass a named value into your code as `inputs`.',
    typedValues: true,
  },
  // The App node's are the same rows for the same reason: the App reads them
  // as `inputs`, exactly as a Code step's code does.
  'tamtree.app:input_data': {
    shape: 'rows',
    noun: 'input',
    emptyHint: 'No inputs yet — add one to pass a named value into the App as `inputs`.',
    typedValues: true,
  },
  // A Cloud Function receives the same `inputs` a Code step and an App
  // do, in the envelope, so it gets the same rows.
  'tamtree.cloud_function:input_data': {
    shape: 'rows',
    noun: 'input',
    emptyHint: 'No inputs yet — add one to send a named value to the function as `inputs`.',
    typedValues: true,
  },
  // Raw mode's body is the request itself, an object of named values, so it
  // gets the rows Return's `data` has. A body that is not an object (a list,
  // a lone `{{ }}`) stays editable as JSON: `isKvEditable` says so.
  'tamtree.cloud_function:body': {
    shape: 'map',
    noun: 'field',
    emptyHint: 'No fields yet — add one to send it to the function as part of the body.',
    typedValues: true,
  },
  // sheet-records: a row is written column → value, exactly as Set Fields
  // sets field → value, so both write nodes get Set's rows.
  'tamtree.records_update:fields': {
    shape: 'map',
    noun: 'column',
    emptyHint: 'No columns yet — add one to write it, e.g. Status → DONE.',
    typedValues: true,
  },
  'tamtree.records_add:fields': {
    shape: 'map',
    noun: 'column',
    emptyHint: 'No columns yet — add one for each column the new record fills in.',
    typedValues: true,
  },
};

export function keyValueParam(nodeType: string, paramName: string): KeyValueParamSpec | null {
  return PARAMS[`${nodeType}:${paramName}`] ?? null;
}
