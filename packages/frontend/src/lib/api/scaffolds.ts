/**
 * `GET /api/extensions/scaffolds` mirror — what `tamtree new` can
 * author. Field names match the server's Pydantic models in `extensions_api.py`;
 * the JSON is the contract, as in `extensions.ts`.
 *
 * **This is the only source for the family/tier matrix.** It exists so the
 * Develop tab reads the capability matrix from the code that enforces it —
 * `SUPPORTED_TIERS`, through `scaffold_extension.py` — rather than carrying a
 * second copy here. A hardcoded matrix in the frontend is the exact failure this
 * endpoint prevents: it would look right, drift the first time a family gains a
 * tier, and nothing in either test suite would go red. Do not add one, and do not
 * hand-write the command strings either: the server returns the same string the
 * CLI's own refusal hint is written with.
 *
 * Read-only reference content. Nothing here scaffolds, installs or runs
 * anything — scaffolding is a CLI-only act, outside the running service.
 */

import { api } from './api';
import type { ExtensionTier } from './extensions';

export interface ScaffoldTier {
  tier: ExtensionTier;
  /** The capability matrix accepts this family/tier pair. Says nothing about
   *  whether a scaffold template exists for it yet — see `command`. */
  supported: boolean;
  /** The exact `tamtree new …` invocation, `<name>` where the author types
   *  theirs. Null when `tamtree new` would refuse the pair today. */
  command: string | null;
  /** Why it refuses, in the CLI's own words. Null exactly when `command` is set.
   *  A tier can be `supported` and still carry one of these — nodes accept the
   *  declarative tier in full with no resource schema shipped yet. */
  unavailable: string | null;
}

export interface ScaffoldFamily {
  /** The URL-facing family name — the entry-point group without `tamtree.`. */
  family: string;
  group: string;
  tiers: ScaffoldTier[];
}

export interface ScaffoldFamilyPage {
  items: ScaffoldFamily[];
}

export function listScaffoldFamilies(): Promise<ScaffoldFamilyPage> {
  return api<ScaffoldFamilyPage>('/api/extensions/scaffolds');
}
