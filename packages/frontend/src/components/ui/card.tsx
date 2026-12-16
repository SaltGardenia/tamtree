import { forwardRef, type HTMLAttributes } from 'react';

import { cn } from '../../lib/ui/utils';

/* Meridian's one container. `.panel` is the only box in the system — cards,
   sections, side rails and tables are panels with different insides, so there
   is no second radius and border to keep in sync.
   14px radius on a 1px --line border, and **no shadow**: the app is
   hairline-first, and elevation is reserved for things that genuinely float
   (see `shadow-pop` on the overlay layer, `shadow-bar` on the save bar). */
export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  /** `section` for a real landmark boundary (e.g. one of /trust's grouped
   * sections) — same styling either way. Defaults to `div`. */
  as?: 'div' | 'section';
}

export const Card = forwardRef<HTMLDivElement, CardProps>(
  ({ className, as: Tag = 'div', ...props }, ref) => (
    <Tag
      ref={ref}
      className={cn('overflow-hidden rounded border border-line bg-surface', className)}
      {...props}
    />
  ),
);
Card.displayName = 'Card';

export const CardHeader = forwardRef<HTMLDivElement, HTMLAttributes<HTMLDivElement>>(
  ({ className, ...props }, ref) => (
    <div
      ref={ref}
      className={cn('flex items-center gap-3 border-b border-line px-6 py-4', className)}
      {...props}
    />
  ),
);
CardHeader.displayName = 'CardHeader';

export const CardTitle = forwardRef<HTMLHeadingElement, HTMLAttributes<HTMLHeadingElement>>(
  ({ className, ...props }, ref) => (
    <h2 ref={ref} className={cn('text-lg font-[620] text-ink', className)} {...props} />
  ),
);
CardTitle.displayName = 'CardTitle';

export const CardContent = forwardRef<HTMLDivElement, HTMLAttributes<HTMLDivElement>>(
  ({ className, ...props }, ref) => (
    <div ref={ref} className={cn('p-6', className)} {...props} />
  ),
);
CardContent.displayName = 'CardContent';

/** The panel foot — actions or a summary line, on the inset surface. */
export const CardFooter = forwardRef<HTMLDivElement, HTMLAttributes<HTMLDivElement>>(
  ({ className, ...props }, ref) => (
    <div
      ref={ref}
      className={cn(
        'flex items-center gap-3 border-t border-line bg-nested px-6 py-3',
        className,
      )}
      {...props}
    />
  ),
);
CardFooter.displayName = 'CardFooter';
