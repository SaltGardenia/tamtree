import { Ban, CheckCircle2, Info, TriangleAlert, type LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/**
 * One box, four tones, used app-wide — not `/trust`-only. Tone answers
 * "does the reader have to act", not just "how bad is this":
 *   info    — explains, no action
 *   success — confirms, no action
 *   warning — degraded, look when you can
 *   error   — broken or unsafe, act now
 * Matches the mockup's `.notice`/`.n-*` classes 1:1.
 */
export type NoticeTone = 'info' | 'success' | 'warn' | 'error';

const TONE_ICON: Record<NoticeTone, LucideIcon> = {
  info: Info,
  success: CheckCircle2,
  warn: TriangleAlert,
  error: Ban,
};

/**
 * **The tinted box, for every callout and every run banner in the product.**
 *
 * Six components were drawing this and no two agreed on the edge: `Notice` at
 * `--warn` 34% / `--danger` 30%, `ApprovalBanner` at `--warn-ink` 30%,
 * `RunFailureBanner` at 30/28, `FlowIssuesBanner` at 35/35, `GateStatusBanner`
 * at a flat `--line`, and `StepRunBanner` from a private `FRAME` string. Five
 * answers to one question, on boxes that sit within inches of each other.
 *
 * The numbers here are the **design's**, not an average: `tamtreerundetail.html`
 * draws `.banner.approval` on `--warn-ink` at 30% and `.banner.error` on
 * `--danger-ink` at 28%, and session 18 measured both against it in the
 * browser. `info` and `success` have no banner in that prototype, so they take
 * the same construction at the same 30%. That also moves `Notice` off `--warn`
 * onto `--warn-ink`, which is the token the measured banners use.
 *
 * Exported as classes rather than as a component because the run banners have
 * bodies of their own — a heading, a lede, a note field, a fold of technical
 * detail — and wrapping them in `Notice` would be forcing one composition onto
 * six. What has to be one thing is the **paint**; padding and radius stay with
 * the caller, because those are scale decisions and a 270px drawer and a
 * 1320px page do not share one.
 */
const TONE_BOX: Record<NoticeTone, string> = {
  info: 'bg-running-soft border-running-ink/30',
  success: 'bg-good-soft border-good-ink/30',
  warn: 'bg-warn-soft border-warn-ink/30',
  error: 'bg-danger-soft border-danger-ink/28',
};

/** The wash and its edge for a tone — see `TONE_BOX`. Add your own border
 *  width, radius and padding. */
export function noticeBox(tone: NoticeTone): string {
  return TONE_BOX[tone];
}

/** The matching ink, for a heading inside that box. */
export function noticeInk(tone: NoticeTone): string {
  return TONE_INK[tone];
}

const TONE_INK: Record<NoticeTone, string> = {
  info: 'text-running-ink',
  success: 'text-good-ink',
  warn: 'text-warn-ink',
  error: 'text-danger-ink',
};

export interface NoticeProps {
  tone: NoticeTone;
  title: ReactNode;
  children?: ReactNode;
  /** Overrides the tone's default icon (e.g. a more specific glyph for what
   * actually happened) — the tone's color still applies. */
  icon?: LucideIcon;
  /** Buttons/links, rendered in a row under the body. */
  actions?: ReactNode;
  className?: string;
}

export function Notice({ tone, title, children, icon, actions, className }: NoticeProps) {
  const Icon = icon ?? TONE_ICON[tone];
  const ink = TONE_INK[tone];
  return (
    <div
      role={tone === 'error' || tone === 'warn' ? 'alert' : 'status'}
      className={cn('flex gap-[11px] rounded-md border px-[15px] py-[13px]', TONE_BOX[tone], className)}
    >
      <Icon aria-hidden size={20} strokeWidth={2} className={cn('mt-0.5 shrink-0', ink)} />
      <div className="min-w-0 flex-1">
        <div className={cn('text-sm font-semibold', ink)}>{title}</div>
        {children && <div className="mt-[3px] text-sm text-ink-2">{children}</div>}
        {actions && <div className="mt-[9px] flex flex-wrap items-center gap-3.5">{actions}</div>}
      </div>
    </div>
  );
}
