import type { ParamPanelProps } from './ParamPanel';
import { type ReactNode } from 'react';
import { cardRuns } from './card-runs';
import { KvCardAccessory } from './KvCardAccessory';
import { StepSettingsGroup } from './StepSettingsGroup';
import { CrewLeadFacetCards, CrewMembersField } from '../members/CrewLeadFields';
import { partitionSettingsFields } from './field-hints';
import { BranchesCard } from '../steppanel/BranchesCard';
import { NextRunsCard } from '../steppanel/NextRunsCard';
import { planCards, summarizeCard } from '../steppanel/card-inventory';
import {
  RecordsPreview,
  recordsPreviewSummary,
  useRecordsInspection,
} from '../steppanel/RecordsFields';
import { MergeInputsCard, type InboundSource } from '../steppanel/MergeInputsCard';
import { CardBadge, StepCard } from '../steppanel/StepCard';
import type { KvMode } from './KeyValueEditor';
import { keyValueParam } from './key-value-params';
import { LEAD_OVERRIDES_PARAM } from '../members/members-projection';
import type { NodeInstance, NodeManifest, ParamField, PinnedData } from '../types';

type PlannedCard = ReturnType<typeof planCards>['cards'][number];

interface StepCardsProps {
  cards: PlannedCard[];
  instance: NodeInstance;
  manifest: NodeManifest;
  renderSection: (primary: ParamField[], settings?: ParamField[], settingsFirst?: boolean) => ReactNode[];
  flowId?: string;
  flowName?: string;
  runId?: string;
  pinnedData?: PinnedData;
  readOnly?: boolean;
  membersOnCanvas: boolean;
  onSelectStep?: ParamPanelProps['onSelectStep'];
  onAddMember?: ParamPanelProps['onAddMember'];
  onChange: ParamPanelProps['onChange'];
  onInput?: ParamPanelProps['onInput'];
  onCommit?: ParamPanelProps['onCommit'];
  records: ReturnType<typeof useRecordsInspection>;
  scheduleProblems: Partial<Record<string, string>>;
  inboundSources: InboundSource[];
  cardHostedKv: Set<string>;
  kvMode: (name: string) => KvMode;
  onKvModeChange: (name: string, mode: KvMode) => void;
  isCodeNode: boolean;
  isCloudFunction: boolean;
  holdsProvider: (fields: ParamField[]) => boolean;
  cloudConnectionRow: ReactNode;
}

/** This step's own cards, in the inventory's order: the data cards (agent
 *  facets, crew members, branches, records preview, next runs, merge inputs)
 *  and the field cards, with the Code step's reference cards under one
 *  "Step settings" group. Moved out of `ParamPanel`. */
export function StepCards(props: StepCardsProps) {
  const {
    cards,
    instance,
    manifest,
    renderSection,
    cardHostedKv,
    kvMode,
    onKvModeChange,
    isCodeNode,
    isCloudFunction,
    holdsProvider,
    cloudConnectionRow,
  } = props;
  const values = instance.params;
    const renderCard = ({ spec, fields }: PlannedCard) => {
      const data = dataCard(spec, fields, props);
    if (data !== undefined) return data;
    // Each card partitions its own: a boolean or a number is still a
      // compact settings row, inside the card it belongs to.
      const held = partitionSettingsFields(fields, manifest.name);
      /* C-B4 — the whole of "shorten the panel without tabs". A collapsed
         card costs one line instead of a section, and that trade is only
         honest if its header says what is behind it: a count for "is
         there anything in there", a dot for "do I owe this step
         something". Without them the panel is not shorter, it is the same
         panel with the information moved behind a click — which is the
         charge the tab bar was removed for. */
      const summary = summarizeCard(fields, values);
      // Design spec: a per-card value summary — "math (stdlib)",
      // "10s · no network" — replaces the static `description` line
      // when the card has one; the count drops out of `CardBadge` at
      // the same time, since the summary text already answers "is
      // there anything in here" with more than a number. A card with
      // no `summary` (every non-Code entry, today) keeps exactly the
      // count-and-dot behaviour this had before.
      const valueSummary = spec.summary?.(values) ?? null;
      const kvCardField = fields.find(
        (field) => cardHostedKv.has(field.name) && keyValueParam(manifest.name, field.name),
      );
      const kvCardSpec = kvCardField
        ? keyValueParam(manifest.name, kvCardField.name)
        : null;
      const settingsGroup = isCodeNode && spec.collapsible;
      const codeCard = isCodeNode && fields.some((field) => field.type === 'code');
      return (
        <StepCard
          key={`${instance.id}:card:${spec.title}`}
          title={spec.title}
          icon={spec.icon}
          description={valueSummary ?? spec.description}
          headless={codeCard}
          collapsible={spec.collapsible}
          group={settingsGroup ? 'code-step-settings' : undefined}
          defaultOpen={Boolean(spec.openWhenFilled) && (summary.count ?? 0) > 0}
          accessory={
            codeCard ? undefined : kvCardField ? (
              <KvCardAccessory
                field={kvCardField}
                spec={kvCardSpec!}
                value={values[kvCardField.name] ?? kvCardField.default ?? null}
                mode={kvMode(kvCardField.name)}
                onModeChange={(next) =>
                  onKvModeChange(kvCardField.name, next)
                }
              />
            ) : spec.collapsible ? (
              <CardBadge
                count={valueSummary != null ? null : summary.count}
                needsAttention={summary.needsAttention}
              />
            ) : undefined
          }
        >
          {isCloudFunction && holdsProvider(held.primary)
            ? cardRuns([
                ...renderSection(held.primary.filter((field) => field.name === 'provider')),
                cloudConnectionRow,
                ...renderSection(
                  held.primary.filter((field) => field.name !== 'provider'),
                  held.settings,
                ),
              ])
            : renderSection(held.primary, held.settings, spec.settingsFirst)}
        </StepCard>
      );
    };
    /* The Code step's reference cards (Output shape, Packages, Limits)
       read as one joined list under a "Step settings" label, so the
       first thing on the panel is the code and everything else is one
       line each until asked for. */
    const isSettingsCard = (entry: PlannedCard) =>
      isCodeNode && Boolean(entry.spec.collapsible);
    const lead = cards.filter((entry) => !isSettingsCard(entry));
    const settings = cards.filter(isSettingsCard);
    return (
      <>
        {lead.map(renderCard)}
        {settings.length > 0 && (
          <StepSettingsGroup>{settings.map(renderCard)}</StepSettingsGroup>
        )}
      </>
    );
}

/** A data card's own body (agent facets, crew members, branches, records
 *  preview, next runs, merge inputs); `undefined` for a field card. */
function dataCard(
  spec: PlannedCard['spec'],
  fields: ParamField[],
  props: StepCardsProps,
): ReactNode | undefined {
  const { instance, manifest, renderSection, flowId, flowName, runId, pinnedData, readOnly } = props;
  const { membersOnCanvas, onSelectStep, onAddMember, onChange, onInput, onCommit } = props;
  const { records, scheduleProblems, inboundSources } = props;
  const values = instance.params;
  if (spec.extra === 'agent-facets') {
      // One agent card, the member panel's — Based on, then the
      // six sections a line each, over `overrides`.
      const held = partitionSettingsFields(fields, manifest.name);
      return (
        <StepCard key={`${instance.id}:agent-facets`} title={spec.title} icon={spec.icon}>
          {renderSection(held.primary, held.settings)}
          <CrewLeadFacetCards
            agentId={values.agent_id ?? null}
            value={values[LEAD_OVERRIDES_PARAM]}
            onInput={(next) => (onInput ?? onChange)(LEAD_OVERRIDES_PARAM, next)}
            onChange={(next) => onChange(LEAD_OVERRIDES_PARAM, next)}
            onCommit={onCommit ?? (() => {})}
            readOnly={readOnly}
            /* Both params in one handler, so one undo step. */
            onSavedAsAgent={(agentId) => {
              onChange('agent_id', agentId);
              onChange(LEAD_OVERRIDES_PARAM, {});
            }}
            crewName={flowName}
          />
        </StepCard>
      );
    }
    if (spec.extra === 'crew-members') {
      // Members are tiles only on a crew canvas; elsewhere, no card.
      if (!membersOnCanvas) return null;
      return (
        <StepCard key={`${instance.id}:crew-members`} title={spec.title} icon={spec.icon}>
          <CrewMembersField
            instance={instance}
            onSelectStep={onSelectStep}
            onAddMember={readOnly ? undefined : onAddMember}
          />
        </StepCard>
      );
    }
    if (spec.extra === 'branches') {
      return (
        <BranchesCard
          key={`${instance.id}:branches`}
          title={spec.title}
          nodeId={instance.id}
          outputs={manifest.outputs ?? []}
          runId={runId}
        />
      );
    }
    if (spec.extra === 'records-preview') {
      return (
        <StepCard
          key={`${instance.id}:records-preview`}
          title={spec.title}
          icon={spec.icon}
          description={recordsPreviewSummary(records.data, manifest.name) ?? undefined}
        >
          <RecordsPreview
            inspection={records.data}
            isFetching={records.isFetching}
            enabled={records.enabled}
            nodeType={manifest.name}
          />
        </StepCard>
      );
    }
    if (spec.extra === 'next-runs') {
      return (
        <NextRunsCard
          key={`${instance.id}:next-runs`}
          title={spec.title}
          flowId={flowId}
          cron={typeof values.cron === 'string' ? values.cron : ''}
          timezone={typeof values.timezone === 'string' && values.timezone ? values.timezone : null}
          invalid={Boolean(scheduleProblems.cron || scheduleProblems.timezone)}
        />
      );
    }
    if (spec.extra === 'merge-inputs') {
      return (
        <MergeInputsCard
          key={`${instance.id}:inputs`}
          title={spec.title}
          inputs={manifest.inputs ?? []}
          sources={inboundSources}
          runId={runId}
          pinnedData={pinnedData}
        />
      );
    }
  return undefined;
}
