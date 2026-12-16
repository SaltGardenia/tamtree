/**
 * The icon registry: one `lucide-react` icon per glyph site that
 * `/trust` and its add-rule wizard rendered as a literal emoji. Mirrors
 * `detectorCopy` (`lib/api/guardrails.ts`) in shape: a lookup with an honest
 * fallback for anything this build doesn't recognize.
 *
 * Detector icons match the approved mockup's `#ic-*` defs 1:1
 * — this is the agreed design, not a fresh pick. The wizard's own pickers
 * (kind, enforcement) aren't in that static mockup, so their icons are
 * chosen to match the emoji they replace, not ported from a reference.
 */

import {
  BookOpen,
  Braces,
  CircleCheck,
  EyeOff,
  FileText,
  Globe,
  Lightbulb,
  Lock,
  OctagonAlert,
  Ruler,
  ScanEye,
  Scale,
  Shield,
  ShieldAlert,
  type LucideIcon,
} from 'lucide-react';

export const DETECTOR_ICONS: Record<string, LucideIcon> = {
  pii: EyeOff,
  injection: ShieldAlert,
  schema: Braces,
  size_format: Ruler,
  injection_llm: ScanEye,
  moderation: OctagonAlert,
  groundedness: BookOpen,
  policy_compliance: Scale,
};

/** Any detector this build doesn't recognize (an installed plugin) — mirrors
 * `detectorCopy`'s own unknown-detector fallback (`guardrails.ts:214-223`). */
export const UNKNOWN_DETECTOR_ICON: LucideIcon = Shield;

export function detectorIcon(detector: string): LucideIcon {
  return DETECTOR_ICONS[detector] ?? UNKNOWN_DETECTOR_ICON;
}

/** Voice & brand policy rows (`RuleGroups.tsx`'s `PolicyRow`) — the mockup
 * uses the same scale glyph as `policy_compliance` for every written rule. */
export const POLICY_ICON: LucideIcon = Scale;

// -- Wider protections (`WiderProtections.tsx`) ------------------------------

export const QUALITY_GATES_ICON: LucideIcon = CircleCheck;
export const CODE_EGRESS_ICON: LucideIcon = Globe;

// -- Enforcement picker (`EnforcementPicker.tsx`, the wizard's Write step) --

export const ADVISORY_ICON: LucideIcon = Lightbulb;
export const MANDATORY_ICON: LucideIcon = Lock;

// -- Add-rule wizard kind step (`wizard/KindStep.tsx`) -----------------------

export const WRITE_RULE_ICON: LucideIcon = FileText;
export const TURN_ON_CHECK_ICON: LucideIcon = Shield;
