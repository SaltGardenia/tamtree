/**
 * Choose a knowledge provider — a service that stores
 * and searches the knowledge itself (`tamtree.knowledge_providers`).
 *
 * The sibling of `StoragePicker`: one of the two is how a knowledge base gets
 * somewhere to live. Choosing a provider opens its own settings and credential
 * (from its manifest), which become the base's `provider_config`.
 */

import { useQuery } from '@tanstack/react-query';

import { listExtensions, type Extension } from '../../lib/api/extensions';
import { cn } from '../../lib/ui/utils';
import { ExtensionConfigForm, type ExtensionConfigValue } from './ExtensionConfigForm';

export interface ProviderChoice {
  provider: string | null;
  config: ExtensionConfigValue;
}

export const NO_PROVIDER: ProviderChoice = {
  provider: null,
  config: { config: {}, credentials: {} },
};

/** The `provider_config` a choice stores: its settings, and the credential by id. */
export function providerConfigOf(choice: ProviderChoice): Record<string, unknown> {
  const credential = Object.values(choice.config.credentials)[0];
  return { ...choice.config.config, ...(credential ? { credential_id: credential } : {}) };
}

export function ProviderPicker({
  value,
  onChange,
}: {
  value: ProviderChoice;
  onChange: (next: ProviderChoice) => void;
}) {
  const providers = useQuery({
    queryKey: ['extensions', 'knowledge_providers'],
    queryFn: () => listExtensions('knowledge_providers'),
  });
  const items = (providers.data?.items ?? []).filter((extension) => extension.enabled);
  const chosen: Extension | undefined = items.find((e) => e.name === value.provider);

  if (providers.isSuccess && items.length === 0) {
    return <p className="text-sm text-ink-3">No knowledge provider is installed.</p>;
  }
  return (
    <div className="flex flex-col gap-3">
      <div className="grid gap-2 sm:grid-cols-2">
        {items.map((extension) => (
          <button
            key={extension.name}
            type="button"
            aria-pressed={extension.name === value.provider}
            onClick={() =>
              onChange({ provider: extension.name, config: { config: {}, credentials: {} } })
            }
            className={cn(
              'flex flex-col items-start gap-0.5 rounded border p-3 text-left',
              extension.name === value.provider
                ? 'border-brand bg-surface'
                : 'border-line-2 bg-nested hover:border-line-strong',
            )}
          >
            <span className="text-sm font-medium text-ink">
              {extension.manifest.display_name || extension.name}
            </span>
            {extension.manifest.description && (
              <span className="text-xs text-ink-3">{extension.manifest.description}</span>
            )}
          </button>
        ))}
      </div>
      {chosen &&
        (chosen.manifest.params.length > 0 || chosen.manifest.credentials.length > 0) && (
          <div className="rounded border border-line bg-nested p-3">
            <ExtensionConfigForm
              extension={chosen}
              value={value.config}
              onChange={(config) => onChange({ ...value, config })}
            />
          </div>
        )}
    </div>
  );
}
