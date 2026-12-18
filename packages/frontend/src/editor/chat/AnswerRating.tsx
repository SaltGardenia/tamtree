/**
 * Thumbs up or down on one of Ask's answers. The thumb rates the turn (run)
 * that wrote the answer, through the same feedback route as the editor's
 * `TurnRating`: append-only, so changing your mind writes a new row, and the
 * newest row is the turn's rating.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ThumbsDown, ThumbsUp } from 'lucide-react';

import { leaveRunFeedback, listRunFeedback, runFeedbackKey } from '../../lib/api/feedback';
import { cn } from '../../lib/ui/utils';

const UP = 5;
const DOWN = 1;

export function AnswerRating({ runId, buttonClass }: { runId: string; buttonClass: string }) {
  const client = useQueryClient();
  const feedback = useQuery({
    queryKey: runFeedbackKey(runId),
    queryFn: () => listRunFeedback(runId),
    staleTime: Infinity,
  });
  const newest = feedback.data?.items?.[0]?.rating ?? null;
  const thumb = newest === null ? null : newest >= 4 ? 'up' : newest <= 2 ? 'down' : null;
  const leave = useMutation({
    mutationFn: (rating: number) => leaveRunFeedback(runId, { rating }),
    onSuccess: (item) =>
      client.setQueryData(runFeedbackKey(runId), (was: { items: typeof item[] } | undefined) => ({
        items: [item, ...(was?.items ?? [])],
      })),
  });
  // While the request is out, show the thumb that was pressed.
  const shown = leave.isPending ? (leave.variables === UP ? 'up' : 'down') : thumb;

  return (
    <>
      <button
        type="button"
        className={cn(buttonClass, shown === 'up' && 'text-good-ink')}
        aria-label="Good answer"
        title="Good answer"
        aria-pressed={shown === 'up'}
        disabled={leave.isPending}
        onClick={() => leave.mutate(UP)}
      >
        <ThumbsUp className="size-3.5" aria-hidden />
      </button>
      <button
        type="button"
        className={cn(buttonClass, shown === 'down' && 'text-danger-ink')}
        aria-label="Bad answer"
        title="Bad answer"
        aria-pressed={shown === 'down'}
        disabled={leave.isPending}
        onClick={() => leave.mutate(DOWN)}
      >
        <ThumbsDown className="size-3.5" aria-hidden />
      </button>
    </>
  );
}
