/**
 * The mechanical summary (TC's "AI summary" section, mockup
 * `.summary`): the always-present, always-correct baseline. A string
 * template over the same numbers the tiles below already show
 * (`RecentActivity`'s stats, `RuleGroups`'s rule/policy counts), recomputed
 * on every render, no network call beyond the queries the rest of the page
 * already makes (same query keys, so react-query dedupes them).
 *
 *  layers the model-written version and its staleness tracking on top:
 * the cached summary (if one exists) replaces the mechanical prose, a
 * "Summarise with AI"/"Rewrite"/"Update summary" button writes a new one,
 * and a freshness line + optional warning `Notice` tell the reader whether
 * to trust it (`computeSummaryFreshness`, `lib/api/guardrails.ts`) — computed
 * entirely from data this component already has loaded, never a second
 * network round trip beyond the summary's own `GET`.
 *
 * One correction to the mockup's canned copy: it says "stepped in on 23 of
 * 1,284 replies" — but `GuardrailStats` has no "replies seen" total
 * (`lib/api/guardrails.ts`'s own comment: the runtime doesn't record a clean
 * pass, so no such number exists). The template below only ever states a
 * number this page can actually back.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Sparkles, Wand2 } from 'lucide-react';
import { useState } from 'react';

import { Button, Card, Modal, Notice, Skeleton, useToast } from '../components/ui';
import { useAskDrawer } from '../layouts/AppShell';
import { ApiError } from '../lib/api/api';
import { relativeTime } from '../lib/ui/format';
import {
  actionBreakdown,
  actionOutcome,
  computeSummaryFreshness,
  generateGuardrailSummary,
  getGuardrailStats,
  getGuardrailSummary,
  getJudgeProfile,
  listGuardrails,
  newEntriesSince,
  type GuardrailStats,
  type GuardrailSummary,
  type GuardrailSummaryFingerprint,
  type SummaryFreshness,
} from '../lib/api/guardrails';
import { listPolicies } from '../lib/api/policies';

export interface AiSummaryProps {
  /** Same window as `RuleGroups` — shares its `['guardrail-stats',
   * days]` query key, so this never triggers a second stats fetch. */
  days: number;
  /** Plain-language window label, e.g. "7 days" (`RANGES` in `lib/api/trust.ts`). */
  windowLabel: string;
}

// The two seeded questions with no number in them, ported verbatim from
// the mockup's `.ask-row` ("exactly as the mockup renders them"). They
// don't send anything yet — every chip just opens the empty drawer — so
// keeping them static here is fine; real suggested-question generation is
//  in the Ask sidebar.
//
// The mockup's third chip ("Which 4 went out unchecked?") was a
// pasted-verbatim count that could disagree with the page's own live number —
// see `askChipsFor` below, which binds it to `stats.detector_errors` instead
// (or drops the chip rather than ship a hardcoded count next to a live one).
const ASK_CHIP_BEFORE = 'Go through my policies';
const ASK_CHIP_AFTER = 'Why was personal data hiding switched off?';

function askChipsFor(detectorErrors: number): string[] {
  return [
    ASK_CHIP_BEFORE,
    ...(detectorErrors > 0 ? [`Which ${detectorErrors} went out unchecked?`] : []),
    ASK_CHIP_AFTER,
  ];
}

const FRESHNESS_DOT: Record<SummaryFreshness, string> = {
  match: 'bg-good',
  log_moved: 'bg-ink-3',
  material: 'bg-warn',
};

/** A `GuardrailSummary` with every field a generated one always carries —
 * narrows away the `| null`s GET's "nothing generated yet" shape has, so the
 * render below never needs a non-null assertion. */
type GeneratedSummary = GuardrailSummary & {
  summary: string;
  fingerprint: GuardrailSummaryFingerprint;
  model_profile: string;
  days: number;
  created_at: string;
};

function isGenerated(summary: GuardrailSummary | undefined): summary is GeneratedSummary {
  return Boolean(summary?.summary && summary.fingerprint && summary.created_at);
}

export function AiSummary({ days, windowLabel }: AiSummaryProps) {
  const openAsk = useAskDrawer();
  const askContext = `Trust summary, last ${windowLabel}`;
  const { toast } = useToast();
  const queryClient = useQueryClient();
  // "Show the counted summary instead" — a manual override, always reset by
  // a fresh generate so a rewrite is never hidden behind a stale click.
  const [showMechanical, setShowMechanical] = useState(false);
  // The cooldown gate 429s instead of silently blocking — this asks the
  // user whether the extra model call is worth it rather than just failing.
  const [confirmCooldown, setConfirmCooldown] = useState(false);

  const stats = useQuery({
    queryKey: ['guardrail-stats', days],
    queryFn: () => getGuardrailStats(days),
  });
  const guardrails = useQuery({ queryKey: ['guardrails'], queryFn: listGuardrails });
  const policies = useQuery({ queryKey: ['policies'], queryFn: listPolicies });
  // Shared with SetupBanner/RecentActivity/ActivityFeed's query key.
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const summary = useQuery({ queryKey: ['guardrail-summary'], queryFn: getGuardrailSummary });

  const generate = useMutation({
    mutationFn: (force: boolean) => generateGuardrailSummary(days, force),
    onSuccess: (data) => {
      queryClient.setQueryData(['guardrail-summary'], data);
      setShowMechanical(false);
      setConfirmCooldown(false);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.code === 'rate_limited') {
        setConfirmCooldown(true);
        return;
      }
      toast(error instanceof Error ? error.message : 'Couldn’t write a summary.', 'error');
    },
  });

  if (stats.isError || guardrails.isError || policies.isError) {
    return (
      <section>
        <p className="text-sm text-danger-ink">Couldn’t load the summary — refresh to try again.</p>
      </section>
    );
  }

  // A failed `summary` fetch degrades to "no AI summary yet", not a blocked
  // section — the mechanical baseline below never depends on it.
  if (!stats.data || !guardrails.data || !policies.data || judge.isPending || summary.isPending) {
    return <AiSummarySkeleton />;
  }

  const offCount = guardrails.data.items.filter((rule) => !rule.enabled).length;
  const checkCount = guardrails.data.items.length;
  const hasJudge = Boolean(judge.data?.profile_name);
  const mechanical = buildMechanicalSummary({
    windowLabel,
    stats: stats.data,
    hasJudge,
    offCount,
    checkCount,
    onCount: checkCount - offCount,
    policyCount: policies.data.items.length,
  });

  const generated = isGenerated(summary.data) ? summary.data : null;
  const freshness: SummaryFreshness | null = generated
    ? computeSummaryFreshness({
        fingerprint: generated.fingerprint,
        storedModelProfile: generated.model_profile,
        currentDays: days,
        currentModelProfile: judge.data?.profile_name ?? null,
        stats: stats.data,
        guardrails: guardrails.data.items,
        policies: policies.data.items,
      })
    : null;
  const showingAi = generated !== null && !showMechanical;

  const buttonLabel = generate.isPending
    ? generated
      ? 'Rewriting…'
      : 'Writing…'
    : generated
      ? freshness === 'match'
        ? 'Rewrite'
        : 'Update summary'
      : 'Summarise with AI';

  const freshnessText =
    generated && freshness === 'match'
      ? `Up to date · written ${relativeTime(generated.created_at)}`
      : generated && freshness === 'log_moved'
        ? `Written ${relativeTime(generated.created_at)} · ${newEntriesSince(
            generated.fingerprint,
            stats.data.actions_taken,
          )} new log entries since`
        : generated && freshness === 'material'
          ? `Written ${relativeTime(generated.created_at)} · a setting has changed since`
          : 'Counted from your data · always current';

  return (
    <section>
      <Card className="relative overflow-hidden p-[18px] pt-5">
        <div className="absolute inset-x-0 top-0 h-0.5 bg-brand" aria-hidden="true" />
        <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-ink-3">
          <Sparkles className="h-3.5 w-3.5" />
          Summary
          {hasJudge && (
            <Button
              variant="secondary"
              size="sm"
              className="ml-auto"
              icon={<Wand2 className="h-3.5 w-3.5" aria-hidden />}
              loading={generate.isPending}
              onClick={() => generate.mutate(false)}
            >
              {buttonLabel}
            </Button>
          )}
        </div>
        <div className="mt-2.5 text-sm leading-relaxed text-ink-2">
          {showingAi && generated ? <SummaryText text={generated.summary} /> : <p>{mechanical}</p>}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => openAsk({ context: askContext })}
            className="inline-flex items-center gap-1.5 rounded-full bg-brand-soft px-3 py-1 text-sm font-semibold text-brand-ink"
          >
            <Sparkles className="h-3 w-3" aria-hidden />
            Ask about this
          </button>
          {askChipsFor(stats.data.detector_errors).map((label) => (
            <button
              key={label}
              type="button"
              onClick={() => openAsk({ question: label, context: askContext })}
              className="rounded-full border border-line-2 bg-surface px-3 py-1 text-sm font-medium text-ink-2 transition-colors hover:border-transparent hover:bg-brand-soft hover:text-brand-ink"
            >
              {label}
            </button>
          ))}
        </div>
        {showingAi && freshness === 'material' && (
          <Notice
            tone="warn"
            title="This summary is out of date"
            className="mt-3"
            actions={
              <>
                {hasJudge && (
                  <Button
                    variant="primary"
                    size="sm"
                    loading={generate.isPending}
                    onClick={() => generate.mutate(false)}
                  >
                    Update it now
                  </Button>
                )}
                <button
                  type="button"
                  className="text-sm font-semibold text-ink-2 underline underline-offset-2"
                  onClick={() => setShowMechanical(true)}
                >
                  Show the counted summary instead
                </button>
              </>
            }
          >
            A rule, a check, or the AI reviewer changed after this summary was written, so it may say
            things that are no longer true. The counts above it are always current.
          </Notice>
        )}
        <div className="mt-3 flex items-center gap-1.5 text-xs text-ink-3">
          <span
            className={`h-1.5 w-1.5 rounded-full ${showingAi && freshness ? FRESHNESS_DOT[freshness] : 'bg-good'}`}
            aria-hidden="true"
          />
          {freshnessText}
        </div>
      </Card>
      <Modal
        isOpen={confirmCooldown}
        onClose={() => setConfirmCooldown(false)}
        title="Write another summary?"
        description="A summary was written moments ago. Writing another this soon costs another model call — do you still want to continue?"
        maxWidth={420}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setConfirmCooldown(false)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={generate.isPending}
              onClick={() => generate.mutate(true)}
            >
              Continue
            </Button>
          </>
        }
      />
    </section>
  );
}

export type SummaryBlock = { type: 'paragraph'; text: string } | { type: 'list'; items: string[] };

const BULLET_RE = /^[-*•]\s+/;

/** Splits the model-written summary (`SUMMARY_SYSTEM_PROMPT`'s FORMAT: an
 * executive-summary block, a blank line, then `- `-prefixed bullets) into
 * renderable blocks, so the page can show real line breaks and a bullet
 * list instead of one flattened `<p>` — a plain string in JSX collapses all
 * whitespace. A block counts as a list only when *every* line in it is
 * bulleted, so a paragraph the model didn't format as asked still renders
 * as prose rather than a single bare list item. Exported for direct unit
 * testing, same reasoning as `buildMechanicalSummary`. */
export function parseSummaryBlocks(text: string): SummaryBlock[] {
  return text
    .trim()
    .split(/\n{2,}/)
    .map((raw) => raw.split('\n').map((line) => line.trim()).filter(Boolean))
    .filter((lines) => lines.length > 0)
    .map((lines): SummaryBlock =>
      lines.every((line) => BULLET_RE.test(line))
        ? { type: 'list', items: lines.map((line) => line.replace(BULLET_RE, '')) }
        : { type: 'paragraph', text: lines.join(' ') },
    );
}

function SummaryText({ text }: { text: string }) {
  return (
    <>
      {parseSummaryBlocks(text).map((block, i) =>
        block.type === 'list' ? (
          <ul key={i} className="mt-2 list-disc space-y-1 pl-4 first:mt-0">
            {block.items.map((item, j) => (
              <li key={j}>{item}</li>
            ))}
          </ul>
        ) : (
          <p key={i} className="mt-2 first:mt-0">
            {block.text}
          </p>
        ),
      )}
    </>
  );
}

function AiSummarySkeleton() {
  return (
    <Card className="relative overflow-hidden p-[18px] pt-5">
      <div className="absolute inset-x-0 top-0 h-0.5 bg-brand" aria-hidden="true" />
      <Skeleton className="h-3 w-16" />
      <Skeleton className="mt-3 h-3.5 w-[92%]" />
      <Skeleton className="mt-2.5 h-3.5 w-[78%]" />
      <Skeleton className="mt-2.5 h-3.5 w-[60%]" />
    </Card>
  );
}

interface MechanicalSummaryInput {
  windowLabel: string;
  stats: Pick<GuardrailStats, 'actions_taken' | 'by_action' | 'detector_errors'>;
  hasJudge: boolean;
  offCount: number;
  checkCount: number;
  onCount: number;
  policyCount: number;
}

/** Builds the mechanical summary's prose. Exported for direct unit testing —
 * every clause's plural/singular and zero-count handling matters, and a
 * render test would only exercise one combination at a time. */
export function buildMechanicalSummary({
  windowLabel,
  stats,
  hasJudge,
  offCount,
  checkCount,
  onCount,
  policyCount,
}: MechanicalSummaryInput): string {
  const sentences: string[] = [];

  if (stats.actions_taken > 0) {
    const breakdown = actionBreakdown(stats.by_action)
      .map(({ action, count }) => `${count} ${actionOutcome(action).toLowerCase()}`)
      .join(', ');
    sentences.push(
      `In the last ${windowLabel}, checks stepped in ${stats.actions_taken} ${
        stats.actions_taken === 1 ? 'time' : 'times'
      } — ${breakdown}.`,
    );
  } else {
    sentences.push(`In the last ${windowLabel}, nothing needed a check to step in.`);
  }

  // Without a judge every deep check errors on every reply — a "couldn't
  // run" clause would be noise, not information (same reasoning as
  // ActivityFeed's error-hiding and RecentActivity's "Couldn't run" tile).
  if (hasJudge && stats.detector_errors > 0) {
    sentences.push(
      `${stats.detector_errors} ${stats.detector_errors === 1 ? 'check' : 'checks'} couldn’t run.`,
    );
  }

  if (offCount > 0) {
    sentences.push(offCount === 1 ? 'One check is switched off.' : `${offCount} checks are switched off.`);
  }

  sentences.push(
    `You have ${policyCount} written ${policyCount === 1 ? 'rule' : 'rules'} and ${checkCount} automatic ${
      checkCount === 1 ? 'check' : 'checks'
    }, ${onCount} of them on.`,
  );

  return sentences.join(' ');
}
