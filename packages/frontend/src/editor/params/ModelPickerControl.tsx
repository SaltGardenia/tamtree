/**
 * ModelPickerControl — the AI steps' `model_profile` + `model_tier` param pair,
 * as one grouped picker rather than a free-text profile box beside a
 * separate tier dropdown.
 *
 * Contract (mirrors `_resolve_route`, packages/ai/tamtree_ai/nodes.py): a
 * selection writes exactly one of the two params and clears the other —
 * a profile pins, a collection routes, both blank is the workspace default. An
 * `{{ }}` value renders as a raw expression input (the ƒx escape), never lost.
 *
 * **This file is now an adapter, not a picker.** The list, the disable rules
 * and the group order live in `lib/model-choices.ts`; the rendering lives in
 * `components/models/ModelChoiceSelect`, shared with the agent form. What is
 * left here is the part that is genuinely about *flow node params*: the
 * name-keyed encoding, the two-call write, and the plain-text fallback for a
 * failed profile fetch.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router';

import { ModelChoiceSelect } from '../../components/models/ModelChoiceSelect';
import { cn } from '../../lib/ui/utils';
import { listModelProfiles, type Modality } from '../../lib/api/models';
import {
  FX_VALUE,
  choiceToNodeParams,
  decodeChoice,
  nodeParamsToChoice,
} from '../../lib/model-choices';
import { CONTROL_CLASS } from './controls';

export interface ModelPickerControlProps {
  profileValue: unknown;
  tierValue: unknown;
  /** The manifest also declares `model_tier` (LLM Chat/Classify/Extract);
   *  Embed has only `model_profile` and gets no Collections group. */
  hasTier: boolean;
  onChange: (name: 'model_profile' | 'model_tier', value: string) => void;
  /** Defaults to `hasTier`: a step that cannot store a collection slug must not
   *  be offered one. */
  allowCollections?: boolean;
  allowExpression?: boolean;
  /** Filters the profile list. Left open by default — a step's list has never
   *  been modality-filtered and narrowing it would drop a profile a live step
   *  is pinned to. */
  modality?: Modality;
}

function asText(value: unknown): string {
  if (value == null) return '';
  return typeof value === 'string' ? value : String(value);
}

/**
 * The write contract (invariant): every selection writes exactly one of the
 * pair and clears the other; `model_tier` is only ever touched when the
 * manifest declares it. Returns true when the ƒx escape was chosen.
 *
 * **ƒx is the one asymmetric case and always was:** picking it clears the tier
 * and *keeps* whatever `model_profile` held, because the expression input is
 * about to be seeded with it. Clearing it here would blank the box the user
 * opened it to edit.
 */
export function applySelection(
  value: string,
  hasTier: boolean,
  onChange: ModelPickerControlProps['onChange'],
): boolean {
  if (value === FX_VALUE) {
    if (hasTier) onChange('model_tier', '');
    return true;
  }
  const params = choiceToNodeParams(decodeChoice(value));
  onChange('model_profile', params.model_profile);
  if (hasTier) onChange('model_tier', params.model_tier);
  return false;
}

export function ModelPickerControl({
  profileValue,
  tierValue,
  hasTier,
  onChange,
  allowCollections = hasTier,
  allowExpression = true,
  modality,
}: ModelPickerControlProps) {
  /* The same query `ModelChoiceSelect` runs — react-query dedupes it to one
     request. Read here because two of this component's states are decided
     before the shared control renders at all. */
  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const [fxMode, setFxMode] = useState(false);

  const profileText = asText(profileValue);
  const tierText = asText(tierValue);
  const choice = nodeParamsToChoice({
    model_profile: profileText,
    model_tier: hasTier ? tierText : '',
  });

  /* A profile fetch failure must not block editing: fall back to the plain text
     input the field had before. Only these params can do this — the box
     writes a raw string, which is exactly what a node param stores and exactly
     what an id-keyed form could not. */
  if (profiles.isError) {
    return (
      <input
        className={cn(CONTROL_CLASS, 'font-mono text-sm')}
        aria-label="Model"
        spellCheck={false}
        value={profileText}
        onChange={(event) => onChange('model_profile', event.target.value)}
      />
    );
  }

  /* Expression mode is entered here rather than left to the shared control, so
     the two `onChange` calls it implies go through `applySelection` — the one
     function the write contract is asserted against. */
  if (fxMode || choice.kind === 'expression') {
    return (
      <div className="flex flex-col gap-1.5">
        <input
          className={cn(CONTROL_CLASS, 'font-mono text-sm')}
          aria-label="Model expression"
          spellCheck={false}
          value={profileText}
          placeholder='{{ $json["model"] }}'
          onChange={(event) => onChange('model_profile', event.target.value)}
        />
        <button
          type="button"
          className="self-start text-sm font-semibold text-brand-ink hover:underline"
          onClick={() => {
            setFxMode(false);
            onChange('model_profile', '');
            if (hasTier) onChange('model_tier', '');
          }}
        >
          ← Choose from the list instead
        </button>
      </div>
    );
  }

  return (
    <ModelChoiceSelect
      value={choice}
      onChange={(next) => {
        if (applySelection(encodeForWrite(next), hasTier, onChange)) setFxMode(true);
      }}
      allowCollections={allowCollections}
      allowExpression={allowExpression}
      modality={modality}
      ariaLabel="Model"
      placeholder="Choose a model"
      footer={
        /* The one state the picker cannot help with: the answer is on another
           page. */
        !profiles.isLoading && (profiles.data?.items.length ?? 0) === 0 ? (
          <p className="text-sm text-ink-3">
            <Link to="/models" className="font-semibold text-brand-ink hover:underline">
              Add a model profile →
            </Link>
          </p>
        ) : null
      }
    />
  );
}

/** Back to the value string `applySelection` takes, so every write in this file
 *  goes through the one function the write invariant is asserted against. */
function encodeForWrite(choice: ReturnType<typeof nodeParamsToChoice>): string {
  if (choice.kind === 'expression') return FX_VALUE;
  const params = choiceToNodeParams(choice);
  if (params.model_profile) return `profile:${params.model_profile}`;
  if (params.model_tier) return `collection:${params.model_tier}`;
  return 'default';
}
