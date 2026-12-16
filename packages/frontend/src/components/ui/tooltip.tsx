/**
 * Tooltip — the label an icon-only control needs, and the aside a piece of
 * jargon sometimes wants.
 *
 * **Two registers, one component.** `label` is the default and by far the
 * common case: a word or two naming a control whose meaning is otherwise
 * carried entirely by a glyph. It sizes to its text. `note` is the original
 * 262px bubble for an explanatory sentence — the "what does *side-effecting*
 * mean" case — and stays wrapped and left-aligned because a sentence set on one
 * line is not readable at any width.
 *
 * **It is Radix now, and it had to be.** The hand-rolled version positioned an
 * absolute box inside the trigger's own stacking context, which meant the one
 * place a tooltip was about to be needed most was the one place it could not
 * work: `TableFrame` sets `overflow-x: auto`, and CSS resolves the other axis
 * to `auto` with it, so a bubble drawn above a table row was clipped by the
 * frame. A portal is the only fix, and portalled overlays are Radix's job here
 * (see `popover.tsx`) rather than something to hand-roll a second time. It also
 * brings collision detection, so a row action at the right edge of the viewport
 * flips instead of disappearing.
 *
 * **Each tooltip carries its own `Provider`.** Radix throws without one, and an
 * app-root provider would mean every one of the ~270 test files that renders a
 * page in isolation had to grow a wrapper. A primitive you cannot drop in is
 * not a primitive. The cost is `skipDelayDuration` — moving between two
 * neighbouring icons re-waits the delay — which is why the `label` delay is
 * short enough that the wait is not what you notice.
 *
 * **`children` is the trigger, and it is always `asChild`.** Pass one element
 * that forwards a ref and spreads props (`Button` does; so does any plain
 * `<span tabIndex={0}>`). Never a bare string, and never a wrapper you meant to
 * be inert — the trigger is what takes hover *and* focus, which is what makes
 * this reachable from the keyboard.
 *
 * A disabled `<button>` receives no pointer events, so it shows no tooltip.
 * That is the browser, not this component: when the reason a control is
 * disabled is the thing worth explaining, put it somewhere that isn't a
 * tooltip.
 */

import * as TooltipPrimitive from '@radix-ui/react-tooltip';
import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export interface TooltipProps {
  /** The tooltip's text. Keep a `label` to a few words; a `note` may be a sentence. */
  content: ReactNode;
  /** The trigger. One element, ref-forwarding — it is cloned, not wrapped. */
  children: ReactNode;
  /**
   * `label` (default) names an icon-only control and sizes to its text.
   * `note` is the 262px explanatory bubble for jargon or a first appearance.
   */
  variant?: 'label' | 'note';
  side?: 'top' | 'right' | 'bottom' | 'left';
  align?: 'start' | 'center' | 'end';
  /** Milliseconds of hover before it opens. Defaults to 200 for a `label`, 500 for a `note`. */
  delayDuration?: number;
  className?: string;
}

export function Tooltip({
  content,
  children,
  variant = 'label',
  side = 'top',
  align = 'center',
  delayDuration,
  className,
}: TooltipProps) {
  return (
    <TooltipPrimitive.Provider delayDuration={delayDuration ?? (variant === 'note' ? 500 : 200)}>
      <TooltipPrimitive.Root>
        <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
        <TooltipPrimitive.Portal>
          <TooltipPrimitive.Content
            side={side}
            align={align}
            sideOffset={6}
            /* Above `MenuContent` (z-50): a tooltip on a menu's own trigger has
               to stay legible while the menu is open. */
            className={cn(
              'z-[60] border border-line-2 text-ink shadow-pop',
              'data-[state=delayed-open]:animate-[fadeInDown_120ms_ease]',
              variant === 'note'
                ? 'glass w-[262px] rounded-md px-3 py-2.5 text-left text-xs leading-[1.45] font-normal'
                : 'rounded-btn bg-popover px-2 py-1 text-xs font-medium whitespace-nowrap',
              className,
            )}
          >
            {content}
          </TooltipPrimitive.Content>
        </TooltipPrimitive.Portal>
      </TooltipPrimitive.Root>
    </TooltipPrimitive.Provider>
  );
}
