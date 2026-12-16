/**
 * The Trust Centre "Add a rule" wizard. Restores
 * policy/detector creation on `/trust` — Batch 4 shipped delete and toggle
 * but deliberately left creation for this batch, since building against the
 * old drawer's form would mean throwing it away here.
 *
 * Branches honestly: **4 steps** to write a rule (kind → template or
 * blank → name/body/enforcement → test & save), **3 steps** to turn on a
 * built-in check (kind → pick checks → review & save). Step count is never
 * padded — the "turn on a check" path has nothing to test, so it doesn't get
 * a test step it has no use for.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState, type ReactNode } from 'react';

import { Button, Modal } from '../../components/ui';
import { guardedClose } from '../../lib/ui/guarded-close';
import { createPolicy, type PolicyEnforcement } from '../../lib/api/policies';
import { upsertGuardrail } from '../../lib/api/guardrails';
import { useCan } from '../../lib/session';
import { cn } from '../../lib/ui/utils';
import { KindStep, type WizardKind } from './KindStep';
import { PickChecksStep } from './PickChecksStep';
import { ReviewChecksStep } from './ReviewChecksStep';
import { TemplateStep } from './TemplateStep';
import { TestRuleStep } from './TestRuleStep';
import { WriteRuleStep } from './WriteRuleStep';

export interface RuleForm {
  name: string;
  contentMd: string;
  enforcement: PolicyEnforcement;
}

const EMPTY_FORM: RuleForm = { name: '', contentMd: '', enforcement: 'advisory' };

type WriteStepKey = 'kind' | 'template' | 'write' | 'test';
type CheckStepKey = 'kind' | 'pick' | 'review';
type StepKey = WriteStepKey | CheckStepKey;

const WRITE_STEPS: WriteStepKey[] = ['kind', 'template', 'write', 'test'];
const CHECK_STEPS: CheckStepKey[] = ['kind', 'pick', 'review'];

const STEP_LABEL: Record<StepKey, string> = {
  kind: 'What kind of rule?',
  template: 'Start from a template',
  write: 'Write it',
  test: 'Test it & save',
  pick: 'Pick checks to turn on',
  review: 'Review & save',
};

export interface AddRuleWizardProps {
  isOpen: boolean;
  onClose: () => void;
  /** Skips straight past the kind step for a context that already implies
   * it (the "+ Add a rule" link under Voice & brand) — Back still returns to
   * "kind" so the choice stays changeable, not locked. */
  initialKind?: WizardKind;
}

export function AddRuleWizard({ isOpen, onClose, initialKind }: AddRuleWizardProps) {
  const queryClient = useQueryClient();
  const canGovern = useCan('enforce:policies'); // mandatory rules

  const [kind, setKind] = useState<WizardKind | null>(initialKind ?? null);
  const [stepIndex, setStepIndex] = useState(initialKind ? 1 : 0);
  const [templateRuleId, setTemplateRuleId] = useState<string | null>(null);
  const [form, setForm] = useState<RuleForm>(EMPTY_FORM);
  const [sampleReply, setSampleReply] = useState('');
  const [selectedDetectors, setSelectedDetectors] = useState<string[]>([]);
  const announceRef = useRef<HTMLDivElement>(null);

  // Re-seed on every open — this instance stays mounted between opens (it
  // lives in `TrustPage`/`RuleGroups`), so a fresh `initialKind` (e.g. the
  // header button after the Voice & brand footer link) has to actually take
  // effect rather than being frozen at the first mount's `useState` default.
  useEffect(() => {
    if (!isOpen) return;
    setKind(initialKind ?? null);
    setStepIndex(initialKind ? 1 : 0);
    setTemplateRuleId(null);
    setForm(EMPTY_FORM);
    setSampleReply('');
    setSelectedDetectors([]);
  }, [isOpen]);

  const steps: StepKey[] = kind === 'turn_on_check' ? CHECK_STEPS : kind === 'write_rule' ? WRITE_STEPS : ['kind'];
  const step = steps[Math.min(stepIndex, steps.length - 1)];
  const totalSteps = kind ? steps.length : null;

  useEffect(() => {
    if (!isOpen) return;
    if (announceRef.current) {
      announceRef.current.textContent = totalSteps
        ? `Step ${stepIndex + 1} of ${totalSteps}: ${STEP_LABEL[step]}`
        : STEP_LABEL[step];
    }
  }, [isOpen, step, stepIndex, totalSteps]);

  const reset = () => {
    setKind(initialKind ?? null);
    setStepIndex(initialKind ? 1 : 0);
    setTemplateRuleId(null);
    setForm(EMPTY_FORM);
    setSampleReply('');
    setSelectedDetectors([]);
  };

  const dirty =
    form.name.trim() !== '' ||
    form.contentMd.trim() !== '' ||
    sampleReply.trim() !== '' ||
    selectedDetectors.length > 0;

  const handleClose = () => {
    reset();
    onClose();
  };
  const guardedHandleClose = guardedClose(dirty, handleClose);

  const savePolicy = useMutation({
    mutationFn: () =>
      createPolicy({
        name: form.name.trim(),
        content_md: form.contentMd.trim(),
        enforcement: form.enforcement,
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['policies'] });
      handleClose();
    },
  });

  const saveChecks = useMutation({
    mutationFn: () =>
      Promise.all(selectedDetectors.map((detector) => upsertGuardrail(detector, { enabled: true }))),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['guardrails'] });
      handleClose();
    },
  });

  if (!isOpen) return null;

  const goTo = (index: number) => setStepIndex(Math.max(0, Math.min(index, steps.length - 1)));
  const back = () => goTo(stepIndex - 1);
  const next = () => goTo(stepIndex + 1);

  const canAdvance =
    (step === 'kind' && kind !== null) ||
    (step === 'write' && form.name.trim() !== '' && form.contentMd.trim() !== '') ||
    (step === 'pick' && selectedDetectors.length > 0);

  let body: ReactNode;
  let footer: ReactNode;

  if (step === 'kind') {
    body = (
      <KindStep
        value={kind}
        onChange={(value) => {
          setKind(value);
        }}
      />
    );
    footer = (
      <>
        <Button variant="ghost" onClick={guardedHandleClose}>
          Cancel
        </Button>
        <Button onClick={next} disabled={!canAdvance}>
          Next
        </Button>
      </>
    );
  } else if (step === 'template') {
    body = (
      <TemplateStep
        selectedId={templateRuleId}
        onSelect={(id, rule) => {
          setTemplateRuleId(id);
          if (rule) {
            // A template rule can default to mandatory; a non-admin can't
            // create one, so land them on advisory rather than a selection
            // they'd have to notice and undo themselves.
            const enforcement = canGovern ? rule.enforcement : 'advisory';
            setForm({ name: rule.name, contentMd: rule.contentMd, enforcement });
          } else {
            setForm(EMPTY_FORM);
          }
        }}
      />
    );
    footer = (
      <>
        <Button variant="ghost" onClick={back}>
          Back
        </Button>
        <Button onClick={next} disabled={templateRuleId === null}>
          Next
        </Button>
      </>
    );
  } else if (step === 'write') {
    body = <WriteRuleStep form={form} onChange={setForm} />;
    footer = (
      <>
        <Button variant="ghost" onClick={back}>
          Back
        </Button>
        <Button onClick={next} disabled={!canAdvance}>
          Next
        </Button>
      </>
    );
  } else if (step === 'test') {
    body = (
      <TestRuleStep form={form} sampleReply={sampleReply} onSampleReplyChange={setSampleReply} />
    );
    footer = (
      <>
        <Button variant="ghost" onClick={back}>
          Back
        </Button>
        <Button
          onClick={() => savePolicy.mutate()}
          disabled={savePolicy.isPending}
          loading={savePolicy.isPending}
        >
          Save rule
        </Button>
      </>
    );
  } else if (step === 'pick') {
    body = <PickChecksStep selected={selectedDetectors} onChange={setSelectedDetectors} />;
    footer = (
      <>
        <Button variant="ghost" onClick={back}>
          Back
        </Button>
        <Button onClick={next} disabled={!canAdvance}>
          Next
        </Button>
      </>
    );
  } else {
    body = <ReviewChecksStep selected={selectedDetectors} />;
    footer = (
      <>
        <Button variant="ghost" onClick={back}>
          Back
        </Button>
        <Button
          onClick={() => saveChecks.mutate()}
          disabled={saveChecks.isPending}
          loading={saveChecks.isPending}
        >
          Turn on
        </Button>
      </>
    );
  }

  return (
    <Modal isOpen={isOpen} onClose={guardedHandleClose} title="Add a rule" maxWidth={640} footer={footer}>
      <div aria-live="polite" className="sr-only" ref={announceRef} />
      {totalSteps && (
        <ol className="mb-5 flex items-center gap-2" aria-label="Progress">
          {steps.map((key, index) => (
            <li
              key={key}
              aria-current={index === stepIndex ? 'step' : undefined}
              className={cn(
                'h-1.5 flex-1 rounded-full',
                index <= stepIndex ? 'bg-brand' : 'bg-line-2',
              )}
            />
          ))}
        </ol>
      )}
      <p className="mb-4 text-sm font-medium text-ink-3">
        {totalSteps ? `Step ${stepIndex + 1} of ${totalSteps}` : 'Add a rule'} — {STEP_LABEL[step]}
      </p>
      {(savePolicy.isError || saveChecks.isError) && (
        <p className="mb-4 text-sm text-danger-ink">
          {(savePolicy.error ?? saveChecks.error) instanceof Error
            ? (savePolicy.error ?? saveChecks.error)?.message
            : 'Something went wrong.'}
        </p>
      )}
      {body}
    </Modal>
  );
}
