/** Package sets: what a Code node declared and whether it resolved.
 *  Polled while a set is still resolving — resolution is a save-time job, so
 *  the panel has to reflect a status that changes without the user acting. */

import { api } from './api';

export interface PackageStatus {
  name: string;
  version?: string | null;
  /** What it locked to; present once the set is ready. */
  resolved_version?: string | null;
}

export interface PackageSet {
  node_id: string;
  language: string;
  status: 'resolving' | 'ready' | 'failed';
  error?: string | null;
  packages: PackageStatus[];
}

export const listFlowPackages = (flowId: string) =>
  api<{ items: PackageSet[] }>(`/api/flows/${flowId}/packages`);

/** The import line to copy, per language — the affordance that turns "it's
 *  installed" into "here's how you use it" without a docs trip.
 *
 *  JavaScript uses a *dynamic* import deliberately. A code step is evaluated as
 *  a function body so that `items` and `inputs` can be real bindings, and a
 *  top-level `import` statement is only legal in a module — pasting one fails
 *  with "Cannot use import statement outside a module", which tells the author
 *  nothing useful. `await import(...)` is legal there and works. */
export const importSnippet = (name: string, language: string): string =>
  language === 'javascript'
    ? `const ${identifierFor(name)} = (await import("npm:${name}")).default;`
    : `import ${identifierFor(name)}`;

/** Package names aren't always valid identifiers (`python-slugify`,
 *  `@scope/thing`), so the snippet uses a usable name rather than pasting
 *  something that won't parse. */
function identifierFor(name: string): string {
  const base = name.replace(/^@[^/]+\//, '').replace(/[.-]/g, '_');
  return /^[0-9]/.test(base) ? `_${base}` : base;
}
