/**
 * "Try on the draft". Re-runs this turn
 * against the flow's current draft — its message, with the conversation's
 * earlier turns replayed ahead of it — and sets the draft's reply beside
 * the one the turn gave. Simulated: tools that change things are mocked. The
 * try is scratch work: no run list shows it, and this panel finds it again
 * through the turn (`/api/runs/{id}/tries`).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FlaskConical } from 'lucide-react';
import { Link } from 'react-router';

import { Button } from '../ui/button';
import { AssistantBubble } from '../../editor/chat/ChatBubbles';
import { isRunInFlight } from '../../editor/run/use-editor-run';
import { getRunEvents, getRunOutput, listTurnTries, tryTurnOnDraft } from '../../lib/api/flows';
import { turnReply, turnTree } from './step-tree';

const POLL_MS = 3_000;

export const turnTriesKey = (runId: string) => ['turn-tries', runId] as const;

export function TryOnDraft({ runId, reply }: { runId: string; reply: string | null }) {
  const client = useQueryClient();
  const tries = useQuery({
    queryKey: turnTriesKey(runId),
    queryFn: () => listTurnTries(runId),
    refetchInterval: (query) =>
      isRunInFlight(query.state.data?.items?.[0]?.status) ? POLL_MS : false,
  });
  const latest = tries.data?.items?.[0] ?? null;
  const running = latest !== null && isRunInFlight(latest.status);

  const events = useQuery({
    queryKey: ['run-events', latest?.id],
    queryFn: () => getRunEvents(latest!.id),
    enabled: latest !== null,
    refetchInterval: running ? POLL_MS : false,
  });
  const said = events.data ? turnReply(turnTree(events.data.items)) : null;
  const output = useQuery({
    queryKey: ['run-output', latest?.id],
    queryFn: () => getRunOutput(latest!.id),
    enabled: latest?.status === 'succeeded' && said === null,
  });
  const answer = output.data?.ports?.main?.[0]?.json?.answer;
  const draftReply = said ?? (typeof answer === 'string' && answer ? answer : null);

  const start = useMutation({
    mutationFn: () => tryTurnOnDraft(runId),
    onSuccess: () => client.invalidateQueries({ queryKey: turnTriesKey(runId) }),
  });

  return (
    <section className="mt-4 border-t border-line pt-3" data-testid="try-on-draft" aria-label="Try on the draft">
      <div className="flex items-center gap-2">
        <p className="min-w-0 flex-1 text-xs text-ink-3">
          Ask the draft this turn’s message, after the turns before it. Tools that change things are simulated.
        </p>
        <Button
          variant="secondary"
          size="sm"
          icon={<FlaskConical className="h-4 w-4" aria-hidden />}
          disabled={start.isPending || running}
          onClick={() => start.mutate()}
        >
          {latest ? 'Try again' : 'Try on the draft'}
        </Button>
      </div>
      {start.isError && (
        <p role="alert" className="mt-1.5 text-xs text-danger-ink">
          Couldn’t try this turn: {start.error instanceof Error ? start.error.message : 'try again'}
        </p>
      )}
      {latest && (
        <div className="mt-3 grid grid-cols-2 gap-3" data-testid="try-side-by-side">
          <div className="min-w-0">
            <p className="mb-1 text-xs font-semibold text-ink-3">This turn</p>
            {reply ? (
              <div className="flex flex-col">
                <AssistantBubble content={reply} />
              </div>
            ) : (
              <p className="text-sm text-ink-3">This turn ended without a reply.</p>
            )}
          </div>
          <div className="min-w-0" data-testid="try-draft-reply">
            <p className="mb-1 flex items-center gap-2 text-xs font-semibold text-ink-3">
              On the draft
              <Link to={`/runs/${latest.id}`} className="font-normal text-brand-ink hover:underline">
                Open the try
              </Link>
            </p>
            {running ? (
              <p className="text-sm text-ink-3">The draft is working on it…</p>
            ) : draftReply ? (
              <div className="flex flex-col">
                <AssistantBubble content={draftReply} />
              </div>
            ) : (
              <p className="text-sm text-ink-3">
                {latest.status === 'succeeded' ? 'The draft gave no reply.' : `The try ${latest.status}.`}
              </p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
