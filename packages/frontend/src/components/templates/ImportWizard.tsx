/**
 * The import wizard — inspect (validation + security summary) → mapping
 * (bind credential/model slots to your own) → install as drafts. Extracted
 * unchanged out of `TemplatesPage.tsx` (A5, templates-page changes) so the
 * page-shell rewrite's own diff stays readable.
 *
 * workflow-promote (W5.2/W5.3): `mode="promote"` is the Flows page's "Import
 * workflow". The same steps, but a workflow imported here before is offered
 * an update (a new draft on it, keeping its triggers, URLs and history)
 * instead of a copy, the last import's connections come back pre-filled, and
 * the finish screen is a checklist of what is left before it works here.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';

import { Button, Checkbox, Choice, Field, Input, Modal, fieldClass } from '../ui';
import { ChooseKnowledgeStorage } from './ChooseKnowledgeStorage';
import { ApiError } from '../../lib/api';
import { publishFlow } from '../../lib/flows';
import { listCredentials } from '../../lib/credentials';
import { buildModelChoices } from '../../lib/model-choices';
import { listModelProfiles } from '../../lib/models';
import {
  collisionKey,
  grantsAreEmpty,
  importTemplate,
  inspectTemplate,
  installedFlowHref,
  type TemplateCollision,
  type TemplateDisposition,
  type ImportChecklistItem,
  type ImportMode,
  type TemplateGrants,
  type TemplateImportResult,
  type TemplateInspection,
  type TemplateSource,
} from '../../lib/templates';

function errorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError && cause.status !== 500) {
    const detail = Array.isArray(cause.detail) ? ` ${cause.detail.join('; ')}` : '';
    return `${cause.message}.${detail}`;
  }
  return fallback;
}

function SecurityNotes({ inspection }: { inspection: TemplateInspection }) {
  const { security } = inspection;
  const notes: string[] = [];
  if (security.skills_scanned_async.length > 0) {
    notes.push(
      `Skills (${security.skills_scanned_async.join(', ')}) are security-scanned after install and quarantined if anything looks off.`,
    );
  }
  if (security.code_nodes.length > 0) {
    notes.push(
      `Contains code steps (${security.code_nodes.join(', ')}) — review them before publishing.`,
    );
  }
  if (security.tools_expected.length > 0) {
    notes.push(
      `The original used tools (${security.tools_expected.join(', ')}); reconnect equivalents from Tools & MCP.`,
    );
  }
  if (security.policies_installed_as_advisory.length > 0) {
    notes.push(
      `Policies (${security.policies_installed_as_advisory.join(', ')}) install as advisory — promoting them is your call.`,
    );
  }
  if (notes.length === 0) return null;
  return (
    <div className="rounded border border-line bg-surface-2 px-3.5 py-3">
      <p className="text-sm font-semibold text-ink">Before you install</p>
      <ul className="mt-1.5 list-disc space-y-1 pl-5 text-sm text-ink-2">
        {notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * H9/D-H7: what this package will be able to do, derived server-side from its
 * specs. Endpoints first — where a package sends your data is *the* trust
 * decision, and the rest is detail beside it.
 */
function GrantsPanel({ grants }: { grants: TemplateGrants }) {
  return (
    <div className="rounded border border-warn bg-warn-soft px-3.5 py-3">
      <p className="text-sm font-semibold text-ink">Once installed, this package can</p>
      <ul className="mt-1.5 space-y-1.5 pl-0 text-sm text-ink-2">
        {grants.endpoints.map((endpoint) => (
          <li key={endpoint.host}>
            <span className="font-medium text-ink">Send data to {endpoint.host}</span>
            {endpoint.user_supplied && (
              <span className="text-ink-3"> — an address you supply during setup</span>
            )}
            <span className="block text-ink-3">for {endpoint.resources.join(', ')}</span>
          </li>
        ))}
        {grants.credentials.map((credential) => (
          <li key={credential.type}>
            <span className="font-medium text-ink">Use your {credential.type} credential</span>
            <span className="block text-ink-3">for {credential.resources.join(', ')}</span>
          </li>
        ))}
        {grants.adds.map((addition) => (
          <li key={`${addition.kind}/${addition.name}`}>
            <span className="font-medium text-ink">
              Add the {addition.kind} “{addition.name}”
            </span>
            <span className="text-ink-3"> (v{addition.version})</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/* ---------------------------------------------------------------- A13: names

   The collision step (`07 §6`). Skipped entirely when `inspect` reports no
   collisions, which is the common case and the reason the two-click install
   is still two clicks — every branch below hangs off a non-empty list. */

/** One collision's answer, in the shape the step edits rather than the shape
 *  the wire wants; `dispositionsFor` converts. */
interface NameChoice {
  action: 'rename' | 'reuse' | 'update';
  /** The rename field's live value, seeded from `suggested_name`. */
  name: string;
  /** `07 §2.3`: never true unless the installer ticked it. */
  applyDelta: boolean;
}

const KIND_LABELS: Record<string, string> = {
  flow: 'Workflow',
  eval_suite: 'Evaluation suite',
  agent: 'Agent',
  skill: 'Skill',
  persona: 'Persona',
  policy: 'Policy',
  knowledge_base: 'Knowledge base',
};

const kindLabel = (kind: string) => KIND_LABELS[kind] ?? kind.replace(/_/g, ' ');

/** Why reuse is the better answer, for the kinds where it is (`07 §2.2`). */
const RECOMMENDATIONS: Record<string, string> = {
  knowledge_base: 'recommended — it has your documents',
  policy: 'recommended — governance is better shared than copied',
};

const defaultChoice = (collision: TemplateCollision): NameChoice => ({
  // `07 §2.3`: "Default across all kinds is rename, never reuse." Promote mode
  // is the exception the server makes too: re-deploying a workflow means
  // updating what the last deploy created, so that is the default there.
  action: collision.update ? 'update' : 'rename',
  name: collision.suggested_name,
  applyDelta: false,
});

/** Reuse is a real option only for the three policies that offer it; `blocked`
 *  and `unavailable` mean the step shows the rename field and the reason. */
const reuseOffered = (collision: TemplateCollision) =>
  collision.reuse === 'preferred' || collision.reuse === 'offered' || collision.reuse === 'gated';

const count = (n: number, singular: string, plural: string) =>
  `${n} ${n === 1 ? singular : plural}`;

/** The itemised additive delta (`07 §2.3`) — the sentence above the consent. */
function deltaSummary(collision: TemplateCollision): { line: string; total: number } | null {
  const delta = collision.delta;
  if (collision.reuse !== 'gated' || !delta) return null;
  const skills = delta.missing_skills ?? [];
  const policies = delta.missing_policies ?? [];
  const total = skills.length + policies.length;
  if (total === 0) return null;
  const parts: string[] = [];
  if (skills.length > 0) parts.push(count(skills.length, 'skill', 'skills'));
  if (policies.length > 0) parts.push(count(policies.length, 'policy', 'policies'));
  return {
    line: `Needs ${parts.join(' and ')} yours doesn't have: ${[...skills, ...policies].join(', ')}`,
    total,
  };
}

function dispositionsFor(
  collisions: TemplateCollision[],
  choices: Record<string, NameChoice>,
): Record<string, TemplateDisposition> {
  const map: Record<string, TemplateDisposition> = {};
  for (const collision of collisions) {
    const key = collisionKey(collision);
    const choice = choices[key] ?? defaultChoice(collision);
    // The server treats an absent key as rename-by-`_duplicate_name`, so
    // sending every collision is the same answer written out in full — and it
    // means the UI is the single source of truth for what was chosen.
    map[key] =
      choice.action === 'update'
        ? { action: 'update', target_id: collision.existing_id }
        : choice.action === 'reuse'
          ? { action: 'reuse', target_id: collision.existing_id, apply_delta: choice.applyDelta }
          : { action: 'rename', name: choice.name.trim() };
  }
  return map;
}

function CollisionRow({
  collision,
  choice,
  onChange,
  packageVersion,
}: {
  collision: TemplateCollision;
  choice: NameChoice;
  onChange: (next: NameChoice) => void;
  /** The exported version number, when the package says (promote mode). */
  packageVersion?: number | null;
}) {
  const key = collisionKey(collision);
  const offered = reuseOffered(collision);
  const recommend = collision.reuse === 'preferred' ? RECOMMENDATIONS[collision.kind] : undefined;
  const delta = deltaSummary(collision);
  const copyLabel =
    collision.kind === 'knowledge_base' ? 'Install an empty copy, named' : 'Install a copy, named';

  const nameField = (
    <Input
      id={`collision-name-${key}`}
      aria-label={`New name for ${collision.package_name}`}
      value={choice.name}
      onChange={(event) => onChange({ ...choice, action: 'rename', name: event.target.value })}
      // Typing in the field is itself a choice of rename — asking for the
      // radio as well would be a click that means nothing.
      onFocus={() => choice.action !== 'rename' && onChange({ ...choice, action: 'rename' })}
    />
  );

  const updateOption = collision.update ? (
    <Choice
      key="update"
      checked={choice.action === 'update'}
      onSelect={() => onChange({ ...choice, action: 'update' })}
      name={
        collision.kind === 'flow' ? (
          <>
            Update “{collision.existing_name}”{' '}
            <span className="text-ink-3">
              ({packageVersion ? `v${packageVersion}` : 'this package'} → a new draft; triggers,
              webhook URLs and run history stay)
            </span>
          </>
        ) : (
          <>
            Update my “{collision.existing_name}”{' '}
            <span className="text-ink-3">(a new version — the last import created it)</span>
          </>
        )
      }
    />
  ) : null;

  // Rename-only: no radio group, because a group of one is a decision the
  // reader has to make and cannot.
  if (!offered && !updateOption) {
    return (
      <div className="rounded border border-line bg-surface-2 px-3.5 py-3">
        <p className="text-sm font-semibold text-ink">
          {kindLabel(collision.kind)} · {collision.package_name}
        </p>
        <p className="mt-0.5 text-sm text-ink-3">
          You already have “{collision.existing_name}”.
          {collision.reuse_blocked_reason ? ` Reusing it isn't offered — ${collision.reuse_blocked_reason}.` : ''}
        </p>
        <p className="mt-2 text-sm text-ink-2">{copyLabel}</p>
        <div className="mt-1">{nameField}</div>
      </div>
    );
  }

  const renameOption = (
    <div key="rename">
      <Choice
        checked={choice.action === 'rename'}
        onSelect={() => onChange({ ...choice, action: 'rename' })}
        name={copyLabel}
      />
      <div className="mt-1 pl-6">{nameField}</div>
    </div>
  );

  const reuseOption = (
    <div key="reuse">
      <Choice
        checked={choice.action === 'reuse'}
        onSelect={() => onChange({ ...choice, action: 'reuse' })}
        name={
          <>
            Use my existing “{collision.existing_name}”
            {recommend && <span className="text-ink-3"> ({recommend})</span>}
          </>
        }
      />
      {choice.action === 'reuse' && delta && (
        <div className="mt-1 pl-6">
          <p className="text-sm text-ink-2">{delta.line}</p>
          <Checkbox
            className="mt-1"
            label={`Also add ${delta.total === 1 ? 'it' : 'them'} to my agent`}
            description="Leaving this off keeps your agent as it is — the template may not work without it."
            checked={choice.applyDelta}
            onChange={(event) => onChange({ ...choice, applyDelta: event.target.checked })}
          />
        </div>
      )}
    </div>
  );

  return (
    <div className="rounded border border-line bg-surface-2 px-3.5 py-3">
      <p className="text-sm font-semibold text-ink">
        {kindLabel(collision.kind)} · {collision.package_name}
      </p>
      <div
        role="radiogroup"
        aria-label={`${kindLabel(collision.kind)} ${collision.package_name}`}
        className="mt-2 space-y-2"
      >
        {/* Update leads when it is offered — it is the default, and the reason
            the person is importing. `preferred` puts reuse first: the
            recommendation is the order as much as it is the copy. */}
        {updateOption}
        {offered &&
          (collision.reuse === 'preferred'
            ? [reuseOption, renameOption]
            : [renameOption, reuseOption])}
        {!offered && renameOption}
      </div>
    </div>
  );
}

function NamesStep({
  collisions,
  choices,
  onChange,
  packageVersion,
}: {
  collisions: TemplateCollision[];
  choices: Record<string, NameChoice>;
  onChange: (key: string, next: NameChoice) => void;
  packageVersion?: number | null;
}) {
  const updates = collisions.filter((collision) => collision.update).length;
  return (
    <div className="space-y-3">
      <p className="text-sm text-ink-2">
        {updates > 0
          ? `${count(updates, 'thing', 'things')} here came from an earlier import of this workflow — update ${updates === 1 ? 'it' : 'them'}, or install a copy.`
          : `${count(collisions.length, 'thing', 'things')} in this template ${collisions.length === 1 ? 'shares' : 'share'} a name with something you already have.`}
      </p>
      {collisions.map((collision) => {
        const key = collisionKey(collision);
        return (
          <CollisionRow
            key={key}
            collision={collision}
            choice={choices[key] ?? defaultChoice(collision)}
            onChange={(next) => onChange(key, next)}
            packageVersion={packageVersion}
          />
        );
      })}
    </div>
  );
}

/** W5.3: the finish screen's checklist, with Publish one click away (D5 —
 *  never automatic). Publishing runs the evaluation gate when one came along. */
function ImportChecklist({ items, result }: { items: ImportChecklistItem[]; result: TemplateImportResult }) {
  const publish = useMutation({ mutationFn: (flowId: string) => publishFlow(flowId) });
  if (items.length === 0) return null;
  return (
    <ul className="space-y-2.5">
      {items.map((item) => (
        <li key={`${item.kind}:${item.title}`} className="flex gap-2.5 text-sm">
          <span
            aria-hidden
            className={
              item.done
                ? 'mt-0.5 h-4 w-4 shrink-0 rounded-full bg-good-soft text-center text-xs leading-4 text-good-ink'
                : 'mt-0.5 h-4 w-4 shrink-0 rounded-full border border-line-2'
            }
          >
            {item.done ? '✓' : ''}
          </span>
          <span className="min-w-0 flex-1">
            <span className="font-medium text-ink">{item.title}</span>
            <span className="sr-only">{item.done ? ' (done)' : ' (to do)'}</span>
            {item.detail && <span className="block text-ink-3">{item.detail}</span>}
            {item.kind === 'publish' && item.flow_id && (
              <span className="mt-1.5 flex items-center gap-2">
                <Button
                  size="sm"
                  disabled={publish.isPending || publish.isSuccess}
                  onClick={() => publish.mutate(item.flow_id as string)}
                >
                  {publish.isPending ? 'Publishing…' : publish.isSuccess ? 'Published' : 'Publish'}
                </Button>
                {publish.isSuccess && (
                  <span className="text-ink-3">
                    If it is gated, the evaluations run now — see the editor for the result.
                  </span>
                )}
                {publish.isError && (
                  <span className="text-danger-ink">
                    {errorMessage(publish.error, 'Could not publish.')}
                  </span>
                )}
              </span>
            )}
            {item.kind !== 'publish' && !item.done && item.flow_id && (
              <Link
                className="mt-0.5 block font-medium text-brand-ink underline-offset-2 hover:underline"
                to={installedFlowHref(result, item.flow_id)}
              >
                Open the workflow
              </Link>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function ImportWizard({
  source,
  onClose,
  onViewPackage,
  mode = 'install',
}: {
  source: TemplateSource;
  onClose: () => void;
  /** workflow-promote: `promote` re-deploys a workflow (see the file header). */
  mode?: ImportMode;
  /** A5: closes the wizard and expands the new entry in the Installed
   *  packages section below, since there is no separate package-detail
   *  route to link to. */
  onViewPackage: (installId: string) => void;
}) {
  const [credentialMap, setCredentialMap] = useState<Record<string, string>>({});
  const [modelMap, setModelMap] = useState<Record<string, string>>({});
  const [installed, setInstalled] = useState<TemplateImportResult | null>(null);
  // H9: an explicit confirm, not a modal someone can dismiss past. Only asked
  // for when there is something to confirm.
  const [acknowledged, setAcknowledged] = useState(false);
  // A13: the wizard only becomes multi-step when there is a second step to
  // show — see `hasCollisions`.
  const [step, setStep] = useState<'mapping' | 'names'>('mapping');
  const [choices, setChoices] = useState<Record<string, NameChoice>>({});

  const inspection = useQuery({
    queryKey: ['template-inspect', source, mode],
    queryFn: () => inspectTemplate(source, mode),
    retry: false,
  });
  // W2.4: what the last import of this workflow was connected to, filled in
  // once when the report arrives. Anything already picked wins.
  const previous = inspection.data?.previous_bindings;
  useEffect(() => {
    if (!previous) return;
    setCredentialMap((current) => ({ ...previous.credentials, ...current }));
    setModelMap((current) => ({ ...previous.models, ...current }));
  }, [previous]);
  const credentials = useQuery({ queryKey: ['credentials'], queryFn: listCredentials });
  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const modelOptions = buildModelChoices({
    profiles: profiles.data?.items,
    collections: undefined,
    modality: 'chat',
    allowCollections: false,
    allowExpression: false,
    allowDefault: false,
  });
  const queryClient = useQueryClient();

  const report = inspection.data;
  const collisions = report?.collisions ?? [];
  const hasCollisions = collisions.length > 0;

  const install = useMutation({
    mutationFn: () =>
      importTemplate(
        source,
        { credentials: credentialMap, models: modelMap },
        acknowledged,
        hasCollisions ? dispositionsFor(collisions, choices) : {},
        mode,
      ),
    onSuccess: (result) => {
      setInstalled(result);
      void queryClient.invalidateQueries({ queryKey: ['template-installs'] });
    },
  });

  const needsAcknowledgement = report !== undefined && !grantsAreEmpty(report.grants);
  const missingApps = (report?.apps ?? []).filter((app) => !app.present);
  const allBound =
    report !== undefined &&
    report.credentials.every((slot) => credentialMap[slot.slot]) &&
    report.models.every((slot) => modelMap[slot.slot]) &&
    missingApps.length === 0 &&
    (!needsAcknowledgement || acknowledged);
  // A blank rename is not a name; the server would reject it, so the button
  // does first.
  const namesResolved = collisions.every((collision) => {
    const choice = choices[collisionKey(collision)] ?? defaultChoice(collision);
    return choice.action !== 'rename' || choice.name.trim().length > 0;
  });
  const onNamesStep = step === 'names' && hasCollisions;
  const promote = mode === 'promote';
  const packageVersion = report?.source?.version;

  if (installed && promote) {
    const updated = installed.updated ?? [];
    const updatedFlow = updated.some((key) => key.startsWith('Flow:'));
    return (
      <Modal
        isOpen
        onClose={onClose}
        title={updatedFlow ? 'Workflow updated' : 'Workflow imported'}
        description={
          updatedFlow
            ? 'It arrived as a new draft. The published version keeps running until you publish this one.'
            : 'Everything arrived as drafts, with triggers off.'
        }
        footer={
          <Button size="sm" onClick={onClose}>
            Done
          </Button>
        }
      >
        <div className="space-y-4">
          <p className="text-sm font-semibold text-ink">Before it works here</p>
          <ImportChecklist items={installed.checklist ?? []} result={installed} />
          <ChooseKnowledgeStorage kbIds={Object.values(installed.knowledge_bases)} />
        </div>
      </Modal>
    );
  }

  if (installed) {
    const flows = Object.entries(installed.flows);
    const counts = [
      [flows.length, 'workflow'],
      [Object.keys(installed.agents).length, 'agent'],
      [Object.keys(installed.skills).length, 'skill'],
      [Object.keys(installed.personas).length, 'persona'],
      [Object.keys(installed.knowledge_bases).length, 'knowledge base'],
    ]
      .filter(([count]) => (count as number) > 0)
      .map(([count, label]) => `${count} ${label}${(count as number) === 1 ? '' : 's'}`)
      .join(', ');
    return (
      <Modal
        isOpen
        onClose={onClose}
        title="Template installed"
        // R2-F-011/R3-F-007: a pipeline test-runs as a draft — publish gates
        // triggers and production chat, not test runs.
        description="Everything arrived as drafts — you can test them right away. Publish to turn on triggers and production chat."
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => onViewPackage(installed.install_id)}>
              View package
            </Button>
            <Button size="sm" onClick={onClose}>
              Done
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <p className="text-sm text-ink-2">Installed {counts}.</p>
          <ChooseKnowledgeStorage kbIds={Object.values(installed.knowledge_bases)} />
          <ul className="space-y-1.5">
            {flows.map(([slug, id]) => (
              <li key={id}>
                <Link
                  className="text-sm font-medium text-brand-ink underline-offset-2 hover:underline"
                  to={installedFlowHref(installed, id)}
                >
                  Open “{slug}” on the canvas
                </Link>
              </li>
            ))}
          </ul>
        </div>
      </Modal>
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={promote ? 'Import workflow' : 'Import template'}
      description={
        onNamesStep
          ? promote
            ? 'Choose what to update and what to add as a copy.'
            : 'Some of these names are already taken here. Choose what to do with each.'
          : "Review what's inside, connect it to your own credentials and models, then install."
      }
      footer={
        <>
          {install.isError && (
            <p className="mr-auto self-center text-sm text-danger-ink">
              {errorMessage(install.error, 'Could not install the template.')}
            </p>
          )}
          {needsAcknowledgement && !onNamesStep && (
            <Checkbox
              className="mr-auto"
              label="I understand what this package can do"
              checked={acknowledged}
              onChange={(event) => setAcknowledged(event.target.checked)}
            />
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={onNamesStep ? () => setStep('mapping') : onClose}
          >
            {onNamesStep ? 'Back' : 'Cancel'}
          </Button>
          {/* A13: the Names step exists only when there is something to name,
              so with no collisions this is the same single button it was. */}
          {hasCollisions && !onNamesStep ? (
            <Button size="sm" disabled={!allBound} onClick={() => setStep('names')}>
              Continue
            </Button>
          ) : (
            <Button
              size="sm"
              disabled={!report || !allBound || !namesResolved || install.isPending}
              onClick={() => install.mutate()}
            >
              {install.isPending
                ? 'Installing…'
                : promote
                  ? 'Import as drafts'
                  : 'Install as drafts'}
            </Button>
          )}
        </>
      }
    >
      <div className="max-h-[60vh] space-y-4 overflow-y-auto">
        {onNamesStep ? (
          <NamesStep
            collisions={collisions}
            choices={choices}
            onChange={(key, next) => setChoices((current) => ({ ...current, [key]: next }))}
            packageVersion={packageVersion}
          />
        ) : (
          <>
          {inspection.isLoading && <p className="text-sm text-ink-3">Checking the package…</p>}
          {inspection.isError && (
            <p className="text-sm text-danger-ink">
              {errorMessage(inspection.error, 'This package could not be read.')}
            </p>
          )}
          {report && (
            <>
              <div>
                <p className="text-base font-semibold text-ink">
                  {report.name}{' '}
                  <span className="font-normal text-ink-3">
                    {report.source
                      ? report.source.version
                        ? `published v${report.source.version}`
                        : 'draft'
                      : `v${report.version}`}
                  </span>
                </p>
                {report.source?.instance && (
                  <p className="mt-0.5 text-sm text-ink-3">Exported from {report.source.instance}</p>
                )}
                {report.description && (
                  <p className="mt-0.5 text-sm text-ink-3">{report.description}</p>
                )}
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {report.resources.map((resource) => (
                    <span
                      key={`${resource.kind}/${resource.name}`}
                      className="rounded-full bg-surface-2 px-2 py-0.5 text-sm text-ink-2"
                    >
                      {resource.kind}: {resource.display_name}
                    </span>
                  ))}
                </div>
              </div>

              {missingApps.length > 0 && (
                <div className="rounded border border-danger bg-danger-soft px-3.5 py-3">
                  <p className="text-sm font-semibold text-ink">Deploy these Apps here first</p>
                  <ul className="mt-1.5 list-disc space-y-1 pl-5 text-sm text-ink-2">
                    {missingApps.map((app) => (
                      <li key={app.slug}>
                        {app.slug}
                        {app.versions.length > 0 && ` (version ${app.versions.join(', ')})`}
                      </li>
                    ))}
                  </ul>
                  <p className="mt-1.5 text-sm text-ink-3">
                    App steps run code deployed in this workspace, so it can't travel in the file.
                  </p>
                </div>
              )}

              {needsAcknowledgement && report.grants && <GrantsPanel grants={report.grants} />}

              <SecurityNotes inspection={report} />

              {report.credentials.length > 0 && (
                <div>
                  <p className="text-sm font-semibold text-ink">Connect credentials</p>
                  {report.credentials.map((slot) => {
                    const matching = (credentials.data?.items ?? []).filter(
                      (credential) => credential.type === slot.type,
                    );
                    return (
                      <Field
                        key={slot.slot}
                        className="mt-2"
                        htmlFor={`cred-${slot.slot}`}
                        label={
                          <>
                            {slot.slot} <span className="text-ink-3">({slot.type})</span>
                          </>
                        }
                        hint={
                          matching.length === 0
                            ? `No ${slot.type} credential yet — add one under Credentials first.`
                            : undefined
                        }
                      >
                        {/* A native `<select>`, which is what `fieldClass` is
                            exported for. Radix `Select` is the richer control but
                            it is not a drop-in for every one of these — see the
                            class's own docstring. */}
                        {(field) => (
                          <select
                            {...field}
                            className={fieldClass}
                            value={credentialMap[slot.slot] ?? ''}
                            onChange={(event) =>
                              setCredentialMap((current) => ({
                                ...current,
                                [slot.slot]: event.target.value,
                              }))
                            }
                          >
                            <option value="">Choose a credential…</option>
                            {matching.map((credential) => (
                              <option key={credential.id} value={credential.id}>
                                {credential.name}
                              </option>
                            ))}
                          </select>
                        )}
                      </Field>
                    );
                  })}
                </div>
              )}

              {report.models.length > 0 && (
                <div>
                  <p className="text-sm font-semibold text-ink">Choose models</p>
                  {report.models.map((slot) => (
                    <Field
                      key={slot.slot}
                      className="mt-2"
                      htmlFor={`model-${slot.slot}`}
                      label={
                        <>
                          {slot.slot} <span className="text-ink-3">({slot.capability})</span>
                        </>
                      }
                    >
                      {(field) => (
                        <select
                          {...field}
                          className={fieldClass}
                          value={modelMap[slot.slot] ?? ''}
                          onChange={(event) =>
                            setModelMap((current) => ({
                              ...current,
                              [slot.slot]: event.target.value,
                            }))
                          }
                        >
                          {/* Chat only. Every slot's capability is `chat` or
                              `chat+tools` (`template_io._model_slot`), and this
                              list was every modality — so an import could be
                              wired to an embedding profile and would fail on its
                              first run with a provider error nobody could trace
                              back to this dropdown. Kept a native `<select>` and
                              keyed by id, which is what `importTemplate` sends;
                              `buildModelChoices` is here for the filter and the
                              ordering, not the rendering. */}
                          <option value="">Choose a model profile…</option>
                          {modelOptions.map((option) => (
                            <option key={option.value} value={option.profileId}>
                              {option.label}
                            </option>
                          ))}
                        </select>
                      )}
                    </Field>
                  ))}
                </div>
              )}
            </>
          )}
            </>
          )}
      </div>
    </Modal>
  );
}
