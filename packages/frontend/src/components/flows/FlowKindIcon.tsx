/**
 * Which kind of workflow this is — step-by-step or an AI crew — as one icon,
 * shared by every grid that lists workflows or their runs (/flows cards and
 * table, /runs). Marking only the crew left most rows with
 * no indicator, and a worded pill on every row looked clumsy against the grid,
 * so both kinds get a bare glyph in the row's muted ink.
 *
 * Never colour or shape alone: the icon carries its name as `aria-label` and
 * a native `title`. Not a `Tooltip`: that needs a focusable trigger, which
 * would add a tab stop to every row of a 300-row list.
 */

import { UsersRound, Workflow } from 'lucide-react';

import { cn } from '../../lib/ui/utils';

export type FlowKind = 'pipeline' | 'crew';

/* `Workflow` (boxes joined in order) for fixed steps; `UsersRound` (a team) for
   a crew. Not `Bot`, which the sidebar already spends on Agents. */
const KIND = {
  pipeline: { label: 'Step-by-step workflow', icon: Workflow },
  crew: { label: 'AI crew', icon: UsersRound },
} as const;

export function FlowKindIcon({ kind, className }: { kind: FlowKind; className?: string }) {
  const spec = KIND[kind] ?? KIND.pipeline;
  const Icon = spec.icon;
  return (
    <span
      role="img"
      aria-label={spec.label}
      title={spec.label}
      className={cn('inline-flex shrink-0 items-center text-ink-3', className)}
    >
      <Icon className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden />
    </span>
  );
}
