import { useQuery } from '@tanstack/react-query';

import { EmptyState, IconChip } from '../../components/ui';
import { detectorIcon } from '../../lib/ui/icons';
import { detectorCopy, listGuardrails, tierLabel, type GuardrailRule } from '../../lib/api/guardrails';
import { cn } from '../../lib/ui/utils';

/** Only a first-party detector (a real `passes` list) currently switched
 * off — an orphaned override has no plugin left to turn on. */
function offRules(rules: GuardrailRule[]): GuardrailRule[] {
  return rules.filter((rule) => rule.passes.length > 0 && !rule.enabled);
}

export function PickChecksStep({
  selected,
  onChange,
}: {
  selected: string[];
  onChange: (detectors: string[]) => void;
}) {
  const guardrails = useQuery({ queryKey: ['guardrails'], queryFn: listGuardrails });

  if (guardrails.isLoading) {
    return <p className="text-sm text-ink-3">Loading…</p>;
  }
  if (guardrails.isError) {
    return <p className="text-sm text-danger-ink">Couldn’t load your checks — refresh to try again.</p>;
  }

  const candidates = offRules(guardrails.data?.items ?? []);

  if (candidates.length === 0) {
    return (
      <EmptyState
        title="All your built-in checks are already on."
        detail="There’s nothing left to turn on here — see “Your rules” to adjust an existing check."
      />
    );
  }

  const toggle = (detector: string) => {
    onChange(
      selected.includes(detector) ? selected.filter((d) => d !== detector) : [...selected, detector],
    );
  };

  return (
    <div role="group" aria-label="Checks to turn on" className="flex flex-col gap-2">
      {candidates.map((rule) => {
        const copy = detectorCopy(rule.detector);
        const checked = selected.includes(rule.detector);
        return (
          <button
            key={rule.detector}
            type="button"
            aria-pressed={checked}
            onClick={() => toggle(rule.detector)}
            className={cn(
              'flex items-start gap-3 rounded-md border p-3 text-left transition-colors',
              checked ? 'border-brand bg-brand-soft' : 'border-line-2 bg-surface hover:bg-hover',
            )}
          >
            <IconChip icon={detectorIcon(rule.detector)} size={28} />
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium text-ink">{copy.name}</span>
                <span className="rounded-full bg-neutral-soft px-2 py-0.5 text-xs text-ink-2">
                  {tierLabel(rule.tier)}
                </span>
              </div>
              <p className="mt-1 text-sm text-ink-3">{copy.description}</p>
            </div>
          </button>
        );
      })}
    </div>
  );
}
