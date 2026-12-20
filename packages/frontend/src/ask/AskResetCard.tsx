/**
 * Reset Ask, in place of deleting it: Ask's workflow is Tamtree's to keep, so
 * the person starts over instead. Settings go back to the defaults and every
 * agent forgets its earlier work with them; topics stay unless they ask.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { RotateCcw } from 'lucide-react';
import { useState, type ReactNode } from 'react';

import { resetAssistant, type AssistantResetResult } from '../lib/api/assistant';
import { Button } from '../components/ui';
import { TOPICS_KEY } from './AskTopicMenu';

export interface AskResetCardProps {
  onDone: (result: AssistantResetResult) => void;
  onCancel: () => void;
}

export function AskResetCard({ onDone, onCancel }: AskResetCardProps) {
  const queryClient = useQueryClient();
  const [clearTopics, setClearTopics] = useState(false);
  const reset = useMutation({
    mutationFn: () => resetAssistant({ clear_topics: clearTopics }),
    onSuccess: async (result) => {
      queryClient.setQueryData(['assistant'], result.assistant);
      await queryClient.invalidateQueries({ queryKey: TOPICS_KEY });
      onDone(result);
    },
  });

  return (
    <section
      role="dialog"
      aria-label="Reset Ask"
      className="rounded-xl border border-line bg-surface p-4 text-sm shadow-pop"
    >
      <h3 className="flex items-center gap-2 font-medium text-ink">
        <RotateCcw className="size-4 text-ink-3" aria-hidden /> Start Ask over?
      </h3>
      <p className="mt-1.5 text-ink-2">
        Ask's settings go back to the defaults, and your agents forget what they did with you
        before. Your workflows, agents and runs are not touched.
      </p>
      <label className="mt-3 flex items-center gap-2 text-ink">
        <input
          type="checkbox"
          checked={clearTopics}
          onChange={(event) => setClearTopics(event.target.checked)}
        />
        Also delete my topics
      </label>
      {reset.isError && (
        <p role="alert" className="mt-2 text-danger-ink">
          {reset.error instanceof Error ? reset.error.message : 'Ask could not be reset.'}
        </p>
      )}
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button
          variant={clearTopics ? 'danger' : 'primary'}
          loading={reset.isPending}
          onClick={() => reset.mutate()}
        >
          Reset Ask
        </Button>
      </div>
    </section>
  );
}

/** Reset's place in the chat: the card while it is open, then a line saying
 *  what happened until the next message (`clearNotice`). */
export function useAskReset(startFresh: () => void): {
  open: () => void;
  clearNotice: () => void;
  panel: ReactNode;
} {
  const [shown, setShown] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const panel = (
    <>
      {notice && <p className="mt-3 text-sm text-ink-2">{notice}</p>}
      {shown && (
        <div className="mt-4">
          <AskResetCard
            onCancel={() => setShown(false)}
            onDone={(result) => {
              setShown(false);
              startFresh();
              setNotice(
                result.topics_deleted
                  ? `Ask starts over. ${result.topics_deleted === 1 ? '1 topic' : `${result.topics_deleted} topics`} deleted.`
                  : 'Ask starts over. Your topics are still in the topic menu.',
              );
            }}
          />
        </div>
      )}
    </>
  );
  return { open: () => setShown(true), clearNotice: () => setNotice(null), panel };
}
