/**
 * Ask's readiness, asked when it opens (`GET /api/assistant/readiness`). When
 * the model Ask would use cannot work, a "Pick a model" card takes the
 * composer's place, so the first message does not fail. Picking pins Ask's own
 * model (`PATCH /api/assistant`), which any member may do for themselves; the
 * workspace default is left to whoever manages Models.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ShieldAlert, TriangleAlert } from 'lucide-react';
import { useEffect } from 'react';
import { Link, useInRouterContext } from 'react-router';

import { Button } from '../components/ui';
import { getAssistantReadiness, patchAssistant, type AskReadiness } from '../lib/api/assistant';

export const READINESS_KEY = ['assistant-readiness'] as const;

/** Readiness, refreshed whenever Ask opens and after a failed turn. A failed
 *  fetch is not "not ready": Ask stays usable and the run says what went wrong. */
export function useAskReadiness(turnFailed: boolean) {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: READINESS_KEY, queryFn: getAssistantReadiness, staleTime: 0 });
  useEffect(() => {
    if (turnFailed) void queryClient.invalidateQueries({ queryKey: READINESS_KEY });
  }, [turnFailed, queryClient]);
  return { readiness: query.data ?? null, blocked: query.data?.ready === false };
}

const TITLES: Record<AskReadiness['chat']['status'], string> = {
  ok: '',
  no_model: 'Ask needs a model first',
  missing_profile: 'Ask’s model is gone',
  missing_credential: 'Ask’s model has no key',
  failing: 'Ask’s model is refusing requests',
};

function PageLink({ to, children }: { to: string; children: string }) {
  const inRouter = useInRouterContext();
  const className = 'text-sm font-medium text-brand-ink hover:underline';
  return inRouter ? (
    <Link to={to} className={className}>
      {children}
    </Link>
  ) : (
    <a href={to} className={className}>
      {children}
    </a>
  );
}

export function AskSetupCard({ readiness }: { readiness: AskReadiness }) {
  const queryClient = useQueryClient();
  const pick = useMutation({
    mutationFn: (name: string) => patchAssistant({ model_profile: name }),
    onSuccess: async (assistant) => {
      queryClient.setQueryData(['assistant'], assistant);
      await queryClient.invalidateQueries({ queryKey: READINESS_KEY });
    },
  });
  const { chat, choices } = readiness;

  return (
    <section
      role="region"
      aria-label="Set up Ask"
      className="rounded-xl border border-line bg-surface p-4 text-sm shadow-pop"
    >
      <h3 className="flex items-center gap-2 font-medium text-ink">
        <TriangleAlert className="size-4 shrink-0 text-warn-ink" aria-hidden />
        {TITLES[chat.status]}
      </h3>
      {chat.message && <p className="mt-1.5 text-ink-2">{chat.message}</p>}
      {choices.length > 0 ? (
        <>
          <p className="mt-3 text-ink-2">Pick a model Ask can use:</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {choices.slice(0, 4).map((choice) => (
              <Button
                key={choice.name}
                size="sm"
                variant="secondary"
                disabled={pick.isPending}
                title={`${choice.provider} · ${choice.model}`}
                onClick={() => pick.mutate(choice.name)}
              >
                Use “{choice.name}”
              </Button>
            ))}
          </div>
        </>
      ) : (
        <p className="mt-3 text-ink-2">No model with a key is set up yet.</p>
      )}
      {pick.isError && (
        <p role="alert" className="mt-2 text-danger-ink">
          {pick.error instanceof Error ? pick.error.message : 'That model could not be picked.'}
        </p>
      )}
      <div className="mt-3">
        <PageLink to="/models">Open Models →</PageLink>
      </div>
    </section>
  );
}

/** Ask runs without moderation, but says so when its judge cannot run. */
export function ModerationNote({ readiness }: { readiness: AskReadiness | null }) {
  const status = readiness?.moderation.status;
  if (status !== 'missing_profile' && status !== 'missing_credential') return null;
  return (
    <p className="mb-2 flex items-start gap-1.5 px-1 text-xs text-warn-ink">
      <ShieldAlert className="mt-px size-3.5 shrink-0" aria-hidden />
      <span>
        Moderation is off: {readiness?.moderation.message} <PageLink to="/trust">Fix on Trust</PageLink>
      </span>
    </p>
  );
}
