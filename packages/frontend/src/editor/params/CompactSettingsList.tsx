import type { ReactNode } from 'react';

import { Label } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { usePanelScale } from '../steppanel/panel-scale';
import { useInCard } from '../steppanel/StepCard';

/** Tight key/value rows — toggles, counts, selects — in one bordered card. */
export function CompactSettingsList({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  const inCard = useInCard();
  const workbench = usePanelScale() === 'workbench';
  return (
    <div
      className={cn(
        /* `shrink-0`: in a fixed-height flex column (the panel body) an
           `overflow-hidden` item has no content minimum and is squeezed to a
           sliver, rows and all. */
        'shrink-0 divide-y divide-line overflow-hidden',
        inCard
          ? /* Inside a card the card is the frame: the rows run to its edges,
               hairlines between them and between the list and its neighbours,
               none against the card's own header or foot. */
            cn(
              'border-y border-line first:border-t-0 last:border-b-0',
              workbench
                ? '-mx-4 first:-mt-4 last:-mb-4'
                : '-mx-3 first:-mt-3 last:-mb-3',
            )
          : // Outside one it is a card itself, framed as `StepCard` is.
            'rounded-md border border-line-2 bg-surface',
        className,
      )}
    >
      {children}
    </div>
  );
}

/** One param as a row of a settings card: label → hint → error on the left,
 *  the control on the right. `stacked` drops the control under the text for
 *  values that need the width (expressions, JSON, pickers) — same card, same
 *  padding, same error slot, so every field in the panel reads one way. */
export function CompactSettingRow({
  label,
  htmlFor,
  required,
  hint,
  error,
  errorId,
  stacked,
  accessory,
  children,
}: {
  label: string;
  /** The control's id, when it has one — clicking the label focuses it. */
  htmlFor?: string;
  required?: boolean;
  hint?: string | null;
  /** What is wrong with the value — the row tints and says so under the hint.
   *  `errorId` lets the control point at it (`aria-describedby`). */
  error?: string | null;
  errorId?: string;
  stacked?: boolean;
  /** Beside the label, at the right of the row (a mode switch, a status chip).
   *  Stacked rows only — an inline row's right side is its control. */
  accessory?: ReactNode;
  children: ReactNode;
}) {
  // 13px help in the workbench, where the panel reads as a form.
  const hintSize = usePanelScale() === 'workbench' ? 'text-sm' : 'text-xs';
  return (
    <div
      className={cn(
        stacked
          ? 'flex flex-col gap-2 px-3.5 py-[11px]'
          : 'flex items-center justify-between gap-3.5 px-3.5 py-[11px]',
        error && 'bg-danger-soft',
      )}
    >
      <div className="min-w-0 flex flex-col gap-0.5">
        <div className="flex items-center justify-between gap-2">
          <Label variant="row" htmlFor={htmlFor} className="font-bold">
            {label}
            {required && <span className="ml-0.5 text-danger-ink">*</span>}
          </Label>
          {stacked && accessory}
        </div>
        {hint && <span className={cn(hintSize, 'leading-snug text-ink-3')}>{hint}</span>}
        {error && (
          <span id={errorId} className={cn(hintSize, 'font-semibold leading-snug text-danger-ink')}>
            {error}
          </span>
        )}
      </div>
      <div className={stacked ? 'min-w-0' : 'shrink-0'}>{children}</div>
    </div>
  );
}
