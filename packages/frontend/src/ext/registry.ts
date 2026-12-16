/**
 * The editor's extension registry: how screens that ship apart from the editor
 * are composed into it.
 *
 * Composition happens when the bundle is built. `main.tsx` imports
 * `./ext/installed` before it renders; that module is empty here, and a build
 * made with `TAMTREE_EDITOR_EXTENSION` set loads the named file in its place
 * (`vite.config.ts`). The file calls `registerEditorExtension`, and the app
 * reads the registry wherever it draws something an extension can add to:
 * routes, navigation, the Settings hub, the landing page, a run's trace links.
 *
 * With nothing registered every reader returns an empty list and the app is
 * exactly what it was. The editor uses the registry for a screen of its own
 * (`pages/builtin-sections.tsx`), so the path is exercised in every build.
 */

import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import type { NavItem } from '../layouts/nav-map';
import type { Edition } from '../lib/api/edition';
import type { SessionUser } from '../lib/session';

/** A page. `path` is absolute for a route inside the Studio shell, and
 *  relative to the shell's `basePath` (`''` for its index) inside a shell. */
export interface ExtensionRoute {
  path: string;
  element: ReactNode;
}

/** A page under `/settings/{path}`, with its card on the Settings hub. It
 *  decides for itself who may read it; the hub shows the card to everyone. */
export interface ExtensionSettingsSection {
  path: string;
  label: string;
  description?: string;
  icon?: LucideIcon;
  element: ReactNode;
}

/** A route tree of its own beside the Studio shell: signed-in, but with the
 *  extension's layout instead of the Studio's rail and bar. `layout` renders
 *  an `<Outlet />` where its routes go. */
export interface ExtensionShell {
  basePath: string;
  layout: ReactNode;
  routes: ExtensionRoute[];
}

/** A run's trace on a platform outside Tamtree. The run pages show it as
 *  "Detailed trace in {name}"; `id` is unique among one run's links. */
export interface ExtensionRunTraceLink {
  id: string;
  name: string;
  url: string;
}

export interface EditorExtension {
  /** Registering the same name again replaces the earlier registration. */
  name: string;
  /** Pages inside the Studio shell. */
  routes?: ExtensionRoute[];
  /** Sidebar entries. `group` is an existing group's label, or a new one,
   *  which is added after the editor's own. */
  nav?: { group: string; item: NavItem }[];
  settingsSections?: ExtensionSettingsSection[];
  shells?: ExtensionShell[];
  /** Where `/` sends this session, or null to leave it to the next extension
   *  and then to the editor (`/dashboard`). */
  landing?: (session: SessionUser, edition: Edition) => string | null;
  /** Where this run's trace can be read outside Tamtree, if anywhere. A
   *  rejection counts as no links: one extension's failure hides only its own. */
  runTraceLinks?: (runId: string) => Promise<ExtensionRunTraceLink[]>;
  /** More ways to sign in, drawn on the login page beside the configured
   *  identity providers (for example "Sign in with SSO" that asks for a work
   *  email first). Rendered signed out, so it must not assume a session. */
  loginOptions?: (context: LoginOptionsContext) => ReactNode;
}

/** What the login page knows when it draws `loginOptions`. */
export interface LoginOptionsContext {
  /** The invite the page was opened with, to carry through the sign-in. */
  inviteToken?: string;
  /** The page to return to afterwards, a path on this site. */
  returnTo?: string;
}

const registered: EditorExtension[] = [];

export function registerEditorExtension(extension: EditorExtension): void {
  const at = registered.findIndex((existing) => existing.name === extension.name);
  if (at === -1) registered.push(extension);
  else registered[at] = extension;
}

export function editorExtensions(): readonly EditorExtension[] {
  return registered;
}

/** Remove one registration, or all of them. For tests. */
export function unregisterEditorExtension(name?: string): void {
  if (name === undefined) {
    registered.length = 0;
    return;
  }
  const at = registered.findIndex((existing) => existing.name === name);
  if (at !== -1) registered.splice(at, 1);
}

export function extensionRoutes(): ExtensionRoute[] {
  return registered.flatMap((extension) => extension.routes ?? []);
}

export function extensionNav(): { group: string; item: NavItem }[] {
  return registered.flatMap((extension) => extension.nav ?? []);
}

export function extensionSettingsSections(): ExtensionSettingsSection[] {
  return registered.flatMap((extension) => extension.settingsSections ?? []);
}

export function extensionShells(): ExtensionShell[] {
  return registered.flatMap((extension) => extension.shells ?? []);
}

export function hasExtensionLanding(): boolean {
  return registered.some((extension) => extension.landing !== undefined);
}

/** The first non-null landing path, in registration order, or null. */
export function extensionLanding(session: SessionUser, edition: Edition): string | null {
  for (const extension of registered) {
    const to = extension.landing?.(session, edition) ?? null;
    if (to !== null) return to;
  }
  return null;
}

/** Every extension's extra sign-in options, in registration order. */
export function extensionLoginOptions(context: LoginOptionsContext): ReactNode[] {
  return registered.flatMap((extension) =>
    extension.loginOptions ? [extension.loginOptions(context)] : [],
  );
}

/** Every extension's trace links for one run, in registration order. */
export async function extensionRunTraceLinks(runId: string): Promise<ExtensionRunTraceLink[]> {
  const answers = await Promise.allSettled(
    registered.map((extension) => extension.runTraceLinks?.(runId) ?? Promise.resolve([])),
  );
  return answers.flatMap((answer) => (answer.status === 'fulfilled' ? answer.value : []));
}
