/** The per-node field rows `ParamPanel` draws in place of a plain `FieldRow`.
 *  Moved out of `ParamPanel`'s `renderField`. */

import type { ExpressionContext } from '../steppanel/RecordsFields';
import { type ReactNode } from 'react';
import { AnswerShapeField, CrewLeadAgentField } from '../members/CrewLeadFields';
import { shortFieldHint } from './field-hints';
import { NetworkControl } from './NetworkControl';
import { PackagesControl } from './PackagesControl';
import { AppPinRows } from './AppPinRows';
import { AssetPickerRow } from './AssetPickerRow';
import { AlphaSliderRow } from './AlphaSliderRow';
import { FiltersRow } from './FiltersRow';
import { ModelPickerRow } from './ModelPickerRow';
import {
  DescribeFunctionRow,
  LambdaFunctionRow,
  missingInputs,
  useDescribeFunction,
} from '../steppanel/CloudFunctionFields';
import {
  RECORD_COLUMN_PARAMS,
  RecordColumnRow,
  RecordConditionsRow,
  RecordOrderRow,
  RecordsListRow,
  useRecordsInspection,
} from '../steppanel/RecordsFields';
import { SchemaBuilder } from './SchemaBuilder';
import { OVERRIDE_BASE_VERSIONS, withoutBaseVersions } from '../members/member-capabilities';
import { LEAD_OVERRIDES_PARAM, type MemberRecord } from '../members/members-projection';
import type { RecordColumn } from '../../lib/api/records';
import type { NodeInstance, ParamField } from '../types';

/** What the per-node field rows need from the panel. */
export interface NodeFieldContext {
  instance: NodeInstance;
  values: Record<string, unknown>;
  flowId?: string;
  onChange: (name: string, value: unknown) => void;
  onInput?: (name: string, value: unknown) => void;
  onCommit?: () => void;
  isCrewLead: boolean;
  hasModelPicker: boolean;
  hasModelTier: boolean;
  isKnowledgeSearch: boolean;
  isRecordsStep: boolean;
  records: ReturnType<typeof useRecordsInspection>;
  recordsCredential: string | null;
  recordColumns: RecordColumn[];
  isAppNode: boolean;
  isCloudFunction: boolean;
  cloudProvider: string;
  cloudSlotTypes: string[];
  isLoadAsset: boolean;
  isCodeNode: boolean;
  usesNetworkControl: boolean;
  describe: ReturnType<typeof useDescribeFunction>;
  /** The pill sources, docked where a records filter's picker docks. */
  expression: Omit<ExpressionContext, 'flowId' | 'wantsDock'>;
}

/** The crew lead's, the model picker's, the knowledge search's and the
 *  records steps' own rows for `field`; `undefined` when the field is not one
 *  of theirs. Moved out of `ParamPanel`'s `renderField`. */
export function dataNodeField(field: ParamField, ctx: NodeFieldContext): ReactNode | undefined {
  const { instance, values, flowId, onChange, onInput, onCommit } = ctx;
  const { isCrewLead, hasModelPicker, hasModelTier, isKnowledgeSearch, isRecordsStep } = ctx;
  const { records, recordsCredential, recordColumns } = ctx;
  if (isCrewLead && field.name === 'agent_id') return (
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
  );
  if (isCrewLead && field.name === 'output_schema') return (
              <AnswerShapeField
                key={`${instance.id}:${field.name}`}
                value={values.output_schema ?? null}
                onChange={(next) => onChange('output_schema', next)}
              />
  );
  if (hasModelPicker && field.name === 'model_profile') return (
              <ModelPickerRow
                key={`${instance.id}:${field.name}`}
                field={field}
                profileValue={values.model_profile ?? ''}
                tierValue={values.model_tier ?? ''}
                hasTier={hasModelTier}
                onChange={onChange}
              />
  );
  if (isKnowledgeSearch && field.name === 'filters') return (
              <FiltersRow
                key={`${instance.id}:${field.name}`}
                field={field}
                kbId={typeof values.kb_id === 'string' ? values.kb_id : null}
                value={values.filters ?? field.default ?? null}
                onChange={onChange}
              />
  );
  if (isRecordsStep && field.name === 'location') return (
              <RecordsListRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                value={values.location}
                inspection={records.data}
                credentialId={recordsCredential}
                onChange={(next) => onChange('location', next)}
              />
  );
  if (isRecordsStep && field.name === 'filters') return (
              <RecordConditionsRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                columns={recordColumns}
                value={values.filters}
                onChange={(next) => (onInput ?? onChange)('filters', next)}
                expression={{
                  ...ctx.expression,
                  flowId,
                  wantsDock: true,
                }}
              />
  );
  if (isRecordsStep && field.name === 'sort') return (
              <RecordOrderRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                columns={recordColumns}
                value={values.sort}
                onChange={(next) => onChange('sort', next)}
              />
  );
  if (isRecordsStep && RECORD_COLUMN_PARAMS.has(field.name)) return (
              <RecordColumnRow
                key={`${instance.id}:${field.name}`}
                label={field.label}
                description={field.description}
                required={field.required}
                columns={recordColumns}
                value={values[field.name]}
                onChange={(next) => onChange(field.name, next)}
              />
  );
  if (isKnowledgeSearch && field.name === 'alpha') return (
              <AlphaSliderRow
                key={`${instance.id}:${field.name}`}
                field={field}
                value={values.alpha ?? field.default ?? null}
                onInput={(value) => (onInput ?? onChange)('alpha', value)}
                onCommit={() => onCommit?.()}
              />
  );
  return undefined;
}

/** The App, Cloud Function, Load Asset and Code steps' own rows for
 *  `field`; `undefined` when the field is not one of theirs. Moved out of
 *  `ParamPanel`'s `renderField`. */
export function runtimeNodeField(field: ParamField, ctx: NodeFieldContext): ReactNode | undefined {
  const { instance, values, flowId, onChange } = ctx;
  const { isAppNode, isCloudFunction, cloudProvider, cloudSlotTypes, isLoadAsset, isCodeNode } = ctx;
  const { usesNetworkControl, describe } = ctx;
  if (isAppNode && field.name === 'app_id') return (
              <AppPinRows key={`${instance.id}:app-pin`} values={values} onChange={onChange} />
  );
  if (isAppNode && (field.name === 'app_version' || field.name === 'entrypoint')) return (
              // Rendered by `AppPinRows` above, which needs all three together.
              null
  );
  if (isCloudFunction && cloudProvider === 'aws_lambda' && field.name === 'function') return (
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
  );
  if (isLoadAsset && field.name === 'asset_id') return (
              <AssetPickerRow
                key={`${instance.id}:${field.name}`}
                field={field}
                value={values.asset_id ?? ''}
                onChange={onChange}
              />
  );
  if (isCodeNode && field.name === 'language') return (
              // Design spec: rendered inline in the Code card's own
              // header (`CodePane`'s `onLanguageChange`), not as an ordinary
              // field below the editor — see `CodePane`'s own comment on why
              // that used to be a second row wearing the header's clothes.
              null
  );
  // rendered inside the network section
  if (usesNetworkControl && field.name === 'network_hosts') return null;
  if (usesNetworkControl && field.name === 'network') return (
              <NetworkControl
                key={`${instance.id}:${field.name}`}
                field={field}
                level={typeof values.network === 'string' ? values.network : 'off'}
                hosts={values.network_hosts}
                onChange={onChange}
                isAppNode={isAppNode}
              />
  );
  if (isCodeNode && field.name === 'packages') return (
              <PackagesControl
                key={`${instance.id}:${field.name}`}
                field={field}
                value={values.packages}
                language={values.language === 'javascript' ? 'javascript' : 'python'}
                flowId={flowId}
                nodeId={instance.id}
                onChange={(next) => onChange('packages', next)}
              />
  );
  if (isCloudFunction && field.name === 'input_schema' && field.type === 'json') return (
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
  );
  return undefined;
}
