/**
 * The bar that pins to the bottom of an editor page carrying its primary
 * action — "You have unsaved changes  [Discard] [Save]".
 *
 * Extracted from `AgentDetailPage`, which inlined it; the policy,
 * knowledge and flow-settings editors want the same thing.
 *
 * It offsets by `var(--rail-w)` rather than a hardcoded pixel value — the
 * mock's `left: 232px` is a mock-ism, and the real sidebar width is a token.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export interface StickyActionBarProps {
  /** Hidden entirely when false — the bar is not a permanent fixture, it
   *  appears when there is something to act on. */
  visible?: boolean;
  /** Status text or an error message on the left. */
  left?: ReactNode;
  actions: ReactNode;
  /** Names the region for assistive tech; defaults to the unsaved-changes case. */
  label?: string;
  className?: string;
}

export function StickyActionBar({
  visible = true,
  left,
  actions,
  label = 'Unsaved changes',
  className,
}: StickyActionBarProps) {
  if (!visible) return null;
  return (
    <div
      role="region"
      aria-label={label}
      style={{ left: 'var(--rail-w)' }}
      className={cn(
        'fixed right-0 bottom-0 z-40 border-t border-line bg-surface/95 px-8 py-4 shadow-bar backdrop-blur-[6px]',
        className,
      )}
    >
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0 text-sm text-ink-2">{left}</div>
        <div className="flex shrink-0 items-center gap-3">{actions}</div>
      </div>
    </div>
  );
}
