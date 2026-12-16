/**
 * TestDataForm — entering a trigger's test data by hand, in two views of one
 * document.
 *
 * Lifted out of `TestInputDialog`, whose behaviour this keeps exactly: typed
 * controls when the trigger declares fields, a JSON box when it does not, and
 * the **text is the single source of truth** with the form as a view over it. A
 * payload may legitimately carry keys the declaration never mentioned (a
 * declaration is descriptive, not enforced —), so editing a
 * declared field must not throw the rest away.
 *
 * What changed is where it lives. The dialog was a second door to the question
 * the trigger's panel already answers, and it saved to run state that a reload
 * threw away. This renders *inside* the Test data card, and what it saves is
 * the fixture.
 */

import { useState } from 'react';

import { Checkbox, Input, Label, Textarea } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { coerceExample, rowsFromSchema, type SchemaRow } from '../params/schema-rows';
import { parseTestData } from './test-data';
import { fieldInText, sampleFromSchema, setFieldInText } from './test-input';

export interface TestDataFormProps {
  /** The payload as text. Empty means "run with no data". */
  text: string;
  onChange: (text: string) => void;
  /** The trigger's declared `input_schema`, when it has one. */
  schema?: Record<string, unknown>;
  /** Focus the JSON box on mount — true when the card opened the editor for a
   *  fixture that has no declared shape to offer controls for. */
  autoFocus?: boolean;
  /** Which view to open on. Defaults to Fields when the trigger declares any,
   *  and is forced to JSON by "Paste JSON" — the same document, the other
   *  door, which is the whole difference between those two menu items. */
  initialView?: 'fields' | 'json';
}

export function TestDataForm({
  text,
  onChange,
  schema,
  autoFocus,
  initialView,
}: TestDataFormProps) {
  const fields = rowsFromSchema(schema);
  const [view, setView] = useState<'fields' | 'json'>(
    initialView ?? (fields.length > 0 ? 'fields' : 'json'),
  );
  const parsed = parseTestData(text);

  return (
    <div className="flex flex-col gap-3">
      {fields.length > 0 && (
        <div className="flex items-center gap-1" role="group" aria-label="Test data view">
          <ViewButton active={view === 'fields'} onClick={() => setView('fields')}>
            Fields
          </ViewButton>
          <ViewButton active={view === 'json'} onClick={() => setView('json')}>
            JSON
          </ViewButton>
        </div>
      )}

      {view === 'fields' && fields.length > 0 ? (
        parsed.ok ? (
          <div className="flex flex-col gap-3">
            {fields.map((field) => (
              <PayloadField key={field.id} field={field} text={text} onChange={onChange} />
            ))}
          </div>
        ) : (
          <p className="text-xs leading-snug text-warn-ink">
            {parsed.problem} Fix it on the JSON view and the fields come back.
          </p>
        )
      ) : (
        <>
          <Textarea
            autoFocus={autoFocus}
            aria-label="Test data"
            rows={7}
            spellCheck={false}
            className="font-mono text-xs leading-relaxed"
            placeholder={sampleFromSchema(schema)}
            value={text}
            onChange={(event) => onChange(event.target.value)}
          />
          {!parsed.ok && <p className="text-xs leading-snug text-warn-ink">{parsed.problem}</p>}
          {fields.length === 0 && (
            /* Why there is a box here and not a form, said once. The shape is
               a by-product of the data — but a trigger that has described its
               fields earns typed controls, and the author should know the
               offer exists. */
            <p className="text-xs leading-snug text-ink-3">
              This trigger hasn’t described its fields yet. Describe them under “Fields it sends”
              and this becomes a form.
            </p>
          )}
        </>
      )}
    </div>
  );
}

function ViewButton({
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
        'touch-target rounded-sm border px-2 py-1 text-xs font-semibold transition-colors',
        active
          ? 'border-brand-soft-2 bg-brand-soft text-brand-ink'
          : 'border-transparent text-ink-3 hover:bg-surface-2',
      )}
    >
      {children}
    </button>
  );
}

/** One declared field as the control its type deserves. Clearing a control
 *  removes the key rather than sending an empty string: "I left this out" is
 *  the common intent, and the JSON view covers the case where an empty value is
 *  the point. */
function PayloadField({
  field,
  text,
  onChange,
}: {
  field: SchemaRow;
  text: string;
  onChange: (text: string) => void;
}) {
  const current = fieldInText(text, field.name);
  const set = (next: unknown) => onChange(setFieldInText(text, field.name, next));
  const label = (
    <Label>
      {field.name}
      {field.required && <span className="ml-0.5 text-danger-ink">*</span>}
      <span className="ml-1.5 font-normal text-ink-3">{field.type}</span>
    </Label>
  );

  if (field.type === 'boolean') {
    return (
      <span className="touch-check">
        <Checkbox
          label={field.name}
          aria-label={field.name}
          checked={current === true}
          onChange={(event) => set(event.target.checked ? true : undefined)}
        />
      </span>
    );
  }

  if (field.type === 'object' || field.type === 'array' || field.type === 'any') {
    return (
      <div className="flex flex-col gap-1.5">
        {label}
        <NestedValue field={field} value={current} onChange={set} />
      </div>
    );
  }

  const numeric = field.type === 'number' || field.type === 'integer';
  return (
    <div className="flex flex-col gap-1.5">
      {label}
      <Input
        type={numeric ? 'number' : 'text'}
        aria-label={field.name}
        className="touch-target"
        placeholder={field.example || (numeric ? '0' : 'value')}
        value={current == null ? '' : String(current)}
        onChange={(event) => {
          const raw = event.target.value;
          if (raw === '') return set(undefined);
          set(numeric ? coerceExample(raw, field.type) : raw);
        }}
      />
    </div>
  );
}

/** Objects, arrays and untyped fields keep a small JSON box — a nested form
 *  would be a second schema editor, and this card is about one payload's
 *  values. */
function NestedValue({
  field,
  value,
  onChange,
}: {
  field: SchemaRow;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const [text, setText] = useState(() => (value === undefined ? '' : JSON.stringify(value)));
  const invalid = text.trim() !== '' && !parsesAsJson(text);

  return (
    <>
      <Textarea
        aria-label={field.name}
        rows={2}
        spellCheck={false}
        placeholder={field.example || (field.type === 'array' ? '[]' : '{}')}
        className="font-mono text-xs"
        value={text}
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          if (next.trim() === '') return onChange(undefined);
          try {
            onChange(JSON.parse(next));
          } catch {
            // Half-typed: the box keeps it, the payload keeps its last good
            // value, and Save stays enabled because the *document* is valid.
          }
        }}
      />
      {invalid && <p className="text-xs text-ink-3">Not JSON yet — this field isn’t set.</p>}
    </>
  );
}

function parsesAsJson(text: string): boolean {
  try {
    JSON.parse(text);
    return true;
  } catch {
    return false;
  }
}
