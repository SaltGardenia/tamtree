/**
 * A checkbox list of catalog items you attach to an agent or crew member —
 * tools, skills, knowledge bases, policies. Extracted verbatim from the inline
 * `CheckboxList` in `AgentDetailPage` so the agent page, the member
 * inspector, and the canvas config drawer all render attachments the same way.
 *
 * `getBadge` lets the tools variant render a trailing chip (e.g. "Needs your
 * approval") without changing the row layout — when it returns nothing the DOM
 * is byte-identical to the original CheckboxList, which the agent page relies on.
 */

import { cn } from '../../lib/ui/utils';

export interface Choice {
  value: string;
  label: string;
  disabled?: boolean;
  note?: string;
}

export function AttachmentPicker({
  choices,
  selected,
  onToggle,
  empty,
  getBadge,
}: {
  choices: Choice[];
  selected: string[];
  onToggle: (value: string) => void;
  empty: string;
  /** Optional trailing chip for a choice (member tools' "needs approval"). */
  getBadge?: (choice: Choice) => React.ReactNode;
}) {
  if (choices.length === 0) {
    return <p className="text-sm text-ink-3">{empty}</p>;
  }
  return (
    <div className="flex flex-col gap-1.5">
      {choices.map((choice) => {
        const badge = getBadge?.(choice);
        return (
          <label
            key={choice.value}
            className={cn(
              'flex items-center gap-2 text-sm text-ink',
              choice.disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer',
            )}
          >
            <input
              type="checkbox"
              className="accent-brand"
              checked={selected.includes(choice.value)}
              disabled={choice.disabled}
              onChange={() => onToggle(choice.value)}
            />
            <span>{choice.label}</span>
            {choice.note && <span className="text-sm text-ink-3">· {choice.note}</span>}
            {badge}
          </label>
        );
      })}
    </div>
  );
}
