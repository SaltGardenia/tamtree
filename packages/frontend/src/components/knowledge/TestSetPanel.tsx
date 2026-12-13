/**
 * Knowledge indexing 4.7: test questions, and how well the base answers them.
 *
 * A question someone wants this knowledge base to keep answering, with the
 * document that should come back for it. Run the set to see how often that
 * document is the top result (hit rate) and how often it is in the top k
 * (recall@k), as configured, or beside a second configuration, such as dense
 * against hybrid, or re-ranking on against off. Questions can be drafted from
 * the base's own passages and kept or dropped one by one. Only the question
 * and the expected document are stored, never passage text.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Trash2 } from 'lucide-react';
import { useState } from 'react';

import { ApiError } from '../../lib/api';
import {
  addTestQuestion,
  deleteTestQuestion,
  documentLabel,
  draftTestQuestions,
  type KbDocument,
  listTestQuestions,
  RETRIEVER_MODE_LABEL,
  type RetrieverMode,
  runTestQuestions,
  type TestRun,
  type TestRunConfig,
} from '../../lib/knowledge';
import {
  Button,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Table,
  TableFrame,
  Td,
  Th,
  Tr,
  useToast,
} from '../ui';

const NONE = '__none__';
const OFF = '__off__';
const percent = (value: number | null) => (value === null ? '—' : `${Math.round(value * 100)}%`);

/** What the second configuration changes, in words, for its column. */
export function compareLabel(mode: string, rerank: string): string {
  const parts = [
    mode !== OFF ? RETRIEVER_MODE_LABEL[mode as RetrieverMode] ?? mode : '',
    rerank === 'on' ? 'Re-ranked' : rerank === 'off' ? 'Not re-ranked' : '',
  ].filter(Boolean);
  return parts.join(', ') || 'As configured';
}

export function TestSetPanel({
  kbId,
  documents,
  canManage,
}: {
  kbId: string;
  documents: KbDocument[];
  canManage: boolean;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const questions = useQuery({
    queryKey: ['kb-test-questions', kbId],
    queryFn: () => listTestQuestions(kbId),
  });
  const items = questions.data?.items ?? [];
  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ['kb-test-questions', kbId] });

  const [draft, setDraft] = useState('');
  const [expected, setExpected] = useState<string>(NONE);
  const [compareMode, setCompareMode] = useState<string>(OFF);
  const [compareRerank, setCompareRerank] = useState<string>(OFF);
  const comparing = compareMode !== OFF || compareRerank !== OFF;

  const add = useMutation({
    mutationFn: (body: { question: string; expected_document_id: string | null }) =>
      addTestQuestion(kbId, body),
    onSuccess: () => {
      invalidate();
      setDraft('');
      setExpected(NONE);
    },
    onError: (error) =>
      toast(error instanceof ApiError ? error.message : 'Couldn’t save that question.', 'error'),
  });
  const remove = useMutation({
    mutationFn: (questionId: string) => deleteTestQuestion(kbId, questionId),
    onSuccess: invalidate,
  });
  const drafts = useMutation({
    mutationFn: () => draftTestQuestions(kbId, 5),
    onError: (error) =>
      toast(error instanceof ApiError ? error.message : 'Couldn’t draft questions.', 'error'),
  });
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const run = useMutation({
    mutationFn: () => {
      const configs: TestRunConfig[] = [{ label: 'As configured' }];
      if (comparing)
        configs.push({
          label: compareLabel(compareMode, compareRerank),
          ...(compareMode !== OFF && { mode: compareMode }),
          ...(compareRerank !== OFF && { rerank: compareRerank === 'on' }),
        });
      return runTestQuestions(kbId, configs);
    },
    onError: (error) =>
      toast(error instanceof ApiError ? error.message : 'Couldn’t run the test set.', 'error'),
  });
  const runs: TestRun[] = run.data?.runs ?? [];
  const rankOf = (index: number, questionId: string) =>
    runs[index]?.results.find((result) => result.question_id === questionId);
  const scorable = items.filter((item) => item.expected_document_id !== null).length;
  const pending = (drafts.data?.cases ?? []).filter((c) => !dismissed.has(c.input));

  return (
    <section
      className="mt-6 flex flex-col gap-3 rounded border border-line-2 bg-surface p-5"
      aria-label="Test questions"
    >
      <div>
        <h2 className="text-lg font-semibold text-ink">Test questions</h2>
        <p className="mt-0.5 text-sm text-ink-2">
          Questions this knowledge base should keep answering, and the document that should come
          back for each.
        </p>
      </div>

      {canManage && (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            aria-label="New test question"
            placeholder="How many days of leave do I get?"
            className="min-w-64 flex-1"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <Select value={expected} onValueChange={setExpected}>
            <SelectTrigger aria-label="Expected document" className="w-60">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NONE}>No expected document</SelectItem>
              {documents.map((doc) => (
                <SelectItem key={doc.id} value={doc.id}>
                  {documentLabel(doc)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="secondary"
            disabled={draft.trim() === '' || add.isPending}
            onClick={() =>
              add.mutate({
                question: draft.trim(),
                expected_document_id: expected === NONE ? null : expected,
              })
            }
          >
            Add
          </Button>
          <Button variant="ghost" disabled={drafts.isPending} onClick={() => drafts.mutate()}>
            {drafts.isPending ? 'Drafting…' : 'Draft questions'}
          </Button>
        </div>
      )}

      {pending.length > 0 && (
        <ul className="flex flex-col gap-1.5 rounded border border-dashed border-line-2 p-3" aria-label="Drafted questions">
          <li className="text-xs text-ink-3">
            Drafted from this knowledge base’s own passages. Keep the ones worth asking.
          </li>
          {pending.map((proposal) => (
            <li key={proposal.input} className="flex flex-wrap items-center gap-2 text-sm">
              <span className="flex-1 text-ink">{proposal.input}</span>
              <Button
                size="sm"
                variant="secondary"
                disabled={add.isPending}
                onClick={() => {
                  add.mutate({
                    question: proposal.input,
                    expected_document_id: proposal.source_document_id,
                  });
                  setDismissed((current) => new Set(current).add(proposal.input));
                }}
              >
                Keep
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setDismissed((current) => new Set(current).add(proposal.input))}
              >
                Drop
              </Button>
            </li>
          ))}
        </ul>
      )}

      {items.length === 0 ? (
        <p className="text-sm text-ink-3">
          No test questions yet. Add the questions people ask most, or draft some from the
          documents.
        </p>
      ) : (
        <>
          {canManage && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm text-ink-2">Compare with</span>
              <Select value={compareMode} onValueChange={setCompareMode}>
                <SelectTrigger aria-label="Compare search mode" className="w-44">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={OFF}>Same search mode</SelectItem>
                  {(Object.keys(RETRIEVER_MODE_LABEL) as RetrieverMode[]).map((mode) => (
                    <SelectItem key={mode} value={mode}>
                      {RETRIEVER_MODE_LABEL[mode]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={compareRerank} onValueChange={setCompareRerank}>
                <SelectTrigger aria-label="Compare re-ranking" className="w-44">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={OFF}>Same re-ranking</SelectItem>
                  <SelectItem value="on">Re-ranked</SelectItem>
                  <SelectItem value="off">Not re-ranked</SelectItem>
                </SelectContent>
              </Select>
              <Button disabled={run.isPending || scorable === 0} onClick={() => run.mutate()}>
                {run.isPending ? 'Running…' : 'Run test set'}
              </Button>
              {scorable === 0 && (
                <span className="text-xs text-ink-3">Pick an expected document for a question to score it.</span>
              )}
            </div>
          )}

          {runs.length > 0 && (
            <div className="flex flex-wrap gap-4" data-testid="test-run-summary">
              {runs.map((result) => (
                <p key={result.label} className="text-sm text-ink-2">
                  <span className="font-medium text-ink">{result.label}:</span> top result{' '}
                  {percent(result.hit_rate)}, in the top {result.k} {percent(result.recall_at_k)}{' '}
                  <span className="text-ink-3">({result.scored} scored)</span>
                </p>
              ))}
            </div>
          )}

          <TableFrame label="Test questions">
            <Table>
              <thead>
                <tr>
                  <Th>Question</Th>
                  <Th>Expected</Th>
                  {runs.map((result) => (
                    <Th key={result.label} fit numeric>
                      {result.label}
                    </Th>
                  ))}
                  {canManage && <Th fit aria-label="Actions" />}
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <Tr key={item.id}>
                    <Td>{item.question}</Td>
                    <Td>
                      {item.expected_document_id === null ? (
                        <span className="text-ink-3">—</span>
                      ) : (
                        item.expected_document_title || (
                          <span className="text-warn-ink">Deleted document</span>
                        )
                      )}
                    </Td>
                    {runs.map((result, index) => {
                      const found = rankOf(index, item.id);
                      return (
                        <Td key={result.label} fit numeric>
                          {!found ? (
                            <span className="text-ink-3">—</span>
                          ) : found.rank === null ? (
                            <span className="text-danger-ink">Not found</span>
                          ) : found.match === 'weak' ? (
                            // Journey review #1: the right document, but nothing
                            // matched strongly, so an agent would likely guess.
                            // The server counts it as a miss; say why here.
                            <span
                              className="text-warn-ink"
                              title="Found, but only by a weak match, so it counts as a miss: an agent given only weak passages is likely to guess."
                            >
                              #{found.rank} · weak
                            </span>
                          ) : (
                            <span className={found.rank === 1 ? 'text-good-ink' : 'text-ink'}>
                              #{found.rank}
                            </span>
                          )}
                        </Td>
                      );
                    })}
                    {canManage && (
                      <Td fit numeric>
                        <Button
                          variant="icon"
                          aria-label={`Remove “${item.question}”`}
                          disabled={remove.isPending}
                          onClick={() => remove.mutate(item.id)}
                          icon={<Trash2 className="h-4 w-4" aria-hidden />}
                        />
                      </Td>
                    )}
                  </Tr>
                ))}
              </tbody>
            </Table>
          </TableFrame>
        </>
      )}
    </section>
  );
}
