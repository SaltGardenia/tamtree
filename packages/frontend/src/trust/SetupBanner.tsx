/**
 * The judge-model gap, fixed at the top with one click. Only renders
 * while no judge profile is set — the four deep checks (prompt-trick review,
 * inappropriate content, grounding, policy compliance) can't run without one,
 * but the four instant checks are unaffected and keep working regardless.
 * Once a judge is set this disappears for good; there's no re-nagging.
 *
 * It is the shared `Notice` at `warn`, not a red box with a ▲: four checks
 * are waiting and four are running, which is "degraded, look when you can",
 * not "broken or unsafe, act now" (`Notice`'s own tone rule). The red alarm
 * tone on a setup prompt read as an outage.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';

import { Button, Notice } from '../components/ui';
import { ProfileSelect } from '../components/models/ProfileSelect';
import { getJudgeProfile, putJudgeProfile } from '../lib/api/guardrails';
import { listModelProfiles } from '../lib/api/models';

export function SetupBanner() {
  const queryClient = useQueryClient();
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  const [choosing, setChoosing] = useState(false);

  const save = useMutation({
    mutationFn: (profileName: string) => putJudgeProfile(profileName),
    onSuccess: () => {
      setChoosing(false);
      void queryClient.invalidateQueries({ queryKey: ['guardrail-judge-profile'] });
    },
  });

  // Still loading, or already set: this banner has nothing to fix.
  if (judge.isLoading || judge.data?.profile_name) return null;

  // The query itself failed (network/500) — `judge.data` is undefined here
  // too, but that must not be read as "no judge configured": one may well be
  // set and this banner would be lying about it.
  if (judge.isError) {
    return <Notice tone="error" title="Couldn’t check your AI reviewer setup. Refresh to try again." />;
  }

  const profiles = models.data?.items ?? [];
  // Only an explicit default earns the one-click button — falling back to
  // "whichever profile sorts first" would silently pick for the workspace.
  const defaultProfile = profiles.find((profile) => profile.is_default) ?? null;

  return (
    <Notice
      tone="warn"
      title="Your AI reviewer isn’t set up yet."
      actions={
        <>
          {profiles.length === 0 && !models.isLoading ? (
            <Link to="/models" className="text-sm text-brand-ink hover:underline">
              Add a model profile →
            </Link>
          ) : choosing ? (
            <ProfileSelect
              value=""
              onChange={(name) => save.mutate(name)}
              profiles={models.data?.items}
              modality="chat"
              ariaLabel="Choose a judge model"
              placeholder="Choose a model"
              className="w-[200px]"
              disabled={save.isPending}
            />
          ) : (
            <>
              {defaultProfile && (
                <Button
                  size="sm"
                  disabled={save.isPending}
                  onClick={() => save.mutate(defaultProfile.name)}
                >
                  {save.isPending ? 'Setting…' : `Use “${defaultProfile.name}”`}
                </Button>
              )}
              <button
                type="button"
                className="text-sm text-ink-2 hover:text-ink"
                onClick={() => setChoosing(true)}
              >
                Choose another →
              </button>
            </>
          )}
          {save.isError && (
            <span className="text-sm text-danger-ink">
              {save.error instanceof Error ? save.error.message : 'Something went wrong.'}
            </span>
          )}
        </>
      }
    >
      Four deeper checks wait for a model to review replies. The four instant checks are running.
    </Notice>
  );
}
