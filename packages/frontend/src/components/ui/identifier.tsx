/**
 * A machine identifier rendered in mono — `shopify.lookup_order`, `v3`, a run
 * id..
 *
 * The mock is right that identifiers want a monospace face; it reaches for a
 * JetBrains Mono webfont to get one. We use `--font-mono` (the system stack)
 * instead — a second webfont request is not worth it, and the design system
 * already declares the token.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export function Identifier({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <span className={cn('font-mono text-xs text-ink-3', className)}>{children}</span>
  );
}
