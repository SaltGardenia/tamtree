import { useQuery } from '@tanstack/react-query';

import { CredentialControl } from '../../components/fields/param-fields';
import { listCredentialTypes } from '../../lib/api/credentials';
import type { CredentialRequirement } from '../types';
import { PanelField } from './PanelField';

/** One manifest-level credential slot (`NodeManifest.credentials`): a
 *  labelled dropdown of the workspace credentials matching the slot's type,
 *  bound into `NodeInstance.credentials[type]` by the canvas. */
export function CredentialSlotRow({
  requirement,
  value,
  onChange,
}: {
  requirement: CredentialRequirement;
  value: string | null;
  onChange: (credentialId: string) => void;
}) {
  const types = useQuery({ queryKey: ['credential-types'], queryFn: listCredentialTypes });
  const label =
    types.data?.items.find((entry) => entry.type === requirement.type)?.display_name ??
    requirement.type;

  return (
    <PanelField label={label} required={requirement.required ?? true}>
      <CredentialControl
        value={value}
        onChange={(next) => onChange(String(next))}
        credentialType={requirement.type}
        label={label}
      />
    </PanelField>
  );
}
