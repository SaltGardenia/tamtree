/**
 * The shared single-profile picker. What is tested here is what the nine
 * surfaces used to each get slightly wrong.
 */

import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';

import { ProfileSelect } from './ProfileSelect';
import type { ModelProfile } from '../../lib/api/models';

beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
  window.HTMLElement.prototype.hasPointerCapture = () => false;
  window.HTMLElement.prototype.releasePointerCapture = () => {};
});

const profile = (over: Partial<ModelProfile> & { name: string }): ModelProfile => ({
  id: `id-${over.name}`,
  provider: 'openai',
  model: 'gpt-4o',
  params: {},
  is_default: false,
  has_credential: true,
  modality: 'chat',
  collection_ids: [],
  created_at: '',
  updated_at: '',
  ...over,
});

const CHAT = profile({ name: 'chatty' });
const HOUSE = profile({ name: 'house', is_default: true });
const VECTORS = profile({ name: 'vectors', modality: 'embedding' });

function open(props: Partial<React.ComponentProps<typeof ProfileSelect>> = {}) {
  const onChange = vi.fn();
  render(
    <ProfileSelect
      value=""
      onChange={onChange}
      profiles={[CHAT, VECTORS]}
      modality="chat"
      ariaLabel="Model"
      {...props}
    />,
  );
  fireEvent.keyDown(screen.getByRole('combobox', { name: 'Model' }), { key: 'ArrowDown' });
  return onChange;
}

describe('ProfileSelect', () => {
  /* The bug that made this component worth building: most of these surfaces
     called `listModelProfiles`, which returns every modality, so an embedding
     profile was offered as a model to review replies with. */
  it('offers only the modality the surface asked for', async () => {
    open();
    expect(await screen.findByRole('option', { name: /chatty/ })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /vectors/ })).not.toBeInTheDocument();
  });

  it('hands back a bare profile name', async () => {
    const onChange = open();
    fireEvent.click(await screen.findByRole('option', { name: /chatty/ }));
    expect(onChange).toHaveBeenCalledWith('chatty');
  });

  it('hands back an empty string for the leading option', async () => {
    const onChange = open({ empty: { label: 'Not set' }, value: 'chatty' });
    fireEvent.click(await screen.findByRole('option', { name: 'Not set' }));
    expect(onChange).toHaveBeenCalledWith('');
  });

  /* The row stays visible because it is the only thing on screen that
     explains why an otherwise-configured feature does nothing. */
  it('disables a workspace-default option when no profile is flagged', async () => {
    open({ empty: { label: 'Workspace default', isWorkspaceDefault: true } });
    const option = await screen.findByRole('option', { name: /Workspace default/ });
    expect(option).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByText(/no workspace default set/i)).toBeInTheDocument();
  });

  it('enables it once one is', async () => {
    open({
      profiles: [CHAT, HOUSE],
      empty: { label: 'Workspace default', isWorkspaceDefault: true },
    });
    const option = await screen.findByRole('option', { name: /Workspace default/ });
    expect(option).not.toHaveAttribute('aria-disabled', 'true');
  });

  /* An empty value that means "Off" or "Not set" is a real answer and is never
     disabled, however the workspace's defaults are set. */
  it('never disables a leading option that is not the workspace default', async () => {
    open({ empty: { label: 'Off' } });
    const option = await screen.findByRole('option', { name: 'Off' });
    expect(option).not.toHaveAttribute('aria-disabled', 'true');
  });

  /* Dropping a name the workspace no longer holds would silently repoint the
     setting the next time anything saved the form around it — a change nobody
     notices until the feature quietly stops working. */
  it('keeps a stored name that no longer resolves, and says so', async () => {
    open({ value: 'retired', empty: { label: 'Workspace default' } });
    expect(await screen.findByRole('option', { name: /retired/ })).toBeInTheDocument();
    expect(screen.getByText(/no longer available/i)).toBeInTheDocument();
  });

  /* Not blank while the fetch is in flight: a Select whose value matches no
     item draws an empty trigger, which reads as "nothing is set". */
  it('shows a stored name before the profiles arrive, without calling it gone', async () => {
    render(
      <ProfileSelect
        value="chatty"
        onChange={vi.fn()}
        profiles={undefined}
        modality="chat"
        ariaLabel="Model"
      />,
    );
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Model' })).toHaveTextContent('chatty'),
    );
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Model' }), { key: 'ArrowDown' });
    expect(screen.queryByText(/no longer available/i)).not.toBeInTheDocument();
  });
});
