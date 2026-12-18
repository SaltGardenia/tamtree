/**
 * One numbered step of the create-knowledge-base wizard.
 *
 * Every step is on the page from the start, so a person can see the whole road
 * before walking it — but a step they have not reached yet is **visible and
 * locked**: its controls sit in a disabled `<fieldset>`, dimmed, with a line
 * saying which step opens it. Native `disabled` on the fieldset is what locks
 * every input and button inside at once, including ones a plugin's settings
 * render, without each control having to know it is in a wizard.
 */

import { Check, Lock, type LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import { Section } from '../ui';
import { cn } from '../../lib/ui/utils';

export type WizardStepState = 'locked' | 'open' | 'done';

export function WizardStep({
  number,
  title,
  description,
  icon,
  state,
  lockedBy,
  actions,
  children,
}: {
  number: number;
  title: string;
  description?: ReactNode;
  icon?: LucideIcon;
  state: WizardStepState;
  /** The step that has to be finished first, for the locked line. */
  lockedBy?: number;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const locked = state === 'locked';
  return (
    <Section
      density="page"
      icon={icon}
      anchorId={`step-${number}`}
      title={
        <span className="flex items-center gap-2">
          <span
            aria-label={state === 'done' ? `Step ${number}, done` : `Step ${number}`}
            data-testid={`step-${number}-marker`}
            data-state={state}
            className={cn(
              'inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold',
              state === 'done' && 'border-good-ink bg-good-soft text-good-ink',
              state === 'open' && 'border-brand bg-brand-soft text-brand-ink',
              state === 'locked' && 'border-line-2 bg-nested text-ink-3',
            )}
          >
            {state === 'done' ? <Check className="h-3.5 w-3.5" aria-hidden /> : number}
          </span>
          {title}
        </span>
      }
      description={description}
      actions={locked ? undefined : actions}
    >
      <fieldset
        disabled={locked}
        aria-disabled={locked}
        data-testid={`step-${number}`}
        className={cn('m-0 min-w-0 border-0 p-0', locked && 'pointer-events-none opacity-50')}
      >
        {locked && lockedBy !== undefined && (
          <p className="flex items-center gap-1.5 px-5 pt-4 text-xs text-ink-3">
            <Lock className="h-3.5 w-3.5" aria-hidden />
            Finish step {lockedBy} to continue here.
          </p>
        )}
        {children}
      </fieldset>
    </Section>
  );
}
