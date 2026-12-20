import type { ParamField } from '../types';
import { ModelPickerControl } from './ModelPickerControl';
import { PanelField } from './PanelField';

/** The AI steps' `model_profile` (+ optional `model_tier`) pair
 *  renders as one unified picker row; the tier row is suppressed by the panel.
 *  Detection is by param name — any node using the convention gets it. */
export function ModelPickerRow({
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
