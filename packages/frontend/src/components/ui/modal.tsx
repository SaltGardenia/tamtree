/**
 * Modal — the studio's centered dialog, absorbing the old
 * dialog-shell.tsx. Closes on overlay click + Escape, locks body scroll while
 * open. Default max-width 560 (07-VERDICT-RESOLUTION); confirm-style
 * dialogs may pass a narrower `maxWidth`.
 */

import { X } from 'lucide-react';
import { useRef, type ReactNode } from 'react';

import { useDialogStack } from '../../lib/ui/dialog-stack';
import { useFocusTrap } from '../../lib/ui/focus-trap';
import { useBodyScrollLock } from '../../lib/ui/scroll-lock';
import { cn } from '../../lib/ui/utils';

export interface ModalProps {
  isOpen: boolean;
  onClose: () => void;
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  /** Panel max-width in px (default 560). */
  maxWidth?: number;
  /** Override the default body padding (px-8 py-6) — e.g. for edge-to-edge content. */
  bodyClassName?: string;
}

export function Modal({
  isOpen,
  onClose,
  title,
  description,
  children,
  footer,
  maxWidth = 560,
  bodyClassName,
}: ModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  useBodyScrollLock(isOpen);
  useFocusTrap(isOpen, dialogRef);
  const depth = useDialogStack(isOpen, onClose);

  if (!isOpen) return null;

  return (
    <div
      style={{ zIndex: 50 + depth }}
      className="fixed inset-0 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[4px] animate-[fadeIn_150ms_ease_forwards]"
      role="presentation"
      onClick={onClose}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal
        aria-label={title}
        style={{ maxWidth }}
        className="max-h-[90vh] w-full overflow-y-auto rounded border border-line bg-surface shadow-pop animate-[slideUp_350ms_cubic-bezier(0.16,1,0.3,1)_forwards]"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between px-8 pt-6">
          <div className="min-w-0">
            <h2 className="text-xl font-[620] text-ink">{title}</h2>
            {description && <p className="mt-2 text-sm text-ink-3">{description}</p>}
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
        {children && <div className={cn('px-8 py-6', bodyClassName)}>{children}</div>}
        {footer && (
          <div className="flex justify-end gap-3 border-t border-line px-8 py-5">{footer}</div>
        )}
      </div>
    </div>
  );
}
