/**
 * The crew lead's own controls — the ones the generic field renderer cannot
 * draw from a manifest alone (crew-lead panel review, 2026-11-01):
 *
 * - **Based on, agent cards, members.** The picker says *which* agent; the
 *   agent cards (shared with the member panel) show what it brings and
 *   edit what this crew changes; the members list says who it can hand work
 *   to, and opens their panels — it never edits a member itself.
 * - **Answer as.** Most crews answer in a paragraph, so the field builder only
 *   opens once the author asks for structured fields.
 * - **Durations and money.** A wait is stored in seconds but read in hours; a
 *   cost cap is a dollar amount.
 */

import { useQuery } from '@tanstack/react-query';
import { Users } from 'lucide-react';
import { useRef, useState } from 'react';

import {
  IconChip,
  Input,
  Row,
  RowAddButton,
  RowList,
  SegmentedTabs,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui';
import { getAgent } from '../../lib/api/agents';
import { memberBuiltinEntries } from '../../lib/builtin-tools';
import { cn } from '../../lib/ui/utils';
import { AgentFacetCards } from './AgentFacetCards';
import { AgentReferenceControl, useAgentName } from './AgentReferenceControl';
import { MEMBER_FACET_ANCHORS } from '../steppanel/inspector-focus';
import {
  builtinsOrigin,
  memberAgentId,
  memberFacetOrigin,
  memberSkillCount,
  memberToolCount,
  patchRecord,
} from './member-capabilities';
import { memberNodeId, projectMembers, type MemberRecord } from './members-projection';
import { PanelField } from '../params/PanelField';
import { SchemaBuilder } from '../params/SchemaBuilder';
import type { NodeInstance } from '../types';

const NUMBER_CLASS = 'h-[34px] px-2 py-0 text-right text-sm font-bold';

/** The lead's agent card: which agent it is based on. What that agent brings,
 *  and what this crew changes, are the agent cards below. */
export function CrewLeadAgentField({
  value,
  onChange,
  description,
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  description?: string | null;
}) {
  const agentId = value == null || value === '' ? null : String(value);
  return (
    <PanelField label="Based on">
      <AgentReferenceControl
        value={value}
        label="Based on agent"
        onChange={onChange}
        description={description}
      />
      {/* With an agent picked, the Settings card below says how it is used
          (Use base or Override). */}
      {!agentId && <p className="text-sm text-ink-3">Pick the agent that leads this crew, or create one.</p>}
    </PanelField>
  );
}

/** The lead's `overrides` record, read defensively (flow JSON is editable). */
function leadOverrides(value: unknown): MemberRecord {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as MemberRecord)
    : {};
}

/**
 * The member's agent cards, for the lead. They edit the lead's
 * `overrides` param, which `_apply_lead_overrides` reads by the member's rules.
 *
 * Every patch is applied to the *latest* record, not the rendered one: the
 * model picker sets its two keys one after the other, before a re-render, and
 * the second would otherwise undo the first.
 */
export function CrewLeadFacetCards({
  agentId,
  value,
  onInput,
  onChange,
  onCommit,
  readOnly,
  onSavedAsAgent,
  crewName,
}: {
  agentId: unknown;
  value: unknown;
  onInput: (value: unknown) => void;
  onChange: (value: unknown) => void;
  onCommit: () => void;
  readOnly?: boolean;
  /** Repoint the lead at the saved agent and clear `overrides`. */
  onSavedAsAgent?: (agentId: string) => void;
  crewName?: string;
}) {
  const latest = useRef<MemberRecord>(leadOverrides(value));
  latest.current = leadOverrides(value);
  const baseId = agentId == null || agentId === '' ? null : String(agentId);
  if (!baseId) return null;
  const apply = (patch: Partial<MemberRecord>, send: (value: unknown) => void) => {
    latest.current = patchRecord(latest.current, patch);
    send(latest.current);
  };
  return (
    <AgentFacetCards
      record={latest.current}
      baseId={baseId}
      subject="the lead"
      onInput={(patch) => apply(patch, onInput)}
      onCommit={onCommit}
      commit={(patch) => apply(patch, onChange)}
      onModelChange={(name, next) => apply({ [name]: next }, onChange)}
      /* The member's anchors: only one of the two panels is ever open, and
         the lead's canvas strip is the member strip. */
      anchors={MEMBER_FACET_ANCHORS}
      readOnly={readOnly}
      onSavedAsAgent={onSavedAsAgent}
      crewName={crewName}
    />
  );
}

/** What a member actually works with, in one line — inherited counts included,
 *  so a member based on an agent never reads as having nothing. */
function MemberMeta({ member }: { member: MemberRecord }) {
  const baseId = memberAgentId(member);
  const base = useQuery({
    queryKey: ['agent', baseId],
    queryFn: () => getAgent(baseId!),
    enabled: baseId !== null,
  }).data;
  const baseName = useAgentName(baseId);
  const hasBase = baseId !== null;
  const tools =
    (memberFacetOrigin(member, 'tools') === 'base'
      ? (base?.tool_ids?.length ?? 0)
      : memberToolCount(member)) +
    (builtinsOrigin(member, hasBase) === 'base'
      ? (base?.builtin_tools?.length ?? 0)
      : memberBuiltinEntries(member.builtin_tools).length);
  const skills =
    memberFacetOrigin(member, 'skills') === 'base'
      ? (base?.skill_version_ids?.length ?? 0)
      : memberSkillCount(member);
  const parts = [
    `${tools} tool${tools === 1 ? '' : 's'}`,
    ...(skills ? [`${skills} skill${skills === 1 ? '' : 's'}`] : []),
    ...(hasBase ? [`based on ${baseName ?? '…'}`] : []),
  ];
  return <>{parts.join(' · ')}</>;
}

/** The Members card: who the lead can hand work to. Members live on the
 *  canvas as tiles, so this only names them and opens their panels. */
export function CrewMembersField({
  instance,
  onSelectStep,
  onAddMember,
}: {
  instance: NodeInstance;
  onSelectStep?: (id: string) => void;
  onAddMember?: () => void;
}) {
  const members = projectMembers(instance).memberNodes;
  return (
    <div className="flex flex-col gap-1.5" data-testid="crew-lead-members">
      {members.length > 0 && (
        <RowList className="overflow-hidden rounded-md border border-line">
          {members.map((member) => (
            <Row
              key={member.id}
              className="px-3 py-2"
              icon={<IconChip icon={Users} size={28} tone="neutral" />}
              title={member.name || 'Unnamed member'}
              meta={<MemberMeta member={member.member} />}
              actions={
                onSelectStep && (
                  <button
                    type="button"
                    className="touch-target rounded-btn px-2 py-1 text-sm font-semibold text-brand-ink hover:bg-brand-soft"
                    onClick={() => onSelectStep(memberNodeId(instance.id, member.index))}
                  >
                    Open
                  </button>
                )
              }
            />
          ))}
        </RowList>
      )}
      {onAddMember && <RowAddButton label="Add member" onClick={onAddMember} />}
      {/* With members, nothing to add: the panel's header already says they
          are the tiles beside the lead. */}
      {members.length === 0 && (
        <p className="text-xs leading-snug text-ink-3">
          No members yet — the lead works alone until you add one.
        </p>
      )}
    </div>
  );
}

type AnswerMode = 'text' | 'structured';

function hasFields(value: unknown): boolean {
  if (value == null || value === '') return false;
  if (typeof value === 'string') return value.trim() !== '';
  if (typeof value !== 'object') return false;
  const properties = (value as { properties?: unknown }).properties;
  return Boolean(properties && typeof properties === 'object' && Object.keys(properties).length);
}

/** The Answer card: a paragraph by default, fields once asked for. Switching
 *  back to Text clears the fields — undo brings them back. */
export function AnswerShapeField({
  value,
  onChange,
}: {
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const [asked, setAsked] = useState(false);
  const mode: AnswerMode = asked || hasFields(value) ? 'structured' : 'text';
  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-bold text-ink">Answer as</span>
        <SegmentedTabs<AnswerMode>
          aria-label="Answer as"
          value={mode}
          onChange={(next) => {
            setAsked(next === 'structured');
            if (next === 'text' && value != null) onChange(null);
          }}
          options={[
            { value: 'text', label: 'Text' },
            { value: 'structured', label: 'Structured fields' },
          ]}
        />
      </div>
      {mode === 'text' ? (
        <p className="text-sm leading-relaxed text-ink-2">
          The crew replies in a paragraph. When it runs as a Crew step, later steps read it as{' '}
          <code className="rounded-sm bg-surface-2 px-1 font-mono text-xs">answer</code>.
        </p>
      ) : (
        <SchemaBuilder
          label="Fields"
          description="The crew fills these instead of writing a paragraph. When it runs as a Crew step, they are the step's output."
          value={value}
          onChange={onChange}
          sample={ANSWER_SAMPLE}
          framed
        />
      )}
    </div>
  );
}

const ANSWER_SAMPLE = {
  prompt: 'Paste one answer you want the crew to give. Tick the fields it must always fill.',
  placeholder: '{\n  "summary": "…",\n  "sources": ["https://…"]\n}',
  action: 'Paste an example answer',
};

const UNITS = [
  { value: 'minutes', label: 'minutes', seconds: 60 },
  { value: 'hours', label: 'hours', seconds: 3600 },
  { value: 'days', label: 'days', seconds: 86_400 },
] as const;
type Unit = (typeof UNITS)[number]['value'];

/** The largest unit the stored seconds divide into evenly. */
function unitFor(seconds: number): Unit {
  for (const unit of [...UNITS].reverse()) {
    if (seconds > 0 && seconds % unit.seconds === 0) return unit.value;
  }
  return 'minutes';
}

/** A control's error wiring: `aria-invalid` paints the house error border
 *  (the house `Input`), `aria-describedby` reads the row's message. */
export interface InvalidProps {
  invalid?: boolean;
  describedBy?: string;
}

/** A wait, read in minutes/hours/days and stored in seconds. */
export function DurationInput({
  value,
  onChange,
  label,
  invalid,
  describedBy,
}: {
  value: unknown;
  onChange: (seconds: number | null) => void;
  label: string;
} & InvalidProps) {
  const seconds = typeof value === 'number' ? value : Number(value) || 0;
  const [unit, setUnit] = useState<Unit>(() => unitFor(seconds));
  const factor = UNITS.find((entry) => entry.value === unit)!.seconds;
  const amount = value == null || value === '' ? '' : String(+(seconds / factor).toFixed(2));
  return (
    <div className="flex items-center gap-1.5">
      <Input
        type="number"
        min={0}
        step="any"
        aria-label={label}
        aria-invalid={invalid || undefined}
        aria-describedby={invalid ? describedBy : undefined}
        className={cn(NUMBER_CLASS, 'w-[72px]')}
        value={amount}
        onChange={(event) =>
          onChange(event.target.value === '' ? null : Number(event.target.value) * factor)
        }
      />
      <Select value={unit} onValueChange={(next) => setUnit(next as Unit)}>
        <SelectTrigger aria-label={`${label} unit`} className="h-[34px] w-[104px] py-0 text-sm">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {UNITS.map((entry) => (
            <SelectItem key={entry.value} value={entry.value}>
              {entry.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** A whole number of turns, at least one. */
export function TurnsInput({
  value,
  onChange,
  label,
  invalid,
  describedBy,
}: {
  value: unknown;
  onChange: (turns: number | null) => void;
  label: string;
} & InvalidProps) {
  return (
    <Input
      type="number"
      min={1}
      step={1}
      aria-label={label}
      aria-invalid={invalid || undefined}
      aria-describedby={invalid ? describedBy : undefined}
      className={cn(NUMBER_CLASS, 'w-[80px]')}
      value={value == null ? '' : String(value)}
      onChange={(event) =>
        onChange(event.target.value === '' ? null : Number(event.target.value))
      }
    />
  );
}

/** A dollar amount; empty means no limit. */
export function MoneyInput({
  value,
  onChange,
  label,
  invalid,
  describedBy,
}: {
  value: unknown;
  onChange: (amount: number | null) => void;
  label: string;
} & InvalidProps) {
  return (
    <div
      className={cn(
        'flex h-[34px] w-[120px] items-center overflow-hidden rounded-btn border bg-surface',
        invalid ? 'border-danger' : 'border-line-2 focus-within:border-brand',
      )}
    >
      <span className="flex h-full items-center border-r border-line bg-surface-2 px-2 text-sm text-ink-3">
        $
      </span>
      <Input
        type="number"
        min={0}
        step="0.01"
        aria-label={label}
        placeholder="No limit"
        aria-invalid={invalid || undefined}
        aria-describedby={invalid ? describedBy : undefined}
        className="h-full min-w-0 flex-1 rounded-none border-0 bg-transparent px-2 py-0 text-right text-sm font-bold shadow-none placeholder:font-normal focus:shadow-none"
        value={value == null ? '' : String(value)}
        onChange={(event) =>
          onChange(event.target.value === '' ? null : Number(event.target.value))
        }
      />
    </div>
  );
}
