/**
 * MemberInspector — the side-panel editor for a selected crew-member node.
 * Edits map to a `params.members` entry on the lead Agent node via
 * the mutation helpers in `members-projection.ts`; this component is pure UI and
 * never touches the members array itself. Text fields update live and commit
 * one history entry on blur (mirroring `ParamPanel`'s text controls); the model
 * pick is a discrete commit.
 *
 * CW-MC 1.3: tools and skills are now real pickers over the workspace catalogs
 * (the same `AttachmentPicker` the agent detail page uses), not read-only chips
 * — equipping a member no longer means hand-editing JSON. Each toggle is a
 * discrete commit, so it is one undo step.
 *
 * A member still carrying pre-CW-MC inline `tools` dicts is shown read-only with
 * a one-click, confirm-guarded switch to picker-managed ids. We do not migrate
 * silently: the flow JSON is the user's, and rewriting it under them on mere
 * selection is the surprise IC7 exists to prevent.
 *
 * CW-MC 3.3: each facet's control group carries its `MEMBER_FACET_ANCHORS` id,
 * so clicking that facet's tile on the canvas strip scrolls here and flashes it
 * — the inline counterpart of the drawer's scroll-to-section.
 *
 * ## It is the step panel's twin now
 *
 * It used to be a bare scrolling column — no frame, no identity band, its one
 * verb ("Remove member") a ghost button at the bottom of the scroll. A step's
 * panel beside it is a card with a washed header naming what you are looking
 * at and a sticky footer holding the verbs. Two inspectors of two objects on
 * one canvas, drawn as two different kinds of thing.
 *
 * So this is `StepPanelShell` + `PanelIdentityBand` + a sticky footer, floating
 * in its track on the same `FLOAT_INSET_PX` gutter the step panel's card keeps
 * — which is exactly what `RIGHT_DOCK_TRACK` being `--inspector-w` was for
 * (2026-08-16: the track is the *form's* width plus that gutter on both
 * sides). What differs from a step's panel is content and only content: a
 * member has no run of its own to chip, and no id other steps reference, so its
 * name is a field in the body rather than an editable title.
 *
 * ## It speaks the agent editor's language, and tells the truth about
 * inheritance
 *
 * The body was a flat stack of eight micro-labels — Based on, Name,
 * Description, Instructions, Model, Tools, Skills, Persona, Policies — with a
 * raw checkbox column for two of them. The panel that edits the *lead* on this
 * same canvas (`AgentConfigDrawer` → `AgentConfigSections`) had long since
 * become titled cards with an icon, one plain sentence of explanation, and
 * `PickerDialog` behind an "Add" button. Two editors of two agents on one
 * canvas, in two dialects.
 *
 * This adopts the drawer's dialect verbatim — `Section density="compact"`, the
 * same headings ("Tools", "Skills", "Voice & rules"), the same explainer copy
 * where it applies, `AttachmentRow` + `PickerDialog` in place of the checkbox
 * columns. Nothing here is new drawing; the member panel simply stopped being
 * the one surface that hand-rolled its own.
 *
 * The other half is not cosmetic. A member with a base agent **inherits**
 * instructions, model, tools, skills and persona from it, field by field, on
 * key presence (`_resolve_member_agents`) — and the panel used to describe that
 * runtime in words that were, in two places, simply false: a persona dropdown
 * reading "No persona" for a member that speaks in its agent's voice, and
 * "Nothing attached" over a tools list the runtime fills from the agent. Every
 * section that can inherit now carries a state chip and, where it is the
 * member's own, a way to hand it back. `member-capabilities.ts` owns the
 * derivation and states each rule against the harness function it mirrors.
 *
 * What this panel deliberately did **not** take from the crew-panel design:
 * a footer Save + dirty count (the editor is live-edit with one Publish), a
 * per-member colour picker (tile hue is derived from node kind), an inline
 * editable name in the header (a deliberate choice), an in-panel capability
 * strip and jump rail (`MemberReadthrough` already puts both on the canvas), a
 * Knowledge card (members have no knowledge field), and client-side skill tiles
 * (`PickerDialog` is this app's answer to the same problem, and it is
 * search-first).
 *
 * ## The cards are shared with the crew lead
 *
 * Instructions, model, built-in tools, tools, skills and voice & rules moved
 * into `AgentFacetCards`, which the crew lead's panel renders too, over its
 * `overrides` param. What stays here is what only a member has: its Role (base
 * agent, name, description), the identity band, and the footer verbs.
 */

import { Bot, Trash2, UserRound, X, MessagesSquare } from 'lucide-react';
import { useEffect, useState } from 'react';

import { Button, Input, Label } from '../../components/ui';
import { docsUrl } from '../../lib/docs';
import { cn } from '../../lib/ui/utils';
import { AgentFacetCards, FacetCard, Note } from './AgentFacetCards';
import { StepCard } from '../steppanel/StepCard';
import { AgentReferenceControl } from './AgentReferenceControl';
import { NEUTRAL_AGENT_INSTRUCTIONS } from './create-agent-in-place';
import { flashAnchor, focusMemberFacet, MEMBER_AGENT_ANCHOR, MEMBER_FACET_ANCHORS } from '../steppanel/inspector-focus';
import { FLOAT_INSET_CLASS } from '../steppanel/inspector-layout';
import type { MemberFacet } from './member-readthrough';
import { memberAgentId, savedAsAgentPatch, setAgentPatch } from './member-capabilities';
import type { MemberRecord, SyntheticMemberNode } from './members-projection';
import { MemberIcon } from '../canvas/node-icons';
import { PanelIdentityBand } from '../steppanel/panel-identity';
import { PanelScaleContext } from '../steppanel/panel-scale';
import { StepPanelShell } from '../steppanel/StepPanelShell';
import {
  DocsLink,
  HistoryControls,
  PanelMenu,
  type StepHistoryControls,
} from '../steppanel/StepPanelHeader';
import { MEMBER_TILE, PANEL_TILE_ICON_SIZE } from '../canvas/tiles';

export interface MemberInspectorProps {
  member: SyntheticMemberNode;
  /** Live (per-keystroke) text edit — updates the draft, no history entry. */
  onInput: (patch: Partial<MemberRecord>) => void;
  /** Discrete edit (model pick) — its own history entry. */
  onChange: (name: 'model_profile' | 'model_tier', value: string) => void;
  /** Blur-time commit for a text edit — exactly one history entry per edit. */
  onCommit: () => void;
  /** Discrete patch commit (a picker toggle, the legacy switch) — one entry. */
  onCommitPatch?: (patch: Partial<MemberRecord>) => void;
  /** Remove this member (already confirmed by the caller's dialog). */
  onRemove: () => void;
  /** **Test this member**. Focuses the crew's docked test chat and
   *  names this member in its placeholder. Absent on a canvas with no crew
   *  chat to focus, and the footer then carries no test verb rather than a
   *  dead one. */
  onTest?: () => void;
  /** Give the track back while keeping the member selected on the canvas — the
   *  same contract as the step panel's close. */
  onClose?: () => void;
  /** The canvas's undo / redo, as the step panel's header shows it. */
  history?: StepHistoryControls;
  /** A capability tile was clicked on the canvas: scroll to that facet's control
   *  and flash it. The `nonce` is what makes a *repeat* click on the same tile
   *  re-focus — the facet alone would be an unchanged prop. */
  focusFacet?: { facet: MemberFacet; nonce: number } | null;
  /** Soft freeze: a Composer turn is in flight, so hold the user's
   *  edits — the same treatment `ParamPanel` gives the node inspector. */
  readOnly?: boolean;
  /** In the member workbench (the drawer a member opens in, like a step's):
   *  the drawer gives the inset and its bar carries the ✕, and Test this
   *  member focuses the chat pane beside the form rather than the dock. It
   *  also draws the cards at the workbench scale, as the lead's are. */
  inWorkbench?: boolean;
  /** The crew's name, for Save as new agent's default "<agent> (<crew>)". */
  crewName?: string;
}

function str(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

/** A labelled control group. */
function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label>{label}</Label>
      {children}
    </div>
  );
}

/** What a crew member *is*, in the header's subtitle slot. */
const MEMBER_SUBTITLE = 'Crew member · a delegate the lead can hand work to';

/** ⓘ: where crew members are explained. */
const MEMBER_DOCS = docsUrl('user-guide/agents-and-ai/agents');

export function MemberInspector({
  member,
  onInput,
  onChange,
  onCommit,
  onCommitPatch,
  onRemove,
  onTest,
  onClose,
  history,
  focusFacet,
  readOnly,
  inWorkbench = false,
  crewName,
}: MemberInspectorProps) {
  const record = member.member;
  const [confirming, setConfirming] = useState(false);

  /* Keyed on the nonce alone: clicking the same tile twice must re-focus, and
     the facet is read fresh each time. */
  const focusNonce = focusFacet?.nonce;
  const focusTarget = focusFacet?.facet;
  useEffect(() => {
    if (focusNonce === undefined || !focusTarget) return;
    focusMemberFacet(focusTarget);
  }, [focusNonce, focusTarget]);

  const basedOnId = memberAgentId(record);
  const commit = (patch: Partial<MemberRecord>) => onCommitPatch?.(patch);
  const name = str(record.name) || 'Unnamed member';

  return (
    /* The card floats in its track on the one gutter every floating thing in
       the editor keeps. `min-w-0` / `min-h-0`: a grid item defaults to
       `min-width:auto` and will not shrink under its content. */
    <PanelScaleContext.Provider value={inWorkbench ? 'workbench' : 'panel'}>
    <div className={cn('flex h-full min-h-0 min-w-0 flex-col', !inWorkbench && FLOAT_INSET_CLASS)}>
      <StepPanelShell>
        <PanelIdentityBand
          tile={MEMBER_TILE}
          /* The same drawing the canvas tile carries. */
          icon={<MemberIcon size={PANEL_TILE_ICON_SIZE} />}
          /* Plain text: a member's name is edited where it is read, in Role. */
          title={
            <span className="block truncate text-base font-extrabold text-ink" title={name}>
              Member · {name}
            </span>
          }
          subtitle={
            <p className="truncate text-xs text-ink-3" title={MEMBER_SUBTITLE}>
              {MEMBER_SUBTITLE}
            </p>
          }
          /* The step panel's header controls, in its order — one canvas
             history, the docs for what this edits, and the ⋯ verbs. Remove
             asks in the footer, as the footer's own button does. */
          aside={
            <>
              {history && !readOnly && <HistoryControls history={history} />}
              <DocsLink href={MEMBER_DOCS} label="Read about crew members" />
              <PanelMenu
                noun="member"
                copy={{ label: 'Copy member name', text: name }}
                /* Change agent…: swap the agent in place, so the member keeps
                   its place in the crew, its name and its brief to the lead.
                   The picker is *Based on*; this brings it into view. */
                onReplace={() => {
                  const field = flashAnchor(MEMBER_AGENT_ANCHOR);
                  field?.querySelector<HTMLElement>('[role="combobox"]')?.focus();
                }}
                replaceLabel="Change agent…"
                replaceTakesFocus
                onDelete={() => setConfirming(true)}
                deleteLabel="Remove member"
                readOnly={readOnly}
              />
              {onClose && !inWorkbench && (
                <Button
                  variant="icon"
                  onClick={onClose}
                  aria-label="Close the member panel"
                  className="size-[30px] shrink-0 rounded-btn pointer-coarse:size-11"
                  icon={<X className="size-[19px]" aria-hidden />}
                />
              )}
            </>
          }
        />

        {readOnly && (
          <p className="border-b border-line bg-surface-2 px-4 py-2 text-sm text-ink-3">
            The Composer is editing this flow — your changes are paused.
          </p>
        )}
        <div
          inert={readOnly || undefined}
          className={cn(
            'flex w-full flex-1 flex-col gap-5 overflow-y-auto p-4',
            readOnly && 'opacity-60',
          )}
        >
          <FacetCard title="Role" icon={UserRound} hint="Who this member is in the crew.">
            {/* Name and description share a row once there is room: two short
                fields need not cost two full-width rows. */}
            <div className="@container/role">
              <div className="grid gap-3 @md/role:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
                <Field label="Name">
                  <Input
                    value={str(record.name)}
                    aria-label="Member name"
                    placeholder="e.g. Researcher"
                    onChange={(event) => onInput({ name: event.target.value })}
                    onBlur={onCommit}
                  />
                </Field>

                <Field label="Description">
                  <Input
                    value={str(record.description)}
                    aria-label="Member description"
                    placeholder="What this member is for"
                    onChange={(event) => onInput({ description: event.target.value })}
                    onBlur={onCommit}
                  />
                </Field>
              </div>
            </div>
          </FacetCard>

          {/* The agent card, the same as the lead's: Based on, then how this
              crew uses it, then its six sections, one line each. */}
          <StepCard title="Agent" icon={Bot}>
            <div id={MEMBER_AGENT_ANCHOR}>
              <Field label="Based on">
                <AgentReferenceControl
                  value={basedOnId ?? ''}
                  label="Based on agent"
                  onChange={(next) => commit(setAgentPatch(next ? String(next) : null))}
                  newAgentName={str(record.name) || 'New agent'}
                  defaultInstructions={NEUTRAL_AGENT_INSTRUCTIONS}
                />
                {/* With a base agent, the switch below says how it is used
                    (Use base or Override). Without one — only a
                    hand-edited flow can get here since — there is nothing
                    to configure until an agent is picked. */}
                {!basedOnId && (
                  <Note>Every member is based on an agent. Pick one, or create one.</Note>
                )}
              </Field>
            </div>

            {basedOnId && (
              <AgentFacetCards
                record={record}
                baseId={basedOnId}
                subject="this member"
                onInput={onInput}
                onCommit={onCommit}
                commit={commit}
                onModelChange={onChange}
                anchors={MEMBER_FACET_ANCHORS}
                readOnly={readOnly}
                onSavedAsAgent={onCommitPatch ? (agentId) => commit(savedAsAgentPatch(agentId)) : undefined}
                crewName={crewName}
              />
            )}
          </StepCard>
        </div>


        {/* The rhythm, for a member: the verb pinned at the foot where a primary
            action belongs, so it is reachable without scrolling past however many
            tools this member is carrying. `run` is the variant the step panel's
            own one-per-panel action beside a delete uses — outlined brand ink,
            not a filled primary, because the filled one on this screen is Publish.

            The remove confirm takes the whole strip rather than opening a dialog:
            it is a question about the thing the panel is already showing, and the
            answer is two buttons.

             kept this footer as it is. The design proposed **Save changes**
            with a dirty count beside it, which is right for the agent editor it
            was borrowed from and wrong here: the flow editor is live-edit with
            undo history and one Publish, so a per-panel save would be a second,
            competing save model on the same screen. */}
        <footer className="flex shrink-0 flex-col gap-2 border-t border-line bg-surface px-3 py-2.5">
          {confirming ? (
            <>
              <p className="text-sm text-ink-2">Remove this member from the crew?</p>
              <div className="flex items-center gap-2">
                <Button
                  variant="danger"
                  onClick={onRemove}
                  disabled={readOnly}
                  className="h-[38px] flex-1 rounded-md pointer-coarse:h-11"
                >
                  Remove member
                </Button>
                <Button
                  variant="secondary"
                  onClick={() => setConfirming(false)}
                  className="h-[38px] rounded-md pointer-coarse:h-11"
                >
                  Cancel
                </Button>
              </div>
            </>
          ) : (
            <div className="flex items-center gap-2">
              {onTest && (
                <Button
                  variant="run"
                  icon={<MessagesSquare className="size-3.5" aria-hidden />}
                  onClick={onTest}
                  disabled={readOnly}
                  /* Deferred #3, said out loud rather than implied. A crew
                     runs as a conversation, so there is no server route that
                     exercises one member on its own; this opens the crew's test
                     chat with the member named in it. A button that claimed to
                     run one agent and quietly ran the whole crew would be the
                     worse half of that trade. */
                  title={
                    inWorkbench
                      ? `Focuses the test chat beside this panel, with ${name} named in it.`
                      : `Opens the crew's test chat with ${name} named in it.`
                  }
                  className="h-[38px] flex-1 rounded-md pointer-coarse:h-11"
                >
                  Test this member
                </Button>
              )}
              <Button
                variant="danger"
                onClick={() => setConfirming(true)}
                disabled={readOnly}
                aria-label="Remove member"
                title="Remove member"
                className="size-[38px] shrink-0 rounded-md px-0 pointer-coarse:size-11"
                icon={<Trash2 className="size-[18px]" aria-hidden />}
              />
            </div>
          )}
        </footer>
      </StepPanelShell>
    </div>
    </PanelScaleContext.Provider>
  );
}
