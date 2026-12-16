/**
 * "Review update" — see what the repository would change before it
 * changes anything.
 *
 * The listing's "Update available" chip comes from `check-upstream`, which is
 * repo-level: the repository moved, not necessarily *this file*. This dialog is
 * the file-level truth, and it costs a clone, which is why it happens when the
 * user asks rather than in the background. `preview-update` writes nothing.
 *
 * Importing is the ordinary funnel: re-fetched content is untrusted
 * every time it arrives, so the new version lands `pending` and can quarantine —
 * that is the feature working, not a failure. Attached agents keep the clean
 * version they pinned until someone attaches the new one, so a bad update costs
 * a review, not an outage. The footnote says so where the button is.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { SkillDiff } from './SkillDiff';
import { importSkillUpdate, previewSkillUpdate } from '../../lib/api/skills';
import { Button, Modal, Notice, Skeleton } from '../ui';

export function SkillUpdateReview({
  skillId,
  skillName,
  repo,
  isOpen,
  onClose,
}: {
  skillId: string;
  skillName: string;
  repo: string;
  isOpen: boolean;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [outcome, setOutcome] = useState<string | null>(null);

  const preview = useQuery({
    /* Deliberately outside the `['skills', …]` namespace: importing invalidates
       that whole prefix, and a prefix match here would spend a second clone
       re-fetching a repository the user has finished with. */
    queryKey: ['skill-upstream', skillId, 'preview'],
    queryFn: () => previewSkillUpdate(skillId),
    enabled: isOpen && outcome === null,
    staleTime: 0,
    retry: false,
  });

  const apply = useMutation({
    mutationFn: () => importSkillUpdate(skillId),
    onSuccess: (result) => {
      setOutcome(
        result.updated
          ? `Imported as v${result.skill.version} — it’s being checked now.`
          : 'Your copy already matched the repository — marked up to date.',
      );
      void queryClient.invalidateQueries({ queryKey: ['skills'] });
      void queryClient.invalidateQueries({ queryKey: ['skills', skillId, 'versions'] });
    },
  });

  const close = () => {
    setOutcome(null);
    apply.reset();
    onClose();
  };

  const unchanged = preview.data?.unchanged ?? false;

  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      maxWidth={860}
      title={`Update “${skillName}”?`}
      description={`Comparing your copy with ${repo}.`}
      footer={
        outcome ? (
          <Button onClick={close}>Done</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={close}>
              Not now
            </Button>
            <Button
              disabled={!preview.data}
              loading={apply.isPending}
              onClick={() => apply.mutate()}
            >
              {unchanged ? 'Mark as up to date' : 'Import update'}
            </Button>
          </>
        )
      }
    >
      {preview.isLoading && (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-3 w-40" />
          <Skeleton className="h-48 rounded" />
        </div>
      )}

      {preview.isError && (
        <Notice tone="error" title="Couldn’t read the repository">
          {preview.error instanceof Error
            ? preview.error.message
            : 'Something went wrong fetching the upstream copy.'}
        </Notice>
      )}

      {preview.data && !outcome && (
        <div className="flex flex-col gap-4">
          {unchanged ? (
            <Notice tone="success" title="Your copy matches the latest">
              The repository moved, but this skill’s file did not. Marking it up to date clears the
              alert without creating a version.
            </Notice>
          ) : (
            <Notice tone="warn" title="Importing creates a new version, and re-runs the check">
              Upstream content is treated as untrusted every time it arrives, so the new version is
              scanned before any agent can attach it — and it can be blocked. Agents keep the
              version they already pinned until you attach the new one.
            </Notice>
          )}
          <SkillDiff before={preview.data.current_md} after={preview.data.upstream_md} />
          {preview.data.upstream_commit && (
            <p className="text-sm text-ink-3">
              Upstream commit{' '}
              <code className="font-mono">{preview.data.upstream_commit.slice(0, 10)}</code>
            </p>
          )}
        </div>
      )}

      {apply.isError && (
        <Notice className="mt-4" tone="error" title="That update didn’t land">
          {apply.error instanceof Error ? apply.error.message : 'Something went wrong.'}
        </Notice>
      )}

      {outcome && (
        <Notice tone="success" title={outcome}>
          {apply.data?.updated
            ? 'It will show as “Checked” once the safety check passes. Attach the new version on each agent that should use it.'
            : 'Nothing changed in your copy.'}
        </Notice>
      )}
    </Modal>
  );
}
