/**
 * Shared `ParamField` rendering — the pieces the node inspector and the
 * extension config form both use.
 *
 * These moved out of `editor/params/ParamPanel` unchanged. The reason they are shared
 * rather than copied: `ExtensionManifest` deliberately reuses `ParamField`,
 * `ParamOption` and `CredentialRequirement` instead of inventing a parallel
 * vocabulary, and a second implementation of the same field types is
 * exactly how the two drift — one grows `display_options` support, the other
 * quietly does not, and a manifest that works in the inspector renders wrong in
 * a connection form.
 *
 * What stayed behind in `ParamPanel` is editor-only by nature: `{{ }}` data
 * pills, the ƒx expression toggle, the code editor with its run/generate
 * affordances, the model picker, upstream-step hints. A connection form has no
 * upstream steps.
 */

import { useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';

import { CONTROL_CLASS, toText } from '../../editor/params/controls';
import type { ParamField } from '../../editor/types';
import { listCredentialTypes, listCredentials, oauthAuthorizeUrl } from '../../lib/api/credentials';
import { loadParamOptions } from '../../lib/api/extensions';
import { isUsable, listKnowledgeBases } from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../ui';
import { ConnectionStatus } from './ConnectionStatus';

/** A field is visible unless a `display_options.show` clause excludes it: for
 *  each named sibling param, the current value must be one of the listed values.
 *
 *  Pass `siblings` wherever the whole field list is at hand, so a controller the
 *  stored params never mention falls back to its **manifest default**. Defaults
 *  are only written into `params` when a node is dropped (`newNodeInstance`), so
 *  without this a manifest that gains a controller field hides the fields it
 *  gates on every node saved before it existed — which is what a Wait step
 *  stored as `{seconds: 3600}` looks like once Wait grows a `mode`. A controller
 *  with neither a stored value nor a default still never satisfies the clause. */
export function isFieldVisible(
  field: ParamField,
  values: Record<string, unknown>,
  siblings: readonly ParamField[] = [],
): boolean {
  const show = field.display_options?.show;
  if (!show) return true;
  return Object.entries(show).every(([name, allowed]) => {
    const current = values[name] ?? siblings.find((sibling) => sibling.name === name)?.default;
    return allowed.includes(current);
  });
}

/** JSON params hold real objects in `NodeInstance.params` — parse
 *  as soon as the text is valid JSON; otherwise keep the raw string (it may
 *  be mid-edit, or an `{{ }}` expression, which the engine resolves). */
export function parseJsonParam(raw: string): unknown {
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return raw;
  }
}

/**
 * `load_options_method` → the fetch that supplies a dropdown's choices.
 *
 * One registry, shared by every surface that renders a `ParamField`. A manifest
 * naming a method that is not here renders as an empty select rather than
 * throwing: the method is server-side vocabulary and a build that predates it
 * must degrade, not break the page.
 */
export type LoadOptionsFn = () => Promise<{ value: string; label: string }[]>;

export const LOAD_OPTIONS_METHODS: Record<string, LoadOptionsFn> = {
  // The RAG node's `kb_id` picker. A first-party lookup against
  // Tamtree's own API, so it belongs here rather than's declarative
  // `load_options` spec, which exists to call a *vendor's* API.
  listKnowledgeBases: async () =>
    (await listKnowledgeBases()).items
      .filter(isUsable) // Drafts are not offered to workflows
      .map((kb) => ({ value: kb.id, label: kb.name })),
  // The `tamtree.retrieve` node asks for `knowledge_bases`, a name
  // nothing ever registered — so its picker sat on "Loading choices…"
  // permanently, in the very palette group this task assembles. Registered as
  // an alias rather than renamed in the manifest, because the manifest is a
  // shipped node's published contract and stored flows refer to it. This does
  // not disturb the reverted behaviour: an *unregistered* method still shows
  // the loading placeholder, which is the case that revert was about.
  knowledge_bases: async () =>
    (await listKnowledgeBases()).items
      .filter(isUsable) // Drafts are not offered to workflows
      .map((kb) => ({ value: kb.id, label: kb.name })),
};

export function loadOptionsMethod(name: string | null | undefined): LoadOptionsFn | undefined {
  return name ? LOAD_OPTIONS_METHODS[name] : undefined;
}

interface ControlProps {
  field: ParamField;
  value: unknown;
  onChange: (value: unknown) => void;
}

/** What a `load_options` spec needs in order to be resolved.
 *
 *  Optional wherever `SelectControl` is used: the node inspector passes none and
 *  behaves exactly as before, so the spec path is additive rather than a second
 *  rendering mode. */
export interface LoadOptionsContext {
  family: string;
  name: string;
  /** The form's current values, posted so an operation can depend on an earlier
   *  answer. */
  values: Record<string, unknown>;
  credentialId?: string | null;
}

/** Which sibling params a `load_options` operation references.
 *
 *  A scan for **cache-keying only** — the query has to re-fetch when "project"
 *  changes and not when an unrelated field does. It deliberately does not
 *  validate anything: `{param.x}` enforcement lives server-side in
 *  `templating.py`, which was made the single point, and a second implementation
 *  of those rules here is exactly the drift that would rot. */
export function referencedParams(spec: { operation: unknown }): string[] {
  const found = new Set<string>();
  for (const match of JSON.stringify(spec.operation ?? {}).matchAll(/\{param\.([A-Za-z0-9_]+)\}/g)) {
    found.add(match[1]);
  }
  return [...found].sort();
}

/** Radix Select rejects `value=""` on items — map empty option values through
 *  a sentinel so "Default" still selects and shows correctly. */
const EMPTY_OPTION_VALUE = '__tamtree_empty__';

function toSelectValue(value: unknown, options: { value: string }[]): string | undefined {
  const str = value == null ? '' : String(value);
  if (str === '') {
    return options.some((option) => option.value === '') ? EMPTY_OPTION_VALUE : undefined;
  }
  return str;
}

function fromSelectValue(value: string): string {
  return value === EMPTY_OPTION_VALUE ? '' : value;
}

function optionSelectValue(value: string): string {
  return value === '' ? EMPTY_OPTION_VALUE : value;
}

/** Options / load-options selects share Radix Select.
 *
 *  Precedence: static `options` → `load_options` (a spec, resolved by the
 *  server against the vendor's API) → `load_options_method` (the frontend
 *  registry). The registry is **not** deprecated by the spec — it stays the
 *  right tool for a first-party lookup against Tamtree's own API, while the spec
 *  is the only tool a third-party extension has ever had. */
export function SelectControl({
  field,
  value,
  onChange,
  loadOptionsContext,
}: ControlProps & { loadOptionsContext?: LoadOptionsContext }) {
  const hasStatic = Boolean(field.options?.length);
  const spec = !hasStatic && loadOptionsContext ? (field.load_options ?? null) : null;
  const dynamicLoader = hasStatic || spec ? undefined : loadOptionsMethod(field.load_options_method);

  const dependencies = spec ? referencedParams(spec) : [];
  const fromSpec = useQuery({
    queryKey: [
      'load-options-spec',
      loadOptionsContext?.family,
      loadOptionsContext?.name,
      field.name,
      // Only the values the operation actually reads: an unrelated keystroke
      // elsewhere in the form must not re-hit the vendor's API.
      dependencies.map((dep) => loadOptionsContext?.values[dep]),
      loadOptionsContext?.credentialId ?? null,
    ],
    queryFn: () =>
      loadParamOptions(loadOptionsContext!.family, loadOptionsContext!.name, field.name, {
        values: loadOptionsContext!.values,
        credential_id: loadOptionsContext!.credentialId ?? null,
      }),
    enabled: Boolean(spec),
  });
  const loaded = useQuery({
    queryKey: ['load-options', field.load_options_method],
    queryFn: () => (dynamicLoader as LoadOptionsFn)(),
    enabled: Boolean(dynamicLoader),
  });

  const options = hasStatic
    ? field.options!
    : spec
      ? (fromSpec.data?.options ?? [])
      : (loaded.data ?? []);
  // Loading, failed and genuinely-empty have to look different for the spec
  // path: an errored fetch rendered as an empty dropdown reads as "the vendor
  // has none", which is the most misleading thing this control could say.
  //
  // The registry path keeps its original single state exactly — "Loading
  // choices…" whenever a method is declared and nothing has arrived, *including*
  // when no loader is registered for it yet. That is the state the panel has
  // shown from early on and the one an author wiring a new method sees first;
  // "No choices available" would tell them their loader ran and found nothing.
  //
  // The registry path gained a failure state, and it does not disturb
  // the placeholder above: an unregistered method leaves the query `enabled:
  // false`, so it can never be `isError` and still reads "Loading choices…".
  // Only a loader that ran and threw lands here — a distinction worth drawing,
  // because "no knowledge bases yet" and "the request failed" call for
  // completely different reactions from the author.
  const registryFailed = Boolean(dynamicLoader) && loaded.isError;
  const failed = (Boolean(spec) && fromSpec.isError) || registryFailed;
  const placeholder = failed
    ? 'Could not load choices'
    : spec
      ? fromSpec.isPending
        ? 'Loading choices…'
        : options.length === 0
          ? 'No choices available'
          : `Choose ${field.label.toLowerCase()}`
      : Boolean(field.load_options_method) && options.length === 0
        ? 'Loading choices…'
        : `Choose ${field.label.toLowerCase()}`;

  const select = (
    <Select
      value={toSelectValue(value, options)}
      onValueChange={(next) => onChange(fromSelectValue(next))}
    >
      <SelectTrigger aria-label={field.label}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={optionSelectValue(option.value)} value={optionSelectValue(option.value)}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );

  const skipped = fromSpec.data?.skipped ?? 0;
  // Returned bare unless there is genuinely something to say beneath it. A
  // wrapper on every select would change the node inspector's DOM for a feature
  // it does not use — the inspector renders no `load_options` spec and its
  // markup must be untouched by this.
  if (!failed && !skipped) return select;
  return (
    <div className="flex flex-col gap-1">
      {select}
      {registryFailed ? (
        // Retryable, unlike the spec path: this is one call to Tamtree's own
        // API, so the fix is nearly always "try again" rather than "correct the
        // manifest" — and an author who has just created a knowledge base in
        // another tab should not have to reselect the step to see it.
        <p role="alert" className="flex items-center gap-1.5 text-xs text-danger-ink">
          Couldn&rsquo;t load {field.label.toLowerCase()} choices.
          <button
            type="button"
            onClick={() => void loaded.refetch()}
            className="font-semibold text-brand-ink hover:underline"
          >
            Retry
          </button>
        </p>
      ) : (
        failed && (
          <p role="alert" className="text-xs text-danger-ink">
            {fromSpec.error instanceof Error ? fromSpec.error.message : 'Could not load choices.'}
          </p>
        )
      )}
      {skipped > 0 && (
        <p className="text-xs text-ink-2">
          {skipped} result{skipped === 1 ? '' : 's'} skipped — no{' '}
          {field.load_options?.value_key}/{field.load_options?.label_key}.
        </p>
      )}
    </div>
  );
}

/** JSON / collection params: a mono textarea. Commits on every keystroke that
 *  parses as valid JSON — a save path that doesn't blur the textarea first
 *  (⌘S, a programmatic submit) must not drop the edit the way a blur-only
 *  commit did. Blur remains the fallback commit for a string mid-edit (or a
 *  deliberate `{{ }}` expression, which the engine resolves, not JSON). */
export function JsonControl({ field, value, onChange }: ControlProps) {
  const [text, setText] = useState(() => toText(value));
  const [focused, setFocused] = useState(false);

  // Resync when the value changes underneath the panel — a Save round-trip,
  // undo/redo, a Composer edit, a run that rewrites params — but never while
  // the textarea is focused, or an in-progress edit would be clobbered.
  useEffect(() => {
    if (focused) return;
    setText(toText(value));
  }, [value, focused]);

  const parsesAsJson = useMemo(() => {
    try {
      JSON.parse(text);
      return true;
    } catch {
      return false;
    }
  }, [text]);

  return (
    <div className="flex flex-col gap-1">
      <textarea
        rows={field.type === 'collection' ? 5 : 4}
        className={cn(CONTROL_CLASS, 'font-mono text-sm leading-relaxed')}
        value={text}
        spellCheck={false}
        onFocus={() => setFocused(true)}
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          try {
            onChange(JSON.parse(next));
          } catch {
            // Not valid JSON yet — keep it live in the textarea only; blur
            // commits it as raw text so an in-progress edit is never lost.
          }
        }}
        onBlur={() => {
          setFocused(false);
          onChange(parseJsonParam(text));
        }}
      />
      {focused && !parsesAsJson && (
        <p className="text-xs text-ink-3">Not valid JSON yet — saved as text until it is.</p>
      )}
    </div>
  );
}

/** Credential picker: choose a saved credential (optionally only those of one
 *  type) and connect OAuth2 when needed. Shared by `credential`-type params,
 *  the node manifest's credential slots, and an extension's `credentials`. */
export function CredentialControl({
  value,
  onChange,
  credentialType,
  label = 'Credential',
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  /** Restrict the choices to credentials of this type (a manifest slot). */
  credentialType?: string;
  label?: string;
}) {
  const credentials = useQuery({ queryKey: ['credentials'], queryFn: listCredentials });
  const kinds = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  const items = (credentials.data?.items ?? []).filter(
    (entry) => !credentialType || entry.type === credentialType,
  );
  const selectedId = value == null ? '' : String(value);
  const selected = items.find((entry) => entry.id === selectedId);
  const needsOAuth =
    selected?.auth_kind === 'oauth2' &&
    (selected.oauth_status === 'pending' || selected.oauth_status === 'expired');

  return (
    <div className="flex flex-col gap-2">
      <Select value={selectedId || undefined} onValueChange={onChange}>
        <SelectTrigger aria-label={label}>
          <SelectValue placeholder="Choose a credential" />
        </SelectTrigger>
        <SelectContent>
          {items.map((entry) => (
            <SelectItem key={entry.id} value={entry.id}>
              {entry.name} ({entry.type})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {needsOAuth && selected && (
        <button
          type="button"
          className={cn(CONTROL_CLASS, 'text-left text-brand hover:bg-surface-2')}
          onClick={() => window.location.assign(oauthAuthorizeUrl(selected.id))}
        >
          {selected.oauth_status === 'expired' ? 'Reconnect account' : 'Connect account'}
        </button>
      )}
      {/* The chosen connection's state, in colour and
          words, with the way to it — Finish setup included when that is what
          it needs. */}
      {selected && (
        <ConnectionStatus
          credential={selected}
          kindLabel={
            kinds.data?.items.find((entry) => entry.type === selected.type)?.display_name ?? selected.type
          }
        />
      )}
      <p className="text-sm text-ink-3">
        {items.length === 0 && 'Nothing saved for this yet. '}
        <Link to="/credentials" className="font-semibold text-brand-ink hover:underline">
          Create new…
        </Link>
      </p>
    </div>
  );
}
