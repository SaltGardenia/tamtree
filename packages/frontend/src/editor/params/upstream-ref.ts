/**
 * What one upstream step looks like to everything that offers its data.
 *
 * This type lived in `InsertDataMenu.tsx` because that menu was the first thing
 * to need it, and eight modules ended up importing a *type* from a component
 * they never render. It moved here when that menu was retired in favour of
 * `insertpicker/` — the type outlived the component, which is the usual sign it
 * was never the component's to own.
 */

import { normalizePort } from './expression-pills';
import type { NodeManifest } from '../types';

export interface UpstreamRef {
  id: string;
  name: string;
  /** Which of the step's outputs this row offers — an If's `true`, a Switch's
   *  `"0"`. Absent means `main`, so a step that declares only `main` (every
   *  ordinary one) yields exactly the single row it always did. A step with
   *  several outputs contributes one `UpstreamRef` per port, all sharing `id`
   *  — the pair `(id, port)` is what identifies a row, never `id` alone. */
  port?: string;
  /** True when this step is a trigger node — only used for the empty-state
   *  wording, which is the one place the difference is worth saying. */
  isTrigger?: boolean;
  /** The fields a step tile is drawn from (`tileFor`, `editor/canvas/tiles.ts`), the
   *  kind pill's label, and the step's **declared outputs** — the one place
   *  "which ports does this step have" is answered, for every node type at
   *  once (an If's `true`/`false`, a Switch's `"0".."N"`, everything else's
   *  single `main`). Optional: a step this session has never fetched a
   *  manifest for still has to render a row rather than vanish, so its absence
   *  falls back the same way `tileFor` does for an unshipped category — empty
   *  category, `action` kind, and a single unnamed `main` output. */
  manifest?: Pick<NodeManifest, 'category' | 'kind' | 'display_name' | 'outputs'>;
}

/**
 * One entry per **(step, port)** — the form everything that reads a step's
 * *data* wants, as opposed to the ancestry walk itself.
 *
 * A step that declares a single `main` output (every ordinary one) yields
 * exactly the one row it always did, `port` absent. A step that declares
 * several — an If's `true`/`false`, a Switch's `"0".."N"` — yields one row
 * per port, all sharing `id`, because each is a separate read with a separate
 * contract: `$node("if_1", "true")` and `$node("if_1", "false")` are two
 * different things that a single row would have to answer as one.
 *
 * A step with no manifest in hand yields one portless row rather than none.
 * The picker's rule is warn-don't-hide, and a step that vanishes because its
 * manifest is still in flight is the worse failure — `main` is what
 * `$node("x")` has always meant, so it is the honest fallback.
 *
 * Deliberately **not** filtered by which branch is wired into the selected
 * step. `upstream-steps.ts` offers every ancestor because `$node()` at runtime
 * reaches every ancestor regardless of wiring, and that is just as true per
 * port: `$node("if_1", "false")` resolves fine from a step hanging off `true`.
 * A picker narrower than the runtime is the bug that module was written to fix.
 */
export function upstreamPorts(steps: readonly UpstreamRef[]): UpstreamRef[] {
  return steps.flatMap((step) => {
    const declared = (step.manifest?.outputs ?? []).map((port) => normalizePort(port.name));
    if (declared.length <= 1) return [{ ...step, port: declared[0] }];
    return declared.map((port) => ({ ...step, port }));
  });
}
