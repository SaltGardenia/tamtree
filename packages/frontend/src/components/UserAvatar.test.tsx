import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { AVATAR_PRESETS } from '../lib/api/account';
import { isAvatarPreset, UserAvatar } from './UserAvatar';

describe('UserAvatar', () => {
  it('shows the photo when there is one', () => {
    const { container } = render(
      <UserAvatar id="u1" label="Ada Lovelace" avatar={{ kind: 'photo', url: '/api/users/u1/avatar?v=1' }} />,
    );
    expect(container.querySelector('img')?.getAttribute('src')).toBe('/api/users/u1/avatar?v=1');
  });

  it('draws the picked avatar', () => {
    const { container } = render(
      <UserAvatar id="u1" label="Ada Lovelace" avatar={{ kind: 'preset', preset: 'leaf' }} />,
    );
    expect(container.querySelector('svg')).not.toBeNull();
    expect(container.textContent).toBe('');
  });

  it('falls back to initials: no avatar, or an avatar this build does not know', () => {
    expect(render(<UserAvatar id="u1" label="Ada Lovelace" />).container.textContent).toBe('AL');
    expect(
      render(<UserAvatar id="u1" label="Ada Lovelace" avatar={{ kind: 'preset', preset: 'gone' }} />)
        .container.textContent,
    ).toBe('AL');
  });

  it('has a drawing for every avatar in the gallery', () => {
    for (const preset of AVATAR_PRESETS) expect(isAvatarPreset(preset)).toBe(true);
  });
});
