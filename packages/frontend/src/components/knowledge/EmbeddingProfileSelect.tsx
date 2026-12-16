/**
 * Which model turns this knowledge base's text into vectors (axis 2).
 *
 * Until now this was a free-text box, which meant a knowledge base could
 * silently point at a chat model and fail at ingest with a provider error
 * nobody could act on — "Unable to determine bedrock embedding provider" is the
 * real one, from this repo's own dev workspace. Two things fix that: the profile
 * now says what it is *for* (migration 0076), and the choices are a list.
 *
 * **The list is a union of the two tiers**, and the grouping comes from data:
 *
 * - `modality='embedding'` model profiles — the declarative tier, which is the
 *   primary path. Any remote embedding API is a `ModelProfile` and needs
 *   no code at all.
 * - registered `tamtree.embedding_providers` — the code tier, which exists only
 *   for what a LiteLLM route cannot express: an in-process model with no HTTP
 *   endpoint (the bundled fastembed is the reference one).
 *
 * **Not converted to `components/models/ProfileSelect`, deliberately.** That
 * component owns the shared vocabulary for a single name-keyed profile, and
 * this picker is not one: its list is a *union* of model profiles and
 * registered code-tier providers, grouped by manifest, and collapsing it would
 * throw away the grouping that makes the two tiers legible. The one shared rule
 * that could apply — the "disable Workspace default when nothing is flagged" —
 * would be wrong here: since phase B, a blank `embed_profile` resolves through
 * `resolve_builtin('embedding')` to the Embedding collection's head, so the row
 * is a working answer even with no default profile set. Collections are not
 * offered, which is the same conclusion `ProfileSelect` reaches by a
 * different route.
 *
 * **No vendor name appears in this file**. Headings come from
 * `ExtensionManifest.group_label`, never from sniffing a provider or an
 * `api_base` — an earlier draft grouped a "Local" section by inspecting those,
 * which is a hardcoded vendor list wearing a disguise and breaks the moment a
 * second local runtime exists. With no providers installed the code-tier group
 * simply does not render: no empty section, no "coming soon".
 */

import { useQuery } from '@tanstack/react-query';

import { listExtensions } from '../../lib/api/extensions';
import { listModelProfilesByModality } from '../../lib/api/models';
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from '../ui';

/** The empty value: "whatever the workspace default is". A real choice, and the
 *  one every knowledge base starts with, so it is an item rather than a
 *  placeholder — Radix cannot hold `''` as an item value. */
export const WORKSPACE_DEFAULT = '__default__';

const REMOTE_GROUP = 'Remote API';

export function EmbeddingProfileSelect({
  id,
  value,
  onChange,
  ariaLabel = 'Embedding model',
}: {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  ariaLabel?: string;
}) {
  const profiles = useQuery({
    queryKey: ['model-profiles', 'embedding'],
    queryFn: () => listModelProfilesByModality('embedding'),
  });
  const providers = useQuery({
    queryKey: ['extensions', 'embedding_providers'],
    queryFn: () => listExtensions('embedding_providers'),
  });

  const remote = (profiles.data?.items ?? []).map((profile) => ({
    value: profile.name,
    label: profile.name,
    hint: `${profile.provider} · ${profile.model}`,
  }));

  // Grouped by whatever each manifest calls its group, so a provider that
  // arrives as a plugin lands under its own heading with no change here.
  // Rows without a manifest are skipped rather than crashing the picker: this
  // list is a convenience, and an inventory answering in a shape this build
  // does not know must cost the user their suggestions, never the form.
  const installed = (providers.data?.items ?? []).filter((entry) => entry.manifest);
  const codeGroups = new Map<string, { value: string; label: string; hint: string }[]>();
  for (const extension of installed) {
    const heading = extension.manifest.group_label || 'Installed providers';
    const dim = extension.capabilities?.dim;
    codeGroups.set(heading, [
      ...(codeGroups.get(heading) ?? []),
      {
        value: extension.name,
        label: extension.manifest.display_name || extension.name,
        // The width matters before a knowledge base exists, not after: it is
        // what the drift guard will refuse to change later.
        hint: typeof dim === 'number' ? `${dim} dimensions` : extension.manifest.description,
      },
    ]);
  }

  // A knowledge base created before profiles had a kind may name a profile that is no longer
  // marked `embedding` — or no longer exists. Dropping it from the list would
  // silently rewrite the base's config the next time anything saved this form.
  const known = new Set([...remote, ...[...codeGroups.values()].flat()].map((o) => o.value));
  const orphan = value && value !== WORKSPACE_DEFAULT && !known.has(value) ? value : null;

  return (
    <Select value={value || WORKSPACE_DEFAULT} onValueChange={onChange}>
      <SelectTrigger id={id} aria-label={ariaLabel}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={WORKSPACE_DEFAULT}>Workspace default</SelectItem>
        {orphan && (
          <SelectGroup>
            <SelectLabel>Currently set</SelectLabel>
            <SelectItem value={orphan}>{orphan}</SelectItem>
          </SelectGroup>
        )}
        {remote.length > 0 && (
          <SelectGroup>
            <SelectLabel>{REMOTE_GROUP}</SelectLabel>
            {remote.map((option) => (
              <SelectItem key={option.value} value={option.value}>
                {option.label}
                <span className="ml-2 text-xs text-ink-3">{option.hint}</span>
              </SelectItem>
            ))}
          </SelectGroup>
        )}
        {[...codeGroups.entries()].map(([heading, options]) => (
          <SelectGroup key={heading}>
            <SelectLabel>{heading}</SelectLabel>
            {options.map((option) => (
              <SelectItem key={option.value} value={option.value}>
                {option.label}
                {option.hint && (
                  <span className="ml-2 text-xs text-ink-3">{option.hint}</span>
                )}
              </SelectItem>
            ))}
          </SelectGroup>
        ))}
      </SelectContent>
    </Select>
  );
}
