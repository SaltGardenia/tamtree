/**
 * A list of items, each drawn as **a record of its fields** — name down
 * the left, value beside it, one block per item.
 *
 * This replaces `ItemTable`, which drew the same items as a grid: `#`, then one
 * column per field anyone emitted. The grid answered "how many, and what
 * fields" well and answered "what is *in* this item" badly, which is the
 * question actually being asked of it. A step that produced one four-field item
 * spent the full width of the pane on four headings and one row of values, and
 * every value past the third was truncated to `max-w-[240px]` in a pane that
 * had room to spare — while a run with twenty items needed a column per field
 * and scrolled sideways. Down the page, both cases read.
 *
 * The node panel had already arrived here from the other end: its output card
 * drew a field list for a single item and the grid for more than one, so the
 * shape of the answer changed depending on how many answers there were. That
 * split is gone — this is the one renderer, and the field row, the type glyph
 * and the long-text expander all come from the panel's version of it. (The card
 * itself is gone too: the run drawer's detail pane absorbed it, Items | JSON
 * pair included.)
 *
 * **One renderer, three callers**: the run drawer's detail pane and the
 * code workspace's input and output tabs. The moment those are separate
 * components they are separate answers to one question, drifting a field apart
 * every time someone improves one of them.
 *
 * ** The list can also be an insert source.** Pass `onInsertField`
 * and every field becomes clickable, putting a read of it at the caller's
 * caret. Opt-in, and absent everywhere but the code workspace's Input pane:
 * the run drawer is a place you read a finished run, and rows that look like
 * buttons there would promise an action that has nowhere to go. The output pane
 * is excluded for the same reason from the other end — those items are what
 * your code *produced*, and a read of them is not a thing code can write.
 *
 * Two rules the list owes the reader, both of which look like details and are
 * not:
 *
 * - **Fields are the union of the shown items' keys, in first-seen order.** A
 *   run where item 2 carries a field item 1 does not is exactly the case worth
 *   seeing; taking the fields from each item alone hides it, and taking them
 *   from the first item hides it twice.
 * - **A missing field is `—`, a present null is `null`.** "This item does not
 *   have it" and "it has it and it is empty" are different answers, and the
 *   difference is usually the bug being hunted.
 */

import { useState } from 'react';

import { cn } from '../../../lib/ui/utils';
import type { RowType } from '../../../editor/params/schema-rows';
import { TYPE_META, TypeGlyph } from '../../../editor/params/schema-types';
import type { PinnedItem } from '../../../editor/types';

/** The drawer's cap. Past this the list has stopped being something a person
 *  reads and become something they scroll — and the run detail page is the
 *  surface for that. */
export const ITEM_RECORDS_MAX = 50;

export interface ItemRecordsProps {
  items: readonly PinnedItem[];
  /** How many items to draw before the footer takes over. */
  max?: number;
  /** The list's accessible name — what these items *are*, in this context. */
  label: string;
  /** Appended to the "showing N of M" footer by callers that offer a way to
   *  see the rest (the panel's JSON view does). */
  footerHint?: string;
  /** The number the first block is labelled with. `1` everywhere today; it
   *  exists so a paged view can keep numbering items by their real position
   *  rather than restarting at 1 on page two, which would make "at item 34" a
   *  lie. */
  startIndex?: number;
  /** Make each field clickable, handing back the field's own key and the
   *  item's 0-based position. The key is passed raw and unquoted — the caller
   *  owns the spelling (`code-accessors.ts`), because this component has no
   *  business knowing what language the text it produces is going into. */
  onInsertField?: (field: string, index: number) => void;
  /** What clicking a field does, for the row's tooltip and the list's hint —
   *  e.g. "Insert into your code". Only read when `onInsertField` is set. */
  insertLabel?: string;
  /** Workbench redesign: fields not drawn as rows — `_record`, which the
   *  header's badge already says in words and the JSON view shows whole. */
  hideFields?: readonly string[];
  /** What an item's header says beyond its number — a title ("Record")
   *  and a badge ("Sheet1 · Row 2"). Null keeps "Item N". */
  describeItem?: (item: PinnedItem) => { title?: string; badge?: string | null } | null;
  /** The workbench's reading — sentence-case item headers and a
   *  Field / Value header over the rows. Everywhere else keeps the
   *  micro-label strip. */
  variant?: 'default' | 'workbench';
}

export function ItemRecords({
  items,
  max = ITEM_RECORDS_MAX,
  label,
  footerHint,
  startIndex = 1,
  onInsertField,
  insertLabel = 'Insert',
  hideFields,
  describeItem,
  variant = 'default',
}: ItemRecordsProps) {
  const shown = items.slice(0, max);
  const fields = unionColumns(shown).filter((field) => !hideFields?.includes(field));

  if (shown.length === 0) {
    return <p className="text-sm text-ink-3">There are no items to show.</p>;
  }
  if (fields.length === 0) {
    return <p className="text-sm text-ink-3">The items have no fields on them.</p>;
  }

  return (
    /* The field rows below stack when the pane gets narrow, and what
       decides is the width of *this list*, not the window's — the same records
       are drawn in a 270px dock, in 62% of a page column, and full-width in the
       narrow drill-down, at three different viewports each. So the list names
       itself as the container and the rows query it. */
    <div className="@container/record flex flex-col gap-1.5">
      <div aria-label={label} className="flex flex-col gap-2">
        {shown.map((item, index) => (
          <ItemRecord
            key={index}
            item={item}
            fields={fields}
            number={startIndex + index}
            onInsertField={onInsertField && ((field) => onInsertField(field, index))}
            insertLabel={insertLabel}
            about={describeItem?.(item) ?? null}
            variant={variant}
          />
        ))}
      </div>
      {items.length > shown.length && (
        <p className="text-xs text-ink-3">
          Showing {shown.length} of {items.length.toLocaleString()} items
          {footerHint ? ` — ${footerHint}` : ''}
        </p>
      )}
    </div>
  );
}

/**
 * One item.
 *
 * The number keeps its own strip rather than being dropped when there is only
 * one item: it is what the grid's `#` column carried, it is how someone says
 * "the third one is wrong", and a shape that rearranges itself between a run
 * that produced one item and the next that produced two is a shape nobody can
 * learn.
 */
function ItemRecord({
  item,
  fields,
  number,
  onInsertField,
  insertLabel,
  about,
  variant,
}: {
  item: PinnedItem;
  fields: readonly string[];
  number: number;
  onInsertField?: (field: string) => void;
  insertLabel: string;
  about: { title?: string; badge?: string | null } | null;
  variant: 'default' | 'workbench';
}) {
  const title = `${about?.title ?? 'Item'} ${number}`;
  return (
    <section
      aria-label={title}
      className="overflow-hidden rounded-btn border border-line"
    >
      {variant === 'workbench' ? (
        <header className="flex items-center gap-2 border-b border-line bg-nested px-3 py-1.5">
          <span className="text-sm font-semibold text-ink">{title}</span>
          {about?.badge && (
            <span
              className="truncate rounded-full bg-surface-2 px-2 py-0.5 text-xs font-[650] text-ink-2"
              data-testid="record-location"
            >
              {about.badge}
            </span>
          )}
        </header>
      ) : (
        <header className="border-b border-line bg-nested px-3 py-1 text-xs font-bold tracking-[0.05em] text-ink-3 uppercase">
          {title}
        </header>
      )}
      {variant === 'workbench' && (
        /* The two columns named, so a first-time reader knows the left is
           the field and the right is what this item holds in it. Only where
           the record is wide enough to draw two columns at all. */
        <div
          className="hidden border-b border-line px-3 py-1 text-sm font-semibold text-ink-3 @[320px]/record:grid @[320px]/record:grid-cols-[auto_minmax(0,8rem)_minmax(0,1fr)] @[320px]/record:gap-x-2"
          aria-hidden
        >
          <span className="w-4" />
          <span>Field</span>
          <span>Value</span>
        </div>
      )}
      <ul className="divide-y divide-line">
        {fields.map((field) => (
          <FieldRow
            key={field}
            name={field}
            value={(item.json ?? {})[field]}
            present={hasField(item, field)}
            onInsert={onInsertField && (() => onInsertField(field))}
            insertLabel={insertLabel}
          />
        ))}
      </ul>
    </section>
  );
}

/**
 * One field — glyph, name, value — in the same compact shape as the schema
 * builder's field rows.
 *
 * The name takes a **fixed column** rather than sizing to its own text, which
 * is the whole point of drawing a record instead of a grid: every value in the
 * item starts at the same x, so the values read as a column you scan down. Let
 * the name shrink-wrap and `amount 240` / `reason duplicate charge` run
 * together into sentences, which is what this looked like before the column was
 * put back. Long names truncate with the full text on hover rather than
 * widening the column for one outlier.
 *
 * A value too big to sit on a line — a paragraph of text, an object, an array —
 * drops below the name and takes the row's whole width instead. A 128px gutter
 * is right for `240`, and a waste in front of a JSON block.
 *
 * **Below 320px of the list's own width every value drops below its name**.
 * The three tracks need 128px for the name, ~16px for the glyph, 16px
 * of gaps and 24px of padding before a value gets its first pixel, so at 300px
 * a number has ~116px and a short string is already truncating — the column
 * that was put there to line the values up is what stops them being readable.
 * Stacked, the name is a label over its value, which is what a field looks like
 * on every phone form.
 *
 * The track list is spelled out in the class rather than computed into an
 * inline grid style: `page-conformance` bans that inline form outright and
 * keeps its allowlist empty, and Tailwind can only compile an arbitrary value
 * it has literally seen anyway.
 */
function FieldRow({
  name,
  value,
  present,
  onInsert,
  insertLabel,
}: {
  name: string;
  value: unknown;
  present: boolean;
  onInsert?: () => void;
  insertLabel: string;
}) {
  const type = present ? valueRowType(value) : 'any';
  const typeLabel = present ? valueTypeLabel(value, type) : 'not on this item';
  const inline = !present || isInlineValue(value);
  const insertTitle = `${insertLabel}: ${name}`;

  if (!inline) {
    /* **Only the name is the control here, not the row.** The value below it is
       a JSON block or a long string with its own Expand button, and a button
       inside a button is invalid markup that browsers resolve by dropping one
       of them — usually the inner one, which is the one that was doing
       something. The name is the part you are pointing at anyway. */
    return (
      <li className="flex min-w-0 items-start gap-1.5 px-3 py-1.5">
        <span title={typeLabel} className="mt-0.5 shrink-0">
          <TypeGlyph type={type} compact />
        </span>
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          {onInsert ? (
            <button
              type="button"
              onClick={onInsert}
              title={insertTitle}
              aria-label={insertTitle}
              className={cn(INSERT_NAME_CLASS, 'self-start')}
            >
              {name}
            </button>
          ) : (
            <code className="font-mono text-sm text-ink">{name}</code>
          )}
          <FieldValue value={value} />
        </div>
      </li>
    );
  }

  const body = (
    <>
      <span title={typeLabel} className="row-span-2 shrink-0 @[320px]/record:row-span-1">
        {/* Neutral: a value is data, and orange is what you can act on. An
            absent field is told by its greyed name. */}
        <TypeGlyph type={type} compact className={present ? undefined : 'opacity-50'} />
      </span>
      <code
        title={name}
        className={cn('truncate font-mono text-sm', present ? 'text-ink' : 'text-ink-3')}
      >
        {name}
      </code>
      <div className="min-w-0 text-left">
        {present ? (
          <FieldValue value={value} inline />
        ) : (
          /* The union's whole point: this item does not carry a field one of
             its siblings does, and that is a fact about the run, not a blank. */
          <span title="Not on this item" className="font-mono text-sm text-ink-3">
            —
          </span>
        )}
      </div>
    </>
  );

  /* The whole row is the target when the value fits on a line — which is the
     case the demo is about: you are looking at `ada@example.com`, and the thing
     you want is a read of the field holding it. A name-sized hit area would
     make you aim at the label instead of the answer. */
  if (onInsert) {
    return (
      <li className="min-w-0">
        <button
          type="button"
          onClick={onInsert}
          title={insertTitle}
          /* Named explicitly rather than left to the row's own content: read
             out, "email a@b.com" says what the row *contains* and nothing about
             what pressing it does — and what it does is the only reason it is a
             button. */
          aria-label={insertTitle}
          className={cn(ROW_GRID_CLASS, 'w-full text-left hover:bg-hover')}
        >
          {body}
        </button>
      </li>
    );
  }

  return <li className={ROW_GRID_CLASS}>{body}</li>;
}

/** Shared by the row and the button that replaces it, so an insertable list and
 *  a read-only one line their columns up identically. */
const ROW_GRID_CLASS =
  'grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-center gap-x-2 px-3 py-1.5 @[320px]/record:grid-cols-[auto_minmax(0,8rem)_minmax(0,1fr)]';

const INSERT_NAME_CLASS =
  'truncate rounded-sm font-mono text-sm text-ink hover:bg-hover hover:text-brand-ink';

/** Every key any shown item carries, in the order they were first met. */
export function unionColumns(items: readonly PinnedItem[]): string[] {
  const columns: string[] = [];
  for (const item of items) {
    for (const key of Object.keys(item.json ?? {})) {
      if (!columns.includes(key)) columns.push(key);
    }
  }
  return columns;
}

function hasField(item: PinnedItem, field: string): boolean {
  return Object.hasOwn(item.json ?? {}, field);
}

/** Map a runtime JSON value to the schema builder's type vocabulary. */
function valueRowType(value: unknown): RowType {
  if (value === null) return 'any';
  if (Array.isArray(value)) return 'array';
  if (typeof value === 'object') return 'object';
  if (typeof value === 'boolean') return 'boolean';
  if (typeof value === 'number') return Number.isInteger(value) ? 'integer' : 'number';
  if (typeof value === 'string') return 'string';
  return 'any';
}

function valueTypeLabel(value: unknown, type: RowType): string {
  if (value === null) return 'null';
  if (value === undefined) return 'empty';
  return TYPE_META[type].label;
}

function isInlineValue(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === 'boolean' || typeof value === 'number') return true;
  if (typeof value === 'string') return value.length <= LONG_TEXT_THRESHOLD;
  return false;
}

/** Long text past this length collapses behind "Expand" — a system prompt or
 *  a document body is a paragraph, not a value to scan inline. */
const LONG_TEXT_THRESHOLD = 240;

function FieldValue({ value, inline = false }: { value: unknown; inline?: boolean }) {
  const [expanded, setExpanded] = useState(false);

  if (value === undefined) {
    return <span className="text-sm text-ink-3 italic">empty</span>;
  }
  if (value === null) {
    return <span className="font-mono text-sm text-brand">null</span>;
  }
  if (typeof value === 'boolean') {
    return (
      <span
        className={cn('font-mono text-sm font-semibold', value ? 'text-good-ink' : 'text-ink-3')}
      >
        {String(value)}
      </span>
    );
  }
  if (typeof value === 'number') {
    return <span className="font-mono text-sm text-brand-ink">{value}</span>;
  }
  if (typeof value === 'string') {
    const long = value.length > LONG_TEXT_THRESHOLD;
    if (inline && !long) {
      return <span className="truncate font-mono text-sm text-ink">{value || 'empty'}</span>;
    }
    return (
      <div className="flex flex-col items-start gap-1">
        <span
          className={cn('font-mono text-sm break-all text-ink', long && !expanded && 'line-clamp-2')}
        >
          {value}
        </span>
        {long && (
          <button
            type="button"
            className="text-xs font-semibold text-brand-ink hover:underline"
            onClick={() => setExpanded((e) => !e)}
          >
            {expanded ? 'Collapse' : 'Expand'}
          </button>
        )}
      </div>
    );
  }
  // Object or array: nested JSON, not a nested list — a second field-list
  // recursion for the rare deeply-nested output isn't worth the depth it adds
  // to a preview whose job is "what shape came out", not "browse it here".
  return (
    <pre className="max-h-[160px] w-full overflow-auto rounded-sm bg-surface-2 px-2 py-1.5 font-mono text-xs leading-relaxed text-ink">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}
