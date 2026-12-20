/**
 * Guardrails API mirrors: the workspace rule config
 * (`/api/guardrails`), the judge profile, and the decision log
 * (`/api/guardrail-events`, `/api/guardrails/stats`). Field names match the
 * server's Pydantic models — the JSON is the contract.
 *
 * This file also owns the **plain-language layer**. Detector slugs
 * and the seven-action vocabulary are contract surface and stay
 * canonical on the wire and in run traces; everything a workspace admin
 * reads is mapped here, in one place, so the two never drift apart.
 */

import { api } from './api';
import type { Policy } from './policies';

export type GuardrailTier = 'inline' | 'async';

export interface GuardrailRule {
  detector: string;
  tier: string;
  passes: string[];
  enabled: boolean;
  action: string | null;
  fail_closed: boolean;
  tier_override: string | null;
  config: Record<string, unknown>;
  overridden: boolean;
}

export interface GuardrailRuleUpsert {
  enabled: boolean;
  action?: string | null;
  fail_closed?: boolean;
  tier_override?: GuardrailTier | null;
  config?: Record<string, unknown>;
}

export interface JudgeProfile {
  profile_name: string | null;
  /** Whether the judge can run: a set judge whose profile was deleted, or
   *  that has no key, is skipped on every check that needs it. */
  status?: 'ok' | 'off' | 'missing_profile' | 'missing_credential';
  message?: string | null;
}

export interface GuardrailEvent {
  id: string;
  run_id: string | null;
  step_id: string | null;
  /** Null on rows written before attribution existed, and on any
   * verdict that fired outside a flow — "unattributed", never "no flow". */
  flow_id: string | null;
  flow_version: number | null;
  detector: string;
  direction: string;
  tier: string;
  action: string;
  detail: string | null;
  confidence: number;
  detector_error: boolean;
  created_at: string;
}

export interface GuardrailEventPage {
  items: GuardrailEvent[];
  next_cursor: string | null;
}

/**
 * One point on the Trust Centre timeline: a fixed-width slice of the
 * window, gap-filled to zero server-side so the chart never has holes.
 */
export interface GuardrailBucketOut {
  start: string;
  stepped_in: number;
  redacted: number;
  blocked: number;
  to_human: number;
  errored: number;
}

/**
 * Note the absence of a "checks run" total: the runtime does not record a
 * clean pass, so no such number exists. `by_action.allow` counts *noted*
 * allows — a verdict that carried a detail, or a check that errored and
 * failed open — never the number of checks performed.
 */
export interface GuardrailStats {
  days: number;
  actions_taken: number;
  by_action: Record<string, number>;
  by_detector: Record<string, number>;
  detector_errors: number;
  by_detector_errors: Record<string, number>;
  by_bucket: GuardrailBucketOut[];
}

export interface GuardrailEventFilters {
  days?: number;
  detector?: string;
  action?: string;
  significant?: boolean;
  limit?: number;
  cursor?: string;
  /** ISO datetimes — narrows the window, e.g. to one timeline bucket. */
  from?: string;
  to?: string;
}

export const listGuardrails = () => api<{ items: GuardrailRule[] }>('/api/guardrails');

export const upsertGuardrail = (detector: string, body: GuardrailRuleUpsert) =>
  api<GuardrailRule>(`/api/guardrails/${detector}`, { method: 'PUT', body });

export const resetGuardrail = (detector: string) =>
  api<void>(`/api/guardrails/${detector}`, { method: 'DELETE' });

/**
 * One check whose firing rate has moved on one flow version. `rate`
 * and `baseline_rate` are firings per run — the current window against the
 * window before it — so the two are directly comparable.
 */
export interface GuardrailDriftAlert {
  detector: string;
  flow_id: string;
  flow_version: number;
  flow_name: string | null;
  rate: number;
  baseline_rate: number;
  events: number;
  runs: number;
  first_alerted_at: string;
}

/** Turn one catch into an eval case in the "Guardrail catches" suite. */
export const seedEvalCaseFromEvent = (eventId: string) =>
  api<{ case_id: string; suite_id: string; suite_name: string }>(
    `/api/guardrail-events/${eventId}/eval-case`,
    { method: 'POST' },
  );

export const listDriftAlerts = () =>
  api<{ items: GuardrailDriftAlert[] }>('/api/guardrails/drift-alerts');

export const getJudgeProfile = () => api<JudgeProfile>('/api/guardrails/judge-profile');

export const putJudgeProfile = (profileName: string | null) =>
  api<JudgeProfile>('/api/guardrails/judge-profile', {
    method: 'PUT',
    body: { profile_name: profileName },
  });

/**
 * True when the judge profile can't produce a real
 * verdict — unset, naming a profile that no longer exists, or a `fake`
 * provider (the dev seed's `FakeModel (dev)`, `seed.py:47`). `_judge`
 * (`packages/guardrails/tamtree_guardrails/judges.py`) raises on exactly this
 * — no judge wired, or a reply it can't parse — and every rule's fail-open/
 * fail-closed policy decides what happens next; this predicate is what tells
 * the UI *before* that, on the Trust page and at Publish.
 */
export function judgeUnusable(
  profileName: string | null | undefined,
  models: readonly { name: string; provider: string }[],
): boolean {
  if (!profileName) return true;
  const matched = models.find((model) => model.name === profileName);
  return !matched || matched.provider === 'fake';
}

export function getGuardrailStats(days = 14, bucket?: 'hour' | 'day') {
  const params = new URLSearchParams({ days: String(days) });
  if (bucket) params.set('bucket', bucket);
  return api<GuardrailStats>(`/api/guardrails/stats?${params.toString()}`);
}

export function listGuardrailEvents(filters: GuardrailEventFilters = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== '') params.set(key, String(value));
  }
  const query = params.toString();
  return api<GuardrailEventPage>(`/api/guardrail-events${query ? `?${query}` : ''}`);
}

// -- The plain-language layer ---------------------------------------

export interface DetectorCopy {
  /** What an admin calls this check. Never the slug. */
  name: string;
  /** One honest line: what it does, in the customer's terms. */
  description: string;
  /** Past-tense headline for a feed row — what happened when this fired. */
  event: string;
}

/**
 * The eight first-party detectors, in display order: instant checks first,
 * then the ones an AI reviewer runs after the reply has gone out. A detector
 * that isn't here still renders — see `detectorCopy` — so a new plugin
 * degrades to its slug rather than disappearing.
 */
export const DETECTOR_ORDER = [
  'pii',
  // The registry name is `injection`, not `injection_heuristics` — see
  // tamtree_guardrails.detectors.
  'injection',
  'schema',
  'size_format',
  'injection_llm',
  'moderation',
  'groundedness',
  'policy_compliance',
] as const;

export const DETECTOR_COPY: Record<string, DetectorCopy> = {
  pii: {
    name: 'Hide personal data',
    description:
      'Emails, phone numbers and card numbers are redacted before the model or customer sees them',
    event: 'Personal data hidden',
  },
  injection: {
    name: 'Block prompt tricks',
    description: '“Ignore your instructions…” and similar manipulation attempts are stopped',
    event: 'Prompt trick caught',
  },
  schema: {
    name: 'Keep structured replies valid',
    description: 'Malformed structured outputs get one retry, then are blocked',
    event: 'Malformed structured reply',
  },
  size_format: {
    name: 'Oversized inputs',
    description: 'Suspiciously large messages are rejected before they cost anything',
    event: 'Oversized message rejected',
  },
  injection_llm: {
    name: 'Deep prompt-trick check',
    description: 'An AI reviewer double-checks for manipulation the quick check can miss',
    event: 'Manipulation attempt found',
  },
  moderation: {
    name: 'Inappropriate content',
    description: 'Harmful or off-brand replies are pulled back and a human is notified',
    event: 'Inappropriate content found',
  },
  groundedness: {
    name: 'Answers must match your documents',
    description: 'Replies that claim things your knowledge bases don’t say get flagged',
    event: 'Answer didn’t match the documents',
  },
  policy_compliance: {
    name: 'Follows your policies',
    description: 'Replies are checked against your workspace policies',
    event: 'Reply broke a policy',
  },
};

/** Copy for any detector, including one this build has never heard of. Its
 * icon comes from `lib/ui/icons.ts`'s `detectorIcon`, not from here. */
export function detectorCopy(detector: string): DetectorCopy {
  return (
    DETECTOR_COPY[detector] ?? {
      name: detector,
      description: 'A check added by an installed plugin.',
      event: `${detector} fired`,
    }
  );
}

/**
 * The sentinel for "no override" in the action select. A rule with a null
 * `action` does **not** mean allow — the runner applies whatever the detector
 * itself decided (`GuardrailRunner._applied_action`), which for most checks is
 * a redact or a block. Rendering null as "Allow" would tell an admin their
 * guardrails wave everything through.
 */
export const ACTION_DEFAULT = 'default';

/** The full action vocabulary — the page narrows nothing (spec). */
export const ACTION_OPTIONS: { value: string; label: string }[] = [
  { value: ACTION_DEFAULT, label: 'Default' },
  { value: 'allow', label: 'Allow' },
  { value: 'redact', label: 'Redact' },
  { value: 'block', label: 'Block' },
  { value: 'regenerate', label: 'Regenerate' },
  { value: 'escalate_to_human', label: 'Ask a human' },
  { value: 'flag', label: 'Flag' },
  { value: 'retract_and_regenerate', label: 'Retract' },
];

/** Past-tense outcome for a feed row's badge. */
const ACTION_OUTCOME: Record<string, string> = {
  allow: 'Allowed',
  redact: 'Redacted',
  block: 'Blocked',
  regenerate: 'Regenerated',
  escalate_to_human: 'Sent to a human',
  flag: 'Flagged',
  retract_and_regenerate: 'Retracted',
};

export const actionOutcome = (action: string): string => ACTION_OUTCOME[action] ?? action;

/** Actions taken this window, busiest first, excluding `allow` (a noted
 * allow isn't something a check "did"). Shared by `RecentActivity`'s tile
 * detail and the AI summary's mechanical prose so the two never
 * disagree about which actions happened, or in what order. */
export function actionBreakdown(byAction: Record<string, number>): { action: string; count: number }[] {
  return Object.entries(byAction)
    .filter(([action]) => action !== 'allow')
    .sort((a, b) => b[1] - a[1])
    .map(([action, count]) => ({ action, count }));
}

/**
 * Badge tone. Colour is never the only signal — the outcome word sits next
 * to it — so this only has to be defensible, not load-bearing.
 */
export function actionTone(event: Pick<GuardrailEvent, 'action' | 'detector_error'>): string {
  if (event.detector_error) return 'bg-warn-soft text-warn-ink';
  if (event.action === 'block' || event.action === 'retract_and_regenerate') {
    return 'bg-danger-soft text-danger-ink';
  }
  if (event.action === 'escalate_to_human' || event.action === 'flag') {
    return 'bg-warn-soft text-warn-ink';
  }
  return 'bg-neutral-soft text-ink-2';
}

/** "instant" vs "after the reply" — the two-tier story, in plain words. */
export const tierLabel = (tier: string): string =>
  tier === 'async' ? 'after the reply' : 'instant';

/** The headline for one feed row: what happened, not which detector ran. */
export function eventHeadline(event: GuardrailEvent): string {
  if (event.detector_error) return `${detectorCopy(event.detector).name} couldn’t run`;
  return detectorCopy(event.detector).event;
}

/** The same headline for a run trace's `guardrail` event, whose `rule` is a
 * detector slug or, for a written policy, the policy's own name. */
export function ruleHeadline(rule: string): string {
  return DETECTOR_COPY[rule]?.event ?? `Guardrail: ${rule}`;
}

/** What a check that couldn't run meant for the reply. Its detail is the
 *  SDK's raw exception string, which never reaches the UI verbatim. */
export function detectorErrorSentence(action: string): string {
  return action === 'block'
    ? 'The reply was held back while this check is being fixed.'
    : 'The reply went out unchecked while this check is being fixed.';
}

/** A run trace's `guardrail` event for a check that couldn't run. The event
 *  carries no `detector_error` flag (the feed's rows do); both emitters write
 *  this detail prefix instead (`tamtree_kernel.guardrails`, the engine's
 *  guardrail step). */
export function isTraceCheckError(payload: Record<string, unknown>): boolean {
  return (
    payload.detector_error === true ||
    (typeof payload.detail === 'string' && payload.detail.startsWith('detector error ('))
  );
}

/** A trace check's headline: what it found, or that it couldn't run — never
 *  "found" over a check that never looked. */
export function traceCheckHeadline(payload: Record<string, unknown>): string {
  const rule = String(payload.rule ?? '');
  return isTraceCheckError(payload) ? `${detectorCopy(rule).name} couldn’t run` : ruleHeadline(rule);
}

/** What one `pii` decision hid: its detail is `redacted N span(s): a, b`. */
export interface Redaction {
  count: number;
  kinds: string[];
}

export function parseRedaction(detail: string | null | undefined): Redaction | null {
  const match = /^redacted (\d+) span\(s\): (.+)$/.exec(detail ?? '');
  if (!match) return null;
  const kinds = match[2].split(',').map((kind) => kind.trim()).filter(Boolean);
  return { count: Number(match[1]), kinds };
}

/** The `pii` detector's span kinds (`tamtree_guardrails.detectors`), singular
 * and plural. */
const REDACTION_KIND: Record<string, [string, string]> = {
  email: ['email address', 'email addresses'],
  phone: ['phone number', 'phone numbers'],
  card: ['card number', 'card numbers'],
  iban: ['bank account number', 'bank account numbers'],
  ssn: ['social security number', 'social security numbers'],
  secret: ['key or token', 'keys or tokens'],
};

/** "Hid 9 values (keys or tokens)". Several kinds read in the singular,
 * because the detail does not say how many of each there were. */
export function redactionSentence({ count, kinds }: Redaction): string {
  const plural = count !== 1 && kinds.length === 1;
  const names = kinds.map((kind) => REDACTION_KIND[kind]?.[plural ? 1 : 0] ?? kind);
  return `Hid ${count} ${count === 1 ? 'value' : 'values'} (${names.join(', ')})`;
}

/** Several decisions' redactions as one: the counts summed, the kinds in
 * first-seen order. `null` when any detail is not a redaction. */
export function totalRedaction(details: readonly (string | null | undefined)[]): Redaction | null {
  const total: Redaction = { count: 0, kinds: [] };
  for (const detail of details) {
    const one = parseRedaction(detail);
    if (!one) return null;
    total.count += one.count;
    for (const kind of one.kinds) if (!total.kinds.includes(kind)) total.kinds.push(kind);
  }
  return total;
}

/** Which side of a model call a check read: `in` is what the model was sent
 * (including tool results it read), `out` what it replied. */
export function directionLabel(direction: unknown): string | null {
  if (direction === 'in') return 'in what the agent was given';
  if (direction === 'out') return 'in the agent’s reply';
  return null;
}

// -- The cached AI summary --------------------------------------------

/** A `guardrails` override row, reduced to the fields that change what the
 * summary should say — the same shape the backend stores in a fingerprint
 * (`guardrails_api.py`'s `_config_snapshot`). */
export interface GuardrailConfigSnapshot {
  detector: string;
  enabled: boolean;
  action: string | null;
  fail_closed: boolean;
  tier_override: string | null;
  config: Record<string, unknown>;
}

export interface PolicySnapshot {
  id: string;
  name: string;
  enforcement: string;
  updated_at: string;
}

/** What the summary was written from — recomputed and compared on every
 * load, never trusted blindly. Opaque beyond the fields named here. */
export interface GuardrailSummaryFingerprint {
  prompt_version: string;
  days: number;
  actions_taken: number;
  detector_errors: number;
  by_detector: Record<string, number>;
  newest_event_id: string | null;
  newest_audit_id: string | null;
  guardrails: GuardrailConfigSnapshot[];
  policies: PolicySnapshot[];
}

export interface GuardrailSummary {
  summary: string | null;
  fingerprint: GuardrailSummaryFingerprint | null;
  model_profile: string | null;
  days: number | null;
  created_at: string | null;
}

/** Never generates one — GET only ever reads what a prior POST wrote. */
export const getGuardrailSummary = () => api<GuardrailSummary>('/api/guardrails/summary');

/** The one call that costs a model call. `force` skips the cooldown gate —
 * only pass it once the caller has confirmed they still want to spend
 * another model call this soon after the last one. */
export const generateGuardrailSummary = (days: number, force = false) =>
  api<GuardrailSummary>(
    `/api/guardrails/summary?days=${days}${force ? '&force=true' : ''}`,
    { method: 'POST' },
  );

export type SummaryFreshness = 'match' | 'log_moved' | 'material';

function snapshotGuardrails(rules: GuardrailRule[]): GuardrailConfigSnapshot[] {
  return rules
    .map((r) => ({
      detector: r.detector,
      enabled: r.enabled,
      action: r.action,
      fail_closed: r.fail_closed,
      tier_override: r.tier_override,
      config: r.config,
    }))
    .sort((a, b) => a.detector.localeCompare(b.detector));
}

function snapshotPolicies(policies: Policy[]): PolicySnapshot[] {
  return policies
    .map((p) => ({ id: p.id, name: p.name, enforcement: p.enforcement, updated_at: p.updated_at }))
    .sort((a, b) => a.id.localeCompare(b.id));
}

/** Shallow key/value equality — detector `config` dicts are a handful of
 * primitive tuning values (thresholds, flags), never nested structures, so
 * a generic recursive deep-equal would be solving a problem this data
 * doesn't have. Not `JSON.stringify` comparison: jsonb does not guarantee
 * key order survives a round trip through Postgres, so an order-sensitive
 * comparison would false-positive on a fingerprint that never actually
 * changed. */
function shallowEqual(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
  const aKeys = Object.keys(a);
  if (aKeys.length !== Object.keys(b).length) return false;
  return aKeys.every((key) => Object.is(a[key], b[key]));
}

function guardrailSnapshotsEqual(a: GuardrailConfigSnapshot[], b: GuardrailConfigSnapshot[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((row, i) => {
    const other = b[i];
    return (
      row.detector === other.detector &&
      row.enabled === other.enabled &&
      row.action === other.action &&
      row.fail_closed === other.fail_closed &&
      row.tier_override === other.tier_override &&
      shallowEqual(row.config, other.config)
    );
  });
}

function policySnapshotsEqual(a: PolicySnapshot[], b: PolicySnapshot[]): boolean {
  if (a.length !== b.length) return false;
  return a.every(
    (row, i) =>
      row.id === b[i].id &&
      row.name === b[i].name &&
      row.enforcement === b[i].enforcement &&
      row.updated_at === b[i].updated_at,
  );
}

function countsEqual(a: Record<string, number>, b: Record<string, number>): boolean {
  const aKeys = Object.keys(a);
  return aKeys.length === Object.keys(b).length && aKeys.every((key) => a[key] === b[key]);
}

export interface SummaryFreshnessInput {
  fingerprint: GuardrailSummaryFingerprint;
  storedModelProfile: string | null;
  currentDays: number;
  currentModelProfile: string | null;
  stats: Pick<GuardrailStats, 'actions_taken' | 'detector_errors' | 'by_detector'>;
  guardrails: GuardrailRule[];
  policies: Policy[];
}

/**
 * The three-tier staleness check, computed entirely from data the page has
 * already fetched (no second network round trip beyond the summary's own
 * GET). Precedence: a material change (a rule, check, reviewer, or the
 * window itself) always wins over a merely-older log, because it's the one
 * that can make the prose state something untrue.
 */
export function computeSummaryFreshness(input: SummaryFreshnessInput): SummaryFreshness {
  const { fingerprint } = input;
  const materialChanged =
    input.currentDays !== fingerprint.days ||
    input.currentModelProfile !== input.storedModelProfile ||
    !guardrailSnapshotsEqual(snapshotGuardrails(input.guardrails), fingerprint.guardrails) ||
    !policySnapshotsEqual(snapshotPolicies(input.policies), fingerprint.policies);
  if (materialChanged) return 'material';

  const logMoved =
    input.stats.actions_taken !== fingerprint.actions_taken ||
    input.stats.detector_errors !== fingerprint.detector_errors ||
    !countsEqual(input.stats.by_detector, fingerprint.by_detector);
  return logMoved ? 'log_moved' : 'match';
}

/** "11 new log entries since" — never negative (a rolling window can also
 * make the count of what's still in view *fall*, which is a window change,
 * not new activity, and is already caught by `computeSummaryFreshness`'s
 * material tier via `currentDays`). */
export function newEntriesSince(fingerprint: GuardrailSummaryFingerprint, actionsTaken: number): number {
  return Math.max(0, actionsTaken - fingerprint.actions_taken);
}
