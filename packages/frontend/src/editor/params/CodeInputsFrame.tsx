import type { ReactNode } from 'react';

import { CountChip } from '../../components/ui';
import { inputAccessor } from '../steppanel/code-accessors';
import { InlineDisclosure } from '../steppanel/StepCard';

/**
 * The Inputs section, shut.
 *
 * It sits under the editor because that is where the code reading it is, and
 * it is shut because the rows are *plumbing you set up once and then read from
 * your code*: after the wiring is done, the thing an author returns to this
 * step for is the code, not the rows. Open, three rows push the settings cards
 * a screen down on a tablet for information already restated as chips directly
 * under the editor.
 *
 * **Shut is only acceptable because the summary carries the count and the
 * accessors.** The whole argument is that the card must show the exact text
 * the code types; a collapsed section printing only "3 inputs" would take that
 * back. So the summary line *is* `inputs["a"] · inputs["b"]`, with the count
 * as the accessory — the answer to "what can I read here" is on screen
 * whether or not anyone opens this.
 *
 * A picker insert that creates a row must **not** open this. The caret is in
 * the editor; opening the rows steals it and scrolls the settings off a
 * tablet. The visible consent is the summary updating (count + accessor),
 * not the section expanding. The author opens it when they want to edit a
 * row.
 *
 * Every other node's key/value param is unaffected (`active` is false), and it
 * renders exactly the bare editor it did before.
 */
export function CodeInputsFrame({
  active,
  names,
  help,
  tabs,
  open,
  onOpenChange,
  children,
}: {
  active: boolean;
  names: readonly string[];
  /** The field's own description. Open, the rows' column header already
   *  spells the accessor, so the summary line says this instead — one line
   *  the section already had, rather than a paragraph under the rows. */
  help?: string | null;
  /** The `Rows | JSON` switch, drawn here while open so the title, the count
   *  and the switch are one row rather than two. */
  tabs: ReactNode;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: ReactNode;
}) {
  if (!active) return children;
  return (
    <InlineDisclosure
      title="Inputs"
      description={
        open && help
          ? help
          : names.length === 0
            ? 'Values fetched before your code runs.'
            : names.map((name) => inputAccessor(name)).join(' · ')
      }
      accessory={
        <span className="flex items-center gap-2">
          {open && (
            // Inside `<summary>`: a click here would also toggle the section.
            // The tab's own handler has run by the time this one cancels it.
            <span onClick={(event) => event.preventDefault()}>{tabs}</span>
          )}
          <CountChip count={names.length} label={names.length === 1 ? 'input' : 'inputs'} />
        </span>
      }
      open={open}
      onOpenChange={onOpenChange}
    >
      {children}
    </InlineDisclosure>
  );
}
