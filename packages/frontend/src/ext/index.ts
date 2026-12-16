/**
 * The editor's extension surface: what an editor extension may import.
 *
 * An editor extension is first-party code that ships apart from the editor and
 * is composed into it when the bundle is built. It imports from this module and
 * from the generated API client, and from nothing else under `src/`: every
 * other path is private to the editor and can change in any commit.
 *
 * Everything here is a re-export of something the editor already has. A name is
 * added when an extension needs it, not before, and a name that is here is a
 * contract: removing or changing one is a breaking change to the surface.
 */

// The design system: every shared primitive, including the page frames.
export * from '../components/ui';

// The session-authenticated API client and its typed error.
export { api, ApiError } from '../lib/api/api';
export type { ApiErrorBody } from '../lib/api/api';

// Who is signed in, and what they may do.
export { useCan, useSession } from '../lib/session';
export type { SessionUser } from '../lib/session';

// Dates and times in the viewer's chosen zone and clock.
export { formatDateTime } from '../lib/ui/format';

// The workspace's stored credentials (names and types; never a secret).
export { listCredentials } from '../lib/api/credentials';
export type { Credential } from '../lib/api/credentials';

// Which edition is running, and which features it turned on.
export { hasFeature, useEdition } from '../lib/api/edition';
export type { Edition } from '../lib/api/edition';

// Composing screens into the editor: routes, navigation, settings, shells.
export { editorExtensions, registerEditorExtension } from './registry';
export type {
  EditorExtension,
  ExtensionRoute,
  ExtensionRunTraceLink,
  ExtensionSettingsSection,
  ExtensionShell,
  LoginOptionsContext,
} from './registry';
export type { NavItem } from '../layouts/nav-map';
