/**
 * "New check" — the rule builder behind `/evals/:id`'s Test conversations.
 *
 * A `Modal` rather than the benchmark's inline two-or-three-field form, and
 * deliberately: a check is a message plus a *variable* number of rules, each a
 * kind and a clause, added and removed while you write it. Three `Field`s
 * cannot express that, and it creates a child of the record you are already on
 * rather than a new record to navigate to — which is the case the inline-form
 * rule was never about.
 *
 * Lifted out of `EvalsPage` when the suite got its own page: the listing no
 * longer knows what a check is.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { X } from 'lucide-react';
import { useState } from 'react';

import { Button, Field, Input, Label, Modal, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Textarea, Tooltip } from '../../components/ui';
import { createEvalCase, type EvalAssertion, type EvalSuite } from '../../lib/api/evals';

interface RuleDraft {
  type: 'contains' | 'not_contains' | 'judge';
  text: string;
}

const RULE_KINDS: { value: RuleDraft['type']; label: string }[] = [
  { value: 'judge', label: 'judged' },
  { value: 'contains', label: 'must say' },
  { value: 'not_contains', label: 'must not say' },
];

export function NewCaseDialog({ suite, onClose }: { suite: EvalSuite; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState('');
  const [message, setMessage] = useState('');
  const [rules, setRules] = useState<RuleDraft[]>([{ type: 'judge', text: '' }]);

  const create = useMutation({
    mutationFn: () => {
      const assertions: EvalAssertion[] = rules
        .filter((rule) => rule.text.trim())
        .map((rule) =>
          rule.type === 'judge'
            ? { type: 'judge', rubric: rule.text, threshold: 3.5 }
            : { type: rule.type, value: rule.text },
        );
      return createEvalCase(suite.id, { name, input: { message }, assertions });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['eval-cases', suite.id] });
      void queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
      onClose();
    },
  });

  const setRule = (index: number, patch: Partial<RuleDraft>) =>
    setRules(rules.map((rule, i) => (i === index ? { ...rule, ...patch } : rule)));

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="New check"
      description="A test conversation your agent must pass before publishing."
      footer={
        <>
          <p className="mr-auto self-center text-sm text-ink-3">
            {/* True since: a test run guards every step that
                sends, charges or posts, not only an agent's tools. */}
            Tests run in pretend mode: steps that send, charge or post do a dry run, or are
            stopped, so no real emails, refunds or messages go out.
          </p>
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={create.isPending || !rules.some((rule) => rule.text.trim())}
            onClick={() => create.mutate()}
          >
            {create.isPending ? 'Creating…' : 'Create check'}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <Field htmlFor="case-name" label="Name">
          {(field) => (
            <Input
              {...field}
              placeholder="EU order — who pays duties?"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          )}
        </Field>
        <Field
          htmlFor="case-message"
          label="What does the customer say?"
          hint="Tip: the best checks come from real runs — open any run and press “Add to eval suite”."
        >
          {(field) => (
            <Textarea
              {...field}
              rows={3}
              value={message}
              onChange={(event) => setMessage(event.target.value)}
            />
          )}
        </Field>
        <div>
          {/* A group of rule rows, not one control — `Label as="span"` rather
              than a label element pointing at nothing. */}
          <Label as="span" className="mb-1.5 block">
            What must be true about the answer?
          </Label>
          <div className="space-y-2">
            {rules.map((rule, index) => (
              <div key={index} className="flex items-center gap-2">
                <Select
                  value={rule.type}
                  onValueChange={(value) => setRule(index, { type: value as RuleDraft['type'] })}
                >
                  <SelectTrigger aria-label={`Rule ${index + 1} kind`} className="w-36 shrink-0">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {RULE_KINDS.map((kind) => (
                      <SelectItem key={kind.value} value={kind.value}>
                        {kind.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Input
                  aria-label={`Rule ${index + 1} text`}
                  value={rule.text}
                  onChange={(event) => setRule(index, { text: event.target.value })}
                />
                <Tooltip content={`Remove rule ${index + 1}`}>
                  <Button
                    variant="icon"
                    size="sm"
                    aria-label={`Remove rule ${index + 1}`}
                    icon={<X size={15} aria-hidden />}
                    onClick={() => setRules(rules.filter((_, i) => i !== index))}
                  />
                </Tooltip>
              </div>
            ))}
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="mt-2"
            onClick={() => setRules([...rules, { type: 'judge', text: '' }])}
          >
            Add another rule
          </Button>
          <p className="mt-1 text-sm text-ink-3">
            “Judged” rules let an AI grade nuance against your wording.
          </p>
        </div>
        {create.isError && (
          <p className="text-sm text-danger-ink">
            {create.error instanceof Error ? create.error.message : 'Couldn’t create the check.'}
          </p>
        )}
      </div>
    </Modal>
  );
}
