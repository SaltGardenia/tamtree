import { Badge } from '../../components/ui';
import { TRUST_TEMPLATES, type TrustTemplateRule } from '../../lib/trust/trust-templates';
import { enforcementLabel } from '../../lib/api/trust';
import { cn } from '../../lib/ui/utils';

const BLANK_ID = 'blank';

export function TemplateStep({
  selectedId,
  onSelect,
}: {
  selectedId: string | null;
  onSelect: (id: string, rule: TrustTemplateRule | null) => void;
}) {
  return (
    <div className="flex max-h-[55vh] flex-col gap-4 overflow-y-auto pr-1">
      <button
        type="button"
        aria-pressed={selectedId === BLANK_ID}
        onClick={() => onSelect(BLANK_ID, null)}
        className={cn(
          'rounded-md border p-3 text-left transition-colors',
          selectedId === BLANK_ID
            ? 'border-brand bg-brand-soft'
            : 'border-line-2 bg-surface hover:bg-hover',
        )}
      >
        <span className="text-sm font-medium text-ink">Start from blank</span>
        <span className="mt-0.5 block text-sm text-ink-3">Write the whole thing yourself.</span>
      </button>

      {TRUST_TEMPLATES.map((pack) => (
        <div key={pack.id}>
          <h3 className="text-sm font-semibold text-ink">{pack.label}</h3>
          <p className="mt-0.5 text-sm text-ink-3">{pack.description}</p>
          <div className="mt-2 flex flex-col gap-2">
            {pack.rules.map((rule) => {
              const selected = selectedId === rule.id;
              return (
                <button
                  key={rule.id}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => onSelect(rule.id, rule)}
                  className={cn(
                    'rounded-md border p-3 text-left transition-colors',
                    selected
                      ? 'border-brand bg-brand-soft'
                      : 'border-line-2 bg-surface hover:bg-hover',
                  )}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-ink">{rule.name}</span>
                    <Badge tone={rule.enforcement === 'mandatory' ? 'danger' : 'neutral'}>
                      {enforcementLabel(rule.enforcement)}
                    </Badge>
                  </div>
                  <p className="mt-1 line-clamp-2 text-sm text-ink-3">
                    {rule.contentMd.split('\n')[0]}
                  </p>
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
