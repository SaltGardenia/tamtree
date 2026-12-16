/**
 * The rows a credential type's spec asks for, and the rail beside them —
 * shared by `/credentials/new` and `/credentials/:id/edit` so the two pages
 * cannot disagree about what a credential is.
 *
 * The field list is the **server's**, not ours: `/api/credentials/types`
 * returns a `CredentialFieldSpec[]` per type, and a contributed type
 * (`linkedin_api`, `google_api`) adds rows here without a frontend change.
 * That is why this is a loop over a spec rather than a form component per type.
 */

import { KeyRound, Lock, ShieldCheck } from 'lucide-react';

import { Disclosure, Field, Input, RailEmpty, RailStat, RailWidget, Timestamp } from '../../components/ui';
import { oauthStatusLabel } from '../../lib/credentials/credential-card';
import {
  probeDetail,
  showsStoredValue,
  type Credential,
  type CredentialFieldSpec,
  type CredentialTypeSpec,
  type StoredField,
  type TestConnectionResult,
} from '../../lib/api/credentials';

/**
 * A credential's secret is stored and validated as **one payload**: `PUT
 * /api/credentials/:id` hands `data` straight to the provider, which replaces
 * the blob, and `_validate_payload` then demands every required field. So
 * there is no per-field "leave this one blank to keep it" — the section is all
 * or nothing, and the pages say so in their own copy rather than under each row.
 */
export function CredentialSecretFields({
  spec,
  idPrefix,
  values,
  onChange,
  /** Per-row message — the edit page marks the required rows a half-filled
   *  replacement has left blank. Create has nothing to say until Save, which
   *  is disabled until the same rows are filled. */
  errorFor,
  hintFor,
  stored,
}: {
  spec: CredentialTypeSpec;
  idPrefix: string;
  values: Record<string, string>;
  onChange: (name: string, value: string) => void;
  errorFor?: (field: CredentialFieldSpec) => string | undefined;
  /** Per-row hint. */
  hintFor?: (field: CredentialFieldSpec) => string | undefined;
  /** What is already stored, on the edit page. A plain field starts filled
   *  with its value; a secret or masked one shows as dots, password-style,
   *  so it is plain that something is saved without showing it. */
  stored?: Record<string, StoredField>;
}) {
  const renderField = (field: CredentialFieldSpec) => {
    const saved = stored?.[field.name];
    const hidden = saved?.stored && !showsStoredValue(field);
    return (
      <Field
        key={field.name}
        htmlFor={`${idPrefix}-${field.name}`}
        label={field.label}
        hint={
          hidden ? 'Saved — shown masked. Type a new value to replace it.' : hintFor?.(field)
        }
        error={errorFor?.(field)}
      >
        {(control) => (
          <Input
            {...control}
            type={field.secret ? 'password' : 'text'}
            autoComplete="off"
            className={hidden ? 'placeholder:text-ink-2 placeholder:tracking-wider' : undefined}
            placeholder={
              hidden
                ? (saved?.preview ?? '••••••••••••')
                : // The default only on create: an update never fills it in,
                  // so on the edit page a cleared field would just be empty.
                  (field.placeholder ?? (stored ? undefined : field.default) ?? undefined)
            }
            value={
              values[field.name] ??
              (saved?.stored && showsStoredValue(field) ? (saved.preview ?? '') : '')
            }
            onChange={(event) => onChange(field.name, event.target.value)}
          />
        )}
      </Field>
    );
  };

  const shown = spec.fields.filter((field) => !field.generated);
  const advanced = shown.filter(isAdvanced);
  return (
    <>
      {shown.filter((field) => !isAdvanced(field)).map(renderField)}
      {advanced.length > 0 && (
        <Disclosure
          title="Advanced"
          description="Filled in for you — change these only if your setup differs."
          // Open when something in here needs fixing, or the error is out of sight.
          defaultOpen={advanced.some((field) => errorFor?.(field))}
        >
          <div className="flex flex-col gap-4">{advanced.map(renderField)}</div>
        </Disclosure>
      )}
    </>
  );
}

/** A field the server fills in on create when left blank (a vendor's fixed
 *  OAuth URLs and scopes): nobody needs to see it to get a working credential,
 *  so it waits behind "Advanced", its default showing as the placeholder. */
function isAdvanced(field: CredentialFieldSpec): boolean {
  return !field.required && Boolean(field.default);
}

/** The edit page's rail: what this credential is, and what it last did.
 *  Read-only by construction — the Test that produces `probe` is a hero
 *  action, not a control in here. */
export function CredentialRail({
  credential,
  spec,
  probe,
}: {
  credential: Credential;
  spec: CredentialTypeSpec | undefined;
  probe: TestConnectionResult | undefined;
}) {
  const isOAuth = (spec?.auth_kind ?? credential.auth_kind) === 'oauth2';
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={KeyRound} label="Credential">
        <RailStat label="Type" value={spec?.display_name ?? credential.type} />
        <RailStat label="Secret" value={credential.has_secret ? 'Saved' : 'Missing'} />
        {isOAuth && (
          <RailStat label="Sign-in" value={oauthStatusLabel(credential.oauth_status)} />
        )}
        <RailStat label="Updated" value={<Timestamp iso={credential.updated_at} format="relative" />} />
      </RailWidget>

      <RailWidget icon={ShieldCheck} label="Last test">
        {probe ? (
          <>
            <RailStat
              label="Result"
              value={
                probe.ok ? 'Working' : <span className="text-danger-ink">{probe.message}</span>
              }
            />
            <RailStat
              label="Round trip"
              value={<span className="tabular-nums">{probe.latency_ms} ms</span>}
            />
            {/* Its own line, not a RailStat value: that column never shrinks,
                and an ARN is wider than the rail. */}
            {probeDetail(probe) && (
              <p className="break-all pt-1 text-sm text-ink-2">{probeDetail(probe)}</p>
            )}
          </>
        ) : (
          <RailEmpty>Not tested in this session</RailEmpty>
        )}
      </RailWidget>

      <RailWidget icon={Lock} label="Storage">
        <RailStat label="At rest" value="Encrypted" />
        <RailStat label="Readable" value="Write-only" />
      </RailWidget>
    </div>
  );
}

/** The same three widgets for `/credentials/new`, each in the state it will be
 *  in a second after Save. Type is the one line already knowable — it is what
 *  the form has selected — and Storage is a fact about the store rather than
 *  about the record, so it is true before the record exists (an empty
 *  state where the *record* is empty, never an invented figure). */
export function CredentialRailEmpty({ spec }: { spec: CredentialTypeSpec | undefined }) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={KeyRound} label="Credential">
        {spec ? (
          <RailStat label="Type" value={spec.display_name} />
        ) : (
          <RailEmpty>No type selected</RailEmpty>
        )}
        <RailEmpty>Not saved yet</RailEmpty>
      </RailWidget>

      <RailWidget icon={ShieldCheck} label="Last test">
        <RailEmpty>Nothing to test yet</RailEmpty>
      </RailWidget>

      <RailWidget icon={Lock} label="Storage">
        <RailStat label="At rest" value="Encrypted" />
        <RailStat label="Readable" value="Write-only" />
      </RailWidget>
    </div>
  );
}
