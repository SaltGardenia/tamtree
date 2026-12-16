/**
 * The grouped model picker: collections, then models, then the escapes.
 *
 * This is `ModelPickerControl`'s body, lifted out when the agent form needed
 * the same control. The two surfaces store their answer differently — flow node
 * params key a profile by **name**, the agent form by **id** — and that is the
 * whole reason this component speaks `ModelChoice` rather than either of them:
 * each caller adapts at its own edge (`lib/model-choices.ts`), and the list,
 * the disable rules and the group order are decided once.
 *
 * Rendering it in a third place by hand is the failure mode phase D exists to
 * prevent, so a new surface should reach for this or `ProfileSelect` — the
 * latter when a collection cannot be stored at all.
 */

import { useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import { ModelChip, Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectSeparator, SelectTrigger, SelectValue } from '../ui';
import { cn } from '../../lib/ui/utils';
import { listModelProfiles, type Modality } from '../../lib/api/models';
import { listModelCollections } from '../../lib/api/model-collections';
import {
  FX_VALUE,
  buildModelChoices,
  encodeChoice,
  optionToChoice,
  type ModelChoice,
  type ModelChoiceOption,
} from '../../lib/model-choices';

/** A trailing item that is an action rather than a value — "＋ New model
 *  profile…". It never becomes the selection: the handler intercepts it. */
export interface ModelChoiceAction {
  value: string;
  label: string;
  onSelect: () => void;
}

export interface ModelChoiceSelectProps {
  value: ModelChoice;
  onChange: (choice: ModelChoice) => void;
  /** Off where the storage cannot hold a slug. See `ProfileSelect`'s header for
   *  the surfaces where that is true and why. */
  allowCollections: boolean;
  /**
   * Whether to offer the ƒx escape — for surfaces whose value is decided per
   * item from step data. An agent has no step data, so it is off there.
   *
   * Only the *item* lives here. Choosing it hands back
   * `{kind:'expression'}` and the caller renders the raw editor, because the
   * thing being edited is a raw string and only a caller whose storage holds
   * one (a flow node param) can offer that at all.
   */
  allowExpression: boolean;
  modality?: Modality;
  id?: string;
  ariaLabel?: string;
  placeholder?: string;
  className?: string;
  actions?: ModelChoiceAction[];
  /** Rendered below the control — the "Add a model profile →" nudge, a hint
   *  line, whatever the surface wants to say about the current choice. */
  footer?: ReactNode;
}

/** One rendered option. A profile gets its provider chip; everything else is
 *  plain text, because a collection has no single provider to name. */
function ChoiceItem({ option }: { option: ModelChoiceOption }) {
  return (
    <SelectItem
      value={option.value}
      disabled={option.disabled}
      className={option.invalid ? 'text-danger-ink' : undefined}
      hint={option.disabledReason ?? option.hint}
    >
      {option.provider ? (
        <ModelChip provider={option.provider} model={option.label} />
      ) : (
        option.label
      )}
    </SelectItem>
  );
}

export function ModelChoiceSelect({
  value,
  onChange,
  allowCollections,
  allowExpression,
  modality,
  id,
  ariaLabel,
  placeholder,
  className,
  actions,
  footer,
}: ModelChoiceSelectProps) {
  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const collections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
    enabled: allowCollections,
  });
  const options = buildModelChoices({
    profiles: profiles.data?.items,
    collections: collections.data?.items,
    modality,
    allowCollections,
    allowExpression,
    selected: value,
    collectionsLoaded: collections.data !== undefined,
  });
  const collectionOptions = options.filter((option) => option.group === 'collections');
  const modelOptions = options.filter((option) => option.group === 'models');
  const invalidProfile = options.some((option) => option.invalid && option.group === 'models');

  function select(next: string) {
    const action = actions?.find((entry) => entry.value === next);
    if (action) {
      action.onSelect();
      return;
    }
    /* With the id, not just the name the value string carries: the agent form
       stores `model_profile_id`, and an empty id there saves as "none" — every
       pick read back as Workspace default. Name-keyed callers ignore it. */
    onChange(optionToChoice(next, options));
  }

  return (
    <div className="flex flex-col gap-1.5">
      <Select
        value={encodeChoice(value)}
        onValueChange={select}
        disabled={profiles.isLoading}
      >
        <SelectTrigger
          id={id}
          aria-label={ariaLabel}
          className={cn(invalidProfile && 'text-danger-ink', className)}
        >
          <SelectValue placeholder={profiles.isLoading ? 'Loading models…' : placeholder} />
        </SelectTrigger>
        <SelectContent>
          {allowCollections && (
            <>
              <SelectGroup>
                <SelectLabel>Collections</SelectLabel>
                {collectionOptions.map((option) => (
                  <ChoiceItem key={option.value} option={option} />
                ))}
                {collectionOptions.length === 0 && (
                  <SelectItem
                    value="collection:__none__"
                    disabled
                    hint="create one on Model collections"
                  >
                    No collections yet
                  </SelectItem>
                )}
              </SelectGroup>
              <SelectSeparator />
            </>
          )}
          <SelectGroup>
            <SelectLabel>Your models</SelectLabel>
            {modelOptions.map((option) => (
              <ChoiceItem key={option.value} option={option} />
            ))}
          </SelectGroup>
          {(allowExpression || (actions && actions.length > 0)) && <SelectSeparator />}
          {actions?.map((action) => (
            <SelectItem key={action.value} value={action.value}>
              {action.label}
            </SelectItem>
          ))}
          {allowExpression && (
            <SelectItem value={FX_VALUE} className="font-mono text-sm text-ink-2">
              ƒx Choose model from step data…
            </SelectItem>
          )}
        </SelectContent>
      </Select>
      {invalidProfile && (
        <p className="text-sm text-danger-ink">Unknown model profile — pick another.</p>
      )}
      {footer}
    </div>
  );
}
