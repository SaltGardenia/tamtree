import { SelectControl } from '../../components/fields/param-fields';
import { Switch } from '../../components/ui';
import { CompactSettingRow, CompactSettingsList } from './CompactSettingsList';
import { CONTROL_CLASS } from './controls';
import type { NodeSettings, ParamField } from '../types';

const ON_ERROR_FIELD: ParamField = {
  name: 'on_error',
  label: 'When it fails anyway',
  type: 'options',
  options: [
    { value: 'stop', label: 'Stop the run' },
    { value: 'continue', label: 'Carry on to the next step' },
    { value: 'error_output', label: 'Send it down the error output' },
  ],
};

export interface NodeSettingsSectionProps {
  settings: NodeSettings;
  onChange: (patch: Partial<NodeSettings>) => void;
}

export function NodeSettingsSection({ settings, onChange }: NodeSettingsSectionProps) {
  return (
    <CompactSettingsList>
      <CompactSettingRow
        label="Retry if it fails"
        hint="Good for anything calling another API."
      >
        <Switch
          id="node-retry"
          checked={settings.retry_on_fail}
          onCheckedChange={(checked) => onChange({ retry_on_fail: checked })}
          aria-label="Retry if it fails"
        />
      </CompactSettingRow>

      {settings.retry_on_fail && (
        <CompactSettingRow label="How many times" hint="Between 1 and 10.">
          <input
            id="node-max-retries"
            type="number"
            min={1}
            max={10}
            aria-label="How many times"
            value={settings.max_retries}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next)) onChange({ max_retries: Math.min(10, Math.max(1, next)) });
            }}
            className={`${CONTROL_CLASS} h-[34px] w-14 text-center text-sm font-bold`}
          />
        </CompactSettingRow>
      )}

      <CompactSettingRow
        label={ON_ERROR_FIELD.label}
        hint={
          settings.on_error === 'stop'
            ? 'Stop the run — the safe default.'
            : settings.on_error === 'continue'
              ? 'The failure is recorded, and the flow keeps going.'
              : 'Adds a second output on this step.'
        }
      >
        <div className="w-[132px]">
          <SelectControl
            field={ON_ERROR_FIELD}
            value={settings.on_error}
            onChange={(value) => onChange({ on_error: value as NodeSettings['on_error'] })}
          />
        </div>
      </CompactSettingRow>

      <CompactSettingRow label="Give up after" hint="Empty = 2 min. At most 15 min.">
        <div className="flex items-center gap-1.5">
          <input
            id="node-timeout"
            type="number"
            min={1}
            max={900}
            placeholder="—"
            aria-label="Give up after"
            value={settings.timeout_s ?? ''}
            onChange={(event) => {
              const raw = event.target.value.trim();
              const next = raw === '' ? null : Number(raw);
              onChange({
                timeout_s: next !== null && Number.isFinite(next) && next > 0 ? next : null,
              });
            }}
            className={`${CONTROL_CLASS} h-[34px] w-16 text-center text-sm font-bold`}
          />
          <span className="text-xs text-ink-3">sec</span>
        </div>
      </CompactSettingRow>
    </CompactSettingsList>
  );
}
