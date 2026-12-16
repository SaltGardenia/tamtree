/**
 * SlidePanel — right-side drawer, absorbing the old drawer.tsx.
 * Closes on overlay click + Escape, locks body scroll while open. Default width
 * is --panel-w (600, 07-VERDICT-RESOLUTION); pass `width` (px) to override.
 * `side="left"` opens it from the left edge (the shell's navigation drawer
 * below 1024px); `flush` drops the body padding for
 * content that brings its own, such as the rail.
 */

import { X } from 'lucide-react';
import { useEffect, useId, useRef, type ReactNode } from 'react';

import { useDialogStack } from '../../lib/ui/dialog-stack';
import { useFocusTrap } from '../../lib/ui/focus-trap';
import { useBodyScrollLock } from '../../lib/ui/scroll-lock';
import { cn } from '../../lib/ui/utils';

export interface SlidePanelProps {
  isOpen: boolean;
  onClose: () => void;
  title: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** Panel width in px (defaults to --panel-w = 600). */
  width?: number;
  /** Which edge it slides from. */
  side?: 'left' | 'right';
  /** No body padding: the content brings its own. */
  flush?: boolean;
}

export function SlidePanel({
  isOpen,
  onClose,
  title,
  subtitle,
  children,
  footer,
  width,
  side = 'right',
  flush = false,
}: SlidePanelProps) {
  const titleId = useId();
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useBodyScrollLock(isOpen);
  useFocusTrap(isOpen, panelRef);
  const depth = useDialogStack(isOpen, onClose);
  // Return focus to whatever opened the panel when it closes.
  useEffect(() => {
    if (!isOpen) return;
    restoreFocusRef.current = document.activeElement as HTMLElement | null;
    return () => restoreFocusRef.current?.focus?.();
  }, [isOpen]);

  if (!isOpen) return null;

  return (
    <div
      style={{ zIndex: 50 + depth }}
      className="fixed inset-0 bg-black/35 animate-[fadeIn_150ms_ease_forwards]"
      role="presentation"
      onClick={onClose}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal
        aria-labelledby={titleId}
        style={{ width: `min(${width ?? 'var(--panel-w)'}${width ? 'px' : ''}, 100vw)` }}
        className={cn(
          'absolute inset-y-0 flex flex-col bg-surface shadow-pop',
          side === 'left'
            ? 'left-0 animate-[slideInLeft_250ms_ease_forwards]'
            : 'right-0 animate-[slideInRight_250ms_ease_forwards]',
        )}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between border-b border-line px-8 py-6">
          <div className="min-w-0">
            <h2 id={titleId} className="text-xl font-[620] text-ink">
              {title}
            </h2>
            {subtitle && (
              <div className="mt-1 flex gap-2 text-sm text-ink-3">{subtitle}</div>
            )}
          </div>
          <button
            type="button"
            aria-label="Close"
            className="-mr-2 shrink-0 rounded-full p-2 text-ink-3 hover:bg-hover hover:text-ink"
            onClick={onClose}
          >
            <X className="h-5 w-5" aria-hidden />
          </button>
        </div>
        <div className={cn('flex-1 overflow-y-auto', !flush && 'px-8 py-6')}>{children}</div>
        {footer && (
          <div className="flex justify-end gap-4 border-t border-line px-8 py-4">{footer}</div>
        )}
      </div>
    </div>
  );
}
