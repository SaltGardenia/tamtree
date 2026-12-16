/**
 * Runs the real `policy_compliance` detector against a pasted reply.
 * Skippable — "Save rule" in the wizard footer never depends on this having
 * run. 409 `judge_not_configured` gets the same one-click default flow as
 * `SetupBanner`, since it's the identical gap.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { Badge, Button, Field, Textarea, type BadgeTone } from '../../components/ui';
import { ProfileSelect } from '../../components/models/ProfileSelect';
import { ApiError } from '../../lib/api/api';
import { actionOutcome, putJudgeProfile } from '../../lib/api/guardrails';
import { listModelProfiles } from '../../lib/api/models';
import { previewPolicy, type PolicyPreviewOut } from '../../lib/api/trust';
import type { RuleForm } from './AddRuleWizard';

export function TestRuleStep({
  form,
  sampleReply,
  onSampleReplyChange,
}: {
  form: RuleForm;
  sampleReply: string;
  onSampleReplyChange: (value: string) => void;
}) {
  const queryClient = useQueryClient();
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  const [choosing, setChoosing] = useState(false);

  const test = useMutation({
    mutationFn: () =>
      previewPolicy({
        name: form.name.trim() || 'Untitled rule',
        content_md: form.contentMd.trim(),
        enforcement: form.enforcement,
        sample_reply: sampleReply.trim(),
      }),
  });

  const setJudge = useMutation({
    mutationFn: (profileName: string) => putJudgeProfile(profileName),
    onSuccess: () => {
      setChoosing(false);
      void queryClient.invalidateQueries({ queryKey: ['guardrail-judge-profile'] });
      test.mutate();
    },
  });

  const needsJudge = test.error instanceof ApiError && test.error.code === 'judge_not_configured';
  const otherError = test.isError && !needsJudge;
  const profiles = models.data?.items ?? [];
  const defaultProfile = profiles.find((profile) => profile.is_default) ?? null;

  return (
    <div className="grid gap-4">
      <Field htmlFor="wizard-sample-reply" label="Sample reply to test against">
        {(field) => (
          <Textarea
            {...field}
            rows={4}
            placeholder="Paste a reply your AI might send — we’ll check it against the rule you just wrote."
            value={sampleReply}
            onChange={(event) => onSampleReplyChange(event.target.value)}
          />
        )}
      </Field>

      <div className="flex items-center gap-3">
        <Button
          type="button"
          variant="secondary"
          onClick={() => test.mutate()}
          disabled={sampleReply.trim() === '' || test.isPending}
          loading={test.isPending}
        >
          Run test
        </Button>
        <p className="text-sm text-ink-3">Optional — you can save without testing.</p>
      </div>

      {test.isSuccess && <ResultCard result={test.data} />}

      {needsJudge && (
        <div className="rounded bg-danger-soft px-3.5 py-3">
          <p className="text-sm font-medium text-ink">Set up a judge model to test this rule.</p>
          <p className="mt-0.5 text-sm text-ink-2">
            You can still save the rule without testing it.
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            {profiles.length === 0 && !models.isLoading ? (
              <span className="text-sm text-ink-3">Add a model profile in Settings first.</span>
            ) : choosing ? (
              <ProfileSelect
                value=""
                onChange={(name) => setJudge.mutate(name)}
                profiles={models.data?.items}
                modality="chat"
                ariaLabel="Choose a judge model"
                placeholder="Choose a model"
                className="w-[200px]"
                disabled={setJudge.isPending}
              />
            ) : (
              <>
                {defaultProfile && (
                  <Button
                    size="sm"
                    disabled={setJudge.isPending}
                    onClick={() => setJudge.mutate(defaultProfile.name)}
                  >
                    {setJudge.isPending ? 'Setting…' : `Use “${defaultProfile.name}”`}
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
          </div>
        </div>
      )}

      {otherError && (
        <p className="text-sm text-danger-ink">
          {test.error instanceof Error ? test.error.message : 'Something went wrong.'}
        </p>
      )}
    </div>
  );
}

function ResultCard({ result }: { result: PolicyPreviewOut }) {
  // An advisory rule can be "broken" (a reason is attached) without ever
  // blocking (advisory violation -> allow, never blocks) — that's not
  // a bug, so it gets its own tone rather than reading as a clean pass.
  const advisoryNote = !result.violated && Boolean(result.reason);
  const tone: BadgeTone = result.violated ? 'danger' : advisoryNote ? 'warn' : 'good';

  return (
    <div className="rounded border border-line bg-surface-2 px-3.5 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={tone}>{actionOutcome(result.action)}</Badge>
        <span className="text-sm text-ink-3">{Math.round(result.confidence * 100)}% confidence</span>
      </div>
      {result.reason && <p className="mt-1.5 text-sm text-ink-2">{result.reason}</p>}
      {advisoryNote && (
        <p className="mt-1.5 text-sm text-ink-3">
          This rule is advisory, so the reply isn’t blocked — it’s a nudge, not a wall.
        </p>
      )}
    </div>
  );
}
