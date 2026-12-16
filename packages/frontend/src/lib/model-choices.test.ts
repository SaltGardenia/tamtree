/**
 * The disable matrix and the two adapters.
 *
 * These are the rules that used to live, differently, in every picker. The
 * point of testing them here rather than through a component is that a surface
 * cannot opt out of them: if a rule is wrong it is wrong once.
 */

import { describe, expect, it } from 'vitest';

import {
  AGENT_NONE,
  DEFAULT_VALUE,
  FX_VALUE,
  HEAD_ONLY_HINT,
  NO_DEFAULT_REASON,
  agentFormToChoice,
  buildModelChoices,
  choiceToAgentForm,
  choiceToNodeParams,
  decodeChoice,
  encodeChoice,
  nodeParamsToChoice,
  optionToChoice,
} from './model-choices';
import { EMPTY_COLLECTION_REASON } from './api/model-collections';
import type { ModelProfile } from './api/models';
import type { ModelCollection } from './api/model-collections';

function profile(over: Partial<ModelProfile> & { name: string }): ModelProfile {
  return {
    id: `id-${over.name}`,
    provider: 'acme',
    model: 'acme-1',
    params: {},
    is_default: false,
    has_credential: true,
    modality: 'chat',
    collection_ids: [],
    created_at: '',
    updated_at: '',
    ...over,
  };
}

function collection(over: Partial<ModelCollection> & { slug: string }): ModelCollection {
  return {
    id: `col-${over.slug}`,
    name: over.slug,
    description: '',
    builtin: null,
    modality: 'chat',
    members: [],
    used_by_agents: 0,
    created_at: '',
    updated_at: '',
    ...over,
  };
}

const member = (name: string, position: number) => ({
  profile_id: `id-${name}`,
  name,
  provider: 'acme',
  model: 'acme-1',
  modality: 'chat',
  position,
});

const FAST = collection({ slug: 'fast', name: 'Fast', members: [member('haiku', 0)] });
const EMPTY = collection({ slug: 'empty', name: 'Empty' });
const CHEAP = profile({ name: 'cheap' });
const HOUSE = profile({ name: 'house', is_default: true });

const find = (options: ReturnType<typeof buildModelChoices>, value: string) =>
  options.find((option) => option.value === value);

describe('buildModelChoices', () => {
  const base = { allowCollections: true, allowExpression: true };

  it('orders collections, then models, then the escape', () => {
    const options = buildModelChoices({
      ...base,
      profiles: [CHEAP],
      collections: [FAST],
    });
    expect(options.map((option) => option.group)).toEqual([
      'collections',
      'models',
      'models',
      'escape',
    ]);
  });

  /* the whole point: unusable options are visible and disabled, and the
     reason travels with them. Hiding an empty collection leaves the user
     hunting for something they can see on the collections page. */
  it('disables an empty collection with its reason instead of hiding it', () => {
    const options = buildModelChoices({ ...base, profiles: [], collections: [EMPTY] });
    expect(find(options, 'collection:empty')).toMatchObject({
      disabled: true,
      disabledReason: EMPTY_COLLECTION_REASON,
    });
  });

  it('disables the workspace default when no profile is flagged', () => {
    const options = buildModelChoices({ ...base, profiles: [CHEAP], collections: [] });
    expect(find(options, DEFAULT_VALUE)).toMatchObject({
      disabled: true,
      disabledReason: NO_DEFAULT_REASON,
    });
  });

  it('enables the workspace default, and names the model behind it', () => {
    const options = buildModelChoices({ ...base, profiles: [CHEAP, HOUSE], collections: [] });
    expect(find(options, DEFAULT_VALUE)).toMatchObject({ disabled: false, hint: 'acme-1' });
    expect(find(options, DEFAULT_VALUE)?.disabledReason).toBeUndefined();
  });

  /* A non-chat collection resolves position 0 and stops. Said out loud,
     because "collection" means failover on every other surface. */
  it('says a non-chat collection uses its head only', () => {
    const vectors = collection({
      slug: 'embedding',
      name: 'Embedding',
      modality: 'embedding',
      members: [member('vec', 0), member('spare', 1)],
    });
    const options = buildModelChoices({
      ...base,
      profiles: [],
      collections: [vectors],
      modality: 'embedding',
    });
    expect(find(options, 'collection:embedding')?.hint).toBe(HEAD_ONLY_HINT);
  });

  it('offers a chat collection its head as the hint, and does not call it head-only', () => {
    const options = buildModelChoices({ ...base, profiles: [], collections: [FAST] });
    expect(find(options, 'collection:fast')?.hint).toBe('starts with haiku');
  });

  it('filters both lists by modality', () => {
    const vectors = profile({ name: 'vec', modality: 'embedding' });
    const options = buildModelChoices({
      ...base,
      profiles: [CHEAP, vectors],
      collections: [FAST],
      modality: 'embedding',
    });
    expect(find(options, 'profile:vec')).toBeDefined();
    expect(find(options, 'profile:cheap')).toBeUndefined();
    expect(find(options, 'collection:fast')).toBeUndefined();
  });

  /* A knowledge base names one concrete model. Nothing else changes. */
  it('omits collections entirely when they are not allowed', () => {
    const options = buildModelChoices({
      profiles: [CHEAP],
      collections: [FAST],
      allowCollections: false,
      allowExpression: false,
    });
    expect(options.every((option) => option.group !== 'collections')).toBe(true);
    expect(find(options, FX_VALUE)).toBeUndefined();
  });

  it('drops the workspace default where the empty value means something else', () => {
    const options = buildModelChoices({
      ...base,
      profiles: [HOUSE],
      collections: [],
      allowDefault: false,
    });
    expect(find(options, DEFAULT_VALUE)).toBeUndefined();
  });

  describe('a stored value the workspace no longer holds', () => {
    /* The item renders in **both** the loading and the deleted case, and only
       the annotation waits for the answer. A Radix Select whose value matches
       no item draws an *empty trigger*, so gating the item on the load state —
       which reads as the tidier condition — makes a configured step flash blank
       on every open. */
    it('is still offered while the collections are in flight', () => {
      const options = buildModelChoices({
        ...base,
        profiles: [CHEAP],
        collections: undefined,
        selected: { kind: 'collection', slug: 'gone' },
      });
      expect(find(options, 'collection:gone')).toMatchObject({
        hint: 'loading…',
        disabled: false,
      });
      expect(find(options, 'collection:gone')?.invalid).toBeFalsy();
    });

    it('is marked invalid once the list has arrived without it', () => {
      const options = buildModelChoices({
        ...base,
        profiles: [CHEAP],
        collections: [FAST],
        selected: { kind: 'collection', slug: 'gone' },
      });
      expect(find(options, 'collection:gone')).toMatchObject({
        invalid: true,
        disabled: false,
      });
    });

    it('does the same for a profile name', () => {
      const options = buildModelChoices({
        ...base,
        profiles: [CHEAP],
        collections: [],
        selected: { kind: 'profile', profileId: '', profileName: 'retired' },
      });
      expect(find(options, 'profile:retired')).toMatchObject({
        invalid: true,
        hint: 'unknown — pick another',
      });
    });

    it('adds nothing when the stored value is in the list', () => {
      const options = buildModelChoices({
        ...base,
        profiles: [CHEAP],
        collections: [FAST],
        selected: { kind: 'collection', slug: 'fast' },
      });
      expect(options.filter((option) => option.value === 'collection:fast')).toHaveLength(1);
    });
  });
});

describe('encode / decode', () => {
  it('round-trips every kind', () => {
    expect(decodeChoice(encodeChoice({ kind: 'default' }))).toEqual({ kind: 'default' });
    expect(decodeChoice(encodeChoice({ kind: 'collection', slug: 'fast' }))).toEqual({
      kind: 'collection',
      slug: 'fast',
    });
    expect(
      decodeChoice(encodeChoice({ kind: 'profile', profileId: 'x', profileName: 'cheap' })),
    ).toEqual({ kind: 'profile', profileId: '', profileName: 'cheap' });
  });

  /* A model literally named `fast` must not decode as the collection of that
     name — the prefixes are what keep the two namespaces apart. */
  it('keeps profile and collection namespaces apart', () => {
    expect(decodeChoice('profile:fast')).toEqual({
      kind: 'profile',
      profileId: '',
      profileName: 'fast',
    });
    expect(decodeChoice('collection:fast')).toEqual({ kind: 'collection', slug: 'fast' });
  });

  it('recovers the id from the option list', () => {
    const options = buildModelChoices({
      profiles: [CHEAP],
      collections: [],
      allowCollections: false,
      allowExpression: false,
    });
    expect(optionToChoice('profile:cheap', options)).toEqual({
      kind: 'profile',
      profileId: 'id-cheap',
      profileName: 'cheap',
    });
  });
});

describe('node param adapter', () => {
  /* Invariant: exactly one of the pair is written and the other cleared.
     Both set is a state the runtime resolves by a precedence rule the user
     cannot see. */
  it('writes one half and clears the other, every time', () => {
    expect(choiceToNodeParams({ kind: 'profile', profileId: 'x', profileName: 'cheap' })).toEqual({
      model_profile: 'cheap',
      model_tier: '',
    });
    expect(choiceToNodeParams({ kind: 'collection', slug: 'fast' })).toEqual({
      model_profile: '',
      model_tier: 'fast',
    });
    expect(choiceToNodeParams({ kind: 'default' })).toEqual({
      model_profile: '',
      model_tier: '',
    });
  });

  it('keeps an expression in model_profile, where the runtime reads it', () => {
    expect(choiceToNodeParams({ kind: 'expression', text: '{{ $json["m"] }}' })).toEqual({
      model_profile: '{{ $json["m"] }}',
      model_tier: '',
    });
  });

  it('reads an expression back out of model_profile', () => {
    expect(nodeParamsToChoice({ model_profile: '{{ $json["m"] }}' })).toEqual({
      kind: 'expression',
      text: '{{ $json["m"] }}',
    });
  });

  it('lets a pinned profile win over a stale tier', () => {
    expect(nodeParamsToChoice({ model_profile: 'cheap', model_tier: 'fast' })).toEqual({
      kind: 'profile',
      profileId: '',
      profileName: 'cheap',
    });
  });

  it('reads both blank as the workspace default', () => {
    expect(nodeParamsToChoice({})).toEqual({ kind: 'default' });
  });
});

describe('agent form adapter', () => {
  it('maps the sentinel both ways', () => {
    expect(agentFormToChoice({ model_profile_id: AGENT_NONE, model_tier: AGENT_NONE }, [])).toEqual(
      { kind: 'default' },
    );
    expect(choiceToAgentForm({ kind: 'default' })).toEqual({
      model_profile_id: AGENT_NONE,
      model_tier: AGENT_NONE,
    });
  });

  it('carries the id in and the name out', () => {
    expect(
      agentFormToChoice({ model_profile_id: 'id-cheap', model_tier: AGENT_NONE }, [CHEAP]),
    ).toEqual({ kind: 'profile', profileId: 'id-cheap', profileName: 'cheap' });
    expect(
      choiceToAgentForm({ kind: 'profile', profileId: 'id-cheap', profileName: 'cheap' }),
    ).toEqual({ model_profile_id: 'id-cheap', model_tier: AGENT_NONE });
  });

  /* A profile deleted out from under a saved agent keeps the id as its label:
     an empty name is what makes the orphan row disappear, and a silently blank
     picker is how the agent gets repointed at the workspace default by someone
     saving an unrelated field. */
  it('falls back to the id when the profile is gone', () => {
    expect(agentFormToChoice({ model_profile_id: 'id-ghost', model_tier: AGENT_NONE }, [])).toEqual(
      { kind: 'profile', profileId: 'id-ghost', profileName: 'id-ghost' },
    );
  });

  /* Both halves set is a state the two-select form can reach, and
     `resolve_route` step 1 pins the profile and never routes — so showing the
     collection here would name a route the agent does not take. */
  it('lets a pinned profile win over a collection, matching resolve_route', () => {
    expect(agentFormToChoice({ model_profile_id: 'id-cheap', model_tier: 'fast' }, [CHEAP])).toEqual(
      { kind: 'profile', profileId: 'id-cheap', profileName: 'cheap' },
    );
  });
});
