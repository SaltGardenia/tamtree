/**
 * TagInput — a list of short values entered as chips.
 *
 * Replaces the comma-separated boxes that stood in for it: document tags,
 * and filter values wherever more than one is allowed. A comma-string
 * box works right up until a value contains a comma, and it never shows the
 * user what the parser did with what they typed — which is the entire problem
 * with entering a list as text.
 *
 * Committing is deliberate rather than per keystroke: Enter or a comma turns
 * the draft into a chip, blur commits whatever is left, and Backspace on an
 * empty draft takes the last one back. The consumer sees one `onChange` per
 * committed list, so a three-letter tag is one save and not three.
 */

import { useState } from 'react';

import { cn } from '../../lib/ui/utils';
import { Tag } from './tag';

export interface TagInputProps {
  value: string[];
  onChange: (value: string[]) => void;
  id?: string;
  placeholder?: string;
  disabled?: boolean;
  'aria-label'?: string;
}

export function TagInput({
  value,
  onChange,
  id,
  placeholder = 'Add…',
  disabled,
  'aria-label': ariaLabel = 'Tags',
}: TagInputProps) {
  const [draft, setDraft] = useState('');

  const commit = (raw: string) => {
    // Splitting on commas here as well as on keypress is what makes pasting a
    // list from a spreadsheet work, which is where most of these come from.
    const next = [...value];
    for (const part of raw.split(',')) {
      const tag = part.trim();
      if (tag && !next.includes(tag)) next.push(tag);
    }
    setDraft('');
    if (next.length !== value.length) onChange(next);
  };

  const remove = (tag: string) => onChange(value.filter((entry) => entry !== tag));

  return (
    <div
      className={cn(
        'flex flex-wrap items-center gap-1 rounded-btn border border-line-2 bg-surface px-1.5 py-1',
        'focus-within:outline-2 focus-within:outline-offset-1 focus-within:outline-brand',
        disabled && 'opacity-50',
      )}
    >
      {/* The chip this drew by hand is `Tag` now, so the tags you type and the
          tags you read afterwards are the same object. */}
      {value.map((tag) => (
        <Tag key={tag} removeLabel={tag} disabled={disabled} onRemove={() => remove(tag)}>
          {tag}
        </Tag>
      ))}
      <input
        id={id}
        aria-label={ariaLabel}
        disabled={disabled}
        placeholder={value.length === 0 ? placeholder : ''}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ',') {
            // Enter inside a form would otherwise submit it, and adding a tag
            // is not the same gesture as saving the thing it is attached to.
            event.preventDefault();
            commit(draft);
          } else if (event.key === 'Backspace' && draft === '' && value.length > 0) {
            remove(value[value.length - 1]);
          }
        }}
        onBlur={() => commit(draft)}
        className="min-w-[6rem] flex-1 bg-transparent px-1 py-0.5 text-sm text-ink placeholder:text-ink-3 focus:outline-none"
      />
    </div>
  );
}
