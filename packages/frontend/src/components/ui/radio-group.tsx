import type { LucideIcon } from 'lucide-react';
import { useRef, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { Choice } from './choice';
import { Hint } from './field';
import { Label } from './label';

/* The container `Choice` never had.
 *
 * `Choice` is one radio-card. A set of them is not a set of buttons — it is a
 * `radiogroup`, and the difference is entirely in the container: the grouping
 * a screen reader announces ("Effort, radio group, 2 of 3"), and the arrow
 * keys, which is how a radio group is operated by anyone not using a mouse.
 * Tab moves *past* a radio group, not through it; without that, a form with
 * three options costs three tab stops and reads as three unrelated toggles.
 *
 * So pages that wanted a group hand-rolled a `<fieldset>` and a `<legend>` —
 * getting the label right and the keyboard wrong, which is the failure mode
 * you cannot see in a screenshot.
 */

export interface RadioOption<T extends string = string> {
  value: T;
  name: ReactNode;
  description?: ReactNode;
  disabled?: boolean;
  /** See `Choice`. */
  icon?: LucideIcon;
  checkedTone?: 'brand' | 'ink';
}

export interface RadioGroupProps<T extends string = string> {
  /** The group's name, drawn as the micro-label every other field label uses. */
  legend: ReactNode;
  /** The line under the group. */
  hint?: ReactNode;
  value: T;
  onChange: (value: T) => void;
  options: RadioOption<T>[];
  /** Side by side, for two or three short options that are a set. Three
   *  stack on a narrow screen. */
  columns?: 1 | 2 | 3;
  /** The legend stays the group's accessible name but is not drawn — for a
   *  group whose options already say everything (it sits under its field). */
  hideLegend?: boolean;
  className?: string;
}

export function RadioGroup<T extends string = string>({
  legend,
  hint,
  value,
  onChange,
  options,
  columns = 1,
  hideLegend,
  className,
}: RadioGroupProps<T>) {
  const list = useRef<HTMLDivElement>(null);

  // Arrow keys wrap, and *select* as they move — that is the ARIA pattern for
  // a radio group, not a listbox: there is no such thing as a focused-but-
  // unselected radio.
  const onKeyDown = (event: React.KeyboardEvent) => {
    const forward = event.key === 'ArrowDown' || event.key === 'ArrowRight';
    const back = event.key === 'ArrowUp' || event.key === 'ArrowLeft';
    if (!forward && !back) return;
    event.preventDefault();

    const enabled = options.filter((option) => !option.disabled);
    if (enabled.length === 0) return;
    const at = enabled.findIndex((option) => option.value === value);
    const next = enabled[(at + (forward ? 1 : -1) + enabled.length) % enabled.length];
    onChange(next.value);

    const index = options.indexOf(next);
    const radios = list.current?.querySelectorAll<HTMLElement>('[role="radio"]');
    radios?.[index]?.focus();
  };

  // The checked option is the group's single tab stop. When nothing is
  // checked the first enabled option takes it, so the group is still reachable.
  const focusable =
    options.find((option) => option.value === value) ??
    options.find((option) => !option.disabled);

  return (
    <div className={cn('flex flex-col gap-1.5', className)}>
      <Label as="span" className={hideLegend ? 'sr-only' : undefined}>
        {legend}
      </Label>
      <div
        ref={list}
        role="radiogroup"
        aria-label={typeof legend === 'string' ? legend : undefined}
        className={
          columns === 3
            ? 'grid grid-cols-1 gap-3 sm:grid-cols-3'
            : columns === 2
              ? 'grid grid-cols-2 gap-3'
              : 'flex flex-col gap-2'
        }
        onKeyDown={onKeyDown}
      >
        {options.map((option) => (
          <Choice
            key={option.value}
            checked={option.value === value}
            disabled={option.disabled}
            tabIndex={option === focusable ? 0 : -1}
            onSelect={() => onChange(option.value)}
            name={option.name}
            description={option.description}
            icon={option.icon}
            checkedTone={option.checkedTone}
          />
        ))}
      </div>
      {hint && <Hint>{hint}</Hint>}
    </div>
  );
}
