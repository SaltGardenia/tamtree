/**
 * Trust page's persistent judge-model indicator, sitting above `AiSummary`.
 * Unlike `SetupBanner` — which nags once and disappears for good the moment
 * a judge is set — this stays visible always, so "which model is reviewing
 * my replies" is never a one-time fact you have to remember. Shares the
 * `guardrail-judge-profile`/`models` query keys with `SetupBanner`/`AiSummary`,
 * so mounting this costs no extra network round trip.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Pencil } from 'lucide-react';

import { ProfileSelect } from '../components/models/ProfileSelect';
import { getJudgeProfile, putJudgeProfile } from '../lib/api/guardrails';
import { providerLabel } from '../lib/model-providers';
import { listModelProfiles } from '../lib/api/models';

export function JudgeModelBar() {
  const queryClient = useQueryClient();
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  const [editing, setEditing] = useState(false);

  const save = useMutation({
    mutationFn: (profileName: string) => putJudgeProfile(profileName),
    onSuccess: () => {
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ['guardrail-judge-profile'] });
    },
  });

  if (judge.isLoading || models.isLoading) {
    return <div className="h-[13px] w-52 animate-pulse rounded bg-line" aria-hidden="true" />;
  }

  // Same lesson as SetupBanner: a failed fetch is not "no judge configured"
  // — stay quiet rather than misreport it (SetupBanner/AiSummary already
  // surface a load failure of their own).
  if (judge.isError) return null;

  const profileName = judge.data?.profile_name ?? null;
  const matched = profileName ? (models.data?.items.find((item) => item.name === profileName) ?? null) : null;

  return (
    <div className="flex items-center gap-1.5 text-sm text-ink-2">
      {editing ? (
        <>
          {/* Chat only. This list was every modality, so an embedding profile
              was offered as a model to review replies with — it cannot do that,
              and the failure lands at the provider as an error nobody can act
              on. No collections: `putJudgeProfile` stores a name that resolves
              through `resolve_profile`, which cannot hold a slug. */}
          <ProfileSelect
            value={profileName ?? ''}
            onChange={(name) => save.mutate(name)}
            profiles={models.data?.items}
            modality="chat"
            ariaLabel="Choose a reviewer model"
            placeholder={profileName ?? 'Choose a model'}
            className="w-[220px]"
            disabled={save.isPending}
          />
          <button
            type="button"
            className="text-sm text-ink-3 hover:text-ink"
            onClick={() => setEditing(false)}
            disabled={save.isPending}
          >
            Cancel
          </button>
        </>
      ) : (
        <>
          <span>
            Reviewed by{' '}
            <span className="font-semibold text-ink">{profileName ?? 'no reviewer set'}</span>
            {matched && (
              <span className="text-ink-3">
                {' '}
                · {providerLabel(matched.provider)} · {matched.model}
              </span>
            )}
          </span>
          <button
            type="button"
            aria-label="Change reviewer model"
            className="text-ink-3 hover:text-ink"
            onClick={() => setEditing(true)}
          >
            <Pencil className="h-3.5 w-3.5" aria-hidden />
          </button>
        </>
      )}
      {save.isError && (
        <span className="text-sm text-danger-ink">
          {save.error instanceof Error ? save.error.message : 'Something went wrong.'}
        </span>
      )}
    </div>
  );
}
