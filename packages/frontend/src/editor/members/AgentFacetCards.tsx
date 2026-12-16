/**
 * AgentFacetCards — the cards that say what an agent *is* in this crew:
 * instructions, model, built-in tools, tools, skills, voice & rules. One
 * component for both the crew lead and a crew member.
 *
 * They were the member panel's alone, and the lead's panel had four
 * read-only chips and a pencil that left the editor. The two now share one
 * model and so one editor: a record of what this crew changes, read over a
 * base agent field by field. For a member the record is the member itself;
 * for the lead it is the lead node's `overrides` param. Both are read
 * by the same rules (`_inherit_from`, `_apply_lead_overrides`), and
 * `member-capabilities.ts` states those rules against the harness.
 *
 * Two things the member panel used to get wrong are fixed here, for both:
 *
 * - **What is inherited is shown, not described.** The base agent's brief,
 *   model, tools and skills are drawn as they are, read-only, under a card
 *   whose header says *Use base*.
 * - **Inheriting and overriding are one explicit choice per card.** Each
 *   card's header carries a *Use base | Override* switch. Override starts the
 *   crew's own value from the base agent's and only then shows the editor;
 *   Use base hands the field back. There is no way to edit a field by
 *   accident while it still follows the agent.
 * - **Editing starts from what is there.** Adding a tool under a base agent
 *   keeps the agent's tools and adds one; removing one removes that one. It
 *   used to replace the whole inherited set with the single tool added.
 *
 * Cards are `StepCard`s, so they draw exactly as the step panel's own cards
 * do at either scale — flat sections in the workbench drawer, framed cards in
 * the narrow inspector.
 */

import { useQueries, useQuery } from '@tanstack/react-query';
import {
  Blocks,
  BookOpen,
  Cpu,
  FileText,
  Link2,
  Mic2,
  PencilLine,
  Plus,
  ScrollText,
  Wrench,
} from 'lucide-react';
import { useState } from 'react';

import { AttachmentRow } from '../../components/attachments/AttachmentRow';
import {
  BUILTIN_TOOLS_FOOTNOTE,
  BuiltinToolRows,
} from '../../components/attachments/BuiltinToolsSection';
import {
  buildAttachmentItems,
  itemLookup,
  pendingItem,
  policyItem,
  skillBadge,
  skillItem,
  toolItem,
  type AttachmentItem,
} from '../../components/attachments/attachment-items';
import { catalogPickerAdapter } from '../../components/attachments/catalog-picker';
import { PickerDialog, type PickerOption } from '../../components/attachments/PickerDialog';
import { toolPickerAdapter } from '../../components/attachments/tool-picker';
import { useAttachedTools } from '../../components/attachments/useAttachedTools';
import { useAttachmentCatalogs } from '../../components/attachments/useAttachmentCatalogs';
import {
  Badge,
  Button,
  IconChip,
  Label,
  Notice,
  SegmentedTabs,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Textarea,
} from '../../components/ui';
import { getAgent, getAgentVersion, type Agent } from '../../lib/api/agents';
import {
  codeRunApprovalOf,
  memberBuiltinEntries,
  setBuiltinAutonomy,
  setCodeRunApproval,
  toggleBuiltinEntry,
} from '../../lib/builtin-tools';
import { listTools } from '../../lib/api/tools';
import { cn } from '../../lib/ui/utils';
import { useAgentName } from './AgentReferenceControl';
import {
  agentFacetValue,
  attachPoliciesPatch,
  builtinsOrigin,
  clearPersonaPatch,
  CREW_FACETS,
  facetOrigin,
  followBaseForAllPatch,
  followBasePatch,
  overrideBaseVersions,
  stampBaseVersionPatch,
  hasLegacyTools,
  hasUnreadableSkills,
  legacyToolIdsInCatalog,
  legacyToolsLostOnSwitch,
  memberPersonaId,
  memberPolicyIds,
  memberSkillIds,
  memberToolIds,
  noToolsPatch,
  setPersonaPatch,
  switchToPickerTools,
  togglePolicyPatch,
  withoutSkillPatch,
  withoutToolPatch,
  withSkillsPatch,
  withToolsPatch,
  type CrewFacet,
  type InheritableFacet,
  type MemberFacetOrigin,
} from './member-capabilities';
import type { MemberRecord } from './members-projection';
import { ModelPickerControl } from '../params/ModelPickerControl';
import { SaveAsNewAgent } from '../publish/SaveAsNewAgent';
import { usePanelScale } from '../steppanel/panel-scale';
import { StepCard } from '../steppanel/StepCard';

/* Radix Select has no empty-string value, so "no persona" needs a sentinel:
   `OWN_VOICE` writes the deliberate blank that stops the agent's voice. The
   other "nothing" — leave the key off and let the agent supply it — is the
   card's *Use base* side, not a choice in this list. */
const OWN_VOICE = '__none__';

/** Which picker is open, if any — one at a time, by the list it fills. */
type OpenPicker = 'tools' | 'skills' | 'policies' | null;

/** Scroll targets for the canvas's capability tiles. */
export interface FacetAnchors {
  model?: string;
  tools?: string;
  skills?: string;
  guardrails?: string;
  persona?: string;
}

function str(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

export function Note({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-ink-3">{children}</p>;
}

/** An inline text action — brand ink, underline on hover, no button chrome.
 *  For a verb that reads better as part of the sentence beside it than as a
 *  boxed control (the "Setup guide" link's treatment). */
function TextAction({
  onClick,
  className,
  children,
}: {
  onClick: () => void;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn('text-sm font-semibold text-brand-ink hover:underline', className)}
    >
      {children}
    </button>
  );
}

/** The noun each section's value goes by, for the note. */
const FACET_NOUN: Record<CrewFacet, string> = {
  instructions: 'brief',
  model: 'model',
  builtin_tools: 'built-in tools',
  tools: 'tools',
  skills: 'skills',
  persona: 'persona',
};

/**
 * An overridden section whose value the base agent has changed since.
 * Information, not a warning — nothing is broken; the crew runs what it says.
 */
function DriftNote({
  agent,
  facet,
  from,
  to,
  onCompare,
  onUseBase,
  onKeep,
}: {
  agent: string;
  facet: CrewFacet;
  from: number;
  to: number;
  onCompare?: () => void;
  onUseBase: () => void;
  onKeep: () => void;
}) {
  return (
    <Notice
      tone="info"
      title={`${agent}'s ${FACET_NOUN[facet]} changed after you overrode it (v${from} → v${to}).`}
      actions={
        <>
          {onCompare && <TextAction onClick={onCompare}>Compare</TextAction>}
          <TextAction onClick={onUseBase}>Use base instead</TextAction>
          <TextAction onClick={onKeep}>Keep mine</TextAction>
        </>
      }
    />
  );
}

/** A value the crew takes from its base agent, drawn so it can't be mistaken
 *  for a field: dashed, filled, no control (design guide 03). */
const READ_ONLY_VALUE =
  'max-h-48 overflow-y-auto whitespace-pre-wrap rounded-btn border border-dashed border-line-strong bg-surface-2 px-3 py-2 text-sm leading-relaxed text-ink-2';

/** The two sides of a card's switch, in the header's words. */
type FacetMode = 'base' | 'own';

const FACET_MODES = [
  { value: 'base', label: 'Use base' },
  { value: 'own', label: 'Override', tone: 'brand' },
] as const;

/**
 * One card: the step panel's `StepCard` with the *Use base | Override* switch
 * in its accessory slot. A record with no base agent gets no switch: a choice
 * with one possible answer is decoration.
 */
export function FacetCard({
  title,
  icon,
  hint,
  anchorId,
  origin,
  onUseBase,
  onOverride,
  disabled,
  showSwitch = true,
  row,
  summary,
  children,
}: {
  title: string;
  icon: React.ComponentProps<typeof StepCard>['icon'];
  hint: React.ReactNode;
  anchorId?: string;
  /** Omit for a card with nothing to inherit (a member's Role). */
  origin?: MemberFacetOrigin;
  /** Hand the field back to the base agent. */
  onUseBase?: () => void;
  /** Make the field this crew's, starting from the base agent's value. */
  onOverride?: () => void;
  /** Read-only, or the base agent has not loaded yet (nothing to start from). */
  disabled?: boolean;
  /** False while the whole agent is on *Use base*: the sections have
   *  nothing to choose until *Override* is picked above them. */
  showSwitch?: boolean;
  /** One row of the agent card's joined list, not a card of its own: closed
   *  while it follows the base, open once it is this crew's. */
  row?: boolean;
  /** The row's one line, closed: what it holds now ("3 from Researcher"). */
  summary?: React.ReactNode;
  children: React.ReactNode;
}) {
  const switchable = showSwitch && origin && origin !== 'standalone' && onUseBase && onOverride;
  return (
    <StepCard
      /* Re-mounted when the section changes hands, so *Override* opens the
         row on its editor and *Use base* folds it back to one line. */
      key={row ? origin : undefined}
      title={title}
      icon={icon}
      description={row ? summary : hint}
      row={row}
      defaultOpen={row ? origin === 'own' : undefined}
      id={anchorId}
      className="scroll-mt-2"
      accessory={
        switchable ? (
          <fieldset disabled={disabled} className="contents">
            <SegmentedTabs<FacetMode>
              size="sm"
              aria-label={`${title}: use the base agent's or override it`}
              value={origin === 'own' ? 'own' : 'base'}
              options={FACET_MODES}
              onChange={(mode) => {
                if (mode === (origin === 'own' ? 'own' : 'base')) return;
                if (mode === 'base') onUseBase();
                else onOverride();
              }}
            />
          </fieldset>
        ) : undefined
      }
    >
      {row && <p className="text-xs leading-snug text-ink-3">{hint}</p>}
      {children}
    </StepCard>
  );
}

/** The attached-rows body the capability cards share: how many, the add verb,
 *  then the rows or the one sentence that says what having none means. */
function Attached({
  items,
  summary,
  addLabel,
  onAdd,
  onRemove,
  icon,
  empty,
}: {
  items: AttachmentItem[];
  summary: React.ReactNode;
  /** Omit both for a read-only list (one the base agent supplies). */
  addLabel?: string;
  onAdd?: () => void;
  onRemove?: (id: string) => void;
  icon?: (item: AttachmentItem) => React.ReactNode;
  /** Shown in place of the rows when there are none. */
  empty: React.ReactNode;
}) {
  return (
    <>
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm text-ink-3">{summary}</span>
        {onAdd && (
          <Button variant="ghost" size="sm" onClick={onAdd} icon={<Plus className="h-3.5 w-3.5" />}>
            {addLabel}
          </Button>
        )}
      </div>
      {items.length === 0 ? (
        <div className="text-sm text-ink-3">{empty}</div>
      ) : (
        <div className="flex flex-col">
          {items.map((item) => (
            <AttachmentRow key={item.id} item={item} icon={icon?.(item)} onRemove={onRemove} />
          ))}
        </div>
      )}
    </>
  );
}

/** "3 tools", "1 skill", "No tools": a closed row's count. */
function countOf(count: number, noun: string, plural = `${noun}s`): string {
  if (count === 0) return `No ${plural}`;
  return `${count} ${count === 1 ? noun : plural}`;
}

/** A brief's first line, for a closed row. */
function firstLine(text: string | null | undefined): string {
  if (text === undefined) return '…';
  const line = (text ?? '').trim().split('\n')[0]?.trim();
  return line || 'No brief yet.';
}

/** The model this crew picked, in the same words as `baseModelLabel`. */
function ownModelLabel(record: MemberRecord): string {
  if (typeof record.model_profile === 'string' && record.model_profile) return record.model_profile;
  if (typeof record.model_tier === 'string' && record.model_tier)
    return `the ${record.model_tier} collection`;
  return 'Not chosen yet';
}

/** The model a base agent thinks with, in words. */
function baseModelLabel(agent: Agent | undefined): string {
  if (!agent) return '…';
  if (agent.model_profile_name) return agent.model_profile_name;
  if (agent.model_tier) return `the ${agent.model_tier} collection`;
  return 'the workspace default';
}

export interface AgentFacetCardsProps {
  /** What this crew changes: a member record, or the lead's `overrides`. */
  record: MemberRecord;
  /** The agent the record is read over. Every crew agent has one, so
   *  both callers render these cards only once it is set. */
  baseId: string;
  /** Whose cards these are, in the copy: "this member", "the lead". */
  subject: string;
  /** Live (per-keystroke) text edit — no history entry. */
  onInput: (patch: Partial<MemberRecord>) => void;
  /** Blur-time commit for a text edit — one history entry. */
  onCommit: () => void;
  /** A discrete edit (a picker, a toggle) — one history entry. */
  commit: (patch: Partial<MemberRecord>) => void;
  /** The model picker's two keys, which it sets one after the other. */
  onModelChange: (name: 'model_profile' | 'model_tier', value: string) => void;
  anchors?: FacetAnchors;
  readOnly?: boolean;
  /** Point the lead or member at a new agent holding this record's
   *  changes and drop the overrides, as one undo step. Without it, the
   *  card offers no Save as new agent. */
  onSavedAsAgent?: (agentId: string) => void;
  /** The crew's name, for Save as new agent's default "<agent> (<crew>)". */
  crewName?: string;
}

export function AgentFacetCards({
  record,
  baseId,
  subject,
  onInput,
  onCommit,
  commit,
  onModelChange,
  anchors = {},
  readOnly,
  onSavedAsAgent,
  crewName,
}: AgentFacetCardsProps) {
  const { personas, policies, skills } = useAttachmentCatalogs();
  const workbench = usePanelScale() === 'workbench';
  const [picking, setPicking] = useState<OpenPicker>(null);
  const [switching, setSwitching] = useState(false);
  /* Override on a base agent that uses the workspace default has no value to
     start from — both keys absent IS "follow the agent" — so the picker is
     open here until a model is chosen. */
  const [overridingModel, setOverridingModel] = useState(false);
  /* *Override* picked with nothing overridden yet changes no data, so it
     lives here — keyed by the base, so choosing another agent starts over.
     With any section overridden the record itself says Override. */
  const [overridingFor, setOverridingFor] = useState<string | null>(null);
  const [confirmingBase, setConfirmingBase] = useState(false);
  const [comparing, setComparing] = useState(false);

  const base = useQuery({
    queryKey: ['agent', baseId],
    queryFn: () => getAgent(baseId),
  }).data;
  const baseName = useAgentName(baseId);
  /* Every inherited-state sentence is about the agent, so it needs a stand-in
     before the lookup lands — "the base agent" is true, unlike a blank. */
  const baseLabel = baseName ?? 'the base agent';

  const origin = (facet: InheritableFacet) => facetOrigin(record, facet, true);
  /* Every *Override* records the base version it started from, and
     every *Use base* forgets it — so the two can never disagree. */
  const overrideFacet = (facet: CrewFacet, patch: Partial<MemberRecord>) =>
    commit({ ...patch, ...stampBaseVersionPatch(record, facet, base?.version) });
  const followBase = (facet: CrewFacet) => commit(followBasePatch(record, facet));
  /* Nothing to start an override from until the base agent has loaded. */
  const switchDisabled = readOnly || !base;

  const skillItems = skills.data?.items ?? [];
  const personaItems = personas.data?.items ?? [];
  const policyItems = policies.data?.items ?? [];

  // -- tools ------------------------------------------------------------------
  const legacyTools = hasLegacyTools(record);
  const toolsOrigin = origin('tools');
  const inheritsTools = toolsOrigin === 'base';
  /* The whole workspace catalog, fetched ONLY for a legacy record: deciding
     which of its inline dicts survive the switch genuinely needs every id. */
  const catalog = useQuery({
    queryKey: ['tools'],
    queryFn: () => listTools(),
    enabled: legacyTools,
  });
  const catalogToolIds = (catalog.data?.items ?? []).map((tool) => tool.id);
  const ownToolIds = legacyTools
    ? legacyToolIdsInCatalog(record, catalogToolIds)
    : memberToolIds(record);
  const droppedOnSwitch = legacyTools ? legacyToolsLostOnSwitch(record, catalogToolIds) : 0;
  const { tools: attachedTools, resolved: toolsResolved } = useAttachedTools(
    inheritsTools ? [] : ownToolIds,
  );
  const usingToolIds = inheritsTools ? (base?.tool_ids ?? []) : ownToolIds;
  const toolRows = inheritsTools
    ? (base?.tools ?? []).map(toolItem)
    : toolsResolved
      ? buildAttachmentItems(ownToolIds, itemLookup(attachedTools.map(toolItem)))
      : ownToolIds.map(pendingItem); // until the bulk-get lands, "…", not "gone"

  // -- skills -----------------------------------------------------------------
  const unreadableSkills = hasUnreadableSkills(record);
  const skillsOrigin = origin('skills');
  const inheritsSkills = skillsOrigin === 'base';
  const usingSkillIds = inheritsSkills ? (base?.skill_version_ids ?? []) : memberSkillIds(record);
  const skillRows = inheritsSkills
    ? (base?.skills ?? []).map(skillItem)
    : buildAttachmentItems(usingSkillIds, itemLookup(skillItems.map(skillItem)));

  // -- built-ins --------------------------------------------------------------
  const builtinOrigin = builtinsOrigin(record, true);
  const builtinEntries =
    builtinOrigin === 'base'
      ? memberBuiltinEntries(base?.builtin_tools ?? [])
      : memberBuiltinEntries(record.builtin_tools);

  // -- voice & rules ----------------------------------------------------------
  const personaOrigin = origin('persona');
  const personaValue = memberPersonaId(record) ?? OWN_VOICE;
  const mandatoryPolicies = policyItems.filter((policy) => policy.enforcement === 'mandatory');
  const advisoryPolicies = policyItems.filter((policy) => policy.enforcement !== 'mandatory');
  /* Advisory only, matching `AgentConfigSections`: a mandatory policy binds
     with no opt-out and is reported by the block below. */
  const policyRows = buildAttachmentItems(
    memberPolicyIds(record).filter((id) => advisoryPolicies.some((policy) => policy.id === id)),
    itemLookup(advisoryPolicies.map(policyItem)),
  );

  const toolIcon = (item: AttachmentItem) => (
    <IconChip icon={Wrench} tone={item.badge?.tone ?? 'neutral'} size={30} />
  );
  const skillIcon = (item: AttachmentItem) => (
    <IconChip icon={BookOpen} tone={item.badge?.tone ?? 'neutral'} size={30} />
  );
  const policyIcon = () => <IconChip icon={ScrollText} tone="neutral" size={30} />;

  const skillOptions: PickerOption[] = skillItems.map((skill) => ({
    id: skill.skill_version_id,
    name: skill.name,
    detail: [`v${skill.version}`, skill.description || null].filter(Boolean).join(' · '),
    badge: skillBadge(skill),
    // Only a clean scan can be attached; say so rather than hiding the row.
    disabledReason:
      skill.scan_status === 'clean'
        ? undefined
        : skill.scan_status === 'pending'
          ? 'Still being checked — try again shortly'
          : 'Quarantined — cannot be attached',
  }));
  const policyOptions: PickerOption[] = advisoryPolicies.map((policy) => ({
    id: policy.id,
    name: policy.name,
    detail: `Optional guidance ${subject} follows`,
  }));

  const personaName =
    personaOrigin === 'base'
      ? base
        ? (base.persona_name ?? 'Its own voice')
        : '…'
      : (personaItems.find((persona) => persona.id === memberPersonaId(record))?.name ??
        'Its own voice');
  const voiceSummary = `${personaName} · ${countOf(policyRows.length, 'optional policy', 'optional policies')}`;

  const instructionsOrigin = origin('instructions');
  const modelOrigin = overridingModel && origin('model') === 'base' ? 'own' : origin('model');

  // -- the whole agent: Use base or Override ---------------------------
  const origins: Record<CrewFacet, MemberFacetOrigin> = {
    instructions: instructionsOrigin,
    model: modelOrigin,
    builtin_tools: builtinOrigin,
    tools: toolsOrigin,
    skills: skillsOrigin,
    persona: personaOrigin,
  };
  const overriddenCount = CREW_FACETS.filter((facet) => origins[facet] === 'own').length;
  const overrideMode = overriddenCount > 0 || overridingFor === baseId;
  const chooseMode = (mode: 'base' | 'own') => {
    if (mode === 'own') {
      setOverridingFor(baseId);
      setConfirmingBase(false);
    } else if (overriddenCount > 0) {
      setConfirmingBase(true); // something would be lost: ask first
    } else {
      setOverridingFor(null);
      setOverridingModel(false);
    }
  };
  const confirmFollowBase = () => {
    commit(followBaseForAllPatch());
    setOverridingFor(null);
    setOverridingModel(false);
    setConfirmingBase(false);
    setComparing(false);
  };

  // -- the base agent changed after a section was overridden -----------
  const startedFrom = overrideBaseVersions(record);
  const staleVersions = base
    ? [
        ...new Set(
          CREW_FACETS.filter((facet) => origins[facet] === 'own')
            .map((facet) => startedFrom[facet])
            .filter((version): version is number => version !== undefined && version !== base.version),
        ),
      ]
    : [];
  const earlier = useQueries({
    queries: staleVersions.map((version) => ({
      queryKey: ['agent-version', baseId, version],
      queryFn: () => getAgentVersion(baseId, version),
    })),
  });
  const driftNote = (facet: CrewFacet, onCompare?: () => void) => {
    const from = startedFrom[facet];
    if (!base || from === undefined || origins[facet] !== 'own' || from === base.version) return null;
    const then = earlier[staleVersions.indexOf(from)]?.data;
    // Unchanged in *this* section (or not loaded yet): nothing to say.
    if (!then || agentFacetValue(then, facet) === agentFacetValue(base, facet)) return null;
    return (
      <DriftNote
        agent={baseLabel}
        facet={facet}
        from={from}
        to={base.version}
        onCompare={onCompare}
        onUseBase={() => followBase(facet)}
        onKeep={() => commit(stampBaseVersionPatch(record, facet, base.version))}
      />
    );
  };

  return (
    <>
      {/* No card of its own: the choice belongs to *Based on* just above it,
         inside the same agent card (design guide 03). */}
      <div className="flex flex-col gap-3">
        {/* One compact row: the same Use base | Override switch each
            section carries, sized up, with the state in words beside it.
            What each choice means is its tooltip (design guide 03). */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <fieldset disabled={readOnly} className="contents">
            <SegmentedTabs<'base' | 'own'>
              aria-label={`How this crew uses ${baseLabel}`}
              value={overrideMode ? 'own' : 'base'}
              onChange={chooseMode}
              options={[
                {
                  value: 'base',
                  label: (
                    <span
                      className="inline-flex items-center gap-1.5"
                      title={`Run ${baseLabel} as it is. When the agent is updated, this crew gets the update.`}
                    >
                      <Link2 aria-hidden size={15} />
                      Use base
                    </span>
                  ),
                },
                {
                  value: 'own',
                  tone: 'brand',
                  label: (
                    <span
                      className="inline-flex items-center gap-1.5"
                      title="Choose, section by section, what to change for this crew."
                    >
                      <PencilLine aria-hidden size={15} />
                      Override
                    </span>
                  ),
                },
              ]}
            />
          </fieldset>
          {!confirmingBase && (
            <span className="text-sm text-ink-3">
              {overrideMode ? (
                <>
                  <span className="font-medium text-ink-2">
                    {CREW_FACETS.length - overriddenCount}
                  </span>{' '}
                  follow {baseLabel} ·{' '}
                  <span className="font-medium text-ink-2">{overriddenCount}</span> overridden
                  {/* Hidden with nothing overridden (nothing to save) and
                      when read-only. */}
                  {onSavedAsAgent && !readOnly && overriddenCount > 0 && (
                    <>
                      {' · '}
                      <SaveAsNewAgent
                        baseId={baseId}
                        baseLabel={baseLabel}
                        crewName={crewName}
                        record={record}
                        onSaved={onSavedAsAgent}
                      />
                    </>
                  )}
                </>
              ) : (
                <>
                  Follows {baseLabel} ·{' '}
                  <a
                    href={`/agents/${baseId}`}
                    target="_blank"
                    rel="noreferrer"
                    className="font-semibold text-brand-ink hover:underline"
                  >
                    Edit {baseLabel}
                  </a>
                </>
              )}
            </span>
          )}
        </div>
        {confirmingBase ? (
          <Notice
            tone="warn"
            title={`Go back to ${baseLabel}?`}
            actions={
              <>
                <Button size="sm" onClick={confirmFollowBase}>
                  Discard changes and use base
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setConfirmingBase(false)}>
                  Keep changes
                </Button>
              </>
            }
          >
            This crew's changes to {overriddenCount}{' '}
            {overriddenCount === 1 ? 'section' : 'sections'} will be discarded. You can undo this.
          </Notice>
        ) : null}
      </div>

      {/* The six sections as one joined list, each one line until opened. The
          list bleeds to the card's edges so its dividers meet the frame. */}
      <div
        className={cn(
          'flex flex-col border-t border-line',
          workbench ? '-mx-4 -mb-4' : '-mx-3 -mb-3',
        )}
      >

      <FacetCard
        row
        summary={firstLine(instructionsOrigin === 'base' ? base?.instructions : str(record.instructions))}
        title="Instructions"
        icon={FileText}
        hint={`The brief ${subject} reads before every reply.`}
        origin={instructionsOrigin}
        disabled={switchDisabled}
        showSwitch={overrideMode}
        onUseBase={() => {
          setComparing(false);
          followBase('instructions');
        }}
        onOverride={() => overrideFacet('instructions', { instructions: base?.instructions ?? '' })}
      >
        {driftNote('instructions', () => setComparing(true))}
        {instructionsOrigin === 'base' ? (
          <p
            className={READ_ONLY_VALUE}
            aria-label={`${baseLabel}'s brief`}
          >
            {base ? base.instructions || 'No brief yet.' : '…'}
          </p>
        ) : (
          <Textarea
            rows={4}
            value={str(record.instructions)}
            aria-label={`Instructions for ${subject}`}
            placeholder={`How ${subject} should work`}
            onChange={(event) => onInput({ instructions: event.target.value })}
            onBlur={onCommit}
          />
        )}
        {instructionsOrigin === 'own' && (
          <>
            <TextAction className="self-start" onClick={() => setComparing(!comparing)}>
              {comparing ? `Hide ${baseLabel}'s brief` : `Compare with ${baseLabel}`}
            </TextAction>
            {comparing && (
              <div
                className="max-h-48 overflow-y-auto whitespace-pre-wrap rounded-btn border border-line bg-surface-2 px-3 py-2 text-sm leading-relaxed text-ink-3"
                aria-label={`${baseLabel}'s brief`}
              >
                <p className="mb-1 font-semibold text-ink-2">{baseLabel}'s brief (not used here)</p>
                {base ? base.instructions || 'No brief yet.' : '…'}
              </div>
            )}
          </>
        )}
      </FacetCard>

      <FacetCard
        row
        summary={modelOrigin === 'base' ? baseModelLabel(base) : ownModelLabel(record)}
        title="Model"
        icon={Cpu}
        hint={`Which model ${subject} thinks with.`}
        anchorId={anchors.model}
        origin={modelOrigin}
        disabled={switchDisabled}
        showSwitch={overrideMode}
        onUseBase={() => {
          setOverridingModel(false);
          followBase('model');
        }}
        onOverride={() => {
          if (base?.model_profile_name)
            overrideFacet('model', { model_profile: base.model_profile_name });
          else if (base?.model_tier) overrideFacet('model', { model_tier: base.model_tier });
          else setOverridingModel(true);
        }}
      >
        {driftNote('model')}
        {/* On *Use base* the picker is not shown: with both keys absent it
            would decode to *Workspace default* (it has no "inherit" choice),
            which is not what runs. The card names the model instead. */}
        {modelOrigin === 'base' ? (
          <p className={READ_ONLY_VALUE} aria-label={`${baseLabel}'s model`}>
            {baseModelLabel(base)}
          </p>
        ) : (
          <ModelPickerControl
            profileValue={record.model_profile}
            tierValue={record.model_tier}
            hasTier
            onChange={onModelChange}
          />
        )}
        {modelOrigin === 'own' && (
          <Note>
            {baseLabel} uses{' '}
            <span className="font-medium text-ink-2">{baseModelLabel(base)}</span>.
          </Note>
        )}
      </FacetCard>

      <FacetCard
        row
        summary={countOf(builtinEntries.length, 'built-in tool')}
        title="Built-in tools"
        icon={Blocks}
        hint="Ready to use, with nothing to connect."
        origin={builtinOrigin}
        disabled={switchDisabled}
        showSwitch={overrideMode}
        onUseBase={() => followBase('builtin_tools')}
        onOverride={() =>
          overrideFacet('builtin_tools', {
            builtin_tools: memberBuiltinEntries(base?.builtin_tools ?? []),
          })
        }
      >
        {driftNote('builtin_tools')}
        <BuiltinToolRows
          enabled={builtinEntries.map((entry) => entry.id)}
          allowAutonomous={Object.fromEntries(
            builtinEntries.map((entry) => [entry.id, entry.allow_autonomous]),
          )}
          disabled={readOnly || builtinOrigin === 'base'}
          onToggle={(id) => commit({ builtin_tools: toggleBuiltinEntry(builtinEntries, id) })}
          onAllowAutonomous={(id, allowed) =>
            commit({ builtin_tools: setBuiltinAutonomy(builtinEntries, id, allowed) })
          }
          codeRunApproval={codeRunApprovalOf(builtinEntries)}
          onCodeRunApproval={(approval) =>
            commit({ builtin_tools: setCodeRunApproval(builtinEntries, approval) })
          }
        />
        <p className="text-xs text-ink-3">{BUILTIN_TOOLS_FOOTNOTE}</p>
      </FacetCard>

      <FacetCard
        row
        summary={countOf(toolRows.length, 'tool')}
        title="Tools"
        icon={Wrench}
        hint={`What ${subject} is allowed to do.`}
        anchorId={anchors.tools}
        origin={toolsOrigin}
        disabled={switchDisabled}
        showSwitch={overrideMode}
        onUseBase={() => followBase('tools')}
        onOverride={() => {
          const ids = base?.tool_ids ?? [];
          overrideFacet('tools', ids.length ? withToolsPatch(ids, []) : noToolsPatch());
        }}
      >
        {driftNote('tools')}
        {legacyTools ? (
          <>
            <Note>These tools are managed as JSON.</Note>
            {switching ? (
              <div className="flex flex-col gap-2">
                <p className="text-sm text-ink-2">
                  Manage these tools with the picker?
                  {droppedOnSwitch > 0 &&
                    ` ${droppedOnSwitch} of them ${
                      droppedOnSwitch === 1 ? 'is' : 'are'
                    } no longer in your workspace and will be dropped.`}
                </p>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    onClick={() => {
                      commit(switchToPickerTools(record, catalogToolIds));
                      setSwitching(false);
                    }}
                  >
                    Switch
                  </Button>
                  <Button variant="ghost" size="sm" onClick={() => setSwitching(false)}>
                    Cancel
                  </Button>
                </div>
              </div>
            ) : (
              <Button variant="ghost" size="sm" onClick={() => setSwitching(true)}>
                Switch to picker-managed tools
              </Button>
            )}
            <div className="flex flex-col">
              {toolRows.map((item) => (
                <AttachmentRow key={item.id} item={item} icon={toolIcon(item)} />
              ))}
            </div>
          </>
        ) : (
          <Attached
            items={toolRows}
            icon={toolIcon}
            addLabel="Add tool"
            onAdd={inheritsTools ? undefined : () => setPicking('tools')}
            onRemove={inheritsTools ? undefined : (id) => commit(withoutToolPatch(usingToolIds, id))}
            summary={
              inheritsTools
                ? `${toolRows.length} from ${baseLabel}`
                : toolRows.length > 0
                  ? `${toolRows.length} attached`
                  : 'Nothing attached'
            }
            empty={
              inheritsTools ? <p>{baseLabel} has no tools.</p> : <p>No tools attached.</p>
            }
          />
        )}
      </FacetCard>

      <FacetCard
        row
        summary={countOf(skillRows.length, 'skill')}
        title="Skills"
        icon={BookOpen}
        hint="Written know-how it follows."
        anchorId={anchors.skills}
        origin={skillsOrigin}
        disabled={switchDisabled}
        showSwitch={overrideMode}
        onUseBase={() => followBase('skills')}
        onOverride={() => overrideFacet('skills', { skills: base?.skill_version_ids ?? [] })}
      >
        {driftNote('skills')}
        {unreadableSkills ? (
          <>
            <Note>These skills are managed as JSON.</Note>
            <div className="flex flex-col">
              {skillRows.map((item) => (
                <AttachmentRow key={item.id} item={item} icon={skillIcon(item)} />
              ))}
            </div>
          </>
        ) : (
          <Attached
            items={skillRows}
            icon={skillIcon}
            addLabel="Add skill"
            onAdd={inheritsSkills ? undefined : () => setPicking('skills')}
            onRemove={
              inheritsSkills ? undefined : (id) => commit(withoutSkillPatch(usingSkillIds, id))
            }
            summary={
              inheritsSkills
                ? `${skillRows.length} from ${baseLabel}`
                : skillRows.length > 0
                  ? `${skillRows.length} attached`
                  : 'Nothing attached'
            }
            empty={
              inheritsSkills ? <p>{baseLabel} has no skills.</p> : <p>No skills attached.</p>
            }
          />
        )}
      </FacetCard>

      <FacetCard
        row
        summary={voiceSummary}
        title="Voice & rules"
        icon={Mic2}
        hint="How it sounds, and which rules apply."
        anchorId={anchors.guardrails}
        origin={personaOrigin}
        disabled={switchDisabled}
        showSwitch={overrideMode}
        onUseBase={() => followBase('persona')}
        onOverride={() =>
          overrideFacet(
            'persona',
            base?.persona_id ? setPersonaPatch(base.persona_id) : clearPersonaPatch(),
          )
        }
      >
        {driftNote('persona')}
        {/* The switch governs the persona only: policies never override (see
            the note under them), so they stay editable either way. */}
        <div id={anchors.persona} className="flex scroll-mt-2 flex-col gap-1.5">
          <Label>Persona — how it sounds</Label>
          {personaOrigin === 'base' ? (
            <Note>
              Sounds like{' '}
              <span className="font-medium text-ink-2">
                {base ? (base.persona_name ?? 'its own voice') : '…'}
              </span>
              , from {baseLabel}.
            </Note>
          ) : (
            <Select
              value={personaValue}
              onValueChange={(next) => {
                if (next === OWN_VOICE) return commit(clearPersonaPatch());
                return commit(setPersonaPatch(next));
              }}
            >
              <SelectTrigger aria-label={`Persona for ${subject}`}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={OWN_VOICE}>Its own voice</SelectItem>
                {personaItems.map((persona) => (
                  <SelectItem key={persona.id} value={persona.id}>
                    {persona.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>

        {mandatoryPolicies.length > 0 && (
          <div className="rounded-btn border border-line-2 bg-neutral-soft/40 p-3">
            <p className="mb-1.5 text-xs font-semibold tracking-wide text-ink-3 uppercase">
              Always applied
            </p>
            <ul className="flex flex-col gap-1">
              {mandatoryPolicies.map((policy) => (
                <li key={policy.id} className="flex items-center gap-2 text-sm text-ink-2">
                  <Badge tone="danger">Mandatory</Badge>
                  <span>{policy.name}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="flex flex-col gap-2">
          <Label>Optional policies</Label>
          <Attached
            items={policyRows}
            icon={policyIcon}
            addLabel="Add policy"
            onAdd={() => setPicking('policies')}
            onRemove={(id) => commit(togglePolicyPatch(record, id))}
            summary={policyRows.length > 0 ? `${policyRows.length} attached` : 'Nothing attached'}
            empty={<p>No optional policies attached.</p>}
          />
          {/* Policies never override — see `POLICIES_ARE_ADDITIVE`: this list
              adds to what already binds, and must never read as the whole set. */}
          <Note>
            Policies stack: the crew's, {baseLabel}'s, and anything added here
            all apply.
          </Note>
        </div>
      </FacetCard>
      </div>

      <PickerDialog
        isOpen={picking === 'tools'}
        onClose={() => setPicking(null)}
        adapter={toolPickerAdapter()}
        attached={usingToolIds}
        onCommit={(picked: PickerOption[]) =>
          commit(withToolsPatch(usingToolIds, picked.map((option) => option.id)))
        }
        description="Search or browse approved tools."
      />
      <PickerDialog
        isOpen={picking === 'skills'}
        onClose={() => setPicking(null)}
        adapter={catalogPickerAdapter({ noun: 'skill', keyPrefix: 'skills', options: skillOptions })}
        attached={usingSkillIds}
        onCommit={(picked: PickerOption[]) =>
          commit(withSkillsPatch(usingSkillIds, picked.map((option) => option.id)))
        }
        description="Attaching pins this version; edits won’t apply until you re-attach."
      />
      <PickerDialog
        isOpen={picking === 'policies'}
        onClose={() => setPicking(null)}
        adapter={catalogPickerAdapter({
          noun: 'policy',
          plural: 'policies',
          keyPrefix: 'policies',
          options: policyOptions,
        })}
        attached={memberPolicyIds(record)}
        onCommit={(picked: PickerOption[]) =>
          commit(attachPoliciesPatch(record, picked.map((option) => option.id)))
        }
        title="Add policies"
        description="Optional guidance — mandatory policies aren’t listed here."
      />
    </>
  );
}
