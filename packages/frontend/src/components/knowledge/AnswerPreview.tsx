/**
 * Knowledge indexing 4.6: "Answer with…" — what an agent would say from this
 * search.
 *
 * The Test tab shows which passages a question finds; this shows what a model
 * makes of them. The same search runs again with a chat model of the editor's
 * choosing, its passages numbered as an agent is shown them, and the answer
 * comes back citing them as [n]. Each citation names its passage, so a wrong
 * answer can be traced to the passage it came from, or to the one that
 * should have been found and wasn't. Editors only: it spends model tokens.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { Fragment, useState } from 'react';

import { ApiError } from '../../lib/api';
import { answerFromKnowledgeBase, type KnowledgeSearchRequest } from '../../lib/knowledge';
import { listAgents } from '../../lib/agents';
import { listModelProfiles } from '../../lib/models';
import { ProfileSelect } from '../models/ProfileSelect';
import { Markdown } from '../templates/ReadmeMarkdown';
import { PassageText } from './PassageText';
import {
  Button,
  noticeBox,
  noticeInk,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../ui';

const NO_AGENT = '__model__';

const CITATION = /\[(\d+)\]/g;

/** One run of the answer's plain text, with each `[n]` it cites marked and
 *  any number that names no passage left as written. */
function markCitations(text: string, known: Set<number>): React.ReactNode {
  const parts: React.ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(CITATION)) {
    const n = Number(match[1]);
    const at = match.index ?? 0;
    parts.push(text.slice(last, at));
    parts.push(
      known.has(n) ? (
        <sup key={`${at}-${n}`} className="font-semibold text-brand-ink">
          [{n}]
        </sup>
      ) : (
        match[0]
      ),
    );
    last = at + match[0].length;
  }
  parts.push(text.slice(last));
  return parts.map((part, index) => <Fragment key={index}>{part}</Fragment>);
}

/**
 * The answer as it reads, not as it was typed (journey review, 2026-12-13).
 * Models answer in markdown, and the raw `**Annual leave:**` and `- ` bullets
 * were printed as they came. `Markdown` builds elements from a closed AST, the
 * same renderer the crew chat uses for a model's untrusted output, so nothing
 * in the answer can put markup on the page. Citations are marked inside its
 * plain-text runs only.
 */
function Cited({ text, known }: { text: string; known: Set<number> }) {
  return (
    <Markdown
      source={text}
      className="text-sm text-ink [&_p]:my-1.5 [&_ul]:my-1.5 [&_ol]:my-1.5"
      renderText={(value) => markCitations(value, known)}
    />
  );
}

export function AnswerPreview({
  kbId,
  request,
}: {
  kbId: string;
  /** The search as the playground would run it now. */
  request: () => KnowledgeSearchRequest;
}) {
  const [profile, setProfile] = useState('');
  // 4.8: answer as one of the workspace's agents, in its voice and model.
  const [agentId, setAgentId] = useState(NO_AGENT);
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents });
  const answer = useMutation({
    mutationFn: () =>
      answerFromKnowledgeBase(kbId, {
        ...request(),
        ...(agentId === NO_AGENT ? { profile } : { agent_id: agentId }),
      }),
  });
  const known = new Set((answer.data?.citations ?? []).map((citation) => citation.n));

  return (
    <section className="mt-4 flex flex-col gap-2 rounded border border-line-2 bg-nested p-3">
      <h3 className="text-sm font-semibold text-ink">Answer with a model or an agent</h3>
      <p className="text-xs text-ink-3">
        What an agent would answer from these passages, citing them as it would. An agent answers
        with its own instructions and model; its tools are not run.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Select value={agentId} onValueChange={setAgentId}>
          <SelectTrigger aria-label="Answer as" className="w-56">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NO_AGENT}>A model</SelectItem>
            {(agents.data?.items ?? []).map((agent) => (
              <SelectItem key={agent.id} value={agent.id}>
                {agent.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {agentId === NO_AGENT && (
        <ProfileSelect
          value={profile}
          onChange={setProfile}
          profiles={models.data?.items}
          modality="chat"
          empty={{ label: 'Workspace default', isWorkspaceDefault: true }}
          ariaLabel="Answer with"
          className="w-64"
        />
        )}
        <Button
          variant="secondary"
          disabled={answer.isPending}
          onClick={() => answer.mutate()}
        >
          {answer.isPending ? 'Answering…' : 'Answer'}
        </Button>
      </div>
      {answer.isError && (
        <p className={`rounded p-2 text-sm ${noticeBox('error')} ${noticeInk('error')}`} role="alert">
          {answer.error instanceof ApiError && answer.error.message
            ? answer.error.message
            : 'Couldn’t get an answer.'}
        </p>
      )}
      {answer.data && (
        <div className="flex flex-col gap-2" data-testid="answer">
          {answer.data.agent_name && (
            <p className="text-xs text-ink-3">{answer.data.agent_name} answered:</p>
          )}
          <Cited text={answer.data.answer} known={known} />
          {answer.data.citations.length > 0 && (
            <ol className="flex flex-col gap-1.5 border-t border-line-2 pt-2">
              {answer.data.citations.map((citation) => (
                <li key={citation.n} className="text-xs text-ink-2">
                  <span className="font-semibold text-ink">[{citation.n}]</span>{' '}
                  {citation.document_title || 'Untitled document'}
                  {/* Headings drawn, not printed as `## Annual leave`. */}
                  <span className="block line-clamp-2 text-ink-3">
                    <PassageText text={citation.text} />
                  </span>
                </li>
              ))}
            </ol>
          )}
          <p className="text-xs text-ink-3">
            From {answer.data.passages} passage{answer.data.passages === 1 ? '' : 's'}
            {answer.data.citations.length === 0 && answer.data.passages > 0
              ? '; the answer cites none of them'
              : ''}
            .
          </p>
        </div>
      )}
    </section>
  );
}
