import { cn } from '../../lib/ui/utils';

/* A 6px track on the inset surface with a --r-pill fill. Used for seat counts,
   budget consumption, pass rates — anything with a denominator.

   The value is always stated in text beside the meter, never by the bar alone:
   a length is a comparison, not a reading, and a bar at "about two thirds" is
   not a number anyone can act on. */
export type MeterTone = 'brand' | 'good' | 'warn' | 'danger';

const FILL: Record<MeterTone, string> = {
  brand: 'bg-brand',
  good: 'bg-good',
  warn: 'bg-warn',
  danger: 'bg-danger',
};

export interface MeterProps {
  /** 0–1. Clamped, so a caller that divides by zero cannot overflow the track. */
  value: number;
  tone?: MeterTone;
  /** Names what is being measured for assistive tech, e.g. "Seats used". */
  label: string;
  className?: string;
}

export function Meter({ value, tone = 'brand', label, className }: MeterProps) {
  const pct = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0)) * 100;
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuenow={Math.round(pct)}
      aria-valuemin={0}
      aria-valuemax={100}
      className={cn('h-1.5 overflow-hidden rounded-full bg-surface-2', className)}
    >
      <span
        className={cn('block h-full rounded-full transition-[width] duration-[180ms]', FILL[tone])}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}
