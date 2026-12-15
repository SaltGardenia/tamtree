/**
 * A small leading badge for a model's provider — a two-letter abbreviation on
 * a provider wash, reusing the task-7.3 identity ramp (`index.css`) so the
 * two colour systems read as one.: replaces the bare provider/model
 * text that appeared in the insights rail, the listing table, and the model
 * picker.
 *
 * **Provider marks, not per-model logos.** The provider set (anthropic,
 * openai, google, bedrock, azure, …) is small and stable, where model names
 * churn every few months — and bundling vendor SVGs carries trademark
 * constraints this system doesn't need.
 */

import { cn } from '../../lib/ui/utils';

interface ProviderMark {
  abbr: string;
  bg: string;
  text: string;
}

// Literal Tailwind class names from the identity ramp (`lib/identity.ts`
// picks its own 12 the same way) — the build-time scanner only picks up class
// names it can see as text, so these can't be assembled from a template
// string. Buckets are spread out, not hashed, so a known provider's colour
// stays fixed rather than depending on the spelling of its name.
const PROVIDER_MARKS: Record<string, ProviderMark> = {
  anthropic: { abbr: 'AN', bg: 'bg-identity-0-soft', text: 'text-identity-0-ink' },
  openai: { abbr: 'OA', bg: 'bg-identity-6-soft', text: 'text-identity-6-ink' },
  google: { abbr: 'GO', bg: 'bg-identity-3-soft', text: 'text-identity-3-ink' },
  bedrock: { abbr: 'BR', bg: 'bg-identity-9-soft', text: 'text-identity-9-ink' },
  azure: { abbr: 'AZ', bg: 'bg-identity-7-soft', text: 'text-identity-7-ink' },
};

const UNKNOWN_WASH = { bg: 'bg-neutral-soft', text: 'text-ink-2' };

/** Pure so the mapping — including the unknown-provider and null-provider
 *  fallbacks — is unit-testable without mounting anything. */
export function providerMark(provider?: string | null): ProviderMark {
  const key = provider?.trim().toLowerCase();
  if (key && PROVIDER_MARKS[key]) return PROVIDER_MARKS[key];
  return { abbr: key ? key.slice(0, 2).toUpperCase() : '—', ...UNKNOWN_WASH };
}

export interface ModelChipProps {
  provider?: string | null;
  /** The name shown after the badge — a model id, or a profile's own name. */
  model?: string | null;
  className?: string;
}

/** No model at all (workspace default) falls back to plain text — a chip
 *  with nothing to identify would be decoration, not information. */
export function ModelChip({ provider, model, className }: ModelChipProps) {
  if (!model) {
    return <span className={cn('text-ink-2', className)}>Workspace default</span>;
  }
  const mark = providerMark(provider);
  return (
    <span className={cn('inline-flex min-w-0 items-center gap-1.5', className)}>
      <span
        aria-hidden
        className={cn(
          // 9px is below Meridian's 11px floor, kept deliberately: this is a
          // provider glyph in a 16px tile — an identifier like a favicon, not
          // text to read. The model name beside it carries the meaning.
          'flex h-4 w-6 shrink-0 items-center justify-center rounded-sm text-[9px] font-bold tracking-tight',
          mark.bg,
          mark.text,
        )}
      >
        {mark.abbr}
      </span>
      <span className="truncate">{model}</span>
    </span>
  );
}
