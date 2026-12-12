/**
 * Knowledge indexing 4.8: a provider-backed knowledge base's own settings
 * section. Its provider holds the index: it embeds, splits and stores the
 * documents itself, so the vector-store and splitting sections do not apply.
 * What does is the provider's configuration and credential, which until now
 * could only be set once, in the wizard.
 */

import { useQuery } from '@tanstack/react-query';

import { listExtensions } from '../../lib/extensions';
import { ExtensionConfigForm } from './ExtensionConfigForm';
import { type ProviderChoice } from './ProviderPicker';

/** The credential key a stored config arrives under, before the provider's
 *  manifest says which slot it fills. */
export const SAVED_CREDENTIAL = '*';

/** A KB's stored provider settings as a picker value. */
export function providerChoiceOf(
  provider: string | null,
  stored: Record<string, unknown>,
): ProviderChoice {
  const { credential_id: credential, ...config } = stored;
  return {
    provider,
    config: {
      config,
      credentials: typeof credential === 'string' && credential ? { [SAVED_CREDENTIAL]: credential } : {},
    },
  };
}

export function ProviderSettings({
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
  const extension = (providers.data?.items ?? []).find((item) => item.name === value.provider);
  if (providers.isPending) return <p className="p-5 text-sm text-ink-3">Loading the provider…</p>;
  if (!extension) {
    return (
      <p className="p-5 text-sm text-warn-ink">
        The provider “{value.provider}” is not installed on this server any more, so its settings
        can’t be shown.
      </p>
    );
  }
  // The saved credential fills the provider's own slot once its manifest is known.
  const slot = extension.manifest.credentials[0]?.type;
  const saved = value.config.credentials[SAVED_CREDENTIAL];
  const credentials =
    slot && saved && !value.config.credentials[slot]
      ? { [slot]: saved }
      : Object.fromEntries(
          Object.entries(value.config.credentials).filter(([key]) => key !== SAVED_CREDENTIAL),
        );
  return (
    <div className="flex flex-col gap-3 p-5">
      <p className="text-sm text-ink-2">
        {extension.manifest.display_name || extension.name} indexes and searches these documents
        itself, so how they are split and stored is its choice, not this page’s.
      </p>
      <ExtensionConfigForm
        extension={extension}
        value={{ config: value.config.config, credentials }}
        onChange={(next) => onChange({ provider: value.provider, config: next })}
      />
    </div>
  );
}
