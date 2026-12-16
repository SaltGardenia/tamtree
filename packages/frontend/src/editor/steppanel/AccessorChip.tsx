/**
 * An accessor, rendered as something you can put in your code.
 *
 * The chip exists because of a small, repeated failure: every surface in this
 * product that wants to teach an accessor prints it as prose — a manifest
 * description, a helper line under a field — and prose is read once and then
 * retyped from memory, wrongly. `items[0]["json"]["email"]` has four punctuation
 * decisions in it and the author has to get all four right before the step
 * runs at all.
 *
 * So the text is a control. **Click copies it; ⌥-click puts it at the caret.**
 * Copy is the default because the chip appears above the editor as well as
 * inside it and copy is the action that always makes sense; insertion is the
 * better one when there is an editor to insert into, and it is offered on the
 * modifier rather than as a second button because a row of five chips with ten
 * buttons on it is not a sentence any more.
 *
 * The text itself never comes from a literal here — every caller passes the
 * output of `code-accessors.ts`, which is the whole point: what the chip
 * teaches and what the picker inserts are the same string by construction.
 */

import { Check } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { cn } from '../../lib/ui/utils';

export interface AccessorChipProps {
  /** The accessor, spelled by `code-accessors.ts`. Never a literal. */
  code: string;
  /** Put it at the caret (⌥-click). Absent where there is no editor, and then
   *  the chip is copy-only rather than advertising something it cannot do. */
  onInsert?: (text: string) => void;
  className?: string;
}

export function AccessorChip({ code, onInsert, className }: AccessorChipProps) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const title = onInsert
    ? `Click to copy · ⌥-click to insert ${code} at the cursor`
    : `Click to copy ${code}`;

  return (
    <button
      type="button"
      title={title}
      onClick={(event) => {
        if (onInsert && event.altKey) {
          onInsert(code);
          return;
        }
        void navigator.clipboard?.writeText(code);
        setCopied(true);
        clearTimeout(timer.current);
        timer.current = setTimeout(() => setCopied(false), 1200);
      }}
      className={cn(
        'inline-flex max-w-full items-center gap-1 rounded-sm border border-line-2 bg-surface-2 px-1 py-px align-middle',
        'font-mono text-xs text-ink-2 hover:border-brand/40 hover:bg-brand-soft hover:text-brand-ink',
        className,
      )}
    >
      <span className="truncate">{code}</span>
      {/* Confirmation on the chip itself, not a toast: the chip is 90px wide in
          a 360px dock and the thing that was copied is the thing that should
          say so. */}
      {copied && <Check className="size-3 shrink-0" aria-hidden />}
      <span className="sr-only">{copied ? ' — copied' : ' — copy this accessor'}</span>
    </button>
  );
}
