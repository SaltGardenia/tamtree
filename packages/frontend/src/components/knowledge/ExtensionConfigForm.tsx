/**
 * `ExtensionConfigForm` — one form for every extension, driven by its manifest
 * (G9, §17.8, D-G2).
 *
 * This is the component that replaces the hand-written vendor forms: a Pinecone
 * API-key-plus-environment panel, a Milvus URI/token/collection-prefix panel, a
 * Qdrant URL/API-key panel, one per store and one per source, each a React file
 * and a release. There is nothing vendor-shaped here — the fields come from
 * `manifest.params`, the account slots from `manifest.credentials`, and the
 * controls are the same ones the node inspector uses (`components/fields`).
 *
 * A vendor is therefore a manifest. Adding one ships no frontend code.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { Label, Notice, Switch, Textarea } from '../ui';
import { CONTROL_CLASS, toText } from '../../editor/controls';
import type { CredentialRequirement, ParamField } from '../../editor/types';
import type { Extension, ProbeResult } from '../../lib/extensions';
import { probeExtension } from '../../lib/extensions';
import { listCredentialTypes } from '../../lib/credentials';
import { safeHref } from '../../lib/safe-href';
import { cn } from '../../lib/utils';
import {
  CredentialControl,
  JsonControl,
  type LoadOptionsContext,
  SelectControl,
  isFieldVisible,
} from '../fields/paramFields';

export interface ExtensionConfigValue {
  config: Record<string, unknown>;
  /** Credential id per requirement `type`, mirroring `NodeInstance.credentials`. */
  credentials: Record<string, string>;
}

/** 3.4: the credential slots that apply to the values chosen so far — a
 *  store with one credential per auth mode shows only the chosen mode's. */
export function visibleCredentials(
  extension: Extension,
  config: Record<string, unknown>,
): CredentialRequirement[] {
  return extension.manifest.credentials.filter((requirement) =>
    isFieldVisible(
      { display_options: requirement.display_options ?? null } as ParamField,
      config,
      extension.manifest.params,
    ),
  );
}

/** 3.4: the one credential a connection carries: the one chosen for a slot
 *  that applies. A credential picked under another auth mode and left behind
 *  is not sent. */
export function activeCredentialId(
  extension: Extension,
  value: ExtensionConfigValue,
): string | null {
  for (const requirement of visibleCredentials(extension, value.config)) {
    const chosen = value.credentials[requirement.type];
    if (chosen) return chosen;
  }
  return null;
}

interface Props {
  extension: Extension;
  value: ExtensionConfigValue;
  onChange: (next: ExtensionConfigValue) => void;
  /** Hides the Test-connection button even where the manifest offers one — for
   *  a read-only view of a saved connection. */
  readOnlyProbe?: boolean;
}

/** The control for one manifest param. Editor-only field types (`code`,
 *  `agent_reference`, `crew_reference`) have no meaning in a connection form and
 *  fall back to a plain text input rather than dragging the editor's machinery
 *  in here. By construction: this dispatches on the types it handles and
 *  everything else lands on the text input, so a new editor-only type is covered
 *  without a change here. */
function ParamControl({
  field,
  value,
  onChange,
  loadOptionsContext,
}: {
  field: ParamField;
  value: unknown;
  onChange: (value: unknown) => void;
  /** Threaded through for `load_options` (H5): the spec is resolved server-side
   *  against the extension it belongs to, with the form's current values. */
  loadOptionsContext?: LoadOptionsContext;
}) {
  if (field.type === 'boolean') {
    return (
      <Switch checked={Boolean(value)} onCheckedChange={onChange} aria-label={field.label} />
    );
  }
  if (field.type === 'number') {
    return (
      <input
        type="number"
        aria-label={field.label}
        className={CONTROL_CLASS}
        value={value == null ? '' : String(value)}
        onChange={(event) =>
          onChange(event.target.value === '' ? null : Number(event.target.value))
        }
      />
    );
  }
  if (field.type === 'options' || field.load_options_method || field.load_options) {
    return (
      <SelectControl
        field={field}
        value={value}
        onChange={onChange}
        loadOptionsContext={loadOptionsContext}
      />
    );
  }
  if (field.type === 'multi_options') {
    const selected = Array.isArray(value) ? (value as unknown[]) : [];
    return (
      <div className="flex flex-col gap-1.5">
        {(field.options ?? []).map((option) => (
          <label
            key={option.value}
            className="flex cursor-pointer items-center gap-2 text-sm text-ink"
          >
            <input
              type="checkbox"
              className="accent-brand"
              checked={selected.includes(option.value)}
              onChange={(event) =>
                onChange(
                  event.target.checked
                    ? [...selected, option.value]
                    : selected.filter((entry) => entry !== option.value),
                )
              }
            />
            {option.label}
          </label>
        ))}
      </div>
    );
  }
  if (field.type === 'json' || field.type === 'collection') {
    return <JsonControl field={field} value={value} onChange={onChange} />;
  }
  if (field.type === 'credential') {
    return <CredentialControl value={value} onChange={onChange} label={field.label} />;
  }
  if (field.type === 'code') {
    // 4.8: several lines kept as typed, such as a pasted PEM bundle, which a
    // single-line box would flatten.
    return (
      <Textarea
        aria-label={field.label}
        rows={6}
        spellCheck={false}
        className="font-mono text-xs"
        value={toText(value)}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  }
  return (
    <input
      aria-label={field.label}
      className={CONTROL_CLASS}
      // A secret field is masked here as it is in the credentials form; the
      // value itself never comes back from the server, so this is about not
      // shoulder-surfacing what the user just typed.
      type={field.name.match(/key|secret|token|password/i) ? 'password' : 'text'}
      value={toText(value)}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

export function ExtensionConfigForm({ extension, value, onChange, readOnlyProbe }: Props) {
  // 4.8 (3.4): a slot with no label of its own is named by its credential
  // type's display name from the registry, never by the raw type key.
  const credentialTypes = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  const credentialLabel = (requirement: CredentialRequirement) =>
    requirement.label ||
    credentialTypes.data?.items.find((kind) => kind.type === requirement.type)?.display_name ||
    requirement.type;
  const { manifest } = extension;
  const docsUrl = safeHref(manifest.docs_url);
  const service = manifest.requires_service ?? null;
  const cloudUrl = safeHref(service?.cloud_docs_url ?? undefined);
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [probing, setProbing] = useState(false);

  // 3.3: a result is about the values it was run with; a change makes it stale.
  const setParam = (name: string, next: unknown) => {
    setProbe(null);
    onChange({ ...value, config: { ...value.config, [name]: next } });
  };
  const setCredential = (requirement: CredentialRequirement, id: string) => {
    setProbe(null);
    onChange({ ...value, credentials: { ...value.credentials, [requirement.type]: id } });
  };

  async function runProbe() {
    setProbing(true);
    try {
      setProbe(
        await probeExtension(extension.family, extension.name, {
          config: value.config,
          credential_id: activeCredentialId(extension, value),
        }),
      );
    } catch (cause) {
      setProbe({
        ok: false,
        detail: cause instanceof Error ? cause.message : 'Could not reach it.',
        capabilities: null,
        status: null,
        sample_records: null,
        record_count_on_page: null,
      });
    } finally {
      setProbing(false);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <span className="text-base font-semibold text-ink">{manifest.display_name}</span>
          {/* Tier is provenance, never a behavioural branch (§17.8). */}
          <span className="rounded-sm border border-line-2 px-1.5 py-px text-xs text-ink-3">
            {manifest.tier === 'declarative' ? 'No-code' : 'Plugin'}
          </span>
          {manifest.badges.map((badge) => (
            <span
              key={badge}
              className="rounded-sm bg-surface-2 px-1.5 py-px text-xs text-ink-3"
            >
              {badge}
            </span>
          ))}
        </div>
        {manifest.description && (
          <p className="text-sm text-ink-3">{manifest.description}</p>
        )}
      </div>

      {manifest.params
        .filter((field) => isFieldVisible(field, value.config, manifest.params))
        .map((field) =>
          // 4.8 (3.4): a notice is something to read, not a value to set, so
          // it is a callout rather than a labelled, empty control.
          field.type === 'notice' ? (
            <Notice key={field.name} tone="info" title={field.label}>
              {field.description}
            </Notice>
          ) : (
          <div key={field.name} className="flex flex-col gap-1.5">
            <Label>
              {field.label}
              {field.required && <span className="ml-0.5 text-danger-ink">*</span>}
            </Label>
            <ParamControl
              field={field}
              value={value.config[field.name] ?? field.default}
              onChange={(next) => setParam(field.name, next)}
              loadOptionsContext={{
                family: extension.family,
                name: extension.name,
                values: value.config,
                credentialId: activeCredentialId(extension, value),
              }}
            />
            {field.description && <p className="text-sm text-ink-3">{field.description}</p>}
          </div>
          ),
        )}

      {visibleCredentials(extension, value.config).map((requirement) => (
        <div key={requirement.type} className="flex flex-col gap-1.5">
          <Label>
            {credentialLabel(requirement)}
            {(requirement.required ?? true) && <span className="ml-0.5 text-danger-ink">*</span>}
          </Label>
          <CredentialControl
            value={value.credentials[requirement.type] ?? ''}
            onChange={(next) => setCredential(requirement, String(next))}
            credentialType={requirement.type}
            label={credentialLabel(requirement)}
          />
        </div>
      ))}

      {manifest.supports_probe && !readOnlyProbe && (
        <div className="flex flex-col gap-2">
          <button
            type="button"
            disabled={probing}
            onClick={() => void runProbe()}
            className={cn(
              CONTROL_CLASS,
              'w-auto self-start px-3 font-semibold text-brand hover:bg-surface-2 disabled:opacity-60',
            )}
          >
            {probing ? 'Testing…' : 'Test connection'}
          </button>
          {probe && (
            <p
              role="status"
              className={cn(
                'text-sm',
                probe.ok ? 'text-good-ink' : 'text-danger-ink',
              )}
            >
              {probe.ok ? 'Connected.' : 'Could not connect.'} {probe.detail}
            </p>
          )}
          {probe && probe.reachable != null && <StoreChecks probe={probe} />}
          {probe?.sample_records && probe.sample_records.length > 0 && (
            // The declarative tier's inner loop (H4). "Connected." tells an
            // author nothing about whether `record_path` found the right thing;
            // the records do. Code-tier probes send none and this stays absent.
            <details className="text-sm">
              <summary className="cursor-pointer font-semibold text-ink-2">
                {probe.record_count_on_page} record
                {probe.record_count_on_page === 1 ? '' : 's'} on the first page
              </summary>
              <pre className="mt-1.5 max-h-64 overflow-auto rounded bg-surface-2 p-2 text-xs">
                {JSON.stringify(probe.sample_records, null, 2)}
              </pre>
            </details>
          )}
        </div>
      )}

      {docsUrl && (
        <a
          href={docsUrl}
          target="_blank"
          rel="noreferrer"
          className="self-start text-sm font-semibold text-brand-ink hover:underline"
        >
          Setup guide
        </a>
      )}
      {/* 3.3: a quick start, from what the manifest says it needs — so a store
          ships its own, and nothing here names a vendor. */}
      {service && (service.docker_profile || cloudUrl) && (
        <div className="flex flex-col gap-1 rounded border border-line-2 bg-nested p-3 text-xs text-ink-2">
          <span className="font-semibold text-ink">Don’t have one yet?</span>
          {service.docker_profile && (
            <span>
              Run it beside Tamtree:{' '}
              <code className="font-mono">
                docker compose --profile {service.docker_profile} up -d
              </code>
            </span>
          )}
          {cloudUrl && (
            <a
              href={cloudUrl}
              target="_blank"
              rel="noreferrer"
              className="self-start text-brand-ink hover:underline"
            >
              Set one up in the cloud ↗
            </a>
          )}
        </div>
      )}
    </div>
  );
}

const METRIC_LABEL: Record<string, string> = {
  cosine: 'cosine',
  dot: 'dot product',
  l2: 'euclidean',
};

/** 3.3: what a vector store's probe checked, one line each, then what the
 *  store can hold. "Connected." alone said only that something answered. */
function StoreChecks({ probe }: { probe: ProbeResult }) {
  const checks: [string, boolean | null | undefined][] = [
    ['Reached the store', probe.reachable],
    ['Accepted the credential', probe.authenticated],
    ['Created, wrote to, searched and removed a test collection', probe.round_trip],
  ];
  const facts = [
    probe.version ? `Version ${probe.version}` : null,
    probe.max_dims ? `Up to ${probe.max_dims.toLocaleString('en')} dimensions` : null,
    probe.metrics?.length
      ? probe.metrics.map((metric) => METRIC_LABEL[metric] ?? metric).join(', ')
      : null,
    probe.keyword === 'scored'
      ? 'Ranked keyword search'
      : probe.keyword === 'filter'
        ? 'Match-only keyword search'
        : probe.keyword === 'none'
          ? 'No keyword search'
          : null,
    probe.hybrid ? 'Native hybrid search' : probe.hybrid === false ? 'Hybrid combined in Tamtree' : null,
  ].filter(Boolean);
  return (
    <div className="flex flex-col gap-1 text-xs" data-testid="store-checks">
      <ul className="flex flex-col gap-0.5">
        {checks
          .filter(([, result]) => result !== null && result !== undefined)
          .map(([label, result]) => (
            <li key={label} className={result ? 'text-good-ink' : 'text-danger-ink'}>
              {result ? '✓' : '✗'} {label}
            </li>
          ))}
      </ul>
      {facts.length > 0 && <p className="text-ink-3">{facts.join(' · ')}</p>}
    </div>
  );
}
