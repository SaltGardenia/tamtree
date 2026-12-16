import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { CredentialTypeSpec } from '../../lib/api/credentials';
import { CredentialSecretFields } from './CredentialFields';

const youtube: CredentialTypeSpec = {
  type: 'youtube_oauth',
  display_name: 'YouTube',
  description: 'Your own Google Cloud OAuth client',
  auth_kind: 'oauth2',
  fields: [
    { name: 'client_id', label: 'Client ID', secret: false, required: true },
    { name: 'client_secret', label: 'Client secret', secret: true, required: true },
    {
      name: 'token_url',
      label: 'Token URL',
      secret: false,
      required: false,
      default: 'https://oauth2.googleapis.com/token',
    },
    // Optional with no default: nothing fills it in, so it stays in view.
    { name: 'note', label: 'Note', secret: false, required: false },
  ],
};

const noop = () => {};

describe('CredentialSecretFields', () => {
  it('folds a defaulted field into a collapsed Advanced, showing the default', () => {
    render(<CredentialSecretFields spec={youtube} idPrefix="cred" values={{}} onChange={noop} />);

    const tokenUrl = screen.getByLabelText('Token URL');
    const advanced = tokenUrl.closest('details');
    expect(advanced).not.toBeNull();
    expect(advanced).not.toHaveAttribute('open');
    expect(advanced).toHaveTextContent('Advanced');
    expect(tokenUrl).toHaveAttribute('placeholder', 'https://oauth2.googleapis.com/token');

    for (const label of ['Client ID', 'Client secret', 'Note']) {
      expect(screen.getByLabelText(label).closest('details')).toBeNull();
    }
  });

  it('does not offer the default as a placeholder on the edit page', () => {
    render(
      <CredentialSecretFields
        spec={youtube}
        idPrefix="cred"
        values={{}}
        onChange={noop}
        stored={{}}
      />,
    );

    expect(screen.getByLabelText('Token URL')).not.toHaveAttribute('placeholder');
  });

  it('opens Advanced when a field inside it has an error', () => {
    render(
      <CredentialSecretFields
        spec={youtube}
        idPrefix="cred"
        values={{}}
        onChange={noop}
        errorFor={(field) => (field.name === 'token_url' ? 'Not a URL' : undefined)}
      />,
    );

    expect(screen.getByLabelText('Token URL').closest('details')).toHaveAttribute('open');
  });
});
