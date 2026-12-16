/**
 * test-input — reading and writing the payload *document* a form edits.
 *
 * What this module is no longer: the payload's home. That used to be React
 * state on the editor page, thrown away on every reload and outranked without
 * warning by a pin on the trigger. The payload now lives in exactly one place —
 * the trigger's `pinned_data`, see `test-data.ts` — and what survives here is
 * the half that was always about *text*: parse one object, seed a box from a
 * declared shape, set one field without disturbing the keys around it.
 *
 * The payload is one JSON object, matching what `/v1 …/run` accepts — the
 * engine wraps it as the trigger's single item, so `{{ $json['topic'] }}`
 * resolves in the editor exactly as it does on a triggered run.
 *
 * Pure, so the parse rules are unit-testable without the form.
 */

export type TestInputParse =
  | { ok: true; value: Record<string, unknown> | undefined }
  | { ok: false; problem: string };

/**
 * Text from the payload box to something `startTestRun` can send. Empty means
 * "no payload" (the trigger emits its one empty item, the pre-existing
 * behaviour) rather than an error, so the box can be cleared.
 */
export function parseTestInput(text: string): TestInputParse {
  if (!text.trim()) return { ok: true, value: undefined };
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, problem: 'This isn’t valid JSON yet.' };
  }
  // The server takes an object (one item). A list would be ambiguous — N items
  // or one list-shaped item? — and Split Out already covers fanning one out.
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return {
      ok: false,
      problem: 'The payload has to be a JSON object, like {"topic": "the water cycle"}.',
    };
  }
  return { ok: true, value: parsed as Record<string, unknown> };
}

/**
 * A starting point for the box, built from the trigger's declared fields: the
 * keys it promises, each with an empty value of the right type. An author fills
 * in values instead of remembering field names. Falls back to a one-key example
 * when the trigger declares nothing.
 */
export function sampleFromSchema(schema: Record<string, unknown> | undefined): string {
  const properties = schema?.['properties'];
  if (properties === null || typeof properties !== 'object' || Array.isArray(properties)) {
    return '{\n  "example": "value"\n}';
  }
  const sample: Record<string, unknown> = {};
  for (const [field, spec] of Object.entries(properties as Record<string, unknown>)) {
    sample[field] = emptyValueFor(spec);
  }
  if (Object.keys(sample).length === 0) return '{\n  "example": "value"\n}';
  return JSON.stringify(sample, null, 2);
}

function emptyValueFor(spec: unknown): unknown {
  const declared =
    spec !== null && typeof spec === 'object' && !Array.isArray(spec)
      ? (spec as Record<string, unknown>)
      : undefined;
  // Gave the author a place to type an example per field; a placeholder
  // that shows their own example beats one that shows `""`.
  const examples = declared?.['examples'];
  if (Array.isArray(examples) && examples.length > 0) return examples[0];
  const type = declared?.['type'];
  switch (type) {
    case 'number':
    case 'integer':
      return 0;
    case 'boolean':
      return false;
    case 'array':
      return [];
    case 'object':
      return {};
    default:
      return '';
  }
}

/**
 * One field of the typed test-input form, and the value edits that keep
 * the form and the JSON tab the same document.
 *
 * The form is a *view over the text*, never a second source of truth: every
 * edit parses the text, sets one key and re-serializes. Unknown keys the
 * schema never mentioned survive untouched, which matters — a trigger's
 * declaration is descriptive, so a payload legitimately carries
 * more than it promises.
 */
export function setFieldInText(
  text: string,
  name: string,
  value: unknown,
): string {
  const parsed = parseTestInput(text);
  const current: Record<string, unknown> = parsed.ok && parsed.value ? { ...parsed.value } : {};
  if (value === undefined) delete current[name];
  else current[name] = value;
  if (Object.keys(current).length === 0) return '';
  return JSON.stringify(current, null, 2);
}

/** The value currently in the box for one field, or `undefined`. */
export function fieldInText(text: string, name: string): unknown {
  const parsed = parseTestInput(text);
  if (!parsed.ok || !parsed.value) return undefined;
  return parsed.value[name];
}
