/**
 * One model profile, chosen by **name** — the shape most of this app's model
 * settings actually have.
 *
 * The judge model, a suite's grading model, the skill generator's model and a
 * knowledge base's three models are all the same question wearing different
 * labels: pick one concrete profile, with one special empty meaning
 * ("Workspace default", "Not set", "Off"). Each of the nine places asking it
 * had built its own list, and the lists disagreed in ways that mattered —
 * most of them called `listModelProfiles`, which returns **every** modality, so
 * an embedding profile was offered as a model to review replies with. It cannot
 * do that. It would fail at the provider with an error nobody could act on,
 * which is the exact failure this picker exists to remove.
 *
 * **Collections are deliberately not offered here, on any surface.** Not by
 * taste — by storage. Every one of these settings persists a profile *name* and
 * resolves it through `resolve_profile` or `resolve_route(profile_name=)`,
 * which pins one profile and never routes; the judge and eval-suite endpoints
 * validate against `model_profiles` and answer 422 for anything else. A
 * collection slug in this control would be an option that cannot be saved. The
 * knowledge selects reach the same place from the other direction — a KB
 * is pinned from birth because its vectors do not move when a collection's head
 * does — but the reason here is simply that nothing downstream can hold one.
 */

import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from '../ui';
import { buildModelChoices } from '../../lib/model-choices';
import type { Modality, ModelProfile } from '../../lib/api/models';

/** The leading option, and what an empty stored value means on this surface. */
export interface ProfileSelectEmpty {
  /** Radix cannot hold `''` as an item value, so the sentinel is internal and
   *  never reaches `onChange` — callers see `''`. */
  label: string;
  /**
   * Whether choosing it resolves the workspace default.
   *
   * True gets the treatment: with no profile flagged default it is shown
   * **disabled with its reason** rather than hidden, because that row is the
   * only thing on screen that explains why an otherwise-configured feature does
   * nothing. False means the empty value is a real, always-available answer —
   * "Off", "Not set" — and is never disabled.
   */
  isWorkspaceDefault?: boolean;
}

const EMPTY_VALUE = '__empty__';

export interface ProfileSelectProps {
  /** A profile name, or `''` for the empty meaning. */
  value: string;
  /** A profile name, or `''`. */
  onChange: (value: string) => void;
  profiles: readonly ModelProfile[] | undefined;
  /** What kind of model this setting needs. Omitting it means "any", which is
   *  almost never true and should be justified where it happens. */
  modality?: Modality;
  /** Omit where the control is only mounted to make an explicit choice and a
   *  placeholder covers the unset case. */
  empty?: ProfileSelectEmpty;
  id?: string;
  ariaLabel?: string;
  placeholder?: string;
  className?: string;
  disabled?: boolean;
  /** Rendered after the profiles — the escape hatches a surface adds for
   *  itself, like "＋ New model profile…" or a code-tier provider group. */
  children?: React.ReactNode;
}

export function ProfileSelect({
  value,
  onChange,
  profiles,
  modality,
  empty,
  id,
  ariaLabel,
  placeholder,
  className,
  disabled,
  children,
}: ProfileSelectProps) {
  const options = buildModelChoices({
    profiles,
    collections: undefined,
    modality,
    allowCollections: false,
    allowExpression: false,
    /* The leading option is this component's, not the vocabulary's: only some
       surfaces mean "workspace default" by it, and `buildModelChoices` would
       give all of them that label. Its *disable rule* is still shared. */
    allowDefault: false,
    selected: value ? { kind: 'profile', profileId: '', profileName: value } : undefined,
  });
  /* Reuse the builder's ruling on the workspace default rather than
     re-deriving `is_default` here — one wrong copy of that rule is how the
     surfaces drifted in the first place. */
  const [defaultOption] = buildModelChoices({
    profiles,
    collections: undefined,
    modality,
    allowCollections: false,
    allowExpression: false,
  });

  return (
    <Select
      /* Undefined rather than the sentinel when there is no leading item to
         select: Radix shows the placeholder for an absent value, but renders a
         value matching no item as an *empty* trigger — which on a surface whose
         placeholder carries the current setting would read as "nothing set". */
      value={value === '' ? (empty ? EMPTY_VALUE : undefined) : value}
      onValueChange={(next) => onChange(next === EMPTY_VALUE ? '' : next)}
      disabled={disabled}
    >
      <SelectTrigger id={id} aria-label={ariaLabel} className={className}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {empty && (
          <SelectItem
            value={EMPTY_VALUE}
            disabled={empty.isWorkspaceDefault ? defaultOption.disabled : false}
            hint={
              empty.isWorkspaceDefault
                ? (defaultOption.disabledReason ?? defaultOption.hint)
                : undefined
            }
          >
            {empty.label}
          </SelectItem>
        )}
        {options.map((option) =>
          /* A name the workspace no longer holds keeps its own group and its
             own colour. Dropping it would silently repoint the setting at the
             empty meaning the next time anything saved this form — a change
             nobody notices until the feature quietly stops working. */
          option.invalid ? (
            <SelectGroup key={option.value}>
              <SelectLabel>Currently set</SelectLabel>
              <SelectItem
                value={option.label}
                className="text-danger-ink"
                hint="no longer available — pick another"
              >
                {option.label}
              </SelectItem>
            </SelectGroup>
          ) : (
            <SelectItem
              key={option.value}
              value={option.label}
              hint={option.provider ? `${option.provider} · ${option.model}` : option.hint}
            >
              {option.label}
            </SelectItem>
          ),
        )}
        {children}
      </SelectContent>
    </Select>
  );
}
