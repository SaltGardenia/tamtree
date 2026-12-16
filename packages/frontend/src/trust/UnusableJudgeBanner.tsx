/**
 * The gap `SetupBanner` deliberately leaves open.
 * `SetupBanner` disappears the moment a profile name is set — but a set
 * profile can still be a `fake` provider (the dev seed's `FakeModel (dev)`,
 * `seed.py:47`) or point at a profile that's since been deleted, and either
 * way the four deep checks can't produce a real verdict (`_judge`,
 * `packages/guardrails/tamtree_guardrails/judges.py`, raises on exactly
 * this). Nothing told the workspace owner that before this — the only trace
 * was a "checks couldn't run" line buried in a run timeline. Shares the
 * `guardrail-judge-profile`/`models` query keys with `SetupBanner`/
 * `JudgeModelBar`, so mounting this costs no extra round trip.
 */

import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';

import { getJudgeProfile, judgeUnusable } from '../lib/api/guardrails';
import { listModelProfiles } from '../lib/api/models';

export function UnusableJudgeBanner() {
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });

  // Loading, a failed fetch (stay quiet rather than misreport), or
  // SetupBanner's own case (no profile set) all fall through to nothing here.
  if (judge.isLoading || models.isLoading || judge.isError || models.isError) return null;
  const profileName = judge.data?.profile_name ?? null;
  if (!profileName) return null;

  const profiles = models.data?.items ?? [];
  if (!judgeUnusable(profileName, profiles)) return null;
  const matched = profiles.find((profile) => profile.name === profileName);

  return (
    <div className="flex items-start gap-3 rounded bg-danger-soft px-4 py-3.5">
      <span aria-hidden className="mt-0.5 text-lg text-danger-ink">
        ▲
      </span>
      <div>
        <p className="text-sm font-medium text-ink">
          {matched
            ? `Your AI reviewer, "${profileName}", is a test model — it can’t actually review replies.`
            : `Your AI reviewer, "${profileName}", no longer exists.`}
        </p>
        <p className="mt-0.5 text-sm text-ink-2">
          The four deeper checks (prompt-trick review, inappropriate content, grounding, policy
          compliance) will report errors instead of real verdicts until you pick a working model.{' '}
          <Link to="/models" className="text-brand-ink hover:underline">
            Change reviewer model →
          </Link>
        </p>
      </div>
    </div>
  );
}
