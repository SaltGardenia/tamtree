/**
 * "Your rules": the three plain-language groups a
 * non-technical owner reads to answer "what is my AI following?". Voice &
 * brand is backed by policies (`GET /api/policies`); Safety & privacy and
 * Quality & accuracy are backed by the guardrail registry, split by the real
 * tier field via `groupForDetector` (`lib/api/trust.ts`) — no keyword-guessing.
 *
 * `ProtectionRow`/`OrphanRow` are ported here from `GuardrailsPage.tsx`
 * (unchanged behaviour) so the old page can import them rather than carry a
 * second copy until it's deleted. The one real change: the "see your
 * policies" note used to link to `/trust` from a different page — now that
 * Voice & brand lives in-page, it's a real anchor.
 *
 * Per-group "stepped in" counts come straight from `stats.by_detector`:
 * a `policy_compliance` hit can't be attributed to one policy, so
 * that count is surfaced once, on the Voice & brand card, and individual
 * policy rows show no fired count of their own.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router';

import { Badge, Button, Card, EmptyState, IconChip, Section, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Skeleton, Switch, Tabs, TabsContent, TabsList, TabsTrigger, Timestamp } from '../components/ui';
import { POLICY_ICON, detectorIcon } from '../lib/ui/icons';
import {
  ACTION_DEFAULT,
  ACTION_OPTIONS,
  DETECTOR_ORDER,
  detectorCopy,
  getGuardrailStats,
  getJudgeProfile,
  listGuardrails,
  putJudgeProfile,
  resetGuardrail,
  tierLabel,
  upsertGuardrail,
  type GuardrailRule,
} from '../lib/api/guardrails';
import { ProfileSelect } from '../components/models/ProfileSelect';
import { listModelProfiles } from '../lib/api/models';
import { deletePolicy, listPolicies, updatePolicy, type Policy } from '../lib/api/policies';
import { enforcementLabel, groupForDetector } from '../lib/api/trust';
import { useCan } from '../lib/session';
import { cn } from '../lib/ui/utils';

const WINDOW_DAYS = 14;

/** Registry order for the eight first-party checks; anything else sorts after. */
export function displayOrder(a: GuardrailRule, b: GuardrailRule): number {
  const rank = (rule: GuardrailRule) => {
    const index = DETECTOR_ORDER.indexOf(rule.detector as (typeof DETECTOR_ORDER)[number]);
    return index === -1 ? DETECTOR_ORDER.length : index;
  };
  return rank(a) - rank(b) || a.detector.localeCompare(b.detector);
}

export function errorMessage(cause: unknown): string {
  return cause instanceof Error ? cause.message : 'Something went wrong.';
}

/** The rule table's "this window" cell. `undefined` means the stats
 * query hasn't resolved yet — distinct from a real zero, which reads as
 * reassurance rather than a loading gap. */
export function firedCopy(count: number): string {
  if (count === 0) return 'Hasn’t fired yet';
  if (count === 1) return 'Stepped in once';
  if (count === 2) return 'Stepped in twice';
  return `Stepped in ${count} times`;
}

/**
 * The tab strip's traffic light. green — every rule in the group is on
 * and nothing errored; amber — degraded, one or more of the group's
 * detectors errored in the window; red — a check is off (checked before
 * amber, since "off" is worse than "erroring").
 */
export type GroupStatus = 'green' | 'amber' | 'red';

export interface GroupStatusInfo {
  status: GroupStatus;
  message: string;
}

export function groupStatus(
  rules: GuardrailRule[],
  errorsByDetector: Record<string, number>,
): GroupStatusInfo {
  const off = rules.filter((rule) => !rule.enabled);
  if (off.length > 0) {
    return { status: 'red', message: off.length === 1 ? '1 switched off' : `${off.length} switched off` };
  }
  const errorTotal = rules.reduce((sum, rule) => sum + (errorsByDetector[rule.detector] ?? 0), 0);
  if (errorTotal > 0) {
    return {
      status: 'amber',
      message: errorTotal === 1 ? "1 couldn't run" : `${errorTotal} couldn't run`,
    };
  }
  return { status: 'green', message: `${rules.length} ${rules.length === 1 ? 'check' : 'checks'} · all fine` };
}

/**
 * Voice & brand's two ways to be red, worst first. `mandatoryUnenforced` — a
 * mandatory policy exists but `policy_compliance`, the check that enforces
 * every written rule, isn't running — outranks `offCount`, because it takes
 * the whole group out of force rather than one rule. Amber is that same check
 * erroring rather than being off.
 */
export function voiceGroupStatus(
  policyCount: number,
  mandatoryUnenforced: boolean,
  policyComplianceErrors: number,
  offCount = 0,
): GroupStatusInfo {
  if (mandatoryUnenforced) {
    return { status: 'red', message: 'A mandatory rule isn’t enforced' };
  }
  // Same copy as `groupStatus` so "switched off" reads identically whichever
  // tab a reader is on.
  if (offCount > 0) {
    return {
      status: 'red',
      message: offCount === 1 ? '1 switched off' : `${offCount} switched off`,
    };
  }
  if (policyComplianceErrors > 0) {
    return {
      status: 'amber',
      message:
        policyComplianceErrors === 1 ? "1 couldn't be checked" : `${policyComplianceErrors} couldn't be checked`,
    };
  }
  return { status: 'green', message: `${policyCount} ${policyCount === 1 ? 'rule' : 'rules'} · all fine` };
}

const STATUS_TEXT_TONE: Record<GroupStatus, string> = {
  green: 'group-data-[state=active]:text-good-ink',
  amber: 'group-data-[state=active]:text-warn-ink',
  red: 'group-data-[state=active]:text-danger-ink',
};

function TrafficDot({ status }: { status: GroupStatus }) {
  return (
    <span
      aria-hidden
      className={cn(
        'h-[9px] w-[9px] shrink-0 rounded-full',
        status === 'green' && 'bg-good',
        status === 'amber' && 'bg-warn',
        status === 'red' && 'bg-danger',
      )}
    />
  );
}

function GroupTabTrigger({
  value,
  title,
  info,
}: {
  value: string;
  title: string;
  info: GroupStatusInfo;
}) {
  return (
    <TabsTrigger value={value}>
      <TrafficDot status={info.status} />
      <span className="min-w-0">
        <span className="block text-sm font-semibold">{title}</span>
        <span className={cn('mt-0.5 block text-xs text-ink-3', STATUS_TEXT_TONE[info.status])}>
          {info.message}
        </span>
      </span>
    </TabsTrigger>
  );
}

export function RuleGroups({
  onAddRule,
  days = WINDOW_DAYS,
}: {
  onAddRule: () => void;
  /** Shares `RecentActivity`'s window so "stepped in" counts here never
   * disagree with the hero tiles above. Defaults to the earlier fallback for
   * standalone use (e.g. tests). */
  days?: number;
}) {
  const canGovern = useCan('write:guardrails');
  const canEnforce = useCan('enforce:policies'); // mandatory policies
  const [activeTab, setActiveTab] = useState<'voice' | 'safety' | 'quality'>('voice');

  const policiesQuery = useQuery({ queryKey: ['policies'], queryFn: listPolicies });
  const guardrailsQuery = useQuery({ queryKey: ['guardrails'], queryFn: listGuardrails });
  const statsQuery = useQuery({
    queryKey: ['guardrail-stats', days],
    queryFn: () => getGuardrailStats(days),
  });

  if (policiesQuery.isError || guardrailsQuery.isError) {
    return (
      <Section density="page" frame={false} title="Your rules">
        <p className="text-sm text-danger-ink">
          Couldn’t load your rules — refresh to try again.
        </p>
      </Section>
    );
  }

  if (!policiesQuery.data || !guardrailsQuery.data) {
    return (
      <Section density="page" frame={false} title="Your rules">
        <div className="flex flex-col gap-3">
          <Skeleton className="h-9 w-80" />
          <Skeleton className="h-64 w-full rounded" />
        </div>
      </Section>
    );
  }

  const policies = policiesQuery.data.items;
  // A switched-off mandatory policy stops pinning `policy_compliance` on — the
  // server's three `enforcement = 'mandatory' AND enabled` guards decide this,
  // and the lock this drives on the Quality tab has to agree with them.
  const hasMandatoryPolicy = policies.some(
    (policy) => policy.enforcement === 'mandatory' && policy.enabled,
  );
  const policiesOff = policies.filter((policy) => !policy.enabled).length;

  const rules = [...guardrailsQuery.data.items].sort(displayOrder);
  const known = rules.filter((rule) => rule.passes.length > 0 || !rule.overridden);
  // An override whose plugin is gone: nothing left to configure, only to remove.
  const orphans = rules.filter((rule) => rule.passes.length === 0 && rule.overridden);
  const safetyRules = known.filter(
    (rule) => groupForDetector(rule.detector) === 'safety_and_privacy',
  );
  const qualityRules = known.filter(
    (rule) => groupForDetector(rule.detector) === 'quality_and_accuracy',
  );

  const stats = statsQuery.data;
  const sumStepped = (list: GuardrailRule[]): number | undefined =>
    stats ? list.reduce((total, rule) => total + (stats.by_detector[rule.detector] ?? 0), 0) : undefined;
  const safetySteppedIn = sumStepped(safetyRules);
  // `policy_compliance` can't be attributed to one policy, so this is
  // the only "stepped in" count Voice & brand gets — one number, not a sum.
  const voiceSteppedIn = stats ? (stats.by_detector.policy_compliance ?? 0) : undefined;

  const errorsByDetector = stats?.by_detector_errors ?? {};
  const policyComplianceRule = rules.find((rule) => rule.detector === 'policy_compliance');
  const mandatoryUnenforced = hasMandatoryPolicy && policyComplianceRule ? !policyComplianceRule.enabled : false;
  const voiceStatus = voiceGroupStatus(
    policies.length,
    mandatoryUnenforced,
    errorsByDetector.policy_compliance ?? 0,
    policiesOff,
  );
  const safetyStatus = groupStatus(safetyRules, errorsByDetector);
  const qualityStatus = groupStatus(qualityRules, errorsByDetector);

  return (
    /* `frame={false}`: the tab panels below are `Card`s already, so the
       section's container would be a second border around a first. */
    <Section
      density="page"
      frame={false}
      title="Your rules"
      description="What your AI is told to do, and what runs automatically on every reply."
    >
      <Tabs
        value={activeTab}
        onValueChange={(value) => setActiveTab(value as typeof activeTab)}
        className="mt-4"
      >
        <TabsList aria-label="Your rules, by group">
          <GroupTabTrigger value="voice" title="Voice & brand" info={voiceStatus} />
          <GroupTabTrigger value="safety" title="Safety & privacy" info={safetyStatus} />
          <GroupTabTrigger value="quality" title="Quality & accuracy" info={qualityStatus} />
        </TabsList>

        <TabsContent value="voice" className="mt-0">
          <Card as="section" className="overflow-hidden">
            <p className="border-b border-line px-4 py-2.5 text-sm text-ink-3">
              {policies.length} {policies.length === 1 ? 'rule' : 'rules'} · {voiceSteppedIn ?? '—'}{' '}
              stepped in
              {policiesOff > 0 && (
                <span className="font-medium text-danger-ink"> · {policiesOff} switched off</span>
              )}
            </p>
            {policies.length === 0 ? (
              <EmptyState
                className="border-0"
                title="No policies yet."
                detail="Rules you write will appear here."
                action={
                  <Button className="mt-3" variant="secondary" size="sm" onClick={onAddRule}>
                    Add your first rule
                  </Button>
                }
              />
            ) : (
              <>
                <RuleTableHead itemLabel="Rule" />
                {policies.map((policy) => (
                  <PolicyRow key={policy.id} policy={policy} canGovern={canEnforce} />
                ))}
              </>
            )}
            {/* Same footer shape as the two check tabs' `BuiltInFooter` (note +
             * trailing link, `ml-auto`) so "add a rule" doesn't read as an
             * orphaned link when a reader tabs between the three panels. */}
            <div className="flex flex-wrap items-center gap-2.5 border-t border-line px-4 py-3">
              <span className="text-sm text-ink-3">
                Rules you write are checked in plain language against every reply.
              </span>
              <button
                type="button"
                className="ml-auto text-sm font-medium text-brand-ink hover:underline"
                onClick={onAddRule}
              >
                + Add a rule
              </button>
            </div>
          </Card>
        </TabsContent>

        <TabsContent value="safety" className="mt-0">
          <Card as="section" className="overflow-hidden">
            <p className="border-b border-line px-4 py-2.5 text-sm text-ink-3">
              instant · {safetySteppedIn ?? '—'} stepped in
            </p>
            {safetyRules.length === 0 ? (
              <EmptyState className="border-0" title="No checks in this group." />
            ) : (
              <>
                <RuleTableHead itemLabel="Check" />
                {safetyRules.map((rule) => (
                  <ProtectionRow
                    key={rule.detector}
                    rule={rule}
                    canGovern={canGovern}
                    lockedOn={false}
                    firedCount={stats ? (stats.by_detector[rule.detector] ?? 0) : undefined}
                  />
                ))}
                <BuiltInFooter
                  note="These four are built in. You can switch them on or off and change what they do, but they can’t be added or deleted."
                  onAddRule={onAddRule}
                />
              </>
            )}
          </Card>
        </TabsContent>

        <TabsContent value="quality" className="mt-0">
          <Card as="section" className="overflow-hidden">
            <p className="border-b border-line px-4 py-2.5 text-sm text-ink-3">
              <JudgeMeta canGovern={canGovern} />
            </p>
            {qualityRules.length === 0 ? (
              <EmptyState className="border-0" title="No checks in this group." />
            ) : (
              <>
                <RuleTableHead itemLabel="Check" />
                {qualityRules.map((rule) => (
                  <ProtectionRow
                    key={rule.detector}
                    rule={rule}
                    canGovern={canGovern}
                    lockedOn={rule.detector === 'policy_compliance' && hasMandatoryPolicy}
                    onJumpToVoice={() => setActiveTab('voice')}
                    firedCount={stats ? (stats.by_detector[rule.detector] ?? 0) : undefined}
                  />
                ))}
                <BuiltInFooter
                  note={
                    hasMandatoryPolicy
                      ? 'These four are built in. “Follows your policies” stays on while you have a mandatory rule.'
                      : 'These four are built in. You can switch them on or off and change what they do, but they can’t be added or deleted.'
                  }
                  onAddRule={onAddRule}
                />
              </>
            )}
          </Card>
        </TabsContent>
      </Tabs>

      <p className="mt-3 rounded border border-line bg-neutral-soft px-3.5 py-3 text-sm text-ink-2">
        <span className="font-semibold text-ink">Instant vs after the reply:</span> instant
        checks run before anything reaches the customer. Deep AI-judged checks run seconds later
        so nobody waits — if one fails, the reply is retracted and you’re notified. Guardrails
        supplement your other safeguards; they don’t replace them.
      </p>

      {orphans.length > 0 && (
        <div className="mt-5">
          <h3 className="text-sm font-semibold text-ink-2">No longer installed</h3>
          <p className="mt-0.5 text-sm text-ink-3">
            These settings are left over from a plugin that isn’t installed any more. They do
            nothing until it returns.
          </p>
          <div className="mt-2 overflow-hidden rounded border border-line bg-surface">
            {orphans.map((rule) => (
              <OrphanRow key={rule.detector} rule={rule} canGovern={canGovern} />
            ))}
          </div>
        </div>
      )}
    </Section>
  );
}

/**
 * The Quality & accuracy card's meta line doubles as judge-model management —
 * the only place `/trust` can change the reviewer once one is set (`SetupBanner`
 * only handles the unset case). Ported behaviour from the old page's
 * `JudgeCard` (GuardrailsPage.tsx): change the model, and flag one that's
 * been deleted out from under the setting rather than silently treating it as
 * unset.
 */
function JudgeMeta({ canGovern }: { canGovern: boolean }) {
  const queryClient = useQueryClient();
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  const [editing, setEditing] = useState(false);

  const save = useMutation({
    mutationFn: (profileName: string | null) => putJudgeProfile(profileName),
    onSuccess: () => {
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ['guardrail-judge-profile'] });
    },
  });

  const current = judge.data?.profile_name ?? null;
  const profiles = models.data?.items ?? [];
  const missing = current !== null && profiles.length > 0 && !profiles.some((p) => p.name === current);

  if (editing) {
    return (
      /* "Not set" is a real answer here rather than the workspace default —
         unsetting the reviewer turns the four deeper checks off — so it is
         never disabled the way a workspace-default row would be. */
      <ProfileSelect
        value={current ?? ''}
        onChange={(value) => save.mutate(value === '' ? null : value)}
        profiles={models.data?.items}
        modality="chat"
        empty={{ label: 'Not set' }}
        ariaLabel="Reviewer model"
        placeholder="Choose a model"
        className="h-7 w-[170px] text-sm"
        disabled={save.isPending}
      />
    );
  }

  return (
    <span aria-label="Quality & accuracy reviewer">
      after the reply ·{' '}
      {missing ? (
        <span className="text-warn-ink">“{current}” is no longer a model profile</span>
      ) : current ? (
        `reviewer: ${current}`
      ) : (
        'no reviewer set'
      )}
      {canGovern && (
        <>
          {' '}
          <button
            type="button"
            className="text-brand-ink hover:underline"
            onClick={() => setEditing(true)}
          >
            Change
          </button>
        </>
      )}
      {save.isError && <span className="ml-1 text-danger-ink">{errorMessage(save.error)}</span>}
    </span>
  );
}

/**
 * One grid — icon / name+description / this window / setting — shared
 * by every row in all three tabs. `.t`/`.s` (name/description) must be
 * `display:block`: they're spans inside a grid cell and otherwise run
 * together on one line.
 *
 * Below 900px (mockup's own breakpoint) the "this window" and "setting"
 * columns don't fit next to a name column that's already fighting for space,
 * so the grid drops to icon/name only and those two cells fall onto their
 * own left-aligned rows under the name — see `RULE_ROW_MOVED_CELL` below,
 * applied to the two cells that no longer have a column of their own.
 */
const RULE_ROW_GRID = 'grid grid-cols-[34px_minmax(0,1fr)_168px_250px] gap-3.5 max-[900px]:grid-cols-[34px_minmax(0,1fr)]';
const RULE_ROW_MOVED_CELL = 'max-[900px]:col-start-2 max-[900px]:justify-self-start';

function RuleTableHead({ itemLabel }: { itemLabel: string }) {
  return (
    <div
      className={cn(
        RULE_ROW_GRID,
        'items-center border-b border-line bg-nested px-4 py-2.5 text-xs font-semibold tracking-[.05em] text-ink-3 uppercase max-[900px]:hidden',
      )}
    >
      <span />
      <span>{itemLabel}</span>
      <span>This window</span>
      <span className="text-right">Setting</span>
    </div>
  );
}

/** Answers "why can't I add one here?" on both check tabs — the eight
 * first-party detectors are a fixed registry, not a list you extend from
 * this page. `onAddRule` reuses the same wizard entry point as Voice &
 * brand's "+ Add a rule" (`TrustPage` always opens it pre-set to "write a
 * rule", the one kind that applies outside Voice & brand too). */
function BuiltInFooter({ note, onAddRule }: { note: string; onAddRule: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-2.5 border-t border-line px-4 py-3">
      <span className="text-sm text-ink-3">{note}</span>
      <button
        type="button"
        className="ml-auto text-sm font-medium text-brand-ink hover:underline"
        onClick={onAddRule}
      >
        Write your own rule instead
      </button>
    </div>
  );
}

function PolicyRow({ policy, canGovern }: { policy: Policy; canGovern: boolean }) {
  const queryClient = useQueryClient();
  const mandatory = policy.enforcement === 'mandatory';
  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['policies'] });
    // Switching a mandatory rule off releases `policy_compliance`'s lock — the
    // Quality & accuracy tab is showing that lock right now, off the same
    // cached `policies` list this row just changed.
    void queryClient.invalidateQueries({ queryKey: ['guardrails'] });
  };
  const remove = useMutation({
    mutationFn: () => deletePolicy(policy.id),
    onSuccess: invalidate,
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => updatePolicy(policy.id, { enabled }),
    onSuccess: invalidate,
  });
  // The server governs a mandatory policy's switch exactly like its Remove
  // button and its downgrade: owner/admin only, and audited either way.
  const locked = mandatory && !canGovern;
  const busy = remove.isPending || toggle.isPending;

  return (
    <div
      className={cn('border-b border-line last:border-b-0', !policy.enabled && 'bg-danger-soft')}
    >
      <div className={cn(RULE_ROW_GRID, 'items-start p-4')}>
        <IconChip icon={POLICY_ICON} tone={policy.enabled ? 'brand' : 'off'} />
        <div className="min-w-0">
          <Link to={`/trust/policies/${policy.id}`} className="group block min-w-0">
            <span className="block text-sm font-medium text-ink group-hover:text-brand">
              {policy.name}
              {!policy.enabled && (
                <Badge tone="danger" className="ml-2">
                  Off
                </Badge>
              )}
            </span>
            <span className="mt-0.5 block text-sm text-ink-3">
              v{policy.version} · <Timestamp iso={policy.updated_at} format="relative" />
            </span>
          </Link>
          {/* The switch alone doesn't say what was lost: a policy is prose the
           * model follows, so "off" has to spell out that replies stop being
           * held to it — and that the rule itself is still here. */}
          {!policy.enabled && (
            <span className="mt-1.5 block text-sm font-medium text-danger-ink">
              Switched off — replies aren’t checked against this rule, and it isn’t sent to your
              AI. The rule and its history are kept.
            </span>
          )}
        </div>
        {/* A policy_compliance hit can't be attributed to one policy — the
         * only "stepped in" figure Voice & brand gets is the group total
         * above the table. */}
        <span className={cn('pt-0.5 text-sm text-ink-3', RULE_ROW_MOVED_CELL, 'max-[900px]:mt-1')}>—</span>
        <div className={cn('flex items-center justify-end gap-2.5', RULE_ROW_MOVED_CELL, 'max-[900px]:mt-1.5')}>
          <Badge tone={mandatory ? 'danger' : 'neutral'}>{enforcementLabel(policy.enforcement)}</Badge>
          <Button
            variant="ghost"
            size="sm"
            disabled={locked || busy}
            title={locked ? 'Only owners and admins can remove a mandatory policy' : undefined}
            onClick={() => remove.mutate()}
          >
            Remove
          </Button>
          <Switch
            aria-label={`${policy.name} — turn ${policy.enabled ? 'off' : 'on'}`}
            checked={policy.enabled}
            disabled={locked || busy}
            title={locked ? 'Only owners and admins can switch a mandatory policy off' : undefined}
            onCheckedChange={(enabled) => toggle.mutate(enabled)}
          />
        </div>
        {(remove.isError || toggle.isError) && (
          <p className="col-span-3 col-start-2 text-sm text-danger-ink">
            {errorMessage(remove.error ?? toggle.error)}
          </p>
        )}
      </div>
      {/* The same trailing affordance every check row ends on, so the
       * page's rhythm doesn't change tab to tab. */}
      <div className="flex flex-wrap items-center gap-3 px-4 pb-3 pl-[48px]">
        <Link to={`/trust/policies/${policy.id}`} className="text-sm text-ink-3 hover:text-ink-2">
          Edit
        </Link>
      </div>
    </div>
  );
}

export function ProtectionRow({
  rule,
  canGovern,
  lockedOn,
  onJumpToVoice,
  firedCount,
}: {
  rule: GuardrailRule;
  canGovern: boolean;
  lockedOn: boolean;
  /** Rows render inside one tab's panel at a time, so the old anchor
   * link to Voice & brand can't jump to a hidden panel — it switches the
   * tab instead. Only needed where `lockedOn` can be true (Quality). */
  onJumpToVoice?: () => void;
  /** `stats.by_detector[rule.detector]` for the window `RuleGroups` was
   * given. `undefined` while stats are still loading — rendered as `—`,
   * distinct from a real, confirmed zero. */
  firedCount?: number;
}) {
  const queryClient = useQueryClient();
  const [advanced, setAdvanced] = useState(false);
  const copy = detectorCopy(rule.detector);

  const save = useMutation({
    mutationFn: (patch: Partial<GuardrailRule>) =>
      // PUT replaces the whole override row, so every field travels — sending
      // only the changed one would silently reset the others to defaults.
      upsertGuardrail(rule.detector, {
        enabled: patch.enabled ?? rule.enabled,
        action: patch.action !== undefined ? patch.action : rule.action,
        fail_closed: patch.fail_closed ?? rule.fail_closed,
        tier_override:
          patch.tier_override !== undefined
            ? (patch.tier_override as 'inline' | 'async' | null)
            : (rule.tier_override as 'inline' | 'async' | null),
        config: rule.config,
      }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['guardrails'] }),
  });

  const reset = useMutation({
    mutationFn: () => resetGuardrail(rule.detector),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['guardrails'] }),
  });

  const disabled = !canGovern || save.isPending || reset.isPending;
  const switchLabel = `${copy.name} — turn ${rule.enabled ? 'off' : 'on'}`;
  // Moving a deep check inline buys certainty with latency and model spend on
  // every single reply. The architecture requires saying so where it's chosen.
  const inlineJudgeWarning = rule.tier_override === 'inline' && isJudgeDetector(rule.detector);

  return (
    <div className={cn('border-b border-line last:border-b-0', !rule.enabled && 'bg-danger-soft')}>
      <div className={cn(RULE_ROW_GRID, 'items-start p-4')}>
        <IconChip icon={detectorIcon(rule.detector)} tone={rule.enabled ? 'brand' : 'off'} />
        <div className="min-w-0">
          <span className="block text-sm font-medium text-ink">
            {copy.name}
            <span className="ml-2 rounded-full bg-neutral-soft px-2 py-0.5 text-xs font-normal text-ink-2">
              {tierLabel(rule.tier)}
            </span>
            {rule.overridden && (
              <span className="ml-2 rounded-full bg-brand-soft px-2 py-0.5 text-xs font-medium text-brand">
                Customised
              </span>
            )}
            {!rule.enabled && (
              <Badge tone="danger" className="ml-2">
                Off
              </Badge>
            )}
          </span>
          <span className="mt-0.5 block text-sm text-ink-3">{copy.description}</span>
          {lockedOn && (
            <span className="mt-1.5 block text-sm text-ink-2">
              Always on while a mandatory policy exists —{' '}
              <button type="button" className="text-brand-ink hover:underline" onClick={onJumpToVoice}>
                see your policies
              </button>
              .
            </span>
          )}
        </div>

        <span
          className={cn(
            'pt-0.5 text-sm',
            firedCount ? 'text-ink-2' : 'text-ink-3',
            RULE_ROW_MOVED_CELL,
            'max-[900px]:mt-1',
          )}
        >
          {firedCount === undefined ? '—' : firedCopy(firedCount)}
        </span>

        <div className={cn('flex items-center justify-end gap-2', RULE_ROW_MOVED_CELL, 'max-[900px]:mt-1.5')}>
          <Select
            // Null means "whatever the detector decided" — see ACTION_DEFAULT.
            value={rule.action ?? ACTION_DEFAULT}
            onValueChange={(action) =>
              save.mutate({ action: action === ACTION_DEFAULT ? null : action })
            }
            disabled={disabled}
          >
            <SelectTrigger aria-label={`${copy.name} — what happens`} className="w-[128px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ACTION_OPTIONS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Switch
            aria-label={switchLabel}
            checked={rule.enabled}
            disabled={disabled || (lockedOn && rule.enabled)}
            onCheckedChange={(enabled) => save.mutate({ enabled })}
          />
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 px-4 pb-3 pl-[48px]">
        <button
          type="button"
          className="text-sm text-ink-3 hover:text-ink-2"
          aria-expanded={advanced}
          onClick={() => setAdvanced((open) => !open)}
        >
          {advanced ? 'Hide advanced' : 'Advanced'}
        </button>
        {rule.overridden && (
          <button
            type="button"
            className="text-sm text-ink-3 hover:text-ink-2 disabled:opacity-50"
            disabled={disabled}
            onClick={() => reset.mutate()}
          >
            Reset to default
          </button>
        )}
        {(save.isError || reset.isError) && (
          <span className="text-sm text-danger-ink">
            {errorMessage(save.error ?? reset.error)}
          </span>
        )}
      </div>

      {advanced && (
        <div className="mx-4 mb-4 ml-[48px] grid gap-3 rounded border border-line bg-surface-2 p-3">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="text-sm font-medium text-ink">If this check itself errors</div>
              <p className="text-sm text-ink-3">
                {rule.fail_closed
                  ? 'Block the reply.'
                  : 'Let the reply through with a warning (default).'}
              </p>
            </div>
            <Switch
              aria-label={`${copy.name} — block the reply if the check errors`}
              checked={rule.fail_closed}
              disabled={disabled}
              onCheckedChange={(failClosed) => save.mutate({ fail_closed: failClosed })}
            />
          </div>
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="text-sm font-medium text-ink">When it runs</div>
              <p className="text-sm text-ink-3">
                Leave this alone unless you know you need it.
              </p>
            </div>
            <Select
              value={rule.tier_override ?? 'default'}
              onValueChange={(value) =>
                save.mutate({ tier_override: value === 'default' ? null : value })
              }
              disabled={disabled}
            >
              <SelectTrigger aria-label={`${copy.name} — when it runs`} className="w-[168px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">Default</SelectItem>
                <SelectItem value="inline">Instant</SelectItem>
                <SelectItem value="async">After the reply</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {inlineJudgeWarning && (
            <p className="rounded bg-warn-soft px-2.5 py-2 text-sm text-warn-ink">
              Runs an extra AI call before every reply — adds seconds of latency and model cost.
              Most teams leave deep checks on “after the reply”.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** The four checks that call the judge model, so moving them inline costs. */
const JUDGE_DETECTORS = new Set([
  'injection_llm',
  'moderation',
  'groundedness',
  'policy_compliance',
]);
const isJudgeDetector = (detector: string) => JUDGE_DETECTORS.has(detector);

export function OrphanRow({ rule, canGovern }: { rule: GuardrailRule; canGovern: boolean }) {
  const queryClient = useQueryClient();
  const remove = useMutation({
    mutationFn: () => resetGuardrail(rule.detector),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['guardrails'] }),
  });
  return (
    <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3 last:border-b-0">
      <span className="text-sm text-ink-2">{rule.detector}</span>
      <Button
        variant="ghost"
        size="sm"
        disabled={!canGovern || remove.isPending}
        onClick={() => remove.mutate()}
      >
        Remove
      </Button>
    </div>
  );
}
