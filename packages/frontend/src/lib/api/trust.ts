/**
 * Trust Centre shared layer. Detector plain-language stays owned by
 * `lib/api/guardrails.ts`; this file only adds what's specific to hosting
 * policies and guardrails on one page: which "your rules" group a detector's
 * row sorts into, the enforcement copy, and the dry-run preview
 * client (the `POST /api/policies/preview`, wired up in the wizard's
 * "test it" step).
 */

import { api } from './api';
import type { PolicyEnforcement } from './policies';

export type TrustGroupKey = 'voice_and_brand' | 'safety_and_privacy' | 'quality_and_accuracy';

export interface TrustGroup {
  key: TrustGroupKey;
  label: string;
}

/**
 * The one time window `/trust` reads from: `RecentActivity`'s range
 * switch, `RuleGroups`'s "stepped in" counts, and `ActivityFeed`'s default
 * window all derive from the same `RangeKey`, so the numbers on screen can
 * never quietly disagree about what period they describe.
 */
export type RangeKey = '24h' | '7d' | '30d';

export const RANGES: { key: RangeKey; label: string; days: number; bucket: 'hour' | 'day' }[] = [
  { key: '24h', label: '24 hours', days: 1, bucket: 'hour' },
  // 7 days is the default: on a quiet workspace a 24-hour view is usually a
  // flat zero line, which is the wrong first impression of a working product.
  { key: '7d', label: '7 days', days: 7, bucket: 'day' },
  { key: '30d', label: '30 days', days: 30, bucket: 'day' },
];

/** Display order for the three "your rules" group cards. */
export const TRUST_GROUPS: TrustGroup[] = [
  { key: 'voice_and_brand', label: 'Voice & brand' },
  { key: 'safety_and_privacy', label: 'Safety & privacy' },
  { key: 'quality_and_accuracy', label: 'Quality & accuracy' },
];

/** Instant, always-on detectors — the "Safety & privacy" group. */
const SAFETY_DETECTORS = new Set(['pii', 'injection', 'schema', 'size_format']);

/** Judge-reviewed detectors that only run after the reply — "Quality & accuracy". */
const QUALITY_DETECTORS = new Set([
  'injection_llm',
  'moderation',
  'groundedness',
  'policy_compliance',
]);

/**
 * Which group a `GuardrailRule` row sorts into. Policies (the ⚖ rows under
 * "Voice & brand") aren't detectors and don't go through this — they group by
 * being policies at all.
 */
export function groupForDetector(detector: string): TrustGroupKey {
  if (QUALITY_DETECTORS.has(detector)) return 'quality_and_accuracy';
  if (SAFETY_DETECTORS.has(detector)) return 'safety_and_privacy';
  return 'safety_and_privacy';
}

// -- enforcement copy ------------------------------------------------

/**
 * "Always enforced" / "Guidance" — the only two words the copy rules allow on the
 * Trust page for enforcement. The wire vocabulary (`advisory`/`mandatory`)
 * is unchanged; this is copy only.
 */
export function enforcementLabel(enforcement: PolicyEnforcement): string {
  return enforcement === 'mandatory' ? 'Always enforced' : 'Guidance';
}

// -- Policy preview client (POST /api/policies/preview) -----------------

export interface PolicyPreviewIn {
  name: string;
  content_md: string;
  enforcement: PolicyEnforcement;
  sample_reply: string;
}

export interface PolicyPreviewOut {
  violated: boolean;
  action: string;
  reason: string | null;
  confidence: number;
}

/** Dry-runs the real `policy_compliance` detector against a pasted reply.
 * Records no `guardrail_event` — this is a preview, never a
 * decision. 409s as `judge_not_configured` when no judge profile resolves. */
export const previewPolicy = (body: PolicyPreviewIn) =>
  api<PolicyPreviewOut>('/api/policies/preview', { method: 'POST', body });
