/** Shared input styling for param-panel controls (extracted from ParamPanel so
 *  sibling controls like ModelPickerControl reuse it without a cycle). */
export const CONTROL_CLASS =
  'w-full rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-sm text-ink placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand ' +
  // Every panel control clears the touch floor on a coarse pointer. The
  // gate is `pointer: coarse`, not a width — a 1280px tablet is still a finger
  // and a narrow laptop window is still a mouse (the rule established).
  'pointer-coarse:min-h-11';

/** Render a param value as editable text: strings verbatim (an `{{ }}`
 *  expression is a string), `null`/`undefined` as empty, anything else as
 *  pretty JSON. Shared by the param-panel text controls. */
export function toText(value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  return JSON.stringify(value, null, 2);
}
