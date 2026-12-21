/**
 * One param of the step panel: the control for its `ParamField.type`
 * (`FieldControl`), the ƒx switch between a literal and an expression
 * (`FieldControlBody`), and the two row shapes a section draws it in —
 * `FieldRow` for the generic params and `SettingFieldRow` inside a compact
 * settings card. Moved out of `ParamPanel.tsx` unchanged.
 */

import { useQuery } from '@tanstack/react-query';
import { useId, useState, type MutableRefObject, type ReactNode } from 'react';

import { Label, Switch } from '../../components/ui';
import {
  CredentialControl,
  JsonControl,
  SelectControl,
  loadOptionsMethod,
} from '../../components/fields/param-fields';
import type { FieldPreview, StepContract } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { type CodeLanguage } from '../code/CodeEditor';
import type { Catalog } from '../insertpicker/catalog';
import type { InsertPickerProps } from '../insertpicker/InsertPicker';
import { AgentReferenceControl } from '../members/AgentReferenceControl';
import { DurationInput, MoneyInput, TurnsInput } from '../members/CrewLeadFields';
import { CrewReferenceControl } from '../members/CrewReferenceControl';
import type { CodeDataSources } from '../steppanel/code-data';
import { CodePane } from '../steppanel/CodePane';
import { usePanelScale } from '../steppanel/panel-scale';
import { LoopBodyReferenceControl } from '../subflow/LoopBodyReferenceControl';
import type { ParamField, PinnedData, VariableSpec } from '../types';
import { previewLine } from '../use-expression-preview';
import { CompactSettingRow } from './CompactSettingsList';
import { CONTROL_CLASS, toText } from './controls';
import { ExpressionModeField } from './ExpressionModeField';
import { shortFieldHint } from './field-hints';
import type { UpstreamRef } from './upstream-ref';

export interface FieldControlProps {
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

/** The single control for one field, dispatched on `field.type`. */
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
export function FieldRow(rowProps: FieldControlProps) {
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
export function SettingFieldRow(props: FieldControlProps & { error?: string | null }) {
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
