/** The small pieces both of the step workbench's panes use: tabs, the JSON
 *  view and its copy button, the item stepper. Moved out of `StepWorkbench.tsx`. */

import {
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  type LucideIcon,
} from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { cn } from '../../lib/ui/utils';
import { JSON_PREVIEW_LIMIT, jsonPreview } from './workbench-layout';

/** One segmented control for every pane: Input's views, Output's views.
 *  Labels are given, never derived from the id, so "JSON" stays "JSON". */
export function Tabs<T extends string>({
  tabs,
  labels,
  icons,
  value,
  onChange,
}: {
  tabs: readonly T[];
  labels: Record<T, string>;
  /** A mark per tab, so the strip reads before its words do. */
  icons?: Record<T, LucideIcon>;
  value: T;
  onChange: (tab: T) => void;
}) {
  return (
    <div role="tablist" className="flex shrink-0 gap-0.5 rounded-btn border border-line-2 bg-surface-2 p-0.5 text-xs">
      {tabs.map((tab) => (
        <button
          key={tab}
          type="button"
          role="tab"
          aria-selected={tab === value}
          onClick={() => onChange(tab)}
          className={cn(
            'flex h-7 flex-1 items-center justify-center gap-1.5 rounded-sm px-2 font-[650] transition-colors',
            tab === value ? 'bg-surface text-ink shadow-sm' : 'text-ink-3 hover:text-ink',
          )}
        >
          {icons && (() => {
            const Icon: LucideIcon = icons[tab];
            return <Icon className={cn('size-3.5 shrink-0', tab === value && 'text-brand-ink')} aria-hidden />;
          })()}
          {labels[tab]}
        </button>
      ))}
    </div>
  );
}

/** 3.4: an item's JSON, cut at `JSON_PREVIEW_LIMIT` characters so a large
 *  payload stays responsive; "Show all" renders the rest on request. */
export function JsonView({ value, testId = 'input-json' }: { value: unknown; testId?: string }) {
  const [all, setAll] = useState(false);
  useEffect(() => setAll(false), [value]);
  const preview = useMemo(
    () => jsonPreview(value, all ? Number.POSITIVE_INFINITY : JSON_PREVIEW_LIMIT),
    [value, all],
  );
  return (
    <>
      <div className="relative">
        <CopyButton text={() => JSON.stringify(value, null, 2)} />
        <pre
          className="overflow-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-2 pr-9 font-mono text-xs"
          data-testid={testId}
        >
          {preview.text}
        </pre>
      </div>
      {preview.truncated && (
        <button
          type="button"
          onClick={() => setAll(true)}
          className="self-start text-xs font-[650] text-brand-ink underline"
        >
          Show all ({Math.round(preview.full / 1024).toLocaleString()} KB)
        </button>
      )}
    </>
  );
}

/** Copy a block, with a tick for a moment so the click is seen. */
export function CopyButton({ text }: { text: () => string }) {
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (!done) return undefined;
    const timer = setTimeout(() => setDone(false), 1200);
    return () => clearTimeout(timer);
  }, [done]);
  return (
    <button
      type="button"
      aria-label={done ? 'Copied' : 'Copy'}
      title="Copy"
      onClick={() => {
        void navigator.clipboard?.writeText(text());
        setDone(true);
      }}
      className="absolute right-1.5 top-1.5 flex size-6 items-center justify-center rounded-btn bg-surface text-ink-3 shadow-sm hover:text-ink"
    >
      {done ? <Check className="size-3.5 text-good-ink" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
    </button>
  );
}

/** ‹ 2 / 5 › — one stepper for items and attempts. */
export function Stepper({
  testId,
  label,
  position,
  total,
  onPrevious,
  onNext,
  previousLabel,
  nextLabel,
}: {
  testId: string;
  label: string;
  position: number;
  total: number;
  onPrevious?: () => void;
  onNext?: () => void;
  previousLabel: string;
  nextLabel: string;
}) {
  const arrow = 'flex size-6 items-center justify-center rounded-btn text-ink-2 hover:bg-surface-2 hover:text-ink disabled:opacity-35 disabled:hover:bg-transparent';
  return (
    <span className="inline-flex shrink-0 items-center gap-0.5 text-xs text-ink-2" data-testid={testId}>
      <button type="button" aria-label={previousLabel} disabled={!onPrevious} onClick={onPrevious} className={arrow}>
        <ChevronLeft className="size-4" aria-hidden />
      </button>
      <span className="tabular-nums" aria-label={`${label} ${position} of ${total}`}>
        {position} / {total}
      </span>
      <button type="button" aria-label={nextLabel} disabled={!onNext} onClick={onNext} className={arrow}>
        <ChevronRight className="size-4" aria-hidden />
      </button>
    </span>
  );
}
