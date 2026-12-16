/**
 * A builder's thumb and note on a turn,
 * under its reply in the transcript. Kept in `feedback` as `source = 'studio'`
 * with its author, so the Feedback page can tell it from an end user's; it
 * never seeds an eval case (P2-a: a case is saved on purpose).
 *
 * Feedback is append-only: changing a thumb, or adding a note, writes a new
 * row, and the newest row is the turn's rating, whoever left it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ThumbsDown, ThumbsUp } from 'lucide-react';
import { useState } from 'react';

import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { leaveRunFeedback, listRunFeedback, runFeedbackKey } from '../../lib/api/feedback';
import { cn } from '../../lib/ui/utils';

const UP = 5;
const DOWN = 1;

export function TurnRating({ runId }: { runId: string }) {
  const client = useQueryClient();
  const feedback = useQuery({ queryKey: runFeedbackKey(runId), queryFn: () => listRunFeedback(runId) });
  const newest = feedback.data?.items?.[0] ?? null;
  const thumb = newest === null ? null : newest.rating >= 4 ? 'up' : newest.rating <= 2 ? 'down' : null;
  const [noting, setNoting] = useState(false);
  const [note, setNote] = useState('');

  const leave = useMutation({
    mutationFn: (body: { rating: number; comment?: string }) => leaveRunFeedback(runId, body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: runFeedbackKey(runId) });
      // The Conversations table counts each turn's newest thumb.
      void client.invalidateQueries({ queryKey: ['editor-runs'] });
    },
  });

  const rate = (rating: number) => {
    leave.mutate({ rating });
    setNoting(true);
  };
  const saveNote = () => {
    const rating = newest?.rating ?? (thumb === 'down' ? DOWN : UP);
    leave.mutate(
      { rating, comment: note.trim() },
      {
        onSuccess: () => {
          setNoting(false);
          setNote('');
        },
      },
    );
  };

  return (
    // Two thumbs sit at the end of the turn's strip; once there is a note to
    // show, or one being written, the rating needs the line to itself.
    <div
      className={cn(noting || newest !== null ? 'w-full' : 'shrink-0')}
      data-testid="turn-rating"
    >
      <div className="flex items-center gap-1 text-xs text-ink-3">
        <Button
          variant="icon"
          size="sm"
          aria-label="Good reply"
          title="Good reply"
          aria-pressed={thumb === 'up'}
          className={cn(thumb === 'up' && 'text-good-ink')}
          icon={<ThumbsUp className="h-3.5 w-3.5" aria-hidden />}
          disabled={leave.isPending}
          onClick={() => rate(UP)}
        />
        <Button
          variant="icon"
          size="sm"
          aria-label="Bad reply"
          title="Bad reply"
          aria-pressed={thumb === 'down'}
          className={cn(thumb === 'down' && 'text-danger-ink')}
          icon={<ThumbsDown className="h-3.5 w-3.5" aria-hidden />}
          disabled={leave.isPending}
          onClick={() => rate(DOWN)}
        />
        {newest?.comment && !noting && (
          <span className="min-w-0 truncate" title={newest.comment}>
            “{newest.comment}”
          </span>
        )}
        {newest !== null && !noting && (
          <button
            type="button"
            className="shrink-0 font-semibold text-brand-ink hover:underline"
            onClick={() => setNoting(true)}
          >
            {newest.comment ? 'Change note' : 'Add a note'}
          </button>
        )}
      </div>
      {noting && (
        <form
          className="mt-1 flex items-center gap-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (note.trim()) saveNote();
          }}
        >
          <Input
            aria-label="Note on this reply"
            placeholder="What was wrong, or right, with this reply?"
            value={note}
            maxLength={10_000}
            onChange={(event) => setNote(event.target.value)}
            className="h-7 text-xs"
          />
          <Button type="submit" size="sm" variant="secondary" disabled={!note.trim() || leave.isPending}>
            Save
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setNoting(false)}>
            Skip
          </Button>
        </form>
      )}
      {leave.isError && (
        <p role="alert" className="mt-1 text-xs text-danger-ink">
          Couldn’t save the rating: {leave.error instanceof Error ? leave.error.message : 'try again'}
        </p>
      )}
    </div>
  );
}
