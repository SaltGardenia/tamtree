/**
 * One vocabulary for every model-choosing surface (Phase D).
 *
 * There are roughly twenty places in this app where someone picks a model, and
 * before this module each one hand-rolled its own list: its own idea of what
 * "workspace default" means, its own decision about whether to show an option
 * it knows cannot work, its own encoding of the answer. They drifted, and the
 * drift was invisible — a collection with no members was selectable in the step
 * editor, absent from the agent form, and silently fell back to the workspace
 * default at run time, so a step could look configured and not be.
 *
 * So the vocabulary, the disable rules and the encoding live here, and the
 * surfaces render what they are given.
 *
 * **What this module does not own: storage.** The same choice is persisted two
 * incompatible ways — flow node params key a profile by **name**, agent forms
 * key it by **id** — and neither is going to change, one
 * being published-flow JSON and the other a foreign key. `ModelChoice` is
 * therefore the *decoded* answer and carries **both** halves for the profile
 * case; each adapter drops the half its storage does not use. A surface that
 * invents a third encoding is the bug this design exists to prevent.
 */

import type { ModelProfile, Modality } from './api/models';
import {
  EMPTY_COLLECTION_REASON,
  cascades,
  type ModelCollection,
} from './api/model-collections';

/** What a surface stores, decoded. `expression` is the ƒx escape — a template
 *  the runtime evaluates per item, never resolvable at edit time. */
export type ModelChoice =
  | { kind: 'default' }
  | { kind: 'profile'; profileId: string; profileName: string }
  | { kind: 'collection'; slug: string }
  | { kind: 'expression'; text: string };

export type ModelChoiceGroup = 'collections' | 'models' | 'escape';

export interface ModelChoiceOption {
  /** `'default'` | `profile:${name}` | `collection:${slug}` | `'fx'`. Profile
   *  options are keyed by **name**: it is what a Radix `Select` round-trips,
   *  and `optionToChoice` carries the id alongside for the form adapters. */
  value: string;
  group: ModelChoiceGroup;
  label: string;
  hint?: string;
  /** Unusable options are shown and disabled, never hidden — an option you
   *  cannot see is one you cannot debug. */
  disabled: boolean;
  /** Always set when `disabled`. Never set otherwise. */
  disabledReason?: string;
  /** Render red: the stored value matches nothing the workspace holds. Still
   *  selectable, because a `Select` whose value matches no item draws an empty
   *  trigger — which reads as "nothing is configured" on a step that is. */
  invalid?: boolean;
  /** The profile behind a `profile:` option, for the id-keyed adapters and for
   *  the surfaces that render a provider chip rather than a bare name. */
  profileId?: string;
  provider?: string;
  model?: string;
}

export const DEFAULT_VALUE = 'default';
export const FX_VALUE = 'fx';
const PROFILE_PREFIX = 'profile:';
const COLLECTION_PREFIX = 'collection:';

/** Again, from the other side: "workspace default" with no profile flagged
 *  resolves to nothing, and hiding the row would remove the only affordance
 *  that explains why nothing works. */
export const NO_DEFAULT_REASON = 'No workspace default set';

/** A non-chat collection resolves position 0 and stops. Said out loud
 *  wherever one is selectable, because "collection" everywhere else means
 *  failover, and silently meaning something different here is how someone ends
 *  up believing embeddings retry. */
export const HEAD_ONLY_HINT = 'uses the first model only';

export interface BuildModelChoicesOptions {
  profiles: readonly ModelProfile[] | undefined;
  collections: readonly ModelCollection[] | undefined;
  /** Filters the **profile** list. Omitted means "no opinion", which is what
   *  the step editor has always meant: its list has never been modality-filtered
   *  and narrowing it here would silently drop a profile a live step is pinned
   *  to. Surfaces that know what kind of model they need say so. */
  modality?: Modality;
  /**
   * Filters the **collection** list, and defaults to chat rather than to
   * `modality`.
   *
   * A collection's modality is structural — its members are constrained to it
   * at the API — so offering an embedding collection to a step that routes a
   * chat call is never right, whether or not that surface has an opinion about
   * profiles. The two filters are separate because their defaults have to
   * differ: open for profiles, closed for collections.
   */
  collectionModality?: Modality;
  /** Off for knowledge bases: a KB names one concrete model, pinned from
   *  birth, because its vectors do not move when a collection's head does. */
  allowCollections: boolean;
  /** Off wherever the value is a stored setting rather than a per-item
   *  decision — an agent has no step data to read an expression from. */
  allowExpression: boolean;
  /** Off where the empty value means something else ("Off", "Not set"); those
   *  surfaces pass their own leading option. */
  allowDefault?: boolean;
  /** The currently stored value, so a slug or name the workspace no longer
   *  holds is still offered rather than leaving the trigger blank. */
  selected?: ModelChoice;
  /** Whether the collections list has arrived. A stored slug missing from an
   *  unloaded list is not a deleted collection, and calling it one paints a red
   *  row on every open while the fetch is in flight. */
  collectionsLoaded?: boolean;
}

/**
 * The options every picker renders, in order: collections, then models, then
 * the escape.
 *
 * Ordering is not cosmetic. A collection is the choice that keeps working when
 * a provider has an outage, so it goes first; the ƒx escape is last because it
 * is the one answer that cannot be validated here at all.
 */
export function buildModelChoices({
  profiles,
  collections,
  modality,
  collectionModality = modality ?? 'chat',
  allowCollections,
  allowExpression,
  allowDefault = true,
  selected,
  collectionsLoaded = collections !== undefined,
}: BuildModelChoicesOptions): ModelChoiceOption[] {
  const models = (profiles ?? []).filter(
    (profile) => modality === undefined || profile.modality === modality,
  );
  const routable = (collections ?? []).filter(
    (collection) => collection.modality === collectionModality,
  );

  const options: ModelChoiceOption[] = [];

  if (allowCollections) {
    for (const collection of routable) {
      const empty = collection.members.length === 0;
      options.push({
        value: `${COLLECTION_PREFIX}${collection.slug}`,
        group: 'collections',
        label: collection.name,
        hint: empty
          ? undefined
          : cascades(collection)
            ? collection.description || `starts with ${collection.members[0].name}`
            : HEAD_ONLY_HINT,
        disabled: empty,
        ...(empty ? { disabledReason: EMPTY_COLLECTION_REASON } : {}),
      });
    }
  }

  if (allowDefault) {
    const fallback = models.find((profile) => profile.is_default);
    options.push({
      value: DEFAULT_VALUE,
      group: 'models',
      label: 'Workspace default',
      hint: fallback ? fallback.model : undefined,
      disabled: !fallback,
      ...(fallback ? {} : { disabledReason: NO_DEFAULT_REASON }),
    });
  }

  for (const profile of models) {
    options.push({
      value: `${PROFILE_PREFIX}${profile.name}`,
      group: 'models',
      label: profile.name,
      disabled: false,
      profileId: profile.id,
      provider: profile.provider,
      model: profile.model,
    });
  }

  /* The stored value, when the lists do not contain it. Both cases render —
     "not loaded yet" and "really gone" — because the trigger needs a matching
     item either way; only the *annotation* waits for the answer. */
  if (selected?.kind === 'profile' && selected.profileName !== '') {
    const held = models.some((profile) => profile.name === selected.profileName);
    if (!held) {
      options.push({
        value: `${PROFILE_PREFIX}${selected.profileName}`,
        group: 'models',
        label: selected.profileName,
        hint: profiles === undefined ? 'loading…' : 'unknown — pick another',
        disabled: false,
        invalid: profiles !== undefined,
      });
    }
  }
  if (allowCollections && selected?.kind === 'collection' && selected.slug !== '') {
    const held = routable.some((collection) => collection.slug === selected.slug);
    if (!held) {
      options.push({
        value: `${COLLECTION_PREFIX}${selected.slug}`,
        group: 'collections',
        label: selected.slug,
        hint: collectionsLoaded
          ? 'collection no longer exists — uses the workspace default'
          : 'loading…',
        disabled: false,
        invalid: collectionsLoaded,
      });
    }
  }

  if (allowExpression) {
    options.push({
      value: FX_VALUE,
      group: 'escape',
      label: 'ƒx Choose model from step data…',
      disabled: false,
    });
  }

  return options;
}

/** The option a `ModelChoice` selects, as a `Select` value. */
export function encodeChoice(choice: ModelChoice): string {
  switch (choice.kind) {
    case 'profile':
      return `${PROFILE_PREFIX}${choice.profileName}`;
    case 'collection':
      return `${COLLECTION_PREFIX}${choice.slug}`;
    case 'expression':
      return FX_VALUE;
    default:
      return DEFAULT_VALUE;
  }
}

/**
 * A `Select` value back to a choice.
 *
 * `profileId` comes out empty — the value string does not carry it. Surfaces
 * that store ids resolve it from the option list via `optionToChoice`, which is
 * why that overload exists rather than this one taking the catalog.
 */
export function decodeChoice(value: string): ModelChoice {
  if (value === FX_VALUE) return { kind: 'expression', text: '' };
  if (value.startsWith(PROFILE_PREFIX)) {
    return { kind: 'profile', profileId: '', profileName: value.slice(PROFILE_PREFIX.length) };
  }
  if (value.startsWith(COLLECTION_PREFIX)) {
    return { kind: 'collection', slug: value.slice(COLLECTION_PREFIX.length) };
  }
  return { kind: 'default' };
}

/** `decodeChoice` with the id filled in from the rendered options — the form
 *  adapters need both halves and only the option list has the pair. */
export function optionToChoice(
  value: string,
  options: readonly ModelChoiceOption[],
): ModelChoice {
  const choice = decodeChoice(value);
  if (choice.kind !== 'profile') return choice;
  const option = options.find((entry) => entry.value === value);
  return { ...choice, profileId: option?.profileId ?? '' };
}

/* ---------------------------------------------------------------------------
 * Adapters. Two storages, one vocabulary — see the file header.
 * ------------------------------------------------------------------------ */

/** The `model_profile` / `model_tier` param pair on an AI step. Name-keyed:
 *  the params are published-flow JSON, and an id would not survive an export
 *  into another workspace. */
export interface NodeModelParams {
  model_profile: string;
  model_tier: string;
}

export function nodeParamsToChoice(params: Partial<NodeModelParams>): ModelChoice {
  const profile = params.model_profile ?? '';
  if (profile.includes('{{')) return { kind: 'expression', text: profile };
  if (profile !== '') return { kind: 'profile', profileId: '', profileName: profile };
  const tier = params.model_tier ?? '';
  if (tier !== '') return { kind: 'collection', slug: tier };
  return { kind: 'default' };
}

/**
 * Exactly one of the pair is written and the other cleared — invariant,
 * mirroring `_resolve_route` in `packages/ai/tamtree_ai/nodes.py`. A profile
 * pins, a collection routes, both blank is the workspace default; any state
 * where both are set is one the runtime resolves by a precedence rule the user
 * cannot see, so it is never produced here.
 */
export function choiceToNodeParams(choice: ModelChoice): NodeModelParams {
  switch (choice.kind) {
    case 'profile':
      return { model_profile: choice.profileName, model_tier: '' };
    case 'collection':
      return { model_profile: '', model_tier: choice.slug };
    case 'expression':
      return { model_profile: choice.text, model_tier: '' };
    default:
      return { model_profile: '', model_tier: '' };
  }
}

/** The agent form's pair. Id-keyed, and `NONE` rather than `''` because Radix
 *  cannot hold an empty item value. */
export interface AgentModelForm {
  model_profile_id: string;
  model_tier: string;
}

/** The agent form's sentinel for "nothing chosen". */
export const AGENT_NONE = '__none__';

/**
 * Profile first, then collection — the order `resolve_route` uses.
 *
 * The agent form is two selects today and can hold both at once, and the
 * runtime resolves that pair by pinning the profile and ignoring the
 * collection (`modelresolver.resolve_route` step 1: *"an explicit override
 * never routes and never falls back"*). Reading them the other way round here
 * would show a collection on an agent that demonstrably does not route.
 */
export function agentFormToChoice(
  form: Partial<AgentModelForm>,
  profiles: readonly ModelProfile[] | undefined,
): ModelChoice {
  const id = form.model_profile_id ?? '';
  if (id !== '' && id !== AGENT_NONE) {
    /* The name may not resolve — a profile deleted out from under a saved agent
       — and an empty name is what makes `buildModelChoices` skip the orphan
       row, so the id is kept as the label of last resort rather than dropped. */
    const profile = (profiles ?? []).find((entry) => entry.id === id);
    return { kind: 'profile', profileId: id, profileName: profile?.name ?? id };
  }
  const tier = form.model_tier ?? '';
  if (tier !== '' && tier !== AGENT_NONE) return { kind: 'collection', slug: tier };
  return { kind: 'default' };
}

export function choiceToAgentForm(choice: ModelChoice): AgentModelForm {
  switch (choice.kind) {
    case 'profile':
      return { model_profile_id: choice.profileId || AGENT_NONE, model_tier: AGENT_NONE };
    case 'collection':
      return { model_profile_id: AGENT_NONE, model_tier: choice.slug };
    /* An agent has no step data to evaluate a template against, so the escape
       is never offered there and this branch only guards a caller mistake. */
    default:
      return { model_profile_id: AGENT_NONE, model_tier: AGENT_NONE };
  }
}
