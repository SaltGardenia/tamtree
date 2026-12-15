/**
 * The Trust Centre trend (rebuilt as stacked bars): seven (or
 * so) discrete daily counts have no meaning between points, so a line
 * asserts a slope that doesn't exist. Stacking by outcome — redacted /
 * blocked / sent to a human / couldn't run — also makes the whole column a
 * click target instead of a 3.5px circle, and answers "what kind of thing
 * happened" without a second chart. Colour is legitimate here (unlike most
 * of this app) because the categories genuinely are statuses, backed by the
 * reserved status tokens.
 *
 * Ticks are a "nice" step (1/2/5 × 10ⁿ) picked so `2 × step` covers the
 * window's max, never the old `max/3` fractions that produced repeated
 * integer labels at small values.
 */

import { useState, type KeyboardEvent } from 'react';

import type { GuardrailBucketOut } from '../lib/api/guardrails';
import { formatWith } from '../lib/ui/format';

export interface TrustTimelineProps {
  points: GuardrailBucketOut[];
  bucket: 'hour' | 'day';
  /** Fired when a bar (or its column's hit target) is activated — narrows
   * the activity feed below to that bucket's window. */
  onSelectBucket?: (point: GuardrailBucketOut) => void;
}

const W = 700;
const H = 220;
const PAD_L = 34;
const PAD_R = 8;
const PAD_T = 24;
const PAD_B = 26;
const INNER_W = W - PAD_L - PAD_R;
const INNER_H = H - PAD_T - PAD_B;

/** Smallest 1/2/5 × 10ⁿ step such that `2 × step` covers `rawMax`, so
 * the three ticks `[0, step, 2·step]` are always strictly increasing —
 * including at `rawMax = 0` (the flat-zero window still gets a real scale,
 * not a degenerate one). */
export function niceStep(rawMax: number): number {
  const min = Math.max(rawMax, 1);
  const magnitude = 10 ** Math.floor(Math.log10(min));
  for (const mult of [1, 2, 5, 10]) {
    const step = mult * magnitude;
    if (step * 2 >= min) return step;
  }
  /* istanbul ignore next -- mult=10 always satisfies the loop above */
  return magnitude * 10;
}

/**
 * `redacted`/`blocked`/`to_human` partition `stepped_in` exactly — each
 * non-allow action lands in exactly one of them, so stacking them is a real
 * total. `errored` is `detector_error`, an orthogonal flag: a fail-closed
 * error can carry `action: "block"` while also being `detector_error:
 * true`, so it can already be counted once in `blocked`. Stacking it on top
 * too would double-count that event's volume — it's drawn as a separate
 * translucent bar rising from the same baseline instead, never added to the
 * outcome stack's height.
 */
const OUTCOME_SEGMENTS: { key: 'redacted' | 'blocked' | 'to_human'; label: string; color: string }[] = [
  { key: 'redacted', label: 'redacted', color: 'var(--running)' },
  { key: 'blocked', label: 'blocked or pulled back', color: 'var(--danger)' },
  { key: 'to_human', label: 'sent to a human', color: 'var(--warn)' },
];

function bucketLabel(iso: string, bucket: 'hour' | 'day'): string {
  return bucket === 'hour'
    ? formatWith(iso, { hour: 'numeric' }, { locale: 'en-US' })
    : formatWith(iso, { weekday: 'short' }, { locale: 'en-US' });
}

function bucketFullLabel(iso: string, bucket: 'hour' | 'day'): string {
  return bucket === 'hour'
    ? formatWith(iso, { weekday: 'short', hour: 'numeric' }, { locale: 'en-US' })
    : formatWith(iso, { weekday: 'short', month: 'short', day: 'numeric' }, { locale: 'en-US' });
}

function outcomeBreakdown(point: GuardrailBucketOut): string {
  const parts: string[] = [];
  if (point.redacted > 0) parts.push(`${point.redacted} redacted`);
  if (point.blocked > 0) parts.push(`${point.blocked} blocked or pulled back`);
  if (point.to_human > 0) parts.push(`${point.to_human} sent to a human`);
  if (point.errored > 0) parts.push(`${point.errored} couldn’t run`);
  return parts.length > 0 ? parts.join(' · ') : 'nothing stepped in';
}

export function TrustTimeline({ points, bucket, onSelectBucket }: TrustTimelineProps) {
  const [hover, setHover] = useState<number | null>(null);

  const count = Math.max(points.length, 1);
  // `errored` floats separately from the outcome stack (see OUTCOME_SEGMENTS'
  // doc comment) but still needs to fit the same vertical scale.
  const rawMax = Math.max(0, ...points.map((p) => Math.max(p.stepped_in, p.errored)));
  const step = niceStep(rawMax);
  const top = step * 2;
  const slot = INNER_W / count;
  const barWidth = Math.min(slot * 0.62, 48);
  const labelEvery = Math.max(1, Math.ceil(count / 8));
  const allZero = points.every((p) => p.stepped_in === 0);

  const cx = (i: number) => PAD_L + slot * i + slot / 2;
  const barHeight = (value: number) => (value / top) * INNER_H;

  const ariaLabel = allZero
    ? 'Messages a check stepped in, per period: no checks stepped in during this window'
    : `Messages a check stepped in, per period: ${points
        .map((p) => `${bucketFullLabel(p.start, bucket)}, ${outcomeBreakdown(p)}`)
        .join('; ')}`;

  return (
    <div className="max-w-[700px]">
      <div className="relative">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={ariaLabel}>
          <g fontSize={11} fill="var(--ink-3)">
            {[0, step, top].map((value, i) => {
              const gy = PAD_T + INNER_H - (value / top) * INNER_H;
              return (
                <g key={value}>
                  <line
                    x1={PAD_L}
                    x2={W - PAD_R}
                    y1={gy}
                    y2={gy}
                    stroke={i === 0 ? 'var(--line-2)' : 'var(--grid)'}
                  />
                  <text x={PAD_L - 8} y={gy + 3.5} textAnchor="end">
                    {value}
                  </text>
                </g>
              );
            })}
          </g>

          {points.map((point, i) => {
            const isHover = hover === i;
            const x0 = cx(i) - barWidth / 2;
            const baseline = PAD_T + INNER_H;
            const label = `${bucketFullLabel(point.start, bucket)}, ${outcomeBreakdown(point)}`;
            const outcomeHeight = barHeight(point.stepped_in);
            let cursor = baseline;
            const outcomeRects = OUTCOME_SEGMENTS.map(({ key, color }) => {
              const value = point[key];
              if (value <= 0) return null;
              const h = barHeight(value);
              const y = cursor - h;
              cursor = y;
              return <rect key={key} x={x0} y={y} width={barWidth} height={h} fill={color} />;
            });
            const erroredHeight = barHeight(point.errored);
            const totalLabel = point.errored > 0 ? `${point.stepped_in} + ${point.errored}` : `${point.stepped_in}`;
            const shared = {
              role: 'button' as const,
              tabIndex: 0,
              'aria-label': label,
              className: 'cursor-pointer focus-visible:outline-2 focus-visible:outline-brand',
              onMouseEnter: () => setHover(i),
              onMouseLeave: () => setHover(null),
              onFocus: () => setHover(i),
              onBlur: () => setHover(null),
              onClick: () => onSelectBucket?.(point),
              onKeyDown: (event: KeyboardEvent) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault();
                  onSelectBucket?.(point);
                }
              },
            };
            // The errored overlay rises from the same baseline as every
            // other bar; the label sits above whichever of the two reaches
            // higher.
            const topY = baseline - Math.max(outcomeHeight, erroredHeight);
            return (
              <g key={point.start} {...shared}>
                <title>{label}</title>
                <rect
                  x={PAD_L + slot * i}
                  y={PAD_T}
                  width={slot}
                  height={INNER_H}
                  fill={isHover ? 'var(--brand-soft)' : 'transparent'}
                />
                {point.stepped_in > 0 ? (
                  outcomeRects
                ) : (
                  <rect x={x0} y={baseline - 3} width={barWidth} height={3} rx={1.5} fill="var(--line-2)" />
                )}
                {point.errored > 0 && (
                  <rect
                    x={x0}
                    y={baseline - erroredHeight}
                    width={barWidth}
                    height={erroredHeight}
                    fill="var(--danger)"
                    opacity={0.55}
                  />
                )}
                <text
                  x={cx(i)}
                  y={topY - 8}
                  textAnchor="middle"
                  fontSize={11.5}
                  fontWeight={600}
                  fill="var(--ink-2)"
                >
                  {totalLabel}
                </text>
              </g>
            );
          })}

          {points.map(
            (point, i) =>
              i % labelEvery === 0 && (
                <text
                  key={`label-${point.start}`}
                  x={cx(i)}
                  y={H - 8}
                  textAnchor="middle"
                  style={{ font: '10.5px var(--font-sans)', fill: 'var(--ink-3)' }}
                >
                  {bucketLabel(point.start, bucket)}
                </text>
              ),
          )}
        </svg>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-3">
        {OUTCOME_SEGMENTS.map(({ key, label, color }) => (
          <span key={key} className="flex items-center gap-1.5">
            <span aria-hidden className="inline-block size-2 rounded-sm" style={{ background: color }} />
            {label}
          </span>
        ))}
        <span className="flex items-center gap-1.5">
          <span
            aria-hidden
            className="inline-block size-2 rounded-sm"
            style={{ background: 'var(--danger)', opacity: 0.55 }}
          />
          couldn’t run
        </span>
      </div>

      {allZero && (
        <p className="mt-2 text-sm text-ink-3">No checks stepped in during this window.</p>
      )}

      <table className="sr-only">
        <caption>Messages a check stepped in, per period</caption>
        <thead>
          <tr>
            <th>Period</th>
            <th>Stepped in</th>
            <th>Redacted</th>
            <th>Blocked or pulled back</th>
            <th>Sent to a human</th>
            <th>Couldn’t run</th>
          </tr>
        </thead>
        <tbody>
          {points.map((point) => (
            <tr key={point.start}>
              <td>{bucketFullLabel(point.start, bucket)}</td>
              <td>{point.stepped_in}</td>
              <td>{point.redacted}</td>
              <td>{point.blocked}</td>
              <td>{point.to_human}</td>
              <td>{point.errored}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
