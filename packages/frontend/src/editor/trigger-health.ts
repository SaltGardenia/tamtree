/**
 * trigger-health — presentation logic for a trigger's health.
 *
 * Pure: `TriggerHealth` (server shape) in, tone + plain-language copy out. Kept
 * out of the components so the wording rules — which are the whole point of the
 * feature — are testable without a canvas.
 *
 * The copy follows the house rule: a non-technical author reads "Waiting for
 * you", never `awaiting_human`. So `skipped` becomes "Skipped — your workspace
 * is at its run limit or over budget", not the status word itself.
 */

import type { TriggerHealth } from '../lib/api/flows';

/** Status colors are reserved for state (design system): good / warning /
 *  critical, plus a neutral for "nothing has happened yet". */
export type HealthTone = 'idle' | 'good' | 'warn' | 'danger';

export interface HealthBadge {
  tone: HealthTone;
  /** Short label for the panel; the dot itself is unlabelled. */
  label: string;
  /** Full tooltip: what happened, when, and the error if there was one. */
  tooltip: string;
}

const TONES: Record<string, HealthTone> = {
  ok: 'good',
  skipped: 'warn',
  filtered: 'warn',
  refused: 'warn',
  error: 'danger',
};

const LABELS: Record<string, string> = {
  ok: 'Working',
  skipped: 'Skipped',
  filtered: 'Filtered out',
  refused: 'Not run',
  error: 'Not working',
};

const EXPLANATIONS: Record<string, string> = {
  ok: 'The last check worked.',
  skipped:
    'The last one was skipped — your workspace was at its run limit or over its budget.',
  filtered: 'The last one arrived but nothing matched your filter, so no run started.',
  // A crew flow can't run from a trigger (crews run through conversations); the
  // server refuses the fire rather than starting a pipeline run it can't shape.
  refused: 'The last one did not run — this flow is an AI crew, which runs through conversations.',
  error: 'The last one failed.',
};

/** "just now" / "3 minutes ago" / "2 days ago" — coarse on purpose: the exact
 *  timestamp is in the tooltip's own title attribute, not the summary. */
export function relativeTime(iso: string, now: Date = new Date()): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return 'at an unknown time';
  const seconds = Math.round((now.getTime() - then) / 1000);
  if (seconds < 0) return 'in the future';
  if (seconds < 45) return 'just now';
  const units: Array<[number, string]> = [
    [60, 'minute'],
    [60, 'hour'],
    [24, 'day'],
  ];
  let value = seconds / 60;
  let unit = 'minute';
  for (const [size, name] of units.slice(1)) {
    if (value < size) break;
    value /= size;
    unit = name;
  }
  const rounded = Math.round(value);
  return `${rounded} ${unit}${rounded === 1 ? '' : 's'} ago`;
}

/**
 * The dot + tooltip for one trigger's health.
 *
 * A disabled trigger reads as idle rather than as its last status: whatever
 * happened before, the honest answer now is "this is off".
 */
export function healthBadge(health: TriggerHealth, now: Date = new Date()): HealthBadge {
  if (!health.enabled) {
    return { tone: 'idle', label: 'Turned off', tooltip: 'This trigger is turned off.' };
  }
  if (!health.last_status || !health.last_fire_at) {
    return {
      tone: 'idle',
      label: 'Never fired',
      tooltip: 'This trigger is on but has not fired yet.',
    };
  }
  const tone = TONES[health.last_status] ?? 'idle';
  const label = LABELS[health.last_status] ?? health.last_status;
  const parts = [
    EXPLANATIONS[health.last_status] ?? `Last status: ${health.last_status}.`,
    `Last checked ${relativeTime(health.last_fire_at, now)}.`,
  ];
  // The server sanitizes `last_error` (no URLs, no secrets); it is shown
  // verbatim because it is written for the author to read.
  if (health.last_error) parts.push(health.last_error);
  return { tone, label, tooltip: parts.join(' ') };
}

/** Tailwind background for the canvas dot, from the reserved status colors
 *  (`idle` takes the muted ink — no state to report is not a state). */
export const TONE_DOT: Record<HealthTone, string> = {
  idle: 'bg-ink-3',
  good: 'bg-good',
  warn: 'bg-warn',
  danger: 'bg-danger',
};
