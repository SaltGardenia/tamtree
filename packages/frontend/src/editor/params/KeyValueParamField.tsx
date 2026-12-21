/**
 * A name→value param as rows (`KeyValueEditor`): Set Fields, an HTTP body, a
 * Code step's inputs, a variable writer's assignments. On a Code step the rows
 * sit inside the shut Inputs section (`CodeInputsFrame`); on a variable writer
 * the undeclared-write notice follows them. Moved out of `ParamPanel` unchanged.
 */

import type { ComponentProps } from 'react';

import { VARIABLE_ASSIGNMENTS_PARAM, VARIABLE_WRITER_TYPES } from '../flow-lint';
import { UndeclaredVariablesNotice } from '../steppanel/UndeclaredVariablesNotice';
import type { ParamField, VariableSpec } from '../types';
import { CodeInputsFrame } from './CodeInputsFrame';
import { KeyValueEditor, KvModeTabs, type KvMode } from './KeyValueEditor';
import { keyValueParam } from './key-value-params';
import { kvRowsLabel } from './key-value-rows';

/** What the rows' value controls draw their pills and picker from. */
export type KvPillSources = Pick<
  ComponentProps<typeof KeyValueEditor>,
  | 'nodeNames'
  | 'upstreamSteps'
  | 'upstreamNames'
  | 'contracts'
  | 'contractsLoading'
  | 'variables'
  | 'onEditVariables'
  | 'payload'
  | 'onWantContracts'
  | 'overlayHost'
  | 'onDockOpenChange'
>;

export function KeyValueParamField({
  field,
  nodeType,
  params,
  value,
  onChange,
  onCommit,
  codeInputs,
  cardHosted,
  mode,
  onModeChange,
  inputsOpen,
  onInputsOpenChange,
  inputNames,
  accessor,
  resolvedValues,
  directRead,
  pills,
  variables,
  onDeclareVariable,
  onRenameAssignments,
}: {
  field: ParamField;
  /** The node's manifest name, which `keyValueParam` keys the row shape by. */
  nodeType: string;
  params: Record<string, unknown>;
  value: unknown;
  onChange: (value: unknown) => void;
  onCommit?: () => void;
  /** The Code step's `input_data`: framed as the shut Inputs section. */
  codeInputs: boolean;
  /** A card header draws this param's title and `Rows | JSON` switch. */
  cardHosted: boolean;
  mode: KvMode;
  onModeChange: (mode: KvMode) => void;
  inputsOpen: boolean;
  onInputsOpenChange: (open: boolean) => void;
  inputNames: readonly string[];
  accessor?: ComponentProps<typeof KeyValueEditor>['accessor'];
  resolvedValues?: Record<string, unknown>;
  directRead?: ComponentProps<typeof KeyValueEditor>['directRead'];
  pills: KvPillSources;
  variables?: readonly VariableSpec[];
  onDeclareVariable?: ComponentProps<typeof UndeclaredVariablesNotice>['onDeclare'];
  onRenameAssignments: (next: unknown) => void;
}) {
  const spec = keyValueParam(nodeType, field.name)!;
  return (
    <div
      // Text inside the rows updates the draft per keystroke and
      // records one undo entry here on blur — the boundary
      // every other text control in the panel keeps.
      onBlur={onCommit}
    >
      <CodeInputsFrame
        active={codeInputs}
        names={inputNames}
        help={field.description}
        tabs={
          <KvModeTabs
            mode={mode}
            onModeChange={onModeChange}
            rowsLabel={kvRowsLabel(spec.noun, spec.shape)}
            ariaLabel={`${field.label} view`}
          />
        }
        open={inputsOpen}
        onOpenChange={onInputsOpenChange}
      >
        <KeyValueEditor
          {...spec}
          label={field.label}
          description={codeInputs ? null : field.description}
          hideLabel={codeInputs || cardHosted}
          mode={codeInputs || cardHosted ? mode : undefined}
          onModeChange={codeInputs || cardHosted ? onModeChange : undefined}
          required={field.required}
          value={value}
          onChange={onChange}
          accessor={accessor}
          // What the last Run code resolved these rows to. The
          // server reports it because the server is what resolved it;
          // the panel only carries it across.
          resolvedValues={resolvedValues}
          directRead={directRead}
          {...pills}
          wantsDock
        />
      </CodeInputsFrame>
      {/* The undeclared-write lint, on the rows that caused it. It
          sits under the editor rather than beside a row because the
          sentence names the flow's whole declared set, which is a
          fact about the flow and not about one row. */}
      {VARIABLE_WRITER_TYPES.has(nodeType) && field.name === VARIABLE_ASSIGNMENTS_PARAM && (
        <div className="mt-2">
          <UndeclaredVariablesNotice
            params={params}
            declared={variables}
            onDeclare={onDeclareVariable}
            onRename={onRenameAssignments}
            onEditVariables={pills.onEditVariables}
          />
        </div>
      )}
    </div>
  );
}
