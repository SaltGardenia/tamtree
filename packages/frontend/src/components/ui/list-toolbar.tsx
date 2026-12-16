/**
 * ListToolbar — the search + filters + view controls row every listing page
 * needs. One flex row: search, then caller-supplied filter
 * chips/tabs as `children`, then `trailing` (view toggle, sort) pushed to the
 * far end. The search box is the existing `Input`, never a new one.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { Input } from './input';

export interface ListToolbarProps {
  search?: {
    value: string;
    onChange: (value: string) => void;
    placeholder: string;
    /** Becomes `aria-label` — every search box in the app sets one. */
    label: string;
  };
  /** Filter chips / chip groups, left-aligned after the search box. */
  children?: ReactNode;
  /** View toggle, sort menu — pushed to the end of the row. */
  trailing?: ReactNode;
  className?: string;
}

export function ListToolbar({ search, children, trailing, className }: ListToolbarProps) {
  return (
    <div className={cn('flex flex-wrap items-center gap-3', className)}>
      {search && (
        <Input
          className="max-w-xs"
          placeholder={search.placeholder}
          value={search.value}
          onChange={(event) => search.onChange(event.target.value)}
          aria-label={search.label}
        />
      )}
      {children}
      {trailing && <div className="ml-auto flex items-center gap-3">{trailing}</div>}
    </div>
  );
}
