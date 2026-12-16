/**
 * In the save dialog, what the new test case
 * keeps of the run's step settings. Three ways at the top — keep everything as
 * it ran (the default), keep only what the workflow has changed since, or
 * follow the workflow — and below them every step, whole or setting by
 * setting, to make any mix. The steps the workflow has changed since the run
 * come first and say what changed.
 */

import { Checkbox, Disclosure, RadioGroup } from '../../components/ui';
import {
  KEEP_MODE_HINT,
  KEEP_MODE_LABEL,
  type KeepMode,
  type Selection,
  modeOf,
  selectionFor,
  toggle,
} from '../test-data/case-config';

type Mode = KeepMode | 'mix';

export interface KeepConfigSectionProps {
  /** Every setting the run ran with, the ones the case may keep (`config_ran`). */
  overrides: Record<string, Record<string, unknown>>;
  differences: Record<string, string[]>;
  notKept: string[];
  selection: Selection;
  onChange: (selection: Selection) => void;
}

export function KeepConfigSection({
  overrides,
  differences,
  notKept,
  selection,
  onChange,
}: KeepConfigSectionProps) {
  const mode: Mode = modeOf(selection, overrides, differences) ?? 'mix';
  const steps = Object.keys(overrides).sort(
    (a, b) => Number(Boolean(differences[b])) - Number(Boolean(differences[a])),
  );
  const changed = Object.keys(differences).filter((step) => step in overrides);
  const options = (['all', 'differences', 'none'] as const).map((value) => ({
    value: value as Mode,
    name: KEEP_MODE_LABEL[value],
    description: KEEP_MODE_HINT[value],
  }));
  if (mode === 'mix') {
    options.push({ value: 'mix', name: 'Your own choice', description: 'Chosen step by step below.' });
  }

  return (
    <section className="flex flex-col gap-3" data-testid="keep-config">
      <RadioGroup<Mode>
        legend="Step settings"
        hint={
          changed.length === 0
            ? 'The workflow’s settings are the same as when this run ran.'
            : `The workflow has changed since this run: ${changed.length} step${changed.length === 1 ? '' : 's'} now set up differently.`
        }
        value={mode}
        onChange={(next) => {
          if (next !== 'mix') onChange(selectionFor(next, overrides, differences));
        }}
        options={options}
      />
      {notKept.length > 0 && (
        <p className="text-xs text-ink-3">
          Not kept: {notKept.join(', ')}, which the workflow no longer has, or that are another kind of step now.
        </p>
      )}
      {steps.length > 0 && (
        <Disclosure title="Choose step by step" description="Keep a step’s settings whole, or only some of them.">
          <ul className="flex flex-col gap-2">
            {steps.map((step) => {
              const names = Object.keys(overrides[step]);
              const kept = selection[step] ?? [];
              const diff = differences[step] ?? [];
              return (
                <li key={step} className="flex flex-col gap-1" data-testid={`keep-step-${step}`}>
                  <Checkbox
                    checked={kept.length === names.length}
                    indeterminate={kept.length > 0 && kept.length < names.length}
                    onChange={(event) => onChange(toggle(selection, overrides, step, event.target.checked))}
                    label={
                      <>
                        Keep <code className="font-mono font-semibold">{step}</code> as it ran
                      </>
                    }
                    description={
                      diff.length > 0
                        ? `Changed in the workflow since: ${diff.join(', ')}`
                        : 'Same as the workflow now'
                    }
                  />
                  <div className="ml-6 flex flex-wrap gap-x-4 gap-y-1">
                    {names.map((name) => (
                      <Checkbox
                        key={name}
                        checked={kept.includes(name)}
                        onChange={(event) =>
                          onChange(toggle(selection, overrides, step, event.target.checked, name))
                        }
                        label={
                          <span className="font-mono text-xs">
                            {name}
                            {diff.includes(name) ? ' •' : ''}
                          </span>
                        }
                        aria-label={`Keep ${step}.${name} as it ran`}
                      />
                    ))}
                  </div>
                </li>
              );
            })}
          </ul>
          {changed.length > 0 && <p className="mt-2 text-xs text-ink-3">• changed in the workflow since this run</p>}
        </Disclosure>
      )}
    </section>
  );
}
