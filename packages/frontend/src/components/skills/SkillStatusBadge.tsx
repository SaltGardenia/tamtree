/**
 * The status marks a skill wears everywhere it appears — the listing cards,
 * the listing table and the detail hero — so one skill reads the same on all
 * three (the `RunStatusBadge` precedent, over the shared `Badge` primitive).
 *
 * Tone never travels alone: the word inside the badge is the
 * load-bearing signal and the colour only reinforces it. The glyphs are
 * `aria-hidden` decoration on top of that, never the label.
 */

import { CircleAlert, CircleCheck, Loader, RefreshCw } from 'lucide-react';

import { skillStatus } from '../../lib/skills/skill-card';
import type { ScanStatus } from '../../lib/api/skills';
import { Badge } from '../ui';

const STATUS_ICON = {
  clean: CircleCheck,
  pending: Loader,
  quarantined: CircleAlert,
} as const;

export function SkillStatusBadge({ status }: { status: ScanStatus }) {
  const spec = skillStatus(status);
  const Icon = STATUS_ICON[status] ?? Loader;
  return (
    <Badge tone={spec.tone} className="inline-flex items-center gap-1">
      <Icon size={12} strokeWidth={2.5} aria-hidden className="shrink-0" />
      {spec.label}
    </Badge>
  );
}

/** Sits beside the status badge on a git-imported skill whose upstream has
 *  moved. Neutral on purpose — a newer version upstream is news, not a
 *  problem, and the skill in hand keeps working either way. */
export function UpdateAvailableChip() {
  return (
    <Badge tone="neutral" className="inline-flex items-center gap-1">
      <RefreshCw size={12} strokeWidth={2.5} aria-hidden className="shrink-0" />
      Update available
    </Badge>
  );
}
