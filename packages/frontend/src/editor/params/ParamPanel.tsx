/**
 * ParamPanel — the inspector (demo `.panel.side-right`) for the selected
 * step. Renders a control for every `ParamField.type`, honors
 * `display_options.show` (a field appears only when a sibling param holds one
 * of the listed values), turns `load_options_method` into a dynamic dropdown,
 * and offers an expression stub: for text/code fields it lists the upstream
 * step names you can reference with `{{ }}`. Overlay primitives are Radix (do not hand-roll
 * selects).
 *
 * The panel is controlled: it reads the node's current `params` and reports
 * every edit up via `onChange`; the canvas owns the draft state.
 */

import { useQuery } from '@tanstack/react-query';
import { Settings2, SlidersHorizontal } from 'lucide-react';
import {
  useCallback,
  useContext,
  useEffect,
  isValidElement,
  useId,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from 'react';
import { Link } from 'react-router';

import { CountChip, Label, LabelDefaultVariant, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Slider, Switch, noticeBox, Timestamp } from '../../components/ui';
import { FilterBuilder, type FilterMap } from '../../components/knowledge/FilterBuilder';
import { CLOUD_FUNCTION_CONNECTION_MENU, CLOUD_FUNCTION_CONNECTIONS } from '../../lib/api/cloud-functions';
import { listKnowledgeBases } from '../../lib/api/knowledge';
import { codeDigest } from '../../lib/api/code';
import { cn } from '../../lib/ui/utils';
import { type CodeLanguage } from '../code/CodeEditor';
import { CodeGenSection, useCodeGen } from '../code/CodeGenSection';
import { DeclarativeNodeTest } from '../test-data/DeclarativeNodeTest';
import { DigestActivity } from '../DigestActivity';
import { CodeRunSection, codeRunSummary, useCodeRun, useSchemaInfer } from '../code/CodeRunSection';
import { isKnowledgeBound } from '../knowledge-nodes';
import { assetKindLabel, listAssets } from '../../lib/api/assets';
import { importSnippet, listFlowPackages, type PackageSet } from '../../lib/api/packages';
import { getAppRuntime } from '../../lib/api/app-runtime';
import { listAppVersions, listApps } from '../../lib/api/apps';
import { listCredentialTypes } from '../../lib/api/credentials';
import { RECORD_SOURCE_CONNECTIONS } from '../../lib/api/records';
import type { FieldPreview, StepContract, TriggerHealth } from '../../lib/api/flows';
import { AgentReferenceControl, NewAgentDefaultsContext, useAgentName } from '../members/AgentReferenceControl';
import { NEUTRAL_AGENT_INSTRUCTIONS } from '../members/create-agent-in-place';
import { CompactSettingRow, CompactSettingsList } from './CompactSettingsList';
import {
  AnswerShapeField,
  CrewLeadAgentField,
  CrewLeadFacetCards,
  CrewMembersField,
  DurationInput,
  MoneyInput,
  TurnsInput,
} from '../members/CrewLeadFields';
import { CrewReferenceControl } from '../members/CrewReferenceControl';
import { LoopBodyReferenceControl } from '../subflow/LoopBodyReferenceControl';
import { CONTROL_CLASS, toText } from './controls';
// The reusable half of the param renderers lives in `components/fields` so the
// extension config form uses these exact controls rather than a second
// implementation of the same `ParamField` vocabulary. Re-exported below because
// this module has been their import path since.
import {
  CredentialControl,
  JsonControl,
  SelectControl,
  isFieldVisible,
  loadOptionsMethod,
  parseJsonParam,
} from '../../components/fields/param-fields';
import { ExpressionModeField } from './ExpressionModeField';
import { shortFieldHint, partitionSettingsFields } from './field-hints';
import { ModelPickerControl } from './ModelPickerControl';
import { PanelField } from './PanelField';
import { previewLine, useExpressionPreview } from '../use-expression-preview';
import { refKey } from './pill-types';
import { upstreamPorts, type UpstreamRef } from './upstream-ref';
import { useEscapeLayer } from '../canvas/keyboard';
import { StepPanelHeader, type StepHistoryControls } from '../steppanel/StepPanelHeader';
import { StepPanelShell } from '../steppanel/StepPanelShell';
import {
  CREW_LEAD_TYPES,
  crewLeadLimitProblems,
  type CrewLeadLimitField,
  SCHEDULE_TRIGGER_TYPE,
  scheduleTriggerProblems,
  VARIABLE_ASSIGNMENTS_PARAM,
  VARIABLE_WRITER_TYPES,
  WEBHOOK_TRIGGER_TYPES,
} from '../flow-lint';
import { BranchesCard } from '../steppanel/BranchesCard';
import { NextRunsCard } from '../steppanel/NextRunsCard';
import { UndeclaredVariablesNotice } from '../steppanel/UndeclaredVariablesNotice';
import { claimCardFields, planCards, summarizeCard } from '../steppanel/card-inventory';
import { CodePane, CodeRunButton } from '../steppanel/CodePane';
import { accessorAffix, inputAccessor } from '../steppanel/code-accessors';
import { directReadHint } from '../steppanel/direct-read';
import {
  CloudConnectionRow,
  DescribeFunctionRow,
  LambdaFunctionRow,
  missingInputs,
  useDescribeFunction,
} from '../steppanel/CloudFunctionFields';
import {
  RECORD_COLUMN_PARAMS,
  RECORDS_NODE_TYPES,
  RecordColumnRow,
  RecordConditionsRow,
  RecordOrderRow,
  RecordsListRow,
  RecordsPreview,
  recordsCredentialId,
  recordsPreviewSummary,
  useRecordsInspection,
} from '../steppanel/RecordsFields';
import { CLOUD_FUNCTION_TYPE, cloudConnectionId, useCloudCallConfirm } from '../steppanel/cloud-call-confirm';
import { MergeInputsCard, type InboundSource } from '../steppanel/MergeInputsCard';
import { CodeWorkspace } from '../steppanel/CodeWorkspace';
import { TriggerDataStrip } from '../steppanel/DataStrip';
import { TriggerPurposeCard } from '../steppanel/TriggerPurposeCard';
import { FlowDataContext, pinsWithFlowData } from '../steppanel/flow-data';
import { InsertDockSlotProvider } from '../insertpicker/dock-slot';
import { InsertTargetProvider } from '../steppanel/insert-target';
import { ReadOnlyBand, ReadOnlyProvider, useReadOnlyGuard } from '../steppanel/read-only';
import { useTestWith } from '../test-data/use-test-with';
import { CardBadge, CompactEmpty, InlineDisclosure, StepCard } from '../steppanel/StepCard';
import { ProposedEditCard } from '../steppanel/ProposedEditCard';
import type { NodeEdit } from '../composer/proposal';
import { StepPanelFooter } from '../steppanel/StepPanelFooter';
import { StepPanelNav } from '../steppanel/StepPanelNav';
import { StepRunBanner } from '../steppanel/StepRunBanner';
import { InRunBannerSlot } from '../steppanel/run-banner-slot';
import { stepNeighbours } from '../steppanel/step-order';
import { PanelScaleContext, usePanelScale } from '../steppanel/panel-scale';
import { StepSummary } from '../steppanel/step-summary';
import { tileFor } from '../canvas/tiles';
import { TONE_DOT, healthBadge } from '../trigger-health';
import { NodeSettingsSection } from './NodeSettingsSection';
import { SchemaBuilder } from './SchemaBuilder';
import { KeyValueEditor, KvModeTabs, type KvMode } from './KeyValueEditor';
import { keyValueParam } from './key-value-params';
import { kvRowCount, kvRowsLabel } from './key-value-rows';
import { useCodeData, type CodeDataSources } from '../steppanel/code-data';
import { buildCodeCatalog } from '../insertpicker/code-adapter';
import type { Catalog } from '../insertpicker/catalog';
import type { InsertPickerProps } from '../insertpicker/InsertPicker';
import { useStepContracts } from '../use-step-contract';
import { OVERRIDE_BASE_VERSIONS, withoutBaseVersions } from '../members/member-capabilities';
import {
  AGENT_PIN_PARAM,
  LEAD_OVERRIDES_PARAM,
  MEMBERS_PARAM,
  NEW_AGENT_PARAM,
  type MemberRecord,
} from '../members/members-projection';
import { groupParams, orderSetup } from './param-groups';
import type { NodeRunState } from '../run/run';
import type {
  CredentialRequirement,
  NodeInstance,
  NodeManifest,
  NodeSettings,
  ParamField,
  PinnedData,
  PinnedItem,
  VariableSpec,
} from '../types';


export { isFieldVisible, parseJsonParam };


/** A param value read as a JSON Schema object, or undefined when it is blank,
 *  a string that never parsed, or anything else. The trigger's `input_schema`
 *  is what turns hand entry into a form, and a half-typed one has to yield the
 *  JSON box rather than a broken form. */
/** A stable empty params object, so the preview hook does not re-fire. */
const EMPTY_PARAMS: Record<string, unknown> = {};

/** Talks to the Sheets API itself, but with the Records nodes' Google connections. */
const GOOGLE_SHEETS_APPEND_TYPE = 'tamtree.google_sheets_append';

function schemaParam(value: unknown): Record<string, unknown> | undefined {
  const parsed = typeof value === 'string' ? parseJsonParam(value) : value;
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return undefined;
  return parsed as Record<string, unknown>;
}

interface FieldControlProps {
  field: ParamField;
  value: unknown;
  /** What this field resolves to on the current item. */
  preview?: FieldPreview;
  /** What is wrong with the value (a schedule's cron, `scheduleTriggerProblems`):
   *  the row says so and the control turns red. `errorId` is the message's id,
   *  set by the row. Only the literal box reads it today. */
  error?: string | null;
  errorId?: string;
  upstreamNames: string[];
  onChange: (value: unknown) => void;
  /** An `options` param that may also be an expression: the select, with a
   *  ƒx switch that swaps it for the expression box. Opt-in per param (today
   *  only a Cloud Function's Region), because most choices are a vocabulary
   *  the node branches on, where a computed value has nothing to match. */
  optionsExpression?: boolean;
  /** Blur-time history commit: text/expression fields update the draft
   *  live via `onChange` per keystroke but record one undo entry on blur. */
  onCommit?: () => void;
  /** Data pills (string params only). Optional so the Radix-select /
   *  JSON controls, which never see them, keep their narrower prop types. */
  nodeNames?: Record<string, string>;
  upstreamSteps?: UpstreamRef[];
  runId?: string;
  flowId?: string;
  pinnedData?: PinnedData;
  /** The upstream steps' resolved contracts, keyed by node id — what the
   *  pill menu offers and what a pill's type is checked against. */
  contracts?: Record<string, StepContract | undefined>;
  contractsLoading?: boolean;
  /** The two non-step sources the pill menu can also offer. */
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  payload?: StepContract;
  /** Told when a data surface opens, so the panel fetches then. */
  onWantContracts?: () => void;
  /** Language for a `code` param, read from the node's sibling `language`
   *  value (defaults to python). Only the Code node threads this. */
  codeLanguage?: CodeLanguage;
  /** Design spec: the Code card header's own language toggle. Only the
   *  Code node threads this — every other field type's onChange stays
   *  scoped to its own field name, and this one deliberately writes to
   *  `language` from inside the `code` field's own render branch. */
  codeOnLanguageChange?: (language: CodeLanguage) => void;
  /** `Cmd/Ctrl-Enter` inside the editor runs the code. The
   *  visible `▶ Run code` trigger is the Code card title's accessory, not a
   *  prop on this field. */
  codeOnRun?: () => void;
  /** Opens the "Generate with AI" prompt bar. */
  codeOnGenerate?: () => void;
  /** The Generate-with-AI box, drawn inside the Code field under its toolbar. */
  codeGenerateSlot?: ReactNode;
  codeGenerateOpen?: boolean;
  /** `▶ Run code`, drawn at the right of the Code field's header row. */
  codeHeaderAccessory?: ReactNode;
  /** The last run of this code, for the editor's status bar. */
  codeLastRun?: string;
  /** `⌘E` — hand the whole editor to this step's code. */
  codeOnOpenWorkspace?: () => void;
  /** What this step's code can see (`useCodeData`) — the `@` popup's
   *  completions and the argument chips under the editor. Only the Code node
   *  threads this. */
  codeData?: CodeDataSources;
  /** Design spec: the insert picker's own catalogue — every upstream
   *  step, direct and indirect. Only the Code node threads this. */
  codeCatalog?: Catalog;
  /** Option 2: an indirect pick asks for the visible Input Data row
   *  that makes the read real. */
  codeOnIndirectInsert?: InsertPickerProps['onIndirectInsert'];
  /** Design spec: where the insert picker's `dock` frame portals to — the
   *  editor grid's own mount point, the same one the code workspace uses.
   *
   *  The spec scoped the dock to "Code step and the ⌘E workspace only", and
   *  that was right while Code was the only adopter. It is not right for a
   *  mapping row: the Set Fields mock draws the picker as a column *beside*
   *  the panel precisely so the fields and the value they are going into are
   *  on screen together, which is the whole point of the frame. Every
   *  expression param gets it now, arbitrated by `dock-slot.tsx` so a card
   *  with a trigger per row still only ever shows one. */
  overlayHost?: HTMLElement | null;
  /** Told when a picker docks or undocks, so the canvas can reserve the width
   *  it costs exactly once (`insertPickerDockInsetPx`). */
  onInsertDockOpenChange?: (open: boolean) => void;
  /** Design spec: the `Uses` line's step names select on the canvas.
   *  Only the Code node threads this — it is `ParamPanel`'s own
   *  `onSelectStep`, the same one `StepPanelNav` already uses. */
  codeOnSelectStep?: (id: string) => void;
  /** The line the Code step's code broke on, for `CodePane`'s editor to paint
   *  until the next edit, and the hook a control outside the pane uses to
   *  scroll that editor to it. Only the Code node threads these. */
  codeErrorMarker?: { line: number } | null;
  codeRevealLineRef?: MutableRefObject<((line: number) => void) | null>;
}

/** The params that hold a schema and render as the typed-row builder
 *  rather than a JSON textarea: what a trigger sends, and what a step produces. */
const SCHEMA_PARAMS = new Set(['input_schema', 'output_schema']);

/**
 * The Inputs section, shut.
 *
 * It sits under the editor because that is where the code reading it is, and
 * it is shut because the rows are *plumbing you set up once and then read from
 * your code*: after the wiring is done, the thing an author returns to this
 * step for is the code, not the rows. Open, three rows push the settings cards
 * a screen down on a tablet for information already restated as chips directly
 * under the editor.
 *
 * **Shut is only acceptable because the summary carries the count and the
 * accessors.** The whole argument is that the card must show the exact text
 * the code types; a collapsed section printing only "3 inputs" would take that
 * back. So the summary line *is* `inputs["a"] · inputs["b"]`, with the count
 * as the accessory — the answer to "what can I read here" is on screen
 * whether or not anyone opens this.
 *
 * A picker insert that creates a row must **not** open this. The caret is in
 * the editor; opening the rows steals it and scrolls the settings off a
 * tablet. The visible consent is the summary updating (count + accessor),
 * not the section expanding. The author opens it when they want to edit a
 * row.
 *
 * Every other node's key/value param is unaffected (`active` is false), and it
 * renders exactly the bare editor it did before.
 */
function CodeInputsFrame({
  active,
  names,
  help,
  tabs,
  open,
  onOpenChange,
  children,
}: {
  active: boolean;
  names: readonly string[];
  /** The field's own description. Open, the rows' column header already
   *  spells the accessor, so the summary line says this instead — one line
   *  the section already had, rather than a paragraph under the rows. */
  help?: string | null;
  /** The `Rows | JSON` switch, drawn here while open so the title, the count
   *  and the switch are one row rather than two. */
  tabs: ReactNode;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: ReactNode;
}) {
  if (!active) return children;
  return (
    <InlineDisclosure
      title="Inputs"
      description={
        open && help
          ? help
          : names.length === 0
            ? 'Values fetched before your code runs.'
            : names.map((name) => inputAccessor(name)).join(' · ')
      }
      accessory={
        <span className="flex items-center gap-2">
          {open && (
            // Inside `<summary>`: a click here would also toggle the section.
            // The tab's own handler has run by the time this one cancels it.
            <span onClick={(event) => event.preventDefault()}>{tabs}</span>
          )}
          <CountChip count={names.length} label={names.length === 1 ? 'input' : 'inputs'} />
        </span>
      }
      open={open}
      onOpenChange={onOpenChange}
    >
      {children}
    </InlineDisclosure>
  );
}

/** The Code node's Inputs rows are read back as `inputs["name"]`, so each
 *  row draws its name inside that accessor. Module-level and spelled by
 *  `code-accessors` — a stable identity per render, and the frame follows the
 *  house bracket form rather than restating it in JSX. */
const INPUT_ACCESSOR = {
  affix: accessorAffix(inputAccessor),
  spell: inputAccessor,
};

/** Param types whose control fires once per user action (select / switch /
 *  checkbox, or a textarea that already batches to blur): the change is its own
 *  undo entry. Every other type (string / code / number / unknown) edits text
 *  per keystroke, so it updates the draft live and commits one entry on blur. */
const COMMITS_ON_CHANGE = new Set<ParamField['type']>([
  'boolean',
  'options',
  'multi_options',
  'json',
  'collection',
  'credential',
  'agent_reference',
  'crew_reference',
  'loop_body_reference',
  'notice',
]);


/** The single control for one field, dispatched on `field.type`. */
/** A checklist of a `multi_options` field's choices: its static `options`, or
 *  — "Also search" on the knowledge nodes — the ones its
 *  `load_options_method` loads. Its own component so the load is a hook. */
function MultiOptionsChecklist({
  field,
  value,
  onChange,
}: {
  field: ParamField;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const loader = field.options?.length ? undefined : loadOptionsMethod(field.load_options_method);
  const loaded = useQuery({
    queryKey: ['load-options', field.load_options_method],
    queryFn: () => loader!(),
    enabled: Boolean(loader),
  });
  const options = field.options?.length ? field.options : (loaded.data ?? []);
  const selected = Array.isArray(value) ? (value as unknown[]) : [];
  if (loader && loaded.isPending) {
    return <p className="text-sm text-ink-3">Loading choices…</p>;
  }
  return (
    <div className="flex flex-col gap-1.5">
      {options.map((option) => {
        const checked = selected.includes(option.value);
        return (
          <label
            key={option.value}
            className="touch-row flex cursor-pointer items-center gap-2 text-sm text-ink"
          >
            <input
              type="checkbox"
              className="accent-brand"
              checked={checked}
              onChange={(event) =>
                onChange(
                  event.target.checked
                    ? [...selected, option.value]
                    : selected.filter((v) => v !== option.value),
                )
              }
            />
            {option.label}
          </label>
        );
      })}
    </div>
  );
}

function FieldControl(props: FieldControlProps) {
  const { field, value, upstreamNames, onChange } = props;
  /* Before the switch, because it crosses types: a literal-only param is a
     plain box whatever it is declared as. Not `ExpressionControl` with the
     affordances removed — that control still offers the `{{ }}` hint, and a
     monospace box is itself a claim that what goes in it is code. */
  if (field.literal_only) {
    return (
      <input
        className={cn(CONTROL_CLASS, props.error && 'border-danger')}
        value={toText(value)}
        aria-label={field.label}
        aria-invalid={props.error ? true : undefined}
        aria-describedby={props.error ? props.errorId : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  }
  switch (field.type) {
    case 'boolean':
      return (
        <Switch
          checked={Boolean(value)}
          onCheckedChange={onChange}
          aria-label={field.label}
        />
      );

    case 'number':
      // Compact: a count or a limit reads as one short number, not a
      // full-width box — the same reasoning `isShortControl` already applies
      // when pairing two of these into a row.
      return (
        <input
          type="number"
          className={cn(CONTROL_CLASS, 'h-[34px] w-14 text-center text-sm font-bold')}
          max={field.max_value ?? undefined}
          value={value == null ? '' : String(value)}
          onChange={(event) =>
            onChange(event.target.value === '' ? null : Number(event.target.value))
          }
        />
      );

    case 'options':
      return null; // routed to SelectControl by FieldRow; unreachable here

    case 'multi_options':
      return <MultiOptionsChecklist field={field} value={value} onChange={onChange} />;

    case 'json':
    case 'collection':
      return <JsonControl field={field} value={value} onChange={onChange} />;

    case 'code':
      // The editor is a framed, resizable surface with a status bar rather
      // than a bare CodeMirror capped at 340px of scroll.
      return (
        <CodePane
          language={props.codeLanguage ?? 'python'}
          value={toText(value)}
          onChange={onChange}
          onRun={props.codeOnRun}
          lastRun={props.codeLastRun}
          onOpenWorkspace={props.codeOnOpenWorkspace}
          // What the sandbox can see, for the argument chips and the `@`
          // popup's completions. Design spec: the picker's own catalogue
          // is a separate prop — `InsertPicker` is the reusable core and does
          // not know `CodeDataSources` exists.
          data={props.codeData}
          catalog={props.codeCatalog}
          flowId={props.flowId}
          onIndirectInsert={props.codeOnIndirectInsert}
          onWantData={props.onWantContracts}
          overlayHost={props.overlayHost}
          onInsertDockOpenChange={props.onInsertDockOpenChange}
          label={field.label}
          required={field.required}
          onGenerate={props.codeOnGenerate}
          generateSlot={props.codeGenerateSlot}
          generateOpen={props.codeGenerateOpen}
          headerAccessory={props.codeHeaderAccessory}
          onSelectStep={props.codeOnSelectStep}
          onLanguageChange={props.codeOnLanguageChange}
          errorMarker={props.codeErrorMarker}
          revealLineRef={props.codeRevealLineRef}
        />
      );

    case 'credential':
      return <CredentialControl value={value} onChange={onChange} />;

    case 'agent_reference':
      return (
        <AgentReferenceControl
          value={value}
          onChange={onChange}
          description={shortFieldHint(field)}
        />
      );

    case 'crew_reference':
      return <CrewReferenceControl value={value} onChange={onChange} />;

    case 'loop_body_reference':
      // The label comes from the field: the same picker is "Loop body" on the
      // Loop node and "Sub-workflow" on Run Sub-workflow.
      return <LoopBodyReferenceControl value={value} onChange={onChange} label={field.label} />;

    case 'notice':
      return null; // rendered as a callout by the row, no control

    case 'string':
      // `string` is routed to ExpressionModeField by FieldRow (it carries the
      // ƒx toggle state); this fallback keeps the switch total.
    default:
      return (
        <ExpressionControl
          field={field}
          value={value}
          upstreamNames={upstreamNames}
          onChange={onChange}
        />
      );
  }
}

/** One manifest-level credential slot (`NodeManifest.credentials`): a
 *  labelled dropdown of the workspace credentials matching the slot's type,
 *  bound into `NodeInstance.credentials[type]` by the canvas. */
function CredentialSlotRow({
  requirement,
  value,
  onChange,
}: {
  requirement: CredentialRequirement;
  value: string | null;
  onChange: (credentialId: string) => void;
}) {
  const types = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  const label =
    types.data?.items.find((entry) => entry.type === requirement.type)?.display_name ??
    requirement.type;

  return (
    <PanelField label={label} required={requirement.required ?? true}>
      <CredentialControl
        value={value}
        onChange={(next) => onChange(String(next))}
        credentialType={requirement.type}
        label={label}
      />
    </PanelField>
  );
}

/** Load Asset picker: the node's `asset_id` param renders as a dropdown
 *  of the workspace library — "use our logo in this flow" is a click, not an id
 *  paste. Same shape as the credential picker; the `name` field below stays for
 *  loading by name or an expression. */
function AssetPickerRow({
  field,
  value,
  onChange,
}: {
  field: ParamField;
  value: unknown;
  onChange: (name: string, value: unknown) => void;
}) {
  const assets = useQuery({ queryKey: ['assets', { limit: 500 }], queryFn: () => listAssets({ limit: 500 }) });
  const items = assets.data?.items ?? [];
  const selectedId = value == null ? '' : String(value);

  return (
    <PanelField label={field.label} required={field.required}>
      <Select value={selectedId || undefined} onValueChange={(next) => onChange('asset_id', next)}>
        <SelectTrigger aria-label={field.label}>
          <SelectValue placeholder="Choose an asset" />
        </SelectTrigger>
        <SelectContent>
          {items.map((asset) => (
            <SelectItem key={asset.id} value={asset.id}>
              {asset.name} ({assetKindLabel(asset.kind)})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p className="text-sm text-ink-3">
        {items.length === 0 && 'Nothing in your library yet. '}
        <Link to="/assets" className="font-semibold text-brand-ink hover:underline">
          Open the Asset Library →
        </Link>
      </p>
    </PanelField>
  );
}

/** App node: the pin — App, version, entrypoint — as three
 *  dependent pickers rather than three ids typed by hand.
 *
 *  Dependent is the whole reason this is a component and not three manifest
 *  fields: the versions belong to the chosen App and the entrypoints belong to
 *  the chosen version, and the `load_options_method` registry's loaders take no
 *  arguments, so it can populate the first and neither of the others.
 *
 *  **The upgrade prompt lives here**. A pin does not follow the App —
 *  that is what stops a merge to main from changing a live flow — so a newer
 *  version is offered as a sentence with a button, never applied. Moving is one
 *  click and it is the author's click.
 */
function AppPinRows({
  values,
  onChange,
}: {
  values: Record<string, unknown>;
  onChange: (name: string, value: unknown) => void;
}) {
  const apps = useQuery({ queryKey: ['apps'], queryFn: listApps });
  const appId = typeof values.app_id === 'string' ? values.app_id : '';
  const versions = useQuery({
    queryKey: ['app-versions', appId],
    queryFn: () => listAppVersions(appId),
    enabled: Boolean(appId),
  });
  const rows = versions.data ?? [];
  const pinned = values.app_version == null ? '' : String(values.app_version);
  const selected = rows.find((row) => String(row.version) === pinned) ?? null;
  const newest = rows[0] ?? null; // the API returns newest first
  const entrypoint = typeof values.entrypoint === 'string' ? values.entrypoint : '';
  const offered = selected?.entrypoints ?? [];

  /* Choosing an App abandons a version and an entrypoint that belonged to a
     different App — keeping them would leave a pin that reads as configured
     and resolves to nothing at save. */
  const chooseApp = (next: string) => {
    onChange('app_id', next);
    onChange('app_version', '');
    onChange('entrypoint', '');
  };
  const chooseVersion = (next: string) => {
    onChange('app_version', next);
    const version = rows.find((row) => String(row.version) === next);
    if (entrypoint && version && !version.entrypoints.includes(entrypoint)) {
      onChange('entrypoint', '');
    }
  };

  /* Three rows of the card, not one: each picker is a param of its own. */
  return (
    <>
      <PanelField label="App">
        <Select value={appId || undefined} onValueChange={chooseApp}>
          <SelectTrigger aria-label="App">
            <SelectValue placeholder="Choose an App" />
          </SelectTrigger>
          <SelectContent>
            {(apps.data ?? []).map((app) => (
              <SelectItem key={app.id} value={app.id}>
                {app.name} ({app.slug})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {apps.data?.length === 0 && (
          <p className="text-sm text-ink-3">
            No Apps published yet. An App is published from your terminal or your CI —
            <code className="px-1 font-mono">tamtree publish</code>— and this step runs one of
            its entrypoints.
          </p>
        )}
      </PanelField>

      <PanelField label="Version">
        <Select
          value={pinned || undefined}
          onValueChange={chooseVersion}
          disabled={!appId || rows.length === 0}
        >
          <SelectTrigger aria-label="Version">
            <SelectValue placeholder={appId ? 'Choose a version' : 'Choose an App first'} />
          </SelectTrigger>
          <SelectContent>
            {rows.map((row) => (
              <SelectItem key={row.id} value={String(row.version)}>
                v{row.version}
                {row.label ? ` · ${row.label}` : ''}
                {row.status === 'ready' ? '' : ` · ${row.status}`}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {appId && !versions.isPending && rows.length === 0 && (
          <p className="text-sm text-ink-3">
            This App has no published versions yet, so there is nothing to pin.
          </p>
        )}
        {pinned && !versions.isPending && rows.length > 0 && !selected && (
          <p className="text-sm text-warn-ink">
            Version {pinned} is not in this App any more — choose one that is.
          </p>
        )}
        {selected?.status === 'failed' && (
          <p className="text-sm text-warn-ink">
            v{selected.version} failed to build, so it can never run. Publish a new version.
          </p>
        )}
        {selected && (selected.status === 'pending' || selected.status === 'building') && (
          <p className="text-sm text-ink-3">
            v{selected.version} is still building. You can save this step now; it runs once the
            build finishes.
          </p>
        )}
        {selected && newest && newest.version > selected.version && (
          <p className={cn('flex flex-wrap items-center gap-1.5 rounded-btn border px-2.5 py-1.5 text-sm text-ink-2', noticeBox('info'))}>
            v{newest.version} is available. This step stays on v{selected.version} until you move
            it.
            <button
              type="button"
              className="touch-target rounded-btn border border-line-2 px-2 py-0.5 font-semibold text-ink-2 hover:bg-surface-2"
              onClick={() => chooseVersion(String(newest.version))}
            >
              Move to v{newest.version}
            </button>
          </p>
        )}
      </PanelField>

      <PanelField label="Entrypoint">
        <Select
          value={entrypoint || undefined}
          onValueChange={(next) => onChange('entrypoint', next)}
          disabled={offered.length === 0}
        >
          <SelectTrigger aria-label="Entrypoint">
            <SelectValue placeholder={selected ? 'Choose an entrypoint' : 'Choose a version first'} />
          </SelectTrigger>
          <SelectContent>
            {offered.map((name) => (
              <SelectItem key={name} value={name}>
                {name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {selected && entrypoint && !offered.includes(entrypoint) && (
          <p className="text-sm text-warn-ink">
            v{selected.version} has no <span className="font-mono">{entrypoint}</span> — it offers{' '}
            {offered.join(', ')}.
          </p>
        )}
      </PanelField>
    </>
  );
}

/** The App Runtime tier, said in the one place an author meets it.
 *
 *  The server already refuses an App step at publish on a workspace without the
 *  entitlement, and a 403 arriving after ten steps have been wired is the worst
 *  moment to learn it. Deliberately not a disabled panel: what is configured
 *  here stays configured, because a plan can change and re-typing a pin
 *  afterwards would be a second punishment for the same state. */
function AppTierNotice() {
  const runtime = useQuery({ queryKey: ['app-runtime'], queryFn: getAppRuntime });
  if (runtime.isPending || runtime.data?.entitled !== false) return null;
  return (
    <p className="rounded-btn bg-surface-2 px-3 py-2 text-sm text-ink-2">
      App steps run in your workspace’s own App Runtime, which this plan doesn’t include. You can
      configure this step, but the flow won’t publish until the App Runtime is on.
    </p>
  );
}

/** "Indexes into <knowledge base>" — or "Searches" — above a
 *  KB-bound step's fields, with a link into the base.
 *
 *  Resolved from the same list the `kb_id` dropdown is fed by, so the two can
 *  never disagree, and rendered as a link because the next question after
 *  "which one?" is always "what is in it?".
 *
 *  Three states, all of them said plainly rather than left blank: no knowledge
 *  base chosen, one chosen that the list does not contain (deleted, or an
 *  expression this panel cannot resolve), and the ordinary case. A silent gap
 *  would read as "still loading" for as long as the author kept looking — which
 *  is exactly why the canvas card, read at a glance rather than configured,
 *  makes the opposite choice and shows nothing until it knows. */
function KnowledgeTargetNotice({ nodeType, kbId }: { nodeType: string; kbId: string | null }) {
  const bases = useQuery({ queryKey: ['knowledge-bases'], queryFn: listKnowledgeBases });
  const name = bases.data?.items.find((kb) => kb.id === kbId)?.name;
  const writes = nodeType === 'tamtree.knowledge_upsert';

  return (
    <p className="rounded-btn bg-surface-2 px-3 py-2 text-sm text-ink-2">
      {!kbId ? (
        writes
          ? 'Choose a knowledge base — it decides how the text is split and which embedding model is used.'
          : 'Choose a knowledge base to search.'
      ) : name ? (
        <>
          {writes ? 'Indexes into' : 'Searches'}{' '}
          <Link to={`/knowledge/${kbId}`} className="font-semibold text-brand-ink hover:underline">
            {name}
          </Link>
          .
        </>
      ) : bases.isPending ? (
        `${writes ? 'Indexes into' : 'Searches'} the knowledge base below.`
      ) : (
        'This knowledge base is no longer in your workspace — choose another one.'
      )}
    </p>
  );
}

/** Read a stored `network_hosts` param into editable strings. Accepts the plain
 *  list we write and the `{key, value}` row shape a hand-written flow might use,
 *  so neither form silently drops the hosts someone configured. */
function normalizeHostRows(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) =>
    typeof entry === 'string'
      ? entry
      : entry && typeof entry === 'object' && 'value' in entry
        ? String((entry as { value: unknown }).value ?? '')
        : '',
  );
}

/** Read a stored `packages` param into editable rows. Accepts the object rows we
 *  write and bare strings, so a hand-written flow shows what it declared. */
function normalizePackageRows(value: unknown): { name: string; version: string }[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) =>
    typeof entry === 'string'
      ? { name: entry, version: '' }
      : {
          name: String((entry as { name?: unknown })?.name ?? ''),
          version: String((entry as { version?: unknown })?.version ?? ''),
        },
  );
}

/** Packages panel: the rows a Code node declares, each with the
 *  status of the workspace's resolution and a copy-import affordance.
 *
 *  Status is polled rather than pushed because resolution is a save-time job:
 *  the row goes `resolving` when the flow is saved and flips later without the
 *  user doing anything, so a panel that only re-rendered on edit would sit on a
 *  stale "still working" forever. */
function PackagesControl({
  field,
  value,
  language,
  flowId,
  nodeId,
  onChange,
}: {
  field: ParamField;
  value: unknown;
  language: string;
  flowId: string | undefined;
  nodeId: string;
  onChange: (value: unknown) => void;
}) {
  const rows = normalizePackageRows(value);
  const [status, setStatus] = useState<PackageSet | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!flowId || rows.length === 0) {
      setStatus(null);
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const { items } = await listFlowPackages(flowId);
        if (cancelled) return;
        const mine = items.find((item) => item.node_id === nodeId) ?? null;
        setStatus(mine);
        // Stop as soon as there is nothing left to wait for.
        if (mine?.status === 'resolving') timer = setTimeout(poll, 2000);
      } catch {
        // A status read failing is not worth an error state in the panel; the
        // declared rows are still correct and the next save re-checks.
      }
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
    // Re-poll when the declared set changes, not on every keystroke.
  }, [flowId, nodeId, JSON.stringify(rows.map((r) => [r.name, r.version]))]);

  const commit = (next: { name: string; version: string }[]) =>
    onChange(next.map((row) => ({ name: row.name.trim(), version: row.version.trim() || null })));

  const resolvedFor = (name: string) =>
    status?.packages.find((p) => p.name === name)?.resolved_version ?? null;

  return (
    <PanelField
      label={field.label}
      accessory={rows.length > 0 && status && <PackageStatusChip status={status.status} />}
    >

      {rows.length === 0 && (
        <p className="text-sm text-ink-3">
          No packages yet — add one to import a public PyPI or npm library.
        </p>
      )}

      {rows.map((row, index) => {
        const resolved = resolvedFor(row.name);
        const snippet = importSnippet(row.name, language);
        return (
          <div key={index} className="flex flex-col gap-1">
            <div className="flex items-start gap-1.5">
              <input
                aria-label={`Package name ${index + 1}`}
                placeholder="package name"
                className={cn(CONTROL_CLASS, 'font-mono text-sm', 'flex-1')}
                value={row.name}
                spellCheck={false}
                onChange={(event) =>
                  commit(rows.map((r, i) => (i === index ? { ...r, name: event.target.value } : r)))
                }
              />
              <input
                aria-label={`Package version ${index + 1}`}
                placeholder="latest"
                className={cn(CONTROL_CLASS, 'font-mono text-sm', 'w-24')}
                value={row.version}
                spellCheck={false}
                onChange={(event) =>
                  commit(
                    rows.map((r, i) => (i === index ? { ...r, version: event.target.value } : r)),
                  )
                }
              />
              <button
                type="button"
                aria-label={`Remove package ${index + 1}`}
                className="touch-target shrink-0 rounded-sm border border-line-2 px-2 py-[7px] text-sm text-ink-3 hover:bg-surface-2"
                onClick={() => commit(rows.filter((_, i) => i !== index))}
              >
                ✕
              </button>
            </div>
            {row.name && (
              <div className="flex items-center gap-2 pl-0.5">
                {resolved && !row.version && (
                  <span className="text-xs text-ink-3">locked to {resolved}</span>
                )}
                <button
                  type="button"
                  className="touch-target text-xs font-semibold text-brand-ink hover:underline"
                  onClick={() => {
                    void navigator.clipboard?.writeText(snippet);
                    setCopied(row.name);
                    setTimeout(() => setCopied(null), 1500);
                  }}
                >
                  {copied === row.name ? 'Copied' : 'Copy import'}
                </button>
                <code className="truncate font-mono text-xs text-ink-3">{snippet}</code>
              </div>
            )}
          </div>
        );
      })}

      <button
        type="button"
        className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1 text-sm font-semibold text-ink-2 hover:bg-surface-2"
        onClick={() => commit([...rows, { name: '', version: '' }])}
      >
        + Add package
      </button>

      {status?.status === 'failed' && status.error && (
        <p className="text-sm text-danger-ink">{status.error}</p>
      )}
      {field.description && <p className="text-sm text-ink-3">{field.description}</p>}
    </PanelField>
  );
}

function PackageStatusChip({ status }: { status: PackageSet['status'] }) {
  const label =
    status === 'ready' ? 'Ready' : status === 'failed' ? "Couldn't install" : 'Setting up…';
  return (
    <span
      className={cn(
        'rounded-sm px-1.5 py-[2px] text-xs font-semibold',
        status === 'ready' && 'bg-good-soft text-good-ink',
        status === 'failed' && 'bg-danger-soft text-danger-ink',
        status === 'resolving' && 'bg-surface-2 text-ink-3',
      )}
    >
      {label}
    </span>
  );
}

/** Egress for the Code and App nodes: the level, the host rows that only matter at
 *  `allowlist`, and the warning that full access carries. Rendered as one section
 *  because the three only make sense together — a level select on its own leaves
 *  people wondering where to type the websites.
 *
 *  What this control offers is not the same for both. An App step runs in
 *  the App Runtime, where the pod's one route out is an HTTP proxy holding
 *  the workspace's allowlist — so 'Full internet access' does not exist, a raw
 *  socket does not connect, and a workspace whose admin has allowed nothing
 *  reaches nothing where the sandbox reached everything. All three are silent
 *  failures from here: the step just cannot connect, on a website this panel
 *  lists as allowed. The tier's own sentences come from `/api/app-runtime`, so
 *  the description of the boundary lives with the boundary. */
function NetworkControl({
  field,
  level,
  hosts,
  onChange,
  isAppNode,
}: {
  field: ParamField;
  level: string;
  hosts: unknown;
  onChange: (name: string, value: unknown) => void;
  /** Only an App step runs in the App Runtime. A Code step is built-in code
   *  execution and always runs in this app's own sandbox. */
  isAppNode: boolean;
}) {
  const rows = normalizeHostRows(hosts);
  const commit = (next: string[]) => onChange('network_hosts', next);
  // Every editor session asks once; the answer changes when an admin provisions
  // a runtime, not while a step is being edited.
  const runtime = useQuery({
    queryKey: ['app-runtime'],
    queryFn: getAppRuntime,
    enabled: isAppNode,
  });
  const inAppRuntime = isAppNode && runtime.data?.tier === 'app_runtime';
  const note = inAppRuntime ? runtime.data?.egress_note : null;
  return (
    <PanelField label={field.label}>
      <SelectControl
        field={field}
        value={level || 'off'}
        onChange={(value) => onChange('network', value)}
      />
      {level === 'allowlist' && (
        <div className="flex flex-col gap-2 pt-1">
          {rows.length === 0 && (
            <p className="text-sm text-ink-3">
              No websites yet — your code can’t reach anything until you add one.
            </p>
          )}
          {rows.map((host, index) => (
            <div key={index} className="flex items-start gap-1.5">
              <input
                aria-label={`Allowed website ${index + 1}`}
                placeholder="api.example.com"
                className={cn(CONTROL_CLASS, 'font-mono text-sm', 'flex-1')}
                value={host}
                spellCheck={false}
                onChange={(event) =>
                  commit(rows.map((row, i) => (i === index ? event.target.value : row)))
                }
              />
              <button
                type="button"
                aria-label={`Remove website ${index + 1}`}
                className="touch-target shrink-0 rounded-sm border border-line-2 px-2 py-[7px] text-sm text-ink-3 hover:bg-surface-2"
                onClick={() => commit(rows.filter((_, i) => i !== index))}
              >
                ✕
              </button>
            </div>
          ))}
          <button
            type="button"
            className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1 text-sm font-semibold text-ink-2 hover:bg-surface-2"
            onClick={() => commit([...rows, ''])}
          >
            + Add website
          </button>
          <p className="text-sm text-ink-3">
            Subdomains are included. In Python this is a best-effort check; in JavaScript the
            runtime enforces it.
          </p>
        </div>
      )}
      {level === 'full' && !inAppRuntime && (
        <p className="text-sm text-warn-ink">
          Your code can reach any address this server can, including internal ones. Prefer listing
          just the websites you need.
        </p>
      )}
      {/* Not a warning about what this step may reach — a statement that this
          setting has no effect here. The old copy would be actively wrong: full
          access is not a risk this workspace is taking, it is an option the
          runtime does not have. */}
      {level === 'full' && inAppRuntime && (
        <p className="text-sm text-warn-ink">
          This workspace runs code in the App Runtime, where full internet access isn’t available —
          this step will be refused. List the websites it needs instead.
        </p>
      )}
      {note && level !== 'off' && <p className="text-sm text-ink-3">{note}</p>}
      {level !== 'full' && field.description && (
        <p className="text-sm text-ink-3">{field.description}</p>
      )}
    </PanelField>
  );
}

interface ExpressionControlProps extends FieldControlProps {
  multiline?: boolean;
}

/** Expression editor stub: a mono text/code field that lists the upstream step
 *  names you can pull data from with `{{ }}`. Real completion lands later; this
 *  gives the hint the demo shows ("From Tidy order data: total · customer"). */
function ExpressionControl({ value, upstreamNames, onChange, multiline }: ExpressionControlProps) {
  const mono = 'font-mono text-sm';
  return (
    <div>
      {multiline ? (
        <textarea
          rows={5}
          className={cn(CONTROL_CLASS, mono, 'leading-relaxed')}
          value={toText(value)}
          spellCheck={false}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : (
        <input
          className={cn(CONTROL_CLASS, mono)}
          value={toText(value)}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      {upstreamNames.length > 0 && (
        <p className="mt-1.5 text-sm text-ink-3">
          Use data with <code className="font-mono text-ink-2">{'{{ }}'}</code> from{' '}
          {upstreamNames.join(' · ')}
        </p>
      )}
    </div>
  );
}

/** The AI steps' `model_profile` (+ optional `model_tier`) pair
 *  renders as one unified picker row; the tier row is suppressed by the panel.
 *  Detection is by param name — any node using the convention gets it. */
function ModelPickerRow({
  field,
  profileValue,
  tierValue,
  hasTier,
  onChange,
}: {
  field: ParamField;
  profileValue: unknown;
  tierValue: unknown;
  hasTier: boolean;
  onChange: (name: string, value: unknown) => void;
}) {
  return (
    <PanelField
      label={field.label}
      hint={
        hasTier
          ? 'A collection tries its models in order, falling over to the next one when a provider fails. Picking a specific model pins it.'
          : (field.description ?? 'Blank uses the workspace default.')
      }
    >
      <ModelPickerControl
        profileValue={profileValue}
        tierValue={tierValue}
        hasTier={hasTier}
        onChange={onChange}
      />
    </PanelField>
  );
}

/** The RAG node's `alpha` renders as the "Keywords ↔ Meaning"
 *  slider the playground and the KB's own retrieval card already use, rather
 *  than as the bare number box its `number` type would otherwise get.
 *
 *  A number between 0 and 1 is exactly the value nobody can guess the effect of
 *  by typing — the slider makes the two ends of the scale legible, which is the
 *  whole of BC's plain-language rule applied to one field. The manifest already
 *  labels it and already hides it outside hybrid mode
 *  (`display_options.show.mode`), so this row supplies presentation only.
 *
 *  `null` is a real value here and not merely "unset": it means *use the
 *  knowledge base's own balance*, so the row keeps a way back to it once the
 *  slider has been moved. */
function AlphaSliderRow({
  field,
  value,
  onInput,
  onCommit,
}: {
  field: ParamField;
  value: unknown;
  onInput: (value: unknown) => void;
  onCommit: () => void;
}) {
  const alpha = typeof value === 'number' ? value : null;
  return (
    <PanelField
      label={field.label}
      hint={field.description}
      accessory={
        alpha !== null && (
          <button
            type="button"
            onClick={() => {
              onInput(null);
              onCommit();
            }}
            className="touch-target text-xs font-semibold text-brand-ink hover:underline"
          >
            Use the knowledge base&rsquo;s balance
          </button>
        )
      }
    >
      <Slider
        aria-label="Keywords to Meaning"
        min={0}
        max={1}
        step={0.05}
        value={[alpha ?? 0.5]}
        onValueChange={([next]) => onInput(next)}
        // A drag is one edit, not forty: the intermediate values update the
        // draft live and the release records the single history entry, which is
        // the same bargain the text fields strike on blur.
        onValueCommit={onCommit}
      />
      <div className="flex justify-between text-xs text-ink-3">
        <span>Keywords</span>
        <span>
          {alpha === null
            ? 'Knowledge base default'
            : `${Math.round(alpha * 100)}% meaning`}
        </span>
        <span>Meaning</span>
      </div>
    </PanelField>
  );
}

/** The RAG node's `filters` renders as the same key/value builder
 *  the knowledge base's own retrieval card and the playground use, fed by that
 *  KB's real metadata keys.
 *
 *  The JSON editor stays reachable rather than being replaced. A filter is
 *  often the one thing in a flow that *should* come from upstream data —
 *  `{"customer": "{{ steps.lookup.id }}"}` — and a key/value builder cannot
 *  express an expression that produces the whole object. So the two modes are
 *  explicit: an object edits as rows, a string edits as text, and the toggle
 *  says which is which rather than leaving the author to discover that typing a
 *  brace made the rows disappear. */
function FiltersRow({
  field,
  kbId,
  value,
  onChange,
}: {
  field: ParamField;
  kbId: string | null;
  value: unknown;
  onChange: (name: string, value: unknown) => void;
}) {
  const asExpression = typeof value === 'string';
  const filters =
    !asExpression && value !== null && typeof value === 'object' && !Array.isArray(value)
      ? (value as FilterMap)
      : {};

  return (
    <PanelField
      label={field.label}
      hint={field.description}
      accessory={
        <button
          type="button"
          onClick={() => onChange('filters', asExpression ? {} : '')}
          className="touch-target text-xs font-semibold text-brand-ink hover:underline"
        >
          {asExpression ? 'Use the filter builder' : 'Use an expression'}
        </button>
      }
    >
      {asExpression ? (
        <JsonControl field={field} value={value} onChange={(next) => onChange('filters', next)} />
      ) : (
        <FilterBuilder
          // Remounted per knowledge base: the builder seeds its rows once, and
          // carrying another KB's half-typed keys across the switch would
          // suggest fields this one has never had.
          key={kbId ?? 'no-kb'}
          value={filters}
          onChange={(next) => onChange('filters', next)}
          kbId={kbId}
          idPrefix="node-filter"
        />
      )}
    </PanelField>
  );
}

/** The control for one param — label layout is chosen by the caller. */
function FieldControlBody(props: FieldControlProps) {
  const { field } = props;
  // An expression-capable select opens in ƒx when its value is one already;
  // a plain string field starts with its pills either way.
  const [fxMode, setFxMode] = useState(
    () => Boolean(props.optionsExpression) && toText(props.value).includes('{{'),
  );

  if (field.type === 'notice') {
    return (
      <div className="flex gap-2 rounded-btn border border-line bg-surface-2 px-3 py-2.5 text-sm text-ink-2">
        <span aria-hidden>💡</span>
        <div>{field.description ?? field.label}</div>
      </div>
    );
  }

  /* A param whose value is read where no run data exists gets a plain box.
     The affordances are the claim: a ƒx toggle and a data picker on a webhook's
     `path` say an expression belongs there, and the author who believes them
     writes one that is registered verbatim as the literal characters
     `{{ $json['x'] }}`. Nothing warns them; the webhook simply answers at a URL
     nobody meant. See `literal_only` in `types.ts` for why this is declared
     rather than inferred from an empty picker. */
  const isString = field.type === 'string' && !field.literal_only;
  const useSelect =
    field.type === 'options' ||
    (field.type !== 'multi_options' && Boolean(field.load_options_method));
  if (useSelect && props.optionsExpression) {
    if (fxMode) {
      return expressionField(props, true, () => {
        setFxMode(false);
        // Back to the list: a value the list cannot show would leave the
        // select blank while the step still sent it.
        const known = (field.options ?? []).some((option) => option.value === toText(props.value));
        if (!known) props.onChange(field.default ?? '');
      });
    }
    return (
      <div className="flex flex-col gap-1.5">
        <SelectControl field={field} value={props.value} onChange={props.onChange} />
        <FxSwitch label={field.label} onTurnOn={() => setFxMode(true)} />
      </div>
    );
  }
  const control = useSelect ? (
    <SelectControl field={field} value={props.value} onChange={props.onChange} />
  ) : isString ? (
    expressionField(props, fxMode, () => setFxMode((m) => !m))
  ) : (
    <FieldControl {...props} />
  );

  // `CodePane` draws its own header (design spec — `CODE` label,
  // `✦ Generate`, `{ } Insert data`), so a `code` field's control is not
  // wrapped in a second one the way every other field type is (`FieldRow`
  // below still skips `PanelField`'s own label for the same reason).
  return control;
}

function expressionField(props: FieldControlProps, fxMode: boolean, onToggleFx: () => void) {
  const { field } = props;
  return (
    <ExpressionModeField
      ariaLabel={field.label}
      paramType={field.type}
      value={props.value}
      onChange={props.onChange}
      fxMode={fxMode}
      onToggleFx={onToggleFx}
      nodeNames={props.nodeNames}
      upstreamSteps={props.upstreamSteps}
      upstreamNames={props.upstreamNames}
      contracts={props.contracts}
      contractsLoading={props.contractsLoading}
      variables={props.variables}
      onEditVariables={props.onEditVariables}
      payload={props.payload}
      onWantContracts={props.onWantContracts}
      flowId={props.flowId}
      wantsDock
      overlayHost={props.overlayHost}
      onDockOpenChange={props.onInsertDockOpenChange}
    />
  );
}

/** The ƒx switch under an expression-capable select, drawn as the expression
 *  box draws its own (`ExpressionModeField`'s toolbar) so the two states read
 *  as one control flipping, not two controls. */
function FxSwitch({ label, onTurnOn }: { label: string; onTurnOn: () => void }) {
  const id = useId();
  return (
    <span className="flex items-center gap-1.5 px-1 py-0.5">
      <Switch
        id={id}
        checked={false}
        onCheckedChange={(on) => on && onTurnOn()}
        aria-label={`Edit ${label} as expression`}
      />
      <Label
        variant="row"
        htmlFor={id}
        className="cursor-pointer font-mono text-xs font-semibold text-ink-2"
      >
        <span className="italic">ƒx</span> As expression
      </Label>
    </span>
  );
}

/** "3 fields", "1 header" — the count beside a card title.
 *
 *  `KeyValueEditor`'s own header pluralizes (`plural()`), and a card header
 *  that says "0 field" beside a card whose empty state says "No fields yet" is
 *  the same noun disagreeing with itself two lines apart. Found in the browser;
 *  every unit test in range asserts the rows, not the chip. */
function KvCountChip({ count, noun }: { count: number; noun: string }) {
  return <CountChip count={count} label={`${noun}${count === 1 ? '' : 's'}`} />;
}

/** Stage E: scroll to and focus the field row named `name` inside `root`,
 *  opening any collapsed `<details>` it sits in first — a link that names
 *  a field in the closed Advanced card has to land on it, not on the card.
 *  Rows are found by the `data-param-field` both row shapes carry. */
function revealParamField(root: HTMLElement | null, name: string): void {
  // Manifest param names are identifiers; anything else is not ours to put in
  // a selector (and jsdom has no `CSS.escape` to make it safe).
  if (!root || !/^[\w.-]+$/.test(name)) return;
  const row = root.querySelector<HTMLElement>(`[data-param-field="${name}"]`);
  if (!row) return;
  for (let details = row.closest('details'); details; details = details.parentElement?.closest('details') ?? null) {
    details.open = true;
  }
  // Optional call: jsdom has no scrollIntoView, and this must not throw there.
  row.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
  row
    .querySelector<HTMLElement>('input, textarea, select, [contenteditable="true"], button')
    ?.focus({ preventScroll: true });
}

/** The help line under a param. The curated short hint wins; in the
 *  workbench a param without one shows its schema `description`, visible
 *  rather than behind a hover. No description, no line — never an empty one. */
function useFieldHelp(field: ParamField): string | null {
  const workbench = usePanelScale() === 'workbench';
  const short = shortFieldHint(field);
  if (short) return short;
  const description = field.description?.trim();
  return workbench && description ? description : null;
}

/** A param whose control is short enough to sit at the right of its row — a
 *  select or a literal box. Everything else (expressions, JSON, pickers) takes
 *  the stacked row, control under the text. */
function isInlineField(field: ParamField, optionsExpression?: boolean): boolean {
  if (optionsExpression) return false;
  if (field.type === 'options') return true;
  if (field.type !== 'multi_options' && field.load_options_method) return true;
  return Boolean(field.literal_only) && field.type === 'string';
}

/** One param as a row of its section's card (`CompactSettingRow`). A notice
 *  and the Code pane draw their own frame and stay outside the card
 *  (`cardRuns`). */
function FieldRow(rowProps: FieldControlProps) {
  const errorId = useId();
  const props = { ...rowProps, errorId };
  const { field } = props;
  const help = useFieldHelp(field);

  if (field.type === 'notice') {
    return <FieldControlBody {...props} />;
  }

  if (field.type === 'code') {
    // `CodePane` draws its own label (design spec the Code card header) —
    // every `code`-type field is the Code node's own `code` param in
    // practice, so this is unconditional rather than gated on `codeOnGenerate`
    // (which is absent when codegen is disabled, and was never a signal about
    // *labelling*). A second label from `PanelField` here would be the
    // one this component exists to prevent duplicating.
    return (
      <div onBlur={props.onCommit} data-param-field={field.name}>
        <FieldControlBody {...props} />
      </div>
    );
  }

  const inline = isInlineField(field, props.optionsExpression);
  return (
    <CompactSettingRow
      label={field.label}
      required={field.required}
      hint={field.type === 'agent_reference' ? null : help}
      error={props.error}
      errorId={errorId}
      stacked={!inline}
    >
      <div
        onBlur={props.onCommit}
        data-param-field={field.name}
        className={inline ? 'w-[208px]' : undefined}
      >
        <FieldControlBody {...props} />
      </div>
      <PreviewLine preview={props.preview} />
    </CompactSettingRow>
  );
}

/** 3.1: `= value` under a field, or what is wrong with it — the engine's
 *  answer for the current input item, never a guess made in the browser. */
function PreviewLine({ preview }: { preview?: FieldPreview }) {
  const line = previewLine(preview);
  if (!line) return null;
  const tone =
    preview?.status === 'ok'
      ? 'text-ink-3'
      : preview?.status === 'warning'
        ? 'text-warn-ink'
        : 'text-danger-ink';
  return (
    <p
      className={cn('truncate font-mono text-xs leading-snug', tone)}
      data-testid="field-preview"
      title={line}
    >
      {preview?.status !== 'ok' && <span aria-hidden="true">⚠ </span>}
      {line}
    </p>
  );
}

/** One row inside a compact settings card. `error` tints the row and names
 *  what is wrong (the crew lead's limits, `crewLeadLimitProblems`). */
function SettingFieldRow(props: FieldControlProps & { error?: string | null }) {
  const { field, value, onChange, error } = props;
  const compactSelect = field.type === 'options';
  const isApprovalWait = field.name === 'timeout_s' && field.label === 'Wait for';
  const help = useFieldHelp(field);
  const errorId = useId();
  const invalid = { invalid: Boolean(error), describedBy: errorId };
  return (
    <CompactSettingRow
      label={field.label}
      required={field.required}
      hint={help}
      error={error}
      errorId={errorId}
    >
      <div
        onBlur={props.onCommit}
        data-param-field={field.name}
        className={
          compactSelect
            ? field.name === 'on_max_iterations'
              ? 'w-[208px]'
              : 'w-[148px]'
            : undefined
        }
      >
        {field.name === 'human_input_timeout_s' ? (
          <DurationInput value={value} onChange={onChange} label={field.label} {...invalid} />
        ) : field.name === 'max_cost_usd' ? (
          <MoneyInput value={value} onChange={onChange} label={field.label} {...invalid} />
        ) : field.name === 'max_iterations' ? (
          <TurnsInput value={value} onChange={onChange} label={field.label} {...invalid} />
        ) : isApprovalWait ? (
          <div className="flex items-center gap-1.5">
            <input
              type="number"
              min={0}
              aria-label={field.label}
              className={cn(CONTROL_CLASS, 'h-[34px] w-[72px] text-center text-sm font-bold')}
              value={value == null ? '' : String(value)}
              onChange={(event) =>
                onChange(
                  event.target.value === '' ? null : Number(event.target.value),
                )
              }
            />
            <span className="text-xs text-ink-3">sec</span>
          </div>
        ) : (
          <FieldControlBody {...props} />
        )}
      </div>
    </CompactSettingRow>
  );
}


/** The field types whose control draws its own frame, so `FieldRow` renders
 *  them bare rather than as a card row. */
const SELF_FRAMED_TYPES = new Set(['notice', 'code']);

/** The panel's bespoke params that render as card rows (`PanelField` /
 *  `CompactSettingRow`) and so belong inside a card, not between two. A
 *  function, not a constant: some of these are declared further down. */
const cardRowComponents = (): ReadonlySet<unknown> =>
  new Set<unknown>([
    SettingFieldRow,
    CredentialSlotRow,
    CloudConnectionRow,
    CrewLeadAgentField,
    ModelPickerRow,
    FiltersRow,
    AlphaSliderRow,
    AppPinRows,
    AssetPickerRow,
    LambdaFunctionRow,
    NetworkControl,
    PackagesControl,
    RecordsListRow,
    RecordColumnRow,
    RecordConditionsRow,
    RecordOrderRow,
  ]);

function isCardRow(node: ReactNode): boolean {
  if (!isValidElement<{ field?: ParamField }>(node)) return false;
  if (node.type === FieldRow) return !SELF_FRAMED_TYPES.has(node.props.field!.type);
  return cardRowComponents().has(node.type);
}

/** One card per run of param rows. Every section reads the same way as the
 *  crew lead's Limits: rows in a bordered card, divided by hairlines. A field
 *  that draws its own frame — a key/value editor, a schema builder, a picker
 *  row, the Code pane — ends the run and stands between cards, so no card ever
 *  wraps a second frame. */
function cardRuns(nodes: ReactNode[]): ReactNode[] {
  const out: ReactNode[] = [];
  let run: ReactNode[] = [];
  const flush = () => {
    if (run.length === 0) return;
    const first = run[0];
    out.push(
      <CompactSettingsList key={`card:${isValidElement(first) ? first.key : out.length}`}>
        {run}
      </CompactSettingsList>,
    );
    run = [];
  };
  for (const node of nodes) {
    if (node === null || node === undefined || node === false) continue;
    if (isCardRow(node)) run.push(node);
    else {
      flush();
      out.push(node);
    }
  }
  flush();
  return out;
}

/** "Trigger activity" — the registered trigger's own report, shown
 *  under its params. Rendered only for a *registered* trigger: on a draft or a
 *  deactivated flow there is nothing true to say, and saying nothing beats a
 *  row of zeroes that reads like "it fired zero times". */
function TriggerActivity({ health }: { health: TriggerHealth }) {
  const badge = healthBadge(health);
  return (
    <section className="flex flex-col gap-2">
      <hr className="border-line" />
      <h3 className="text-sm font-[650] text-ink-2">Trigger activity</h3>
      <p className="flex items-center gap-2 text-sm text-ink">
        <span aria-hidden className={cn('size-2 shrink-0 rounded-full', TONE_DOT[badge.tone])} />
        <span className="font-[650]">{badge.label}</span>
      </p>
      <p className="text-sm text-ink-2">{badge.tooltip}</p>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
        <dt className="text-ink-3">Runs started</dt>
        <dd className="text-ink-2">{health.fired_count}</dd>
        {health.filtered_count > 0 && (
          <>
            <dt className="text-ink-3">Filtered out</dt>
            <dd className="text-ink-2">{health.filtered_count}</dd>
          </>
        )}
        {health.next_fire_at && (
          <>
            <dt className="text-ink-3">Next check</dt>
            <dd className="text-ink-2"><Timestamp iso={health.next_fire_at} format="datetime" /></dd>
          </>
        )}
      </dl>
      {health.kind === 'digest' && <DigestActivity triggerId={health.trigger_id} />}
    </section>
  );
}

export interface ParamPanelProps {
  instance: NodeInstance | null;
  manifest: NodeManifest | null;
  /** This node's trigger health, when it is a registered trigger. */
  health?: TriggerHealth;
  /** Flow id — lets the pill menu read a trigger's stored payload sample. */
  flowId?: string;
  /** Display names of steps feeding the selected node (for expression hints). */
  upstreamNames: string[];
  /** Upstream steps (id + name) feeding this node — the "Insert data"
   *  source for string params, and the pill-label lookup. */
  upstreamSteps?: UpstreamRef[];
  /** The flow's variables, straight off the draft — the
   *  editor already holds them, so the "This run" group needs no endpoint.
   *  Undefined for a caller with no draft (the crew inspector, tests), which
   *  is not the same as `[]` and renders differently. */
  variables?: readonly VariableSpec[];
  /** Open Flow settings, from the variables group's empty state. */
  onEditVariables?: () => void;
  /** Declare a variable from the step that writes it, without the round trip
   *  through Flow settings — a plain draft edit, the same one the settings
   *  dialog makes (`UndeclaredVariablesNotice`). Absent for a caller with no
   *  draft to edit, and then the notice offers settings as before. */
  onDeclareVariable?: (spec: VariableSpec) => void;
  /** Last test run id, if any — the fallback data source for pills. */
  runId?: string;
  /** Draft pinned outputs — the preferred pill data source. */
  pinnedData?: PinnedData;
  /** Write the values typed on a trigger's panel (its
   *  pin); `null` clears them. Omitted when the panel is read-only. */
  onTriggerDataChange?: (items: PinnedItem[] | null) => void;
  /** Open the step catalogue on triggers — the Manual Trigger's way to go live. */
  onAddTrigger?: () => void;
  onChange: (name: string, value: unknown) => void;
  /** Live (per-keystroke) update for text/expression params — no undo
   *  entry. Defaults to `onChange` when omitted (non-canvas callers / tests). */
  onInput?: (name: string, value: unknown) => void;
  /** Blur-time history commit for text/expression params. */
  onCommit?: () => void;
  /** Binds a manifest credential slot into `NodeInstance.credentials[type]`. */
  /** `null` empties the slot (a Cloud Function step's one Connection list
   *  clears the types it did not choose). */
  onCredentialChange?: (type: string, credentialId: string | null) => void;
  /** Partial execution: run the flow from this step only. */
  onRunFrom?: () => void;
  runFromDisabled?: boolean;
  /** Why "Run from here" is unavailable, said out loud on the disabled button.
   *  A control that refuses without explaining is worse than no control. */
  runFromDisabledReason?: string;
  /** Per-node settings (retries, on_error, timeout) — the Advanced
   *  section's "Error handling & retries" group. Omit and the group is hidden
   *  (non-canvas callers that can't persist a settings change). */
  onSettingsChange?: (patch: Partial<NodeSettings>) => void;
  /** Live (per-keystroke) update for the note field — no history entry.
   *  Omit and the note group is hidden (non-canvas callers that can't persist
   *  a note). */
  onNoteInput?: (note: string | null) => void;
  /** Blur-time history commit for the note field (one entry per edit),
   *  same batching boundary as `onCommit`/`onParamCommit`. */
  onNoteCommit?: () => void;
  /** This step's state in the last/current run, for the header's summary line.
   *  Undefined when the step has never run. */
  runState?: NodeRunState;
  /** Whether the run `runState` describes has finished. Handed to the
   *  header's status chip so an unreached step reads *Queued* mid-run and
   *  *Didn't run* afterwards. Omitted when no run is in view at all. */
  runFinished?: boolean;
  /** Duplicate / delete this step. Rendered in the header's ⋯ menu. */
  onDuplicate?: () => void;
  /** Swap this step for one of another kind, in place (`replace-node.ts`). */
  onReplace?: () => void;
  onDelete?: () => void;
  /** Draft history: this step's saved settings, ready to restore. */
  onSettingsHistory?: () => void;
  /** The canvas's undo / redo, shown in the header. */
  stepHistory?: StepHistoryControls;
  /** Rename the step. A step's id is its name (the resource format has no separate
   *  label), so the canvas owns the refactor — edges, pinned data and every
   *  `$node("id")` reference move with it. Omit and the title is plain text. */
  onRename?: (nextId: string) => void;
  /** Every id in the flow, so a clash is refused in the box rather than at
   *  save time. The header also walks this — in execution order — for the header nav. */
  nodeIds?: string[];
  /** `nodeIds` in execution order (`stepOrder`), for `◂` / `▸` / `step 3 of
   *  6`. Handed in rather than derived here because the edges live on the
   *  canvas and the panel has no reason to know them. */
  stepOrderIds?: string[];
  /** Select another step — what the header nav presses. Omit and the nav
   *  is not rendered (the crew member inspector, tests). */
  onSelectStep?: (id: string) => void;
  /** The step a run is currently executing, when it is **not** this one.
   *  Drives the "another run is in progress" banner. */
  otherRunningStep?: string | null;
  /** Stop the run in flight and run from this step instead. */
  onStopAndRun?: () => void;
  /** How many steps after this one a run from here would re-run. */
  downstreamCount?: number;
  /** The flow this step belongs to, when it is not the flow on the canvas —
   *  i.e. a step inside an expanded sub-workflow frame. */
  belongsToFlow?: string;
  /** A crew canvas draws the lead's members as tiles beside it, each opening
   *  its own drawer, so the lead's raw `members` JSON is left out here. A
   *  pipeline's Agent step has no tiles, and keeps the field. */
  membersOnCanvas?: boolean;
  /** A crew lead's "Add member" — the canvas's own member catalogue, so the
   *  panel and the `+` on the canvas are one gesture. */
  onAddMember?: () => void;
  /** Hovering Run from here asks the canvas to dim everything outside the
   *  scope that run would touch. */
  onRunScopeHover?: (active: boolean) => void;
  /** Close the expanded panel and go back to the workflow. The step stays
   *  selected — closing is "let me look at the canvas", not "I'm done here".
   *  Omitted for the docked placeholder, which has nothing to close. */
  onClose?: () => void;
  /** What is wired into each of this step's inputs, from the canvas. The
   *  panel has no edges of its own, and `upstreamSteps` has already thrown the
   *  port away. Only the steps whose card asks for it read this (Merge). */
  inboundSources?: InboundSource[];
  /** Where the code workspace mounts — the editor grid, so it covers the
   *  canvas as well as this panel. Omitted by non-canvas callers, and then the
   *  workspace falls back to a fixed overlay (`CodeWorkspace`). */
  overlayHost?: HTMLElement | null;
  /** Told when the Code field's own insert picker docks or undocks — whether
   *  from `CodePane`'s own trigger or from the ⌘E workspace's. Both are the
   *  same picker in different frames (design spec), so one callback
   *  covers either. */
  onInsertDockOpenChange?: (open: boolean) => void;
  /** Soft freeze (a composer turn is editing this flow) or a past run
   *  viewed as it ran: the settings are shown and can be read — groups open,
   *  views switch, text selects — but nothing can be changed. Not `inert`: that
   *  hid the settings it was meant to protect. See `steppanel/read-only`. */
  readOnly?: boolean;
  /** Why `readOnly`, in a line above the fields. The Composer's by default;
   *  a pinned step's carries its Edit action. */
  readOnlyNote?: ReactNode;
  /** Whose settings the panel edits while a test
   *  case is loaded (`CaseScopeBand`), above the fields. */
  caseBand?: ReactNode;
  /** Editing the draft on a past run's data: says the run is not what is
   *  being edited (`RunDataBand`), above the fields. */
  runDataBand?: ReactNode;
  /** Rendered as the drawer's Settings pane. The
   *  drawer header owns running (Test step, Continue from here) and the Output
   *  pane owns Pin output, so the panel's own copies are not drawn. */
  inWorkbench?: boolean;
  /** A pending composer proposal would change *this* step. Undefined
   *  otherwise, which is almost always. */
  proposedEdit?: NodeEdit;
  /** The workflow's name, so "＋ New agent…" on a crew lead names the
   *  agent "<crew> lead". */
  flowName?: string;
}

export function ParamPanel({
  instance,
  proposedEdit,
  flowName,
  manifest,
  health,
  flowId,
  upstreamNames,
  upstreamSteps = [],
  runId,
  pinnedData,
  onTriggerDataChange,
  onAddTrigger,
  onChange,
  onInput,
  onCommit,
  onCredentialChange,
  onRunFrom,
  runFromDisabled,
  runFromDisabledReason,
  onSettingsChange,
  onNoteInput,
  onNoteCommit,
  runState,
  runFinished,
  variables,
  onEditVariables,
  onDeclareVariable,
  onDuplicate,
  onReplace,
  onDelete,
  onSettingsHistory,
  stepHistory,
  onRename,
  nodeIds = [],
  stepOrderIds,
  onSelectStep,
  otherRunningStep,
  onStopAndRun,
  downstreamCount,
  belongsToFlow,
  membersOnCanvas = false,
  onAddMember,
  onRunScopeHover,
  onClose,
  inboundSources = [],
  overlayHost,
  onInsertDockOpenChange,
  readOnly,
  readOnlyNote = 'The Composer is editing this flow — your changes are paused.',
  caseBand,
  runDataBand,
  inWorkbench = false,
}: ParamPanelProps) {
  // The dock is a column pinned against `--inspector-w`, placed for the old
  // side inspector. Inside the workbench that lands mid-drawer over Output,
  // stays open on an outside click, and repeats the Input pane beside it.
  // No host there degrades the field pickers to the anchored popover, which
  // closes on an outside click or Esc. The ⌘E workspace keeps its dock.
  const dockHost = inWorkbench ? null : overlayHost;
  // Stable identity so PillInput's relabel effect fires only on an actual
  // upstream change, not on every keystroke-driven re-render. Declared before
  // the early return to keep the hook order unconditional.
  const nodeNames = useMemo(
    () => Object.fromEntries(upstreamSteps.map((step) => [step.id, step.name])),
    [upstreamSteps],
  );
  // Live values under every `{{ }}` field.
  const previews = useExpressionPreview({
    flowId,
    nodeId: instance?.id,
    params: instance?.params ?? EMPTY_PARAMS,
    runId,
    enabled: !readOnly,
  });
  // The resolved contract of every upstream step, fetched once per
  // panel rather than once per field — a node with eight string params would
  // otherwise ask eight times for the same answer. Deferred until the author
  // reaches for data (`Insert data` opening, or a pill already needing a type
  // to validate against), so merely selecting a node costs nothing.
  const [wantsContracts, setWantsContracts] = useState(false);
  /* Which view each key/value param is in, held at panel level so the card
     header can draw the switch. The state has to outlive the editor's own tree
     for exactly one reason: the mock puts the card title, the count and
     `Fields | JSON` on one row, and the title is drawn by `StepCard`. Keyed by
     param name; a step change remounts the panel, which resets it — the same
     per-node lifetime ƒx mode has (invariant). */
  const [kvModes, setKvModes] = useState<Record<string, KvMode>>({});
  /* The Inputs section's open state. Shut by default and **per step** —
     `ParamPanel` is keyed by node in its parent, so selecting another step
     mounts a new panel and this starts shut again, exactly like `wrap` and the
     chips toggle. A section you opened once should not follow you down the
     flow. A picker-created row updates the summary; it does not open this. */
  const [inputsOpen, setInputsOpen] = useState(false);
  const needsValidation = useMemo(
    () =>
      Object.values(instance?.params ?? {}).some(
        (value) => typeof value === 'string' && value.includes('$node('),
      ),
    [instance?.params],
  );
  /* A trigger's own contract, asked for alongside the upstream set.
     A trigger has no upstream — which is why its fields had no source in the
     picker at all — and its own contract describes the payload `$json` reads,
     built from the very `pinned_data` `DataStrip` supplies. Appended rather
     than fetched separately so it shares the one `useStepContracts` call and
     the same laziness: nothing is requested until the author reaches for data. */
  const wantsPayload = manifest?.kind === 'trigger';
  /* Multi-output step references: the ancestry walk answers "which steps",
     and this answers "which of each step's outputs" — an If contributes its
     `true` and its `false`, a Switch one row per case, everything else the
     single `main` it always did. Both the contract fetch below and the
     picker's groups are per *port*, because `$node("if_1", "true")` and
     `$node("if_1", "false")` are two reads with two contracts. */
  const upstreamReads = useMemo(() => upstreamPorts(upstreamSteps), [upstreamSteps]);
  const contractQueries = useStepContracts([
    ...upstreamReads.map((step) => ({
      flowId,
      nodeId: step.id,
      port: step.port,
      runId,
      enabled: wantsContracts || needsValidation,
    })),
    {
      flowId,
      nodeId: instance?.id,
      runId,
      enabled: wantsPayload && (wantsContracts || needsValidation),
    },
  ]);
  /* Keyed by `refKey` (`pill-types.ts`), which is the bare node id for a
     `main` read — so every consumer that has always looked a contract up by
     node id, `code-adapter.ts` included, finds exactly what it used to. */
  const contracts = useMemo(() => {
    const byRead: Record<string, StepContract | undefined> = {};
    upstreamReads.forEach((step, index) => {
      byRead[refKey(step.id, step.port)] = contractQueries[index]?.data;
    });
    return byRead;
  }, [upstreamReads, contractQueries]);
  /** The trigger's payload contract — the last query, and only when this step
   *  is one. Not "the first step": a non-trigger with nothing upstream is still
   *  not what starts the flow, and reads its input through `$node("upstream")`
   *  like any other step, which the step groups already offer. */
  const payloadContract = wantsPayload
    ? contractQueries[upstreamReads.length]?.data
    : undefined;
  /* `isFetching && !isError`: a query that has already failed keeps *fetching*
     while it retries, so `some(isFetching)` alone reports "still loading"
     forever for a step whose contract 404s — and a step that has been deleted,
     or one not yet in the saved draft, does exactly that. The picker then spins
     a skeleton over a group that will never fill, instead of saying the true
     thing ("nothing is known about this step's output yet"). Seen in the
     browser; no unit test has a retrying query in it. */
  const contractsLoading = contractQueries.some((query) => query.isFetching && !query.isError);

  /* **the tab bar is gone.** Configure / Test / Advanced were three
     places for one step's work, two of them usually empty, and the navigation
     was charged on every step whether or not it had anything behind it.

     What replaced each:
     - *Configure* was the body, and now the body is one scroll of cards.
     - *Test* became the "What this step produced" card, in the body —
       the argument (output one tap from the fields, never across the
       screen) without the tab it had been implemented as. **That card is now
       gone too**, and the run drawer's detail pane is the one place a step's
       items are read. It was drawing the same items, with the same renderer,
       from the same `node-output` query as the pane a keystroke below it, and
       one answer printed twice on one screen is two answers as soon as either
       moves. The pane is the better of the two homes: it has the run's input
       and logs beside the output, its pin, and every row of the run rather
       than only the selected step's. What the panel keeps of the run is the
       banner at the top of the body — "what just happened" — and the Input
       card, which is about the fields you are writing, not about a run.
     - *Advanced* becomes a collapsed disclosure card at the foot.

     Gone with it: the per-step tab reset, the swipe gesture, and the
     jump-to-Test-when-a-run-finishes effect. That last one was doing real work
     — a finished run wants looking at — and the replacement is that the result
     is now *already on screen*, below the fields, with a run banner at the top
     of the body announcing it. Nothing has to move under the reader for them to
     see it, which is strictly better than moving them somewhere. */

  /* The nav position. `useMemo` before the early return so the hook order
     stays unconditional, and it falls back to `nodeIds` when the caller has no
     ordering to offer — creation order is a worse answer than execution order
     but a much better one than no nav at all. */
  const neighbours = useMemo(
    () => stepNeighbours(instance?.id ?? '', stepOrderIds ?? nodeIds),
    [instance?.id, stepOrderIds, nodeIds],
  );

  // Run Code: declared before the early return so hook order stays
  // unconditional. Inert for every node but the Code node — it only calls the
  // endpoint when `run` fires.
  const codeRun = useCodeRun(flowId, instance?.id ?? '', instance?.params ?? {}, runId);

  // Running a Cloud Function step calls the customer's real function,
  // so the first run on each connection asks first. Before the early return
  // for the same reason as `codeRun`.
  // What the function says it takes and returns. Running the step from
  // the editor also asks, filling only a shape that is still empty.
  const isCloudStep = manifest?.name === CLOUD_FUNCTION_TYPE && Boolean(instance);
  const cloudParams = instance?.params ?? {};
  const cloudRegion = typeof cloudParams.region === 'string' ? cloudParams.region : '';
  const describe = useDescribeFunction(
    {
      instanceId: isCloudStep && instance ? instance.id : null,
      provider: typeof cloudParams.provider === 'string' ? cloudParams.provider : 'https',
      credentialId:
        isCloudStep && instance ? cloudConnectionId(instance.params, instance.credentials) : null,
      fn: typeof cloudParams.function === 'string' ? cloudParams.function.trim() : '',
      region: cloudRegion && !cloudRegion.includes('{{') ? cloudRegion : null,
      values: cloudParams,
    },
    onChange,
  );
  const runCloudStep =
    onRunFrom &&
    (() => {
      onRunFrom();
      if (cloudParams.mode !== 'raw') describe.ask(false);
    });
  // sheet-records: one read of the step's list, shared by its tab list,
  // column choices and preview. Inert (no credential) for every other node.
  const isRecordsStep = Boolean(manifest && instance && RECORDS_NODE_TYPES.has(manifest.name));
  const recordsSource =
    typeof instance?.params?.source === 'string' && instance.params.source
      ? instance.params.source
      : 'google_sheets';
  const recordsCredential =
    isRecordsStep && instance ? recordsCredentialId(recordsSource, instance.credentials) : null;
  const records = useRecordsInspection(isRecordsStep ? (instance?.params ?? {}) : {}, recordsCredential);
  const recordColumns = records.data?.columns ?? [];

  const cloudCall = useCloudCallConfirm(
    isCloudStep ? runCloudStep : onRunFrom,
    isCloudStep && instance ? cloudConnectionId(instance.params, instance.credentials) : null,
  );

  /* What this step's code can see, as one answer for three consumers: the
     `@` popup, the editor's data picker, and the workspace's panes. Computed
     here rather than inside each surface for the reason `useStepInput` was
     extracted in the first place — two components asking "what arrives here"
     two ways are two answers, disagreeing exactly when it matters.

     Declared before the early return so hook order stays unconditional, and
     inert for every node but the Code node: `useStepInput`'s query is the one
     the Input card already issues, and the rest is memoized arithmetic over
     props the panel is holding anyway. */
  /* In the drawer, what each upstream step handed on (a trigger's test
     data is a test case's, not a pin), so Code's catalogue knows its fields. */
  const flowData = useContext(FlowDataContext);
  const codePins = useMemo(() => pinsWithFlowData(pinnedData, flowData), [pinnedData, flowData]);
  const codeData = useCodeData({
    upstreamSteps,
    runId,
    pinnedData: codePins,
    // The nearest ancestor's contract — the same step `useStepInput` reads
    // items from, so the declared shape and the observed one describe the one
    // thing that actually arrives. Lazy: `undefined` until the picker asks.
    // Its *first* declared port, which matters only when the nearest ancestor
    // is a routing step: it has no `main` to ask for, and a branch's contract
    // is the right answer because an If routes items rather than reshaping
    // them — every branch of one carries the same fields.
    contract: contracts[refKey(upstreamReads[0]?.id ?? '', upstreamReads[0]?.port)],
    inputData: instance?.params?.input_data,
    variables,
  });
  /* Design spec: the insert picker's own catalogue — every upstream step,
     direct and indirect, built from the same `codeData`/`upstreamSteps`
     /`contracts` the panel already holds. It was first called with an empty
     manifests record, since `FlowCanvas`'s `upstreamSteps` carried only
     `id`/`name`/`isTrigger`; it was later widened to also carry `manifest`
     (`upstream-ref.ts`'s `UpstreamRef`) and this reads it straight through
     — a step whose manifest is still unfetched keeps `undefined`, and
     `toCatalogStep` (`code-adapter.ts`) already renders that with `tileFor`'s
     own fallback tile rather than dropping the step. Computed unconditionally,
     like `codeData` above, so the hook order stays stable across the early
     return below. */
  const upstreamManifests = useMemo(
    () => Object.fromEntries(upstreamSteps.map((step) => [step.id, step.manifest])),
    [upstreamSteps],
  );
  const codeCatalog = useMemo(
    () =>
      buildCodeCatalog(
        instance?.params?.language === 'javascript' ? 'javascript' : 'python',
        codeData,
        upstreamSteps,
        contracts,
        upstreamManifests,
      ),
    [instance?.params?.language, codeData, upstreamSteps, contracts, upstreamManifests],
  );
  /* The step whose items arrive here, from the catalogue that already
     answers this for the editor's reference chips — one derivation of "which
     step is direct", not two that could disagree. Bound into the row-level
     question `KeyValueEditor` asks per row. */
  const directRead = useMemo(() => {
    const directStep = codeCatalog.steps.find((step) => step.direct);
    return (value: string) => directReadHint(value, directStep);
  }, [codeCatalog]);
  /* Option 2: an indirect pick creates the Input Data row that makes the
     read real — visibly, through the ordinary param `onChange`, so it is one
     undo entry (⌘Z) and the row appears where every other Input row does,
     under the editor. */
  const handleIndirectInsert = useCallback<NonNullable<InsertPickerProps['onIndirectInsert']>>(
    ({ sideEffect }) => {
      const rows = Array.isArray(instance?.params?.input_data)
        ? (instance.params.input_data as { key?: unknown }[])
        : [];
      // `resolveInputName` (`code-input-rows.ts`) has already decided this name
      // against these same rows, so a fresh one cannot collide. The guard is
      // for the one case that resolution cannot see: two picks committing
      // inside a single render, before `data.args` has caught up. Appending a
      // name that is already present is the failure this whole change exists to
      // end, so it is refused here too rather than trusted upstream.
      if (rows.some((row) => row?.key === sideEffect.name)) return;
      onChange('input_data', [...rows, { key: sideEffect.name, value: sideEffect.expression }]);
      // The row is created — still holds — but the section stays shut.
      // Opening it would steal the caret the insert just put in the editor,
      // which is the surface the author is looking at. The closed summary
      // (count + `inputs["name"]`) is the visible consent.
    },
    [instance?.params?.input_data, onChange],
  );
  // The AI half, same shape and same reason: inert until `infer` fires.
  const schemaInfer = useSchemaInfer(flowId, instance?.id ?? '', instance?.params ?? {});
  /* A past run picked in Tests feeds the trigger values that can't be edited.
     That is said where every read-only panel says it — the band under the
     header — not inside the data card, so "As it ran" and an edit with a run
     picked put the same message in the same place. */
  const { selection: testWith } = useTestWith();
  // Codegen. Apply writes through the ordinary param `onChange`, so an
  // applied generation is one undo entry — Cmd-Z restores the previous code.
  const applyGenerated = useCallback(
    (code: string) => onChange('code', code),
    [onChange],
  );
  // Decision 3: after a Fix-with-AI apply, move focus to Run code — a
  // nudge to re-test, never an auto-run.
  const runButtonRef = useRef<HTMLButtonElement>(null);
  const codeGen = useCodeGen(
    flowId,
    instance?.id ?? '',
    instance?.params ?? {},
    applyGenerated,
    codeRun.result && !codeRun.result.ok ? codeRun.result : undefined,
    (mode) => {
      if (mode === 'fix') runButtonRef.current?.focus();
    },
  );
  /* The code workspace's open flag, and the two keys that move it.
     Declared before the early return so the hook order stays unconditional, and
     inert on every step but a Code step.

     It lives here rather than on the canvas because everything the workspace
     needs — the code, the run, the commit boundary — is already here. What the
     canvas owns is *where* it mounts (`overlayHost`), which is a layout fact
     and the only thing that had to be passed down. */
  const isCodeStep = manifest?.name === 'tamtree.code';
  const [workspaceOpen, setWorkspaceOpen] = useState(false);

  /* Per step and transient: selecting another step leaves the workspace, the
     same way it leaves everything else about the step you were editing. */
  const workspaceStep = useRef(instance?.id);
  if (workspaceStep.current !== instance?.id) {
    workspaceStep.current = instance?.id;
    if (workspaceOpen) setWorkspaceOpen(false);
  }

  useEffect(() => {
    if (!isCodeStep) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.shiftKey || event.altKey) return;
      if (event.key.toLowerCase() !== 'e') return;
      /* Deliberately **not** guarded by `isEditableTarget`: the chord's whole
         job is to be pressable from inside the editor you are typing in, which
         is the state the modifier vocabulary exists to survive. */
      event.preventDefault();
      setWorkspaceOpen((open) => !open);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [isCodeStep]);

  useEscapeLayer(
    'code-workspace',
    useCallback(() => {
      if (!workspaceOpen) return false;
      setWorkspaceOpen(false);
      return true;
    }, [workspaceOpen]),
  );

  /* Where the Code step's code broke, from whichever of the two ways it fails
     here happened last: a Run Code test, or the step in a flow run. Both stay
     in state after the fact, so "most recent" is tracked rather than guessed. */
  const [lineSource, setLineSource] = useState<'test' | 'run'>('test');
  useEffect(() => {
    if (codeRun.result) setLineSource('test');
  }, [codeRun.result]);
  useEffect(() => {
    if (runState?.status === 'failed') setLineSource('run');
  }, [runState]);
  const codeText = typeof instance?.params?.code === 'string' ? instance.params.code : '';
  const codeHash = useMemo(() => codeDigest(codeText), [codeText]);
  const testLine = codeRun.result && !codeRun.result.ok ? (codeRun.result.error_line ?? null) : null;
  const runLine = runState?.status === 'failed' ? (runState.errorLine ?? null) : null;
  /* A flow run's line is a claim about the code *as it ran*. Painted
     only while the buffer still is that code; otherwise the banner says the
     number and nothing marks a line that may have moved. */
  const runLineIsCurrent = runLine != null && runState?.errorCodeHash === codeHash;
  const markedLine = lineSource === 'test' ? testLine : runLineIsCurrent ? runLine : null;
  /* A fresh object per report — `CodeEditor` watches identity, so a second run
     failing on the line an edit just cleared marks it again. */
  const codeErrorMarker = useMemo(
    () => (markedLine == null ? null : { line: markedLine }),
    [markedLine, codeRun.result, runState],
  );
  const codeRevealLineRef = useRef<((line: number) => void) | null>(null);
  const revealCodeLine = useCallback((line: number) => codeRevealLineRef.current?.(line), []);
  // Stage E: the panel body, for "Open the failing …" to find its field in.
  const bodyRef = useRef<HTMLDivElement | null>(null);
  useReadOnlyGuard(bodyRef, !!readOnly);
  // A crew lead's workbench title names its agent ("Lead · Researcher").
  const leadAgentName = useAgentName(
    manifest && CREW_LEAD_TYPES.has(manifest.name) ? instance?.params.agent_id : null,
  );

  if (!instance || !manifest) {
    return (
      <StepPanelShell className="items-center justify-center p-6 text-center text-sm text-ink-3">
        Select a step to configure it.
      </StepPanelShell>
    );
  }

  const tile = tileFor(manifest);
  const values = instance.params;
  // `model_profile` (+`model_tier`) render as one unified picker.
  const hasModelPicker = manifest.params.some((field) => field.name === 'model_profile');
  const hasModelTier =
    hasModelPicker && manifest.params.some((field) => field.name === 'model_tier');
  // The Load Asset node's `asset_id` param renders as a library picker.
  const isLoadAsset = manifest.name === 'tamtree.load_asset';
  // The Code node's `input_data` collection renders as key/value rows.
  const isCodeNode = manifest.name === 'tamtree.code';
  /* The App node's pin renders as three dependent pickers, and its
     egress control is the Code node's — one boundary, one vocabulary, so the
     two steps cannot come to describe the same proxy differently. */
  const isAppNode = manifest.name === 'tamtree.app';
  const usesNetworkControl = isCodeNode || isAppNode;
  /* A trigger opens with its Test data. Other steps do not get an Input card —
     the insert picker is how you pull upstream fields into a param, and a
     second copy of the same payload sitting above the fields was the thing
     you had to scroll past to reach them. */
  const isTrigger = manifest.kind === 'trigger';
  const isCrewLead = CREW_LEAD_TYPES.has(manifest.name);
  // A lead's new agent is "<crew> lead" on the server's lead sentence;
  // an Agent step's is named after the step, on a neutral one.
  const newAgentDefaults = isCrewLead
    ? { name: `${flowName?.trim() || 'Crew'} lead` }
    : { name: instance.id, instructions: NEUTRAL_AGENT_INSTRUCTIONS };
  // The same bounds the engine refuses at load, shown at the field.
  const limitProblems = isCrewLead ? crewLeadLimitProblems(values) : {};
  // Likewise the cron and time zone activation would refuse.
  const scheduleProblems: Partial<Record<string, string>> =
    manifest.name === SCHEDULE_TRIGGER_TYPE ? scheduleTriggerProblems(values) : {};
  /* Pulled out of the field list above and rendered as its own card below Test
     data — undefined for a trigger kind that declares no shape param at all. */
  const triggerSchemaField = isTrigger
    ? manifest.params.find((field) => field.name === 'input_schema')
    : undefined;
  // The RAG node's `alpha` renders as the shared Keywords ↔ Meaning
  // slider. Keyed on the node as well as the field name because `alpha` is a
  // common enough parameter name that a future node could mean something else
  // by it; widening this to the next node that means the same thing is one
  // membership test.
  const isKnowledgeSearch = manifest.name === 'tamtree.knowledge_search';
  // A KB-bound step names the base it is bound to, in words, above
  // its fields. An id in a dropdown is not an answer to "which knowledge base
  // is this filling?", and indexing into the wrong one is expensive to notice
  // and expensive to undo. Membership comes from the one list, not from
  // a name test here, so a step cannot be KB-bound on the canvas and not in the
  // inspector.
  const isKnowledgeBoundNode = isKnowledgeBound(manifest.name);
  /* On a trigger, the declaration is not one of the fields you scroll
     past on the way to the payload. It is pulled out here and rendered as its
     own collapsed card *below* Test data, so the order on screen is data, then
     the shape derived from it. */
  const visible = manifest.params
    .filter((field) => isFieldVisible(field, values, manifest.params))
    .filter((field) => !(hasModelTier && field.name === 'model_tier'))
    .filter((field) => !(isTrigger && field.name === 'input_schema'))
    .filter(
      (field) =>
        !(membersOnCanvas && CREW_LEAD_TYPES.has(manifest.name) && field.name === MEMBERS_PARAM),
    )
    // How often the engine checkpoints a crew — nothing an author can
    // see change, and 0 would stall the run, so it is not offered here.
    .filter((field) => !(isCrewLead && field.name === 'segment_max_turns'))
    // The agent cards edit the lead's `overrides`; no raw JSON field.
    .filter((field) => !(isCrewLead && field.name === LEAD_OVERRIDES_PARAM))
    // Publish stamps the pinned agent version; nobody edits it.
    .filter((field) => field.name !== AGENT_PIN_PARAM)
    // The Composer's record, gone by the time the change is applied.
    .filter((field) => field.name !== NEW_AGENT_PARAM);
  /* Stage E: the parameter `run_failed` blamed, when it is one this panel
     shows. One that isn't on screen gets no link at all — a link that lands
     nowhere is worse than none (`StepRunBanner`). */
  const failingField =
    runState?.status === 'failed' && runState.errorField
      ? visible.find((field) => field.name === runState.errorField)
      : undefined;
  // Conditional visibility runs first and is untouched (`isFieldVisible`); the
  // split is applied to what survives it, so a field that isn't shown at all
  // can't land in a section and leave it looking half-empty.
  // A gated field a card names is the card's, not Advanced's (CF panel).
  const { setup, advanced } = claimCardFields(manifest.name, groupParams(visible));
  const { primary: advancedPrimary, settings: advancedSettings } = partitionSettingsFields(
    advanced,
    manifest.name,
  );
  /* The setup fields, grouped into this step's own cards. Total and
     opt-in: a step with no inventory entry gets no cards and `rest` is
     everything, which is exactly what the body rendered before this. See
     `card-inventory.ts` for why this is allowed to know about step types when
     `param-groups.ts` refuses to.

     Planned **before** the compact-settings partition, not after: that
     partition routes every boolean and number into a settings list, so a plan
     built on what survives it could never claim `keep_only_set` or
     `timeout_s` — and "Limits & access" would be a card about a timeout with
     the timeout somewhere else. Each card partitions its own fields below, so
     a switch still renders as a compact row; it just renders inside the card
     that is about it. */
  const plan = planCards(manifest.name, setup);
  /* Which key/value params have handed their `Fields | JSON` switch to a card
     header (design spec: one header row, not two). A card qualifies when it
     holds exactly one such param and has not already claimed its accessory for
     something else — today that is the Code card's Run button. Computed once
     and read from both sides, because the card and the field have to agree:
     the card drawing tabs the editor also draws is two controls over one piece
     of state. */
  const cardHostedKv = new Set(
    plan.cards
      .filter(
        ({ fields }) =>
          !(isCodeNode && fields.some((field) => field.type === 'code')) &&
          fields.filter((field) => keyValueParam(manifest.name, field.name)).length === 1,
      )
      .map(({ fields }) => fields.find((field) => keyValueParam(manifest.name, field.name))!.name),
  );
  const kvMode = (name: string): KvMode => kvModes[name] ?? 'rows';
  /** The Code step's Inputs rows, which draw inside `CodeInputsFrame`. */
  const isCodeInputs = (name: string) => isCodeNode && name === 'input_data';
  const { primary: setupPrimary, settings: setupSettings } = partitionSettingsFields(
    plan.rest,
    manifest.name,
  );
  // A Cloud Function step declares a slot for every connection type
  // any provider accepts, but only the chosen provider's apply — three slots
  // where one is usable reads as three things to fill in.
  const isCloudFunction = manifest.name === CLOUD_FUNCTION_TYPE;
  const cloudProvider = typeof values.provider === 'string' ? values.provider : 'https';
  const cloudSlotTypes = CLOUD_FUNCTION_CONNECTIONS[cloudProvider] ?? [];
  // A Webhook trigger's signing secret only means something once "Verify
  // sender" checks one; a bound secret stays listed so it can be removed.
  const webhookUnverified =
    WEBHOOK_TRIGGER_TYPES.has(manifest.name) && (values.verify ?? 'none') === 'none';
  // sheet-records: a Google step takes a service account, the workspace's bot or
  // a Google account — the same one-Connection list as a Cloud Function, since
  // three stacked slots read as three things to fill in.
  const googleTypes = isRecordsStep
    ? (RECORD_SOURCE_CONNECTIONS[recordsSource] ?? [])
    : manifest.name === GOOGLE_SHEETS_APPEND_TYPE
      ? (RECORD_SOURCE_CONNECTIONS.google_sheets ?? [])
      : [];
  const googleSlotTypes = googleTypes.filter((type) =>
    (manifest.credentials ?? []).some((requirement) => requirement.type === type),
  );
  const slots = (manifest.credentials ?? []).filter(
    (requirement) =>
      (!isCloudFunction || cloudSlotTypes.includes(requirement.type)) &&
      !(
        webhookUnverified &&
        requirement.type === 'webhook_secret' &&
        !instance.credentials[requirement.type]
      ),
  );
  // Which connections are listed depends on "Where it runs", so the list sits
  // right under it in the Function card: above it, changing the provider
  // emptied a list the user had already looked at. Rendered at the top only
  // when no card holds the provider field.
  const cloudConnectionRow = isCloudFunction ? (
    <CloudConnectionRow
      key={`${instance.id}:credential:cloud`}
      types={cloudSlotTypes}
      menuOrder={CLOUD_FUNCTION_CONNECTION_MENU[cloudProvider] ?? cloudSlotTypes}
      bound={instance.credentials}
      onChange={(type, credentialId) => onCredentialChange?.(type, credentialId)}
    />
  ) : null;
  const holdsProvider = (fields: ParamField[]) =>
    fields.some((field) => field.name === 'provider');
  const cloudConnectionInCard =
    isCloudFunction && plan.cards.some(({ fields }) => holdsProvider(fields));
  // Node-level settings and the note field both render inside Advanced, so
  // Advanced exists whenever either can be edited even if every param
  // happened to bucket into Setup.
  const hasAdvanced = advanced.length > 0 || Boolean(onSettingsChange) || Boolean(onNoteInput);

  /* One renderer, used by both sections — the field-type special cases (model
     picker, code editor, asset picker, …) are unchanged and simply render
     inside whichever section their field bucketed into. */
  const renderField = (field: ParamField) =>

            isCrewLead && field.name === 'agent_id' ? (
              <CrewLeadAgentField
                key={`${instance.id}:${field.name}`}
                value={values.agent_id ?? null}
                onChange={(next) => {
                  onChange('agent_id', next);
                  /* The overrides' stamps are the old agent's version
                     numbers; another agent's mean nothing (setAgentPatch). */
                  const overrides = values[LEAD_OVERRIDES_PARAM];
                  if (overrides && typeof overrides === 'object' && OVERRIDE_BASE_VERSIONS in overrides) {
                    onChange(LEAD_OVERRIDES_PARAM, withoutBaseVersions(overrides as MemberRecord));
                  }
                }}
                description={shortFieldHint(field)}
              />
            ) : isCrewLead && field.name === 'output_schema' ? (
              <AnswerShapeField
                key={`${instance.id}:${field.name}`}
                value={values.output_schema ?? null}
                onChange={(next) => onChange('output_schema', next)}
              />
            ) : hasModelPicker && field.name === 'model_profile' ? (
              <ModelPickerRow
                key={`${instance.id}:${field.name}`}
                field={field}
                profileValue={values.model_profile ?? ''}
                tierValue={values.model_tier ?? ''}
                hasTier={hasModelTier}
                onChange={onChange}
              />
            ) : isKnowledgeSearch && field.name === 'filters' ? (
              <FiltersRow
                key={`${instance.id}:${field.name}`}
                field={field}
                kbId={typeof values.kb_id === 'string' ? values.kb_id : null}
                value={values.filters ?? field.default ?? null}
                onChange={onChange}
              />
            ) : isRecordsStep && field.name === 'location' ? (
              <RecordsListRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                value={values.location}
                inspection={records.data}
                credentialId={recordsCredential}
                onChange={(next) => onChange('location', next)}
              />
            ) : isRecordsStep && field.name === 'filters' ? (
              <RecordConditionsRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                columns={recordColumns}
                value={values.filters}
                onChange={(next) => (onInput ?? onChange)('filters', next)}
                expression={{
                  nodeNames,
                  upstreamSteps: upstreamReads,
                  upstreamNames,
                  contracts,
                  contractsLoading,
                  variables,
                  onEditVariables,
                  payload: payloadContract,
                  onWantContracts: () => setWantsContracts(true),
                  flowId,
                  wantsDock: true,
                  overlayHost,
                  onDockOpenChange: onInsertDockOpenChange,
                }}
              />
            ) : isRecordsStep && field.name === 'sort' ? (
              <RecordOrderRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                columns={recordColumns}
                value={values.sort}
                onChange={(next) => onChange('sort', next)}
              />
            ) : isRecordsStep && RECORD_COLUMN_PARAMS.has(field.name) ? (
              <RecordColumnRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                description={field.description}
                required={field.required}
                columns={recordColumns}
                value={values[field.name]}
                onChange={(next) => onChange(field.name, next)}
              />
            ) : isKnowledgeSearch && field.name === 'alpha' ? (
              <AlphaSliderRow
                key={`${instance.id}:${field.name}`}
                field={field}
                value={values.alpha ?? field.default ?? null}
                onInput={(value) => (onInput ?? onChange)('alpha', value)}
                onCommit={() => onCommit?.()}
              />
            ) : isAppNode && field.name === 'app_id' ? (
              <AppPinRows key={`${instance.id}:app-pin`} values={values} onChange={onChange} />
            ) : isAppNode && (field.name === 'app_version' || field.name === 'entrypoint') ? (
              // Rendered by `AppPinRows` above, which needs all three together.
              null
            ) : isCloudFunction && cloudProvider === 'aws_lambda' && field.name === 'function' ? (
              <LambdaFunctionRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                required={field.required}
                region={
                  typeof values.region === 'string' && values.region && !values.region.includes('{{')
                    ? values.region
                    : null
                }
                credentialId={
                  cloudSlotTypes
                    .map((type) => instance.credentials[type])
                    .find((id): id is string => Boolean(id)) ?? null
                }
                value={typeof values.function === 'string' ? values.function : ''}
                onChange={(name) => onChange('function', name)}
              />
            ) : isLoadAsset && field.name === 'asset_id' ? (
              <AssetPickerRow
                key={`${instance.id}:${field.name}`}
                field={field}
                value={values.asset_id ?? ''}
                onChange={onChange}
              />
            ) : isCodeNode && field.name === 'language' ? (
              // Design spec: rendered inline in the Code card's own
              // header (`CodePane`'s `onLanguageChange`), not as an ordinary
              // field below the editor — see `CodePane`'s own comment on why
              // that used to be a second row wearing the header's clothes.
              null
            ) : usesNetworkControl && field.name === 'network_hosts' ? null : usesNetworkControl && // rendered inside the network section
              field.name === 'network' ? (
              <NetworkControl
                key={`${instance.id}:${field.name}`}
                field={field}
                level={typeof values.network === 'string' ? values.network : 'off'}
                hosts={values.network_hosts}
                onChange={onChange}
                isAppNode={isAppNode}
              />
            ) : isCodeNode && field.name === 'packages' ? (
              <PackagesControl
                key={`${instance.id}:${field.name}`}
                field={field}
                value={values.packages}
                language={values.language === 'javascript' ? 'javascript' : 'python'}
                flowId={flowId}
                nodeId={instance.id}
                onChange={(next) => onChange('packages', next)}
              />
            ) : isCloudFunction && field.name === 'input_schema' && field.type === 'json' ? (
              // The function's own answer fills this and the returned
              // shape below, so the button sits above the first of them.
              <div key={`${instance.id}:${field.name}`} className="flex flex-col gap-3">
                <DescribeFunctionRow
                  state={describe.state}
                  canAsk={describe.canAsk}
                  onAsk={() => describe.ask(true)}
                  missing={missingInputs(values.input_schema, values.input_data)}
                />
                <SchemaBuilder
                  label={field.label}
                  description={field.description}
                  required={field.required}
                  value={values[field.name] ?? field.default ?? null}
                  onChange={(next) => onChange(field.name, next)}
                />
              </div>
            ) : SCHEMA_PARAMS.has(field.name) && field.type === 'json' ? (
              // The params whose payoff is entirely downstream —
              // what a trigger sends, and what a Code node produces — are what
              // let every later step offer real fields before anything runs.
              // The control for them used to be a textarea you hand-wrote JSON
              // Schema into, which is why almost nobody filled one in.
              <SchemaBuilder
                key={`${instance.id}:${field.name}`}
                label={field.label}
                description={field.description}
                required={field.required}
                value={values[field.name] ?? field.default ?? null}
                onChange={(next) => onChange(field.name, next)}
              />
            ) : keyValueParam(manifest.name, field.name) ? (
              // A name→value param renders as rows whose value
              // control is the same `ExpressionModeField` a string param gets
              // — ƒx, Insert data, typed pills. It used to be a raw JSON
              // textarea, which is why "Insert data" was missing from Set
              // Fields, an HTTP body and a Code step's inputs: the promise of
              //  reached exactly one control path and these were not it.
              //
              // On a Code step the Inputs disclosure is always on screen, even
              // empty: the closed summary is the count and (once there are
              // any) the accessors. Hiding it until the first picker insert
              // made that insert also *create* the card, which opened it and
              // stole the editor caret.
              <div
                key={`${instance.id}:${field.name}`}
                // Text inside the rows updates the draft per keystroke and
                // records one undo entry here on blur — the boundary
                // every other text control in the panel keeps.
                onBlur={onCommit}
              >
                <CodeInputsFrame
                  active={isCodeInputs(field.name)}
                  names={codeData?.inputs ?? []}
                  help={field.description}
                  tabs={
                    <KvModeTabs
                      mode={kvMode(field.name)}
                      onModeChange={(next) =>
                        setKvModes((current) => ({ ...current, [field.name]: next }))
                      }
                      rowsLabel={kvRowsLabel(
                        keyValueParam(manifest.name, field.name)!.noun,
                        keyValueParam(manifest.name, field.name)!.shape,
                      )}
                      ariaLabel={`${field.label} view`}
                    />
                  }
                  open={inputsOpen}
                  onOpenChange={setInputsOpen}
                >
                <KeyValueEditor
                  {...keyValueParam(manifest.name, field.name)!}
                  label={field.label}
                  description={isCodeInputs(field.name) ? null : field.description}
                  hideLabel={isCodeInputs(field.name) || cardHostedKv.has(field.name)}
                  mode={isCodeInputs(field.name) || cardHostedKv.has(field.name) ? kvMode(field.name) : undefined}
                  onModeChange={
                    isCodeInputs(field.name) || cardHostedKv.has(field.name)
                      ? (next) => setKvModes((current) => ({ ...current, [field.name]: next }))
                      : undefined
                  }
                  required={field.required}
                  value={values[field.name] ?? field.default ?? null}
                  onChange={(next) => (onInput ?? onChange)(field.name, next)}
                  accessor={
                    isCodeNode && field.name === 'input_data' ? INPUT_ACCESSOR : undefined
                  }
                  // What the last Run code resolved these rows to. The
                  // server reports it because the server is what resolved it;
                  // the panel only carries it across.
                  resolvedValues={
                    isCodeNode && field.name === 'input_data'
                      ? codeRun.result?.inputs
                      : undefined
                  }
                  directRead={
                    isCodeNode && field.name === 'input_data' ? directRead : undefined
                  }
                  nodeNames={nodeNames}
                  upstreamSteps={upstreamReads}
                  upstreamNames={upstreamNames}
                  contracts={contracts}
                  contractsLoading={contractsLoading}
                  variables={variables}
                  onEditVariables={onEditVariables}
                  payload={payloadContract}
                  onWantContracts={() => setWantsContracts(true)}
                  wantsDock
                  overlayHost={dockHost}
                  onDockOpenChange={onInsertDockOpenChange}
                />
                </CodeInputsFrame>
                {/* The undeclared-write lint, on the rows that caused it. It
                    sits under the editor rather than beside a row because the
                    sentence names the flow's whole declared set, which is a
                    fact about the flow and not about one row. */}
                {VARIABLE_WRITER_TYPES.has(manifest.name) &&
                  field.name === VARIABLE_ASSIGNMENTS_PARAM && (
                    <div className="mt-2">
                      <UndeclaredVariablesNotice
                        params={values}
                        declared={variables}
                        onDeclare={onDeclareVariable}
                        onRename={(next) => onChange(VARIABLE_ASSIGNMENTS_PARAM, next)}
                        onEditVariables={onEditVariables}
                      />
                    </div>
                  )}
              </div>
            ) : (
              <FieldRow
                key={`${instance.id}:${field.name}`} /* reset field-local state per node */
                field={field}
                preview={previews[field.name]}
                error={scheduleProblems[field.name]}
                value={values[field.name] ?? field.default ?? null}
                optionsExpression={isCloudFunction && field.name === 'region'}
                upstreamNames={upstreamNames}
                nodeNames={nodeNames}
                upstreamSteps={upstreamReads}
                runId={runId}
                flowId={flowId}
                pinnedData={pinnedData}
                contracts={contracts}
                contractsLoading={contractsLoading}
                variables={variables}
                onEditVariables={onEditVariables}
                payload={payloadContract}
                onWantContracts={() => setWantsContracts(true)}
                codeLanguage={values.language === 'javascript' ? 'javascript' : 'python'}
                codeOnRun={isCodeNode ? codeRun.run : undefined}
                codeOnGenerate={
                  isCodeNode && !codeGen.disabled
                    ? () => (codeGen.open ? codeGen.close() : codeGen.start('write'))
                    : undefined
                }
                codeGenerateSlot={isCodeNode ? <CodeGenSection gen={codeGen} /> : undefined}
                codeGenerateOpen={isCodeNode ? codeGen.open : undefined}
                codeHeaderAccessory={
                  isCodeNode ? (
                    <CodeRunButton
                      ref={runButtonRef}
                      onRun={codeRun.run}
                      running={codeRun.running}
                      disabled={codeRun.disabled}
                    />
                  ) : undefined
                }
                codeLastRun={isCodeNode ? codeRunSummary(codeRun) : undefined}
                codeOnOpenWorkspace={isCodeNode ? () => setWorkspaceOpen(true) : undefined}
                codeData={isCodeNode ? codeData : undefined}
                codeCatalog={isCodeNode ? codeCatalog : undefined}
                codeOnIndirectInsert={isCodeNode ? handleIndirectInsert : undefined}
                overlayHost={dockHost}
                onInsertDockOpenChange={onInsertDockOpenChange}
                codeOnSelectStep={isCodeNode ? onSelectStep : undefined}
                codeOnLanguageChange={isCodeNode ? (lang) => onChange('language', lang) : undefined}
                codeErrorMarker={isCodeNode ? codeErrorMarker : undefined}
                codeRevealLineRef={isCodeNode ? codeRevealLineRef : undefined}
                onChange={(value) =>
                  (COMMITS_ON_CHANGE.has(field.type) ? onChange : (onInput ?? onChange))(
                    field.name,
                    value,
                  )
                }
                onCommit={onCommit}
              />
            );

  const renderSettingField = (field: ParamField) => (
    <SettingFieldRow
      key={`${instance.id}:${field.name}`}
      field={field}
      error={limitProblems[field.name as CrewLeadLimitField]}
      value={values[field.name] ?? field.default ?? null}
      upstreamNames={upstreamNames}
      nodeNames={nodeNames}
      upstreamSteps={upstreamReads}
      onChange={(value) =>
        (COMMITS_ON_CHANGE.has(field.type) ? onChange : (onInput ?? onChange))(field.name, value)
      }
      onCommit={onCommit}
    />
  );

  /** A section's fields as card rows: the primary fields in setup order, then
   *  the compact settings (or the other way round for `settingsFirst`). */
  const renderSection = (
    primary: ParamField[],
    settings: ParamField[] = [],
    settingsFirst = false,
  ): ReactNode[] => {
    const fields = orderSetup(primary).flat().map(renderField);
    const rows = settings.map(renderSettingField);
    return cardRuns(settingsFirst ? [...rows, ...fields] : [...fields, ...rows]);
  };

  return (
    <PanelScaleContext.Provider value={inWorkbench ? 'workbench' : 'panel'}>
    <LabelDefaultVariant.Provider value={inWorkbench ? 'field' : 'micro'}>
    <StepPanelShell>
      <StepPanelHeader
        tile={tile}
        manifest={manifest}
        instanceId={instance.id}
        nodeIds={nodeIds}
        runState={runState}
        runFinished={runFinished}
        belongsToFlow={belongsToFlow}
        onRename={onRename}
        onClose={onClose}
        history={readOnly ? undefined : stepHistory}
        // Design spec: "Code · Runs your Python in a sandbox" — the
        // manifest's own title plus a clause naming the thing that actually
        // varies here (the language toggle), replacing the generic
        // manifest description only for this one node type.
        subtitle={
          isCodeNode
            ? `${manifest.display_name} · Runs your ${
                values.language === 'javascript' ? 'JavaScript' : 'Python'
              } in a sandbox`
            : undefined
        }
        nav={
          onSelectStep &&
          !inWorkbench && (
            <StepPanelNav neighbours={neighbours} onSelectStep={onSelectStep} />
          )
        }
        readOnly={readOnly}
        hideIdleStatus={inWorkbench}
        // The workbench titles the step by what it does, and keeps
        // duplicate and delete in the header's ⋯ menu rather than the footer.
        description={
          isCodeNode
            ? `Runs your ${values.language === 'javascript' ? 'JavaScript' : 'Python'} in a sandbox`
            : undefined
        }
        heading={isCrewLead && leadAgentName ? `Lead · ${leadAgentName}` : undefined}
        onDuplicate={inWorkbench ? onDuplicate : undefined}
        onReplace={inWorkbench ? onReplace : undefined}
        onDelete={inWorkbench ? onDelete : undefined}
      />

      {readOnly ? (
        <div className="border-b border-line px-4 py-2">
          <ReadOnlyBand note={readOnlyNote} />
        </div>
      ) : (
        isTrigger &&
        testWith.kind === 'run' && (
          <div className="border-b border-line px-4 py-2">
            <ReadOnlyBand
              note={`Run #${testWith.runId.slice(-6)}’s input, picked in Tests. Pick nothing in Tests to use your own values, or save the run as a test case to edit a copy.`}
            />
          </div>
        )
      )}
      {/* The canvas leaves the band out where the workbench's case chip
          carries this choice. */}
      {caseBand && !readOnly && <div className="px-4 pt-2">{caseBand}</div>}
      {runDataBand && !readOnly && <div className="px-4 pt-2">{runDataBand}</div>}

      {/* The panel is now as wide as the editor, so the body is a
          measured column inside it rather than fields stretched to 1800px. The
          cap is the reading width, not the panel's — a text input the width of
          a monitor is worse than the 320px one this replaced. */}
      {/* The Input card writes into the last expression field that held
          the caret. Keyed on the step, so a target never outlives the fields
          that registered it. */}
      <ReadOnlyProvider readOnly={!!readOnly}>
      <NewAgentDefaultsContext.Provider value={newAgentDefaults}>
      <InsertTargetProvider resetKey={instance.id}>
      {/* One dock at a time. A Set card has an Insert data per row, so
          without this a second open picker stacks a second identical column on
          the first. Reset per step, like the insert target beside it. */}
      <InsertDockSlotProvider resetKey={instance.id}>
        <div
          ref={bodyRef}
          data-read-only={readOnly || undefined}
          className={cn(
            // No measure cap: the panel is a column narrower than any reading
            // width worth enforcing, so the fields simply take it. The caps this
            // carried were for the expanded panel, which could be most of a
            // monitor wide.
            // The workbench's middle pane gets a 24px gutter and more air
            // between its flat sections; the docked inspector keeps its 16px.
            inWorkbench
              ? '@container/params flex w-full flex-1 flex-col gap-5 overflow-y-auto p-6'
              : '@container/params flex w-full flex-1 flex-col gap-4 overflow-y-auto p-4',
          )}
        >
          {/* The run banner comes first, because a run is what interrupts
              authoring and the answer to "what just happened" has to be above the
              fields you were typing in. */}
          {/* 5.4: in the workbench, portalled to the top of the Output
              pane, with the run's output; inline when that pane is collapsed. */}
          <InRunBannerSlot>
          <StepRunBanner
            state={runState}
            otherRunningStep={otherRunningStep}
            onStopAndRun={onStopAndRun}
            onOpenFailingField={
              failingField ? () => revealParamField(bodyRef.current, failingField.name) : undefined
            }
            failingFieldLabel={failingField?.label ?? null}
            failingLine={isCodeNode ? runLine : null}
            onRevealFailingLine={
              isCodeNode && runLine != null && runLineIsCurrent
                ? () => revealCodeLine(runLine)
                : undefined
            }
          />
          </InRunBannerSlot>

          {/* What the Composer would change here. Above the fields it is
              about, and above the input card: a proposal is a question being
              asked *now*, and a question under the answer is a question nobody
              reads. */}
          {proposedEdit && <ProposedEditCard edit={proposedEdit} />}

          {/* What this step will do, in one sentence rebuilt from the
              fields below — read-only, and above them, never instead. */}
          {inWorkbench && <StepSummary nodeType={manifest.name} params={values} />}

          {/* The trigger's payload — what a test run starts with. Other steps
              used to open with an Input card of the same data; the insert
              picker is how those fields get into a param now, so the card is
              gone everywhere except here. */}
          {manifest.name === 'tamtree.manual_trigger' && (
            <TriggerPurposeCard onAddTrigger={readOnly ? undefined : onAddTrigger} />
          )}

          {isTrigger && (
            <TriggerDataStrip
              typedItems={pinnedData?.[instance.id]}
              onTypedChange={readOnly ? undefined : onTriggerDataChange}
              schema={schemaParam(values['input_schema'])}
              /* The "Fields it sends to later steps" card used to mount
                 separately, below this one, describing the same payload — which
                 is how a shape came to read as a second thing to fill in. It is
                 now this strip's `Fields` tab. */
              schemaField={
                triggerSchemaField && {
                  label: triggerSchemaField.label,
                  description: triggerSchemaField.description,
                  required: triggerSchemaField.required,
                  value: values['input_schema'] ?? triggerSchemaField.default ?? null,
                }
              }
              onSchemaChange={(next) => onChange('input_schema', next)}
              /* The test data is the Test with selection's, read-only
                 here — edited on the Evals page. */
              flowId={flowId}
              nodeId={instance.id}
              nodeType={manifest.name}
              /* Every declarative trigger registers as polling. */
              canSample={
                manifest.name === 'tamtree.poll_trigger' || manifest.tier === 'declarative'
              }
              onUseFields={(next) => onChange('input_schema', next)}
              runId={runId}
              runState={runState}
            />
          )}

          {cardRuns(
            isCloudFunction
              ? [!cloudConnectionInCard && cloudConnectionRow]
              : googleSlotTypes.length > 0
                ? [
                    <CloudConnectionRow
                      key={`${instance.id}:credential:google`}
                      types={googleSlotTypes}
                      menuOrder={googleSlotTypes}
                      bound={instance.credentials}
                      onChange={(type, credentialId) => onCredentialChange?.(type, credentialId)}
                    />,
                  ]
                : slots.map((requirement) => (
                    <CredentialSlotRow
                      key={`${instance.id}:credential:${requirement.type}`}
                      requirement={requirement}
                      value={instance.credentials[requirement.type] ?? null}
                      onChange={(credentialId) => onCredentialChange?.(requirement.type, credentialId)}
                    />
                  )),
          )}
          {isAppNode && <AppTierNotice />}
          {isKnowledgeBoundNode && (
            <KnowledgeTargetNotice
              nodeType={manifest.name}
              kbId={typeof values.kb_id === 'string' && values.kb_id ? values.kb_id : null}
            />
          )}

          {/* "Nothing to configure" only when that is actually true. A node with
              no params of its own still has retries and a timeout, so the empty
              state must not swallow Advanced — it did, and a whole class of node
              lost access to its settings. */}
          {/* This step's own cards, in the inventory's order. The data
              cards (`extra`) are named in the same list as the field ones so
              the inventory decides the whole order; a card dropped in after
              the loop would always be last, whether or not that is where it
              belongs. */}
          {(() => {
          const renderCard = ({ spec, fields }: (typeof plan.cards)[number]) => {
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
                    /* The mock's one header row: title, how many, and the view
                       switch. The count comes from the same pure converter the
                       editor's own rows do (`kvRowsFromValue`), so the number
                       beside the title cannot disagree with the rows under it. */
                    <span className="flex items-center gap-2">
                      <KvCountChip
                        count={kvRowCount(
                          values[kvCardField.name] ?? kvCardField.default ?? null,
                          kvCardSpec!.shape,
                        )}
                        noun={kvCardSpec!.noun}
                      />
                      <KvModeTabs
                        mode={kvMode(kvCardField.name)}
                        onModeChange={(next) =>
                          setKvModes((current) => ({ ...current, [kvCardField.name]: next }))
                        }
                        rowsLabel={kvRowsLabel(kvCardSpec!.noun, kvCardSpec!.shape)}
                        ariaLabel={`${kvCardField.label} view`}
                      />
                    </span>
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
          const isSettingsCard = (entry: (typeof plan.cards)[number]) =>
            isCodeNode && Boolean(entry.spec.collapsible);
          const lead = plan.cards.filter((entry) => !isSettingsCard(entry));
          const settings = plan.cards.filter(isSettingsCard);
          return (
            <>
              {lead.map(renderCard)}
              {settings.length > 0 && (
                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-2.5 pt-1">
                    <span className="text-xs font-bold tracking-wider text-ink-3 uppercase">
                      Step settings
                    </span>
                    <span className="h-px flex-1 bg-line" aria-hidden />
                  </div>
                  <div className="flex flex-col overflow-hidden rounded-md border border-line-2 bg-surface">
                    {settings.map(renderCard)}
                  </div>
                </div>
              )}
            </>
          );
          })()}

          {setupPrimary.length === 0 &&
          setupSettings.length === 0 &&
          slots.length === 0 &&
          plan.cards.length === 0 ? (
            /* A trigger's panel already has its data card; "nothing to
               configure" under it only adds a line to read. */
            isTrigger ? null : (
              <CompactEmpty icon={SlidersHorizontal}>
                This step has nothing to configure.
                {hasAdvanced &&
                  (onSettingsChange
                    ? ' Its retries and timeout are under Error handling & retries.'
                    : ' Its note is below.')}
              </CompactEmpty>
            )
          ) : (
            renderSection(setupPrimary, setupSettings)
          )}

          {/* The two cards used to sit here, at the foot: the webhook capture
              section and "What this step produced". Both are gone now, to two
              different homes. Capture lives inside the Test data card as one
              of that card's four sources, so arm-and-catch and fixture are one
              place. The output preview's home is the run drawer's detail
              pane — it was drawing the same items, with the same renderer,
              from the same query as the pane a keystroke below it, and one
              answer printed twice on one screen is two answers as soon as
              either moves. */}
          {isCodeNode && (
            <CodeRunSection
              {...codeRun}
              onRevealLine={revealCodeLine}
              onFixWithAi={codeGen.disabled ? undefined : () => codeGen.start('fix')}
              onAdoptShape={(schema) => onChange('output_schema', schema)}
              schemaInfer={readOnly ? undefined : schemaInfer}
            />
          )}
          {manifest.tier === 'declarative' && (
            // A declarative node's implementation is a spec, so the generic
            // runtime can run it once and show what came back — the same probe
            // the extension config form offers, on the canvas.
            <DeclarativeNodeTest
              nodeType={manifest.name}
              params={values}
              credentialId={Object.values(instance.credentials)[0] ?? null}
            />
          )}
          {health && <TriggerActivity health={health} />}

          {/* Advanced, demoted from a tab to a disclosure at the foot.
              Closed by default and last in the scroll: it is the content you go
              looking for, never the content you land on. */}
          {hasAdvanced && (
            <StepCard
              title={isCrewLead ? 'If the crew fails' : 'Error handling & retries'}
              icon={Settings2}
              description={
                isCrewLead
                  ? "A failed crew runs the flow's error workflow, set in Flow settings."
                  : 'What happens when this step fails, and how it is annotated.'
              }
              collapsible
            >
              {renderSection(advancedPrimary, advancedSettings)}
              {/* A crew lead is never dispatched as a step, so per-step
                  retries and on-error never apply to it; its failures go to
                  the flow's error workflow instead. */}
              {isCrewLead
                ? onEditVariables && (
                    <button
                      type="button"
                      className="touch-target self-start rounded-btn border border-line-2 px-2.5 py-1.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
                      onClick={onEditVariables}
                    >
                      Flow settings
                    </button>
                  )
                : onSettingsChange && (
                    <NodeSettingsSection settings={instance.settings} onChange={onSettingsChange} />
                  )}
              {onNoteInput && (
                <CompactSettingsList>
                  <PanelField
                    label="Note"
                    htmlFor="node-note"
                    hint="Shown on the tile as a badge — for the next person, not the engine."
                  >
                    <textarea
                      id="node-note"
                      rows={3}
                      className={cn(CONTROL_CLASS, 'leading-relaxed')}
                      placeholder="Why this step exists, what to check before changing it…"
                      value={instance.note ?? ''}
                      onChange={(event) =>
                        onNoteInput(event.target.value === '' ? null : event.target.value)
                      }
                      onBlur={onNoteCommit}
                      disabled={readOnly}
                    />
                  </PanelField>
                </CompactSettingsList>
              )}
            </StepCard>
          )}
        </div>
      </InsertDockSlotProvider>
      </InsertTargetProvider>
      </NewAgentDefaultsContext.Provider>
      </ReadOnlyProvider>

      {/* The primary action, pinned. It was in the header until; a
          header action scrolls away on a body that is now one long scroll, and
          a footer one cannot. */}
      <StepPanelFooter
        onRunFrom={inWorkbench ? undefined : isCloudFunction ? cloudCall.run : onRunFrom}
        runLabel={isCloudFunction ? 'Call your function' : undefined}
        runFromDisabled={runFromDisabled}
        runFromDisabledReason={runFromDisabledReason}
        downstreamCount={downstreamCount}
        upstreamName={upstreamNames[0] ?? null}
        runState={runState}
        onScopeHover={onRunScopeHover}
        onDuplicate={inWorkbench ? undefined : onDuplicate}
        onReplace={inWorkbench ? undefined : onReplace}
        onDelete={inWorkbench ? undefined : onDelete}
        onSettingsHistory={readOnly ? undefined : onSettingsHistory}
        requiredNote={inWorkbench ? manifest.params.some((field) => field.required) : undefined}
        readOnly={readOnly}
      />
      {isCloudFunction && cloudCall.dialog}

      {/* The workspace. Rendered from here because it edits this panel's
          param through this panel's `onChange`; mounted (by portal) against the
          editor grid, because what it covers is the whole editor. */}
      {isCodeNode && workspaceOpen && (
        <CodeWorkspace
          stepName={instance.id}
          language={values.language === 'javascript' ? 'javascript' : 'python'}
          value={typeof values.code === 'string' ? values.code : ''}
          onChange={(next) => (onInput ?? onChange)('code', next)}
          onCommit={onCommit}
          readOnly={readOnly}
          codeRun={codeRun}
          errorMarker={codeErrorMarker}
          upstreamSteps={upstreamSteps}
          runId={runId}
          pinnedData={codePins}
          data={codeData}
          catalog={codeCatalog}
          flowId={flowId}
          onIndirectInsert={handleIndirectInsert}
          onWantData={() => setWantsContracts(true)}
          onClose={() => setWorkspaceOpen(false)}
          host={overlayHost}
          onInsertDockOpenChange={onInsertDockOpenChange}
          onSelectStep={onSelectStep}
        />
      )}
    </StepPanelShell>
    </LabelDefaultVariant.Provider>
    </PanelScaleContext.Provider>
  );
}
