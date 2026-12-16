/**
 * Which of a step's fields you have to fill in, and which you almost never do.
 *
 * The inspector used to render every visible param as one flat list. That is
 * fine for a three-field node and hostile for the Code node's seven or the HTTP
 * Request's eight — the two fields that actually make the step work sit in the
 * same visual weight as `response_format` and `binary_property`, and a first
 * user has no way to tell which is which.
 *
 * The split is deliberately **not** per-node code. A hand-maintained list of
 * "important fields for tamtree.http_request" would be wrong the day someone
 * adds a param, and would silently mis-sort every plugin node nobody thought
 * about. Instead:
 *
 * 1. **An explicit `group` on the field wins.** Node authors who know better
 *    can say so, in the manifest, next to the field.
 * 2. **Otherwise the field's own shape decides.** A required field is Setup.
 *    A `notice` is chrome. A field gated behind `display_options.show` is by
 *    construction conditional — it exists to refine a choice already made —
 *    so it is Advanced. Everything else is Setup.
 *
 * Zero per-type knowledge, so an unannotated node — including one that doesn't
 * exist yet — buckets sanely on the fallback alone.
 */

import type { ParamField } from '../types';

export type ParamGroup = 'setup' | 'advanced';

/** True when this field only appears once a sibling holds a particular value.
 *  Such a field is a refinement of a choice, never the choice itself. */
function isGated(field: ParamField): boolean {
  const show = field.display_options?.show;
  return Boolean(show && Object.keys(show).length > 0);
}

/** Which section a field belongs in. Pure, and the only place that decides. */
export function paramGroup(field: ParamField): ParamGroup {
  if (field.group) return field.group;
  if (field.required) return 'setup';
  // A `notice` is explanatory chrome attached to whatever it explains; it
  // belongs beside its subject, and its subject is usually a Setup field.
  if (field.type === 'notice') return 'setup';
  if (isGated(field)) return 'advanced';
  return 'setup';
}

/** A control short enough that two of them fit one row at the panel's
 *  width, and lose nothing by sharing it.
 *
 *  By type, not by name: a boolean is a switch, a number is a spinner, an
 *  `options` field is a dropdown, and none of the three gets better with 800px.
 *  Everything else — text, code, JSON, key/value rows, a credential picker,
 *  the schema builder — is a surface you work *inside*, and halving it is the
 *  opposite of what phase 1 widened the panel for.
 *
 *  A field with a description is deliberately still pairable: the help text
 *  sits under its own control, in its own column. */
export function isShortControl(field: ParamField): boolean {
  if (field.type === 'boolean' || field.type === 'number') return true;
  // `options` is a dropdown — unless it is `multi_options`, which renders a
  // checkbox list of unknown height and reads as a block.
  return field.type === 'options';
}

export interface GroupedFields {
  setup: ParamField[];
  advanced: ParamField[];
}

/** One row of the setup section: either a single full-width field or a pair of
 *  short controls sharing the row. */
export type FieldRowGroup = ParamField[];

/**
 * The fields you must fill in, first; and short controls paired up.
 *
 * Two rules, in this order:
 *
 * 1. **Required first.** Manifest order is the node author's, and it is
 *    usually right about *grouping* and wrong about *urgency* — HTTP Request
 *    declares `method` before `url`, and a first-time author needs the two
 *    starred fields at the top whatever order they were written in. The sort
 *    is stable, so within "required" and within "optional" the author's order
 *    survives intact.
 * 2. **A notice travels with what it explains.** A `notice` is chrome attached
 *    to the field it introduces, so the sort moves blocks — leading notices
 *    plus the field they lead — never bare fields. Sorting them independently
 *    is how an explanation ends up three fields away from its subject.
 *
 * Pairing runs after: two adjacent short controls become one row. Adjacent in
 * the *sorted* order, so a required boolean never pairs with an optional one
 * across the section boundary — the pair is a layout, and a layout that
 * straddles "must fill in" and "need not" would undo rule 1.
 */
export function orderSetup(fields: ParamField[]): FieldRowGroup[] {
  const blocks: ParamField[][] = [];
  let pending: ParamField[] = [];
  for (const field of fields) {
    pending.push(field);
    if (field.type !== 'notice') {
      blocks.push(pending);
      pending = [];
    }
  }
  // Trailing notices explain the section they close; they stay where they are.
  if (pending.length > 0) blocks.push(pending);

  const rank = (block: ParamField[]) => (block[block.length - 1]?.required ? 0 : 1);
  const sorted = blocks
    .map((block, index) => ({ block, index }))
    .sort((a, b) => rank(a.block) - rank(b.block) || a.index - b.index)
    .flatMap((entry) => entry.block);

  const rows: FieldRowGroup[] = [];
  for (const field of sorted) {
    const last = rows[rows.length - 1];
    if (
      last &&
      last.length === 1 &&
      isShortControl(field) &&
      isShortControl(last[0]) &&
      Boolean(field.required) === Boolean(last[0].required)
    ) {
      last.push(field);
    } else {
      rows.push([field]);
    }
  }
  return rows;
}

/**
 * Split already-visible fields into the two sections, preserving manifest
 * order within each. Callers pass the list *after* `isFieldVisible` filtering —
 * conditional visibility is a separate concern and stays where it is.
 */
export function groupParams(fields: ParamField[]): GroupedFields {
  const setup: ParamField[] = [];
  const advanced: ParamField[] = [];
  for (const field of fields) {
    (paramGroup(field) === 'advanced' ? advanced : setup).push(field);
  }
  return { setup, advanced };
}
