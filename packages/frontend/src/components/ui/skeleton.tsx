import { cn } from '../../lib/ui/utils';

/**
 * A loading placeholder — size it with width/height utilities
 * (`className="h-4 w-24"`). Respects `prefers-reduced-motion` for free via
 * the global rule in `index.css`, which collapses the sweep to
 * effectively-instant rather than needing a second code path here.
 */
export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cn('skeleton', className)} />;
}
