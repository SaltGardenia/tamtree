/**
 * Credential setup — one step of a credential's setup, as a page
 * section.
 *
 * In order: the step's choice (an AWS role's purpose), its guidance, the fields
 * it collects, and its one action (sign in, or test). All of it comes from the
 * type's spec and the server's rendering of the step, so this renders an API
 * key's "Secret", an OAuth sign-in and an AWS role handshake with no branch on
 * which one it is.
 *
 * Guidance needs the saved credential (it may show a value only the save
 * generated), so before the save — the new-credential form — only the step's
 * static blocks are shown, as written.
 */

import { useQuery } from '@tanstack/react-query';
import {
  Compass,
  Lock,
  Plug,
  ShieldCheck,
  SlidersHorizontal,
  type LucideIcon,
} from 'lucide-react';
import type { ReactNode } from 'react';

import { Badge, Button, Notice, RadioGroup, Section, Skeleton } from '../../components/ui';
import {
  getSetupStep,
  probeDetail,
  type CredentialSetupStep,
  type CredentialTypeSpec,
  type StoredField,
  type TestConnectionResult,
} from '../../lib/api/credentials';
import { CredentialSecretFields } from './CredentialFields';
import { SetupBlocks } from './CredentialSetupBlocks';

export type StepStatus = 'done' | 'next' | 'todo';

/** Where a step stands, from the credential's `setup_pending`: steps before it
 *  are done, it is next, the rest wait. A create step was answered before the
 *  credential existed, so it has no status to show. */
export function stepStatus(
  steps: CredentialSetupStep[],
  step: CredentialSetupStep,
  pending: string | null | undefined,
): StepStatus | undefined {
  if (step.stage === 'create') return undefined;
  if (!pending) return step.done_when === 'never' ? undefined : 'done';
  const at = steps.findIndex((entry) => entry.id === pending);
  const here = steps.findIndex((entry) => entry.id === step.id);
  if (here === at) return 'next';
  if (here < at) return step.done_when === 'never' ? undefined : 'done';
  return 'todo';
}

/** `1 · Create the role in AWS`: the steps after the save are numbered, when
 *  there is more than one of them — they are the sequence someone follows.
 *  What the new form asks (an API key's "Secret", an AWS role's "Region")
 *  stays unnumbered. */
export function stepTitle(steps: CredentialSetupStep[], step: CredentialSetupStep): string {
  const sequence = steps.filter((entry) => entry.stage === 'setup');
  if (step.stage !== 'setup' || sequence.length < 2) return step.title;
  return `${sequence.findIndex((entry) => entry.id === step.id) + 1} · ${step.title}`;
}

export const stepAnchor = (id: string) => `setup-${id}`;

function stepIcon(spec: CredentialTypeSpec, step: CredentialSetupStep): LucideIcon {
  if (step.action === 'authorize') return Plug;
  if (step.action === 'test') return ShieldCheck;
  if (spec.fields.some((field) => step.fields.includes(field.name) && field.secret)) return Lock;
  return step.fields.length > 0 ? SlidersHorizontal : Compass;
}

const STATUS_BADGE: Record<StepStatus, ReactNode> = {
  done: <Badge tone="good">Done</Badge>,
  next: <Badge tone="brand">Next</Badge>,
  todo: null,
};

export function SetupStepSection({
  spec,
  step,
  steps,
  status,
  credentialId,
  description,
  footnote,
  choice,
  onChoice,
  values,
  onChange,
  errorFor,
  hintFor,
  stored,
  idPrefix,
  action,
}: {
  spec: CredentialTypeSpec;
  step: CredentialSetupStep;
  steps: CredentialSetupStep[];
  status?: StepStatus;
  /** Set once the credential is saved; guidance is fetched for it. */
  credentialId?: string;
  /** Replaces the step's own description — the edit page says "replace". */
  description?: ReactNode;
  footnote?: ReactNode;
  choice?: string;
  onChoice?: (value: string) => void;
  values: Record<string, string>;
  onChange: (field: string, value: string) => void;
  errorFor?: (field: string) => string | undefined;
  hintFor?: (field: string) => string | undefined;
  /** What is already stored — see `CredentialSecretFields`. */
  stored?: Record<string, StoredField>;
  idPrefix: string;
  /** The step's action, rendered by the page that owns the mutation. */
  action?: ReactNode;
}) {
  const guided = Boolean(step.provider) || step.blocks.length > 0;
  const blocks = useQuery({
    queryKey: ['credential-setup', credentialId, step.id, choice ?? null],
    queryFn: () => getSetupStep(credentialId!, step.id, choice),
    enabled: Boolean(credentialId) && guided,
  });
  const fields = spec.fields.filter((field) => step.fields.includes(field.name));

  return (
    <Section
      density="page"
      icon={stepIcon(spec, step)}
      title={stepTitle(steps, step)}
      count={status ? STATUS_BADGE[status] : undefined}
      description={description ?? step.description ?? undefined}
      footnote={footnote}
      anchorId={stepAnchor(step.id)}
    >
      <div className="flex flex-col gap-4 p-5">
        {step.choice && onChoice && (
          <RadioGroup
            legend={step.choice.legend}
            value={choice ?? step.choice.default}
            onChange={onChoice}
            options={step.choice.options.map((option) => ({
              value: option.value,
              name: option.label,
              description: option.description || undefined,
            }))}
          />
        )}

        {credentialId === undefined ? (
          <SetupBlocks blocks={step.blocks} />
        ) : (
          guided && (
            <>
              {blocks.isPending && <Skeleton className="h-16" />}
              {blocks.isError && (
                <Notice tone="error" title="Couldn’t load this step’s details">
                  {blocks.error instanceof Error ? blocks.error.message : 'Please try again.'}
                </Notice>
              )}
              {blocks.data && <SetupBlocks blocks={blocks.data} />}
            </>
          )
        )}

        {fields.length > 0 && (
          <CredentialSecretFields
            spec={{ ...spec, fields }}
            idPrefix={idPrefix}
            values={values}
            onChange={onChange}
            errorFor={errorFor ? (field) => errorFor(field.name) : undefined}
            hintFor={hintFor ? (field) => hintFor(field.name) : undefined}
            stored={stored}
          />
        )}

        {action}
      </div>
    </Section>
  );
}

/** A Test step's body: the button, and what the last test found. */
export function TestAction({
  onTest,
  testing,
  disabled,
  probe,
}: {
  onTest: () => void;
  testing: boolean;
  disabled?: boolean;
  probe: TestConnectionResult | undefined;
}) {
  return (
    <div className="flex flex-col gap-3">
      <div>
        <Button variant="secondary" onClick={onTest} disabled={testing || disabled}>
          <ShieldCheck aria-hidden />
          {testing ? 'Testing…' : 'Test connection'}
        </Button>
      </div>
      {disabled && !probe && (
        <p className="text-xs text-ink-3">Finish the steps above and save first.</p>
      )}
      {probe &&
        (probe.ok ? (
          <Notice tone="success" title="Working">
            {probeDetail(probe)}
          </Notice>
        ) : (
          <Notice tone="error" title="The test failed">
            {probe.message}
          </Notice>
        ))}
    </div>
  );
}
