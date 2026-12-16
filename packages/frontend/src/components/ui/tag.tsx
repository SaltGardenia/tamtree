import { cn } from '../../lib/ui/utils';

/* Tag / TagList — a user-authored label, and the row of them a record carries.
 *
 * The library had no way to render one. `TagInput` drew chips *inside itself*
 * and nothing else could reach them, so a record's tags could be entered and
 * then never shown: not on its card, not in its table row, not on its detail
 * page. The sample listing's fixtures carry up to fourteen tags per record and
 * rendered none of them, which is how the gap got found.
 *
 * It is a fourth chip, and the three that existed do not cover it:
 *   `Badge`      — status. A closed vocabulary the system owns.
 *   `CountChip`  — a number and its noun.
 *   `FilterChip` — a control. It is pressed.
 * A tag is none of those: arbitrary text the user wrote, which is why it is
 * the one chip that has to survive being long, and the only one that is
 * neutral by construction — there is no tone, because the system has no
 * opinion about a word it did not choose.
 */

export interface TagProps {
  children: React.ReactNode;
  /** Renders the remove affordance. Omit for a read-only tag. */
  onRemove?: () => void;
  /** The accessible name for the remove button — usually the tag's own text. */
  removeLabel?: string;
  disabled?: boolean;
  className?: string;
}

export function Tag({ children, onRemove, removeLabel, disabled, className }: TagProps) {
  return (
    <span
      className={cn(
        'inline-flex max-w-full items-center gap-1 rounded-full bg-nested px-2 py-0.5 text-xs text-ink-2',
        className,
      )}
    >
      {/* The tag truncates, the chip does not grow: one 70-character tag must
          not be able to push a card's layout sideways. */}
      <span className="truncate">{children}</span>
      {onRemove && (
        <button
          type="button"
          aria-label={removeLabel ? `Remove ${removeLabel}` : 'Remove'}
          disabled={disabled}
          onClick={onRemove}
          className="shrink-0 text-ink-3 hover:text-ink"
        >
          ×
        </button>
      )}
    </span>
  );
}

export interface TagListProps {
  tags: string[];
  /**
   * How many to draw before the rest collapse into a `+N`.
   *
   * There is always a limit. Fourteen chips is not a tag row, it is a
   * paragraph of chips, and on a card three-across it is the whole card. The
   * overflow keeps the count honest — "+11" says there are more without
   * pretending the card can show them — and hovering names them.
   */
  max?: number;
  className?: string;
}

export function TagList({ tags, max = 3, className }: TagListProps) {
  if (tags.length === 0) return null;
  const shown = tags.slice(0, max);
  const rest = tags.slice(max);

  return (
    <span className={cn('flex min-w-0 flex-wrap items-center gap-1', className)}>
      {shown.map((tag) => (
        <Tag key={tag}>{tag}</Tag>
      ))}
      {rest.length > 0 && (
        <span
          className="shrink-0 text-xs text-ink-3 tabular-nums"
          title={rest.join(', ')}
        >
          +{rest.length}
        </span>
      )}
    </span>
  );
}
