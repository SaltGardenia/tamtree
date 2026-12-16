/**
 * A person's avatar, from whichever of three sources applies (user-profile):
 * an uploaded photo, else a picked built-in avatar, else initials. The server
 * resolves the order (`profile.avatar_out`) and sends one `avatar` object, so
 * no screen re-derives it.
 *
 * The built-in avatars are drawn here as single-colour line glyphs on the
 * `identity-*` ramp rather than shipped as image files: they inherit the theme
 * (a dark-mode switch recolours them) and add no requests.
 */

import type { ReactNode } from 'react';

import type { Avatar, AvatarPreset } from '../lib/api/account';
import { identityClasses, monogram } from '../lib/identity';
import { cn } from '../lib/ui/utils';

const SIZES = {
  sm: 'h-[30px] w-[30px] text-sm',
  md: 'h-10 w-10 text-lg',
  lg: 'h-[72px] w-[72px] text-2xl',
} as const;

export type AvatarSize = keyof typeof SIZES;

/* 24×24, stroke-only, drawn for Tamtree. Each is a handful of strokes so it
   stays legible at 30px. */
const GLYPHS: Record<AvatarPreset, ReactNode> = {
  leaf: (
    <>
      <path d="M5 19c0-8 5-13 14-14 0 9-5 14-14 14Z" />
      <path d="M5 19 14 10" />
    </>
  ),
  sprout: (
    <>
      <path d="M12 20v-8" />
      <path d="M12 12c0-3-2-5-6-5 0 3 2 5 6 5Z" />
      <path d="M12 10c0-3 2-5 6-5 0 3-2 5-6 5Z" />
    </>
  ),
  fern: (
    <>
      <path d="M12 21V4" />
      <path d="m12 8-4-2m4 6-5-2m5 6-4-2m4-10 4-2m-4 6 5-2m-5 6 4-2" />
    </>
  ),
  pine: (
    <>
      <path d="m12 3 5 7h-3l4 6H6l4-6H7l5-7Z" />
      <path d="M12 16v5" />
    </>
  ),
  acorn: (
    <>
      <path d="M6 10c0-3 3-4 6-4s6 1 6 4H6Z" />
      <path d="M7 10c0 6 2 10 5 10s5-4 5-10" />
      <path d="M12 6V3" />
    </>
  ),
  blossom: (
    <>
      <circle cx="12" cy="12" r="2.2" />
      <path d="M12 9.8c-2-2-2-5 0-6 2 1 2 4 0 6Zm0 4.4c2 2 2 5 0 6-2-1-2-4 0-6Zm-2.2-2.2c-2 2-5 2-6 0 1-2 4-2 6 0Zm4.4 0c2-2 5-2 6 0-1 2-4 2-6 0Z" />
    </>
  ),
  mushroom: (
    <>
      <path d="M4 12c0-5 4-8 8-8s8 3 8 8H4Z" />
      <path d="M10 12v6a2 2 0 0 0 4 0v-6" />
    </>
  ),
  river: (
    <>
      <path d="M3 8c3-2 6 2 9 0s6-2 9 0" />
      <path d="M3 12c3-2 6 2 9 0s6-2 9 0" />
      <path d="M3 16c3-2 6 2 9 0s6-2 9 0" />
    </>
  ),
  stone: (
    <>
      <path d="M5 17c-2-3 0-8 4-9 4-2 9 0 10 4s-1 7-6 7-6 0-8-2Z" />
      <path d="M9 12c1-1 3-1.5 5-1" />
    </>
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 3v2m0 14v2M3 12h2m14 0h2M5.6 5.6 7 7m10 10 1.4 1.4m0-12.8L17 7M7 17l-1.4 1.4" />
    </>
  ),
  moon: <path d="M19 14.5A7.5 7.5 0 0 1 9.5 5a7.5 7.5 0 1 0 9.5 9.5Z" />,
  cloud: <path d="M7 18a4 4 0 0 1-.5-8A5.5 5.5 0 0 1 17 9.5a4.2 4.2 0 0 1 0 8.5H7Z" />,
};

export function isAvatarPreset(value: unknown): value is AvatarPreset {
  return typeof value === 'string' && value in GLYPHS;
}

export interface UserAvatarProps {
  /** The hue of the initials tile derives from this — the user's stable id. */
  id: string;
  /** Name (or email) the initials come from. */
  label: string;
  avatar?: Avatar | null;
  size?: AvatarSize;
  className?: string;
}

/** Decorative: every place that shows an avatar also shows the name. */
export function UserAvatar({ id, label, avatar, size = 'sm', className }: UserAvatarProps) {
  const frame = cn(
    'grid shrink-0 place-items-center overflow-hidden rounded-full border font-semibold',
    SIZES[size],
    className,
  );
  if (avatar?.kind === 'photo' && avatar.url) {
    return (
      <span aria-hidden className={cn(frame, 'border-line-2 bg-surface-2')}>
        <img src={avatar.url} alt="" className="h-full w-full object-cover" draggable={false} />
      </span>
    );
  }
  if (avatar?.kind === 'preset' && isAvatarPreset(avatar.preset)) {
    // The hue comes from the avatar's own id, so "leaf" is the same colour
    // for everyone who picks it.
    const hue = identityClasses(avatar.preset);
    return (
      <span aria-hidden className={cn(frame, hue.bg, hue.text, hue.border)}>
        <PresetGlyph preset={avatar.preset} />
      </span>
    );
  }
  const hue = identityClasses(id);
  return (
    <span aria-hidden className={cn(frame, hue.bg, hue.text, hue.border)}>
      {monogram(label)}
    </span>
  );
}

export function PresetGlyph({ preset }: { preset: AvatarPreset }) {
  return (
    <svg
      viewBox="0 0 24 24"
      className="h-[62%] w-[62%]"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      {GLYPHS[preset]}
    </svg>
  );
}
