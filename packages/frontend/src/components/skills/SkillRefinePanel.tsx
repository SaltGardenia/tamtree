/**
 * "Refine with AI" — a chat that proposes a revision and never
 * applies one.
 *
 * Three properties are the whole design:
 *
 * - **Stateless server, client-held transcript.** `/api/skills/refine` gets the
 *   current document, the instruction, and whatever has been said so far; it
 *   stores none of it. There is no conversation table to leak, expire or
 *   migrate, and closing this panel is genuinely the end of the conversation.
 * - **Nothing is saved, and nothing is even applied without a press.** Each
 *   assistant turn carries a suggested document behind a "View changes" diff.
 *   Apply replaces the *draft* the editor is holding — the skill itself changes
 *   only when the user saves, and then it scans like anything else.
 * - **A suggestion knows what it was computed against.** Apply a second, older
 *   suggestion after a first and you would silently discard the first; the
 *   panel says so instead of pretending the two compose.
 *
 * The bubbles and the input bar are the crew chat's (`editor/chat/ChatBubbles`)
 * — presentation only, none of the run-stream machinery. This panel talks to one
 * request/response endpoint, not to a run.
 */

import { useMutation } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { SkillDiff } from './SkillDiff';
import { AssistantBubble, ChatInputBar, UserBubble } from '../../editor/chat/ChatBubbles';
import { diffSummary, lineDiff } from '../../lib/ui/line-diff';
import { refineSkill, trimTranscript, type RefineTurn } from '../../lib/api/skills';
import { Button, Notice, SlidePanel } from '../ui';

interface Suggestion {
  markdown: string;
  /** The draft this revision was written against. */
  baseline: string;
  state: 'open' | 'applied' | 'dismissed';
}

interface Turn {
  id: number;
  instruction: string;
  reply: string;
  suggestion: Suggestion | null;
}

export interface SkillRefinePanelProps {
  isOpen: boolean;
  onClose: () => void;
  /** The draft as it stands right now — what a revision is computed against. */
  currentMarkdown: string;
  onApply: (markdown: string) => void;
  /** Changing this clears the transcript: a conversation about one skill has
   *  nothing to say about the next. */
  resetKey: string;
  skillName?: string;
}

export function SkillRefinePanel({
  isOpen,
  onClose,
  currentMarkdown,
  onApply,
  resetKey,
  skillName,
}: SkillRefinePanelProps) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [open, setOpen] = useState<number | null>(null);

  useEffect(() => {
    setTurns([]);
    setOpen(null);
  }, [resetKey]);

  const send = useMutation({
    mutationFn: (instruction: string) =>
      refineSkill({
        current_markdown: currentMarkdown,
        instruction,
        // The server caps the transcript, and a cap it enforces with a 422
        // would end the conversation on the eleventh turn with no way back
        // short of closing the panel. Send the most recent entries instead:
        // the far end of a long refine chat is the part that still matters.
        transcript: trimTranscript(
          turns.flatMap<RefineTurn>((turn) => [
            { role: 'user', content: turn.instruction },
            { role: 'assistant', content: turn.reply },
          ]),
        ),
      }),
    onSuccess: (result, instruction) => {
      // One request is ever in flight (the input bar is disabled while pending),
      // so `turns.length` is the id this turn is about to take.
      const id = turns.length;
      setTurns((current) => [
        ...current,
        {
          id,
          instruction,
          reply: result.reply,
          suggestion:
            result.skill_markdown === currentMarkdown
              ? null
              : { markdown: result.skill_markdown, baseline: currentMarkdown, state: 'open' },
        },
      ]);
      setOpen(id);
    },
  });

  const settle = (id: number, state: 'applied' | 'dismissed') =>
    setTurns((current) =>
      current.map((turn) =>
        turn.id === id && turn.suggestion
          ? { ...turn, suggestion: { ...turn.suggestion, state } }
          : turn,
      ),
    );

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={onClose}
      title="Refine with AI"
      subtitle={
        skillName
          ? `Ask for a change to “${skillName}” — nothing is saved until you do.`
          : 'Ask for a change — nothing is saved until you do.'
      }
    >
      {turns.length === 0 && !send.isPending && (
        <p className="text-sm text-ink-3">
          Try “make the steps shorter”, “add an example of a refusal”, or “say when not to use
          this”. Every reply comes back as a suggested document you can look at before it touches
          your draft.
        </p>
      )}

      <div className="flex flex-col gap-4">
        {turns.map((turn) => {
          const suggestion = turn.suggestion;
          return (
            <div key={turn.id} className="flex flex-col gap-2.5">
              <div className="flex flex-col">
                <UserBubble content={turn.instruction} />
              </div>
              <div className="flex flex-col gap-2">
                <AssistantBubble content={turn.reply} />
                {suggestion === null ? (
                  <p className="text-sm text-ink-3">
                    That came back identical to your draft — nothing to apply.
                  </p>
                ) : suggestion.state === 'applied' ? (
                  <p className="text-sm text-good-ink">
                    Applied to your draft. Save when you’re happy with it.
                  </p>
                ) : suggestion.state === 'dismissed' ? (
                  <p className="text-sm text-ink-3">Dismissed.</p>
                ) : (
                  <SuggestionCard
                    suggestion={suggestion}
                    current={currentMarkdown}
                    expanded={open === turn.id}
                    onToggle={() => setOpen((value) => (value === turn.id ? null : turn.id))}
                    onApply={() => {
                      onApply(suggestion.markdown);
                      settle(turn.id, 'applied');
                    }}
                    onDismiss={() => settle(turn.id, 'dismissed')}
                  />
                )}
              </div>
            </div>
          );
        })}
      </div>

      {send.isError && (
        <Notice className="mt-4" tone="error" title="That didn’t work">
          {send.error instanceof Error ? send.error.message : 'Something went wrong.'}
        </Notice>
      )}

      <ChatInputBar
        enabled={!send.isPending}
        pending={send.isPending}
        placeholder="What should change?"
        onSend={(instruction) => send.mutate(instruction)}
      />
    </SlidePanel>
  );
}

function SuggestionCard({
  suggestion,
  current,
  expanded,
  onToggle,
  onApply,
  onDismiss,
}: {
  suggestion: Suggestion;
  current: string;
  expanded: boolean;
  onToggle: () => void;
  onApply: () => void;
  onDismiss: () => void;
}) {
  /* The draft may have moved since this suggestion was written — the user
     applied an earlier one, or typed in the editor behind the panel. Applying
     would then quietly throw those changes away, so say so first. */
  const stale = suggestion.baseline !== current;
  return (
    <div className="rounded-md border border-line bg-surface-2 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-semibold text-ink-2">
          Suggested revision · {diffSummary(lineDiff(suggestion.baseline, suggestion.markdown))}
        </span>
        <button
          type="button"
          onClick={onToggle}
          className="text-sm font-semibold text-brand-ink hover:underline"
        >
          {expanded ? 'Hide changes' : 'View changes'}
        </button>
      </div>
      {expanded && (
        <SkillDiff
          className="mt-2.5"
          showSummary={false}
          before={suggestion.baseline}
          after={suggestion.markdown}
        />
      )}
      {stale && (
        <p className="mt-2.5 text-sm text-warn-ink">
          Your draft has changed since this was written — applying it replaces the draft with this
          version.
        </p>
      )}
      <div className="mt-3 flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={onDismiss}>
          Dismiss
        </Button>
        <Button size="sm" onClick={onApply}>
          Apply
        </Button>
      </div>
    </div>
  );
}
