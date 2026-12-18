/**
 * The run-mode banner — a pill at the top of the canvas that
 * says, for the whole run, whether it is a dry run or sends for real. It
 * breathes while the run is going and goes still, in past tense, when it
 * ends; it stays until the next edit or run. The words are `run-mode.ts`'s.
 */

import { Send, ShieldCheck, TriangleAlert } from 'lucide-react';

import { cn } from '../../lib/ui/utils';
import type { RunModeBannerModel } from './run-mode';

export function RunModeBanner({ banner, className }: { banner: RunModeBannerModel; className?: string }) {
  const sending = banner.tone === 'sending';
  const Icon = !sending ? ShieldCheck : banner.dryNote ? Send : TriangleAlert;
  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="run-mode-banner"
      data-tone={banner.tone}
      data-running={banner.running || undefined}
      className={cn(
        'pointer-events-none absolute left-1/2 z-10 flex h-[34px] -translate-x-1/2 items-center gap-2 whitespace-nowrap rounded-full pl-[11px] pr-3.5 text-sm font-semibold',
        sending ? 'bg-sending-soft text-sending-ink' : 'bg-dry-run-soft text-dry-run-ink',
        banner.running
          ? sending
            ? 'tamtree-banner-sending'
            : 'tamtree-banner-dry'
          : 'bg-surface shadow-[0_0_0_1px_currentColor]',
        className,
      )}
    >
      <Icon
        className={cn(
          'h-4 w-4 shrink-0',
          banner.running && (sending ? 'tamtree-sending-glow' : 'tamtree-dry-run-glow'),
        )}
        aria-hidden
      />
      <span>{banner.text}</span>
      {banner.dryNote && <span className="font-medium text-dry-run-ink">{banner.dryNote}</span>}
      <span className="border-l border-current/30 pl-2 font-medium opacity-80 [font-variant-numeric:tabular-nums]">
        {banner.meta}
      </span>
    </div>
  );
}
