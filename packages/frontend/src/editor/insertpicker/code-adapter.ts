/**
 * Code's ~30-line adapter onto the reusable picker (design spec, intro).
 *
 * Everything Code-specific lives here and nowhere else in `insertpicker/`:
 * turning `useCodeData`'s already-computed answer and the contracts
 * `ParamPanel` already holds into one `Catalog`. Adopting the picker on HTTP
 * or Set is writing a second file exactly like this one, not touching
 * `catalog.ts` or `InsertPicker.tsx`.
 *
 * decided 2026-08-20 (option 2): every upstream step appears, not just
 * the immediate one. The nearest ancestor — `upstreamSteps[0]`, the step
 * whose items the sandbox actually binds to `items` — is `direct: true`.
 * Every earlier step is `direct: false`; `InsertPicker` is what
 * turns that into the dimmed "needs a row" affordance, and
 * `codeInsertStrategy.spellIndirect` (`insert-strategy.ts`) is what the row
 * it creates actually carries.
 */

import type { StepContract } from '../../lib/api/flows';
import type { CodeLanguage } from '../code/CodeEditor';
import type { UpstreamRef } from '../params/upstream-ref';
import { itemFieldsFromContract, type CodeDataSources } from '../steppanel/code-data';
import type { ItemFieldRef } from '../steppanel/variable-completion';
import type { NodeManifest } from '../types';
import type { Catalog, CatalogField, CatalogStep } from './catalog';
import { loopSnippet } from './insert-strategy';

const KNOWN_TYPES = new Set<CatalogField['type']>([
  'string',
  'integer',
  'number',
  'boolean',
  'array',
  'object',
]);

/** A contract's `type` is free text (`"a | b"`, `"any"`, a widened union) —
 *  the picker's row glyph needs one of a fixed set, and "unknown" is the
 *  honest answer for anything the fixed set cannot say. */
function normalizeType(type: string | undefined): CatalogField['type'] {
  return type && KNOWN_TYPES.has(type as CatalogField['type'])
    ? (type as CatalogField['type'])
    : 'unknown';
}

/** A dotted path's nesting level: `customer.address.zip` is two levels under
 *  the envelope. Recomputed here rather than threaded through, because both
 *  of `ItemFieldRef`'s two sources (`itemFieldsFromSample`,
 *  `itemFieldsFromContract`) already hand back a flat, depth-first list — the
 *  path alone is enough to redraw the indent it implies. */
function depthOf(path: string): number {
  return path === '' ? 0 : path.split('.').length - 1;
}

/** The one place `ItemFieldRef` (Code's existing field shape, `code-data.ts`
 *  / `variable-completion.ts`) becomes `CatalogField` (the picker's). `path`
 *  carries the subscript chain rather than the dotted path — it is "machine
 *  path, for the strategy to spell", and `codeInsertStrategy.spell` passes it
 *  straight to `itemAccessor`, which wants exactly that form. */
function toCatalogFields(fields: readonly ItemFieldRef[]): CatalogField[] {
  return fields.map((field) => ({
    id: field.path,
    label: field.path,
    path: field.chain,
    type: normalizeType(field.type),
    sample: field.sample,
    depth: depthOf(field.path),
  }));
}

/** Manifest fields a step tile actually needs, matching `tileFor`
 *  (`editor/canvas/tiles.ts`) and the picker's kind pill. A step this session has
 *  never fetched a manifest for — dead reference, plugin uninstalled since —
 *  still has to render a row rather than vanish, so it falls back to
 *  `KIND_TILE`'s own default the same way `tileFor` does for an unshipped
 *  category: empty category, `action` kind. */
function toCatalogStep(
  ref: UpstreamRef,
  manifest: Pick<NodeManifest, 'category' | 'kind' | 'display_name'> | undefined,
  fields: CatalogField[],
  live: boolean,
  direct: boolean,
): CatalogStep {
  return {
    id: ref.id,
    name: ref.name,
    kindLabel: manifest?.display_name ?? '',
    manifest: { category: manifest?.category ?? '', kind: manifest?.kind ?? 'action' },
    direct,
    live,
    fields,
  };
}

/**
 * `useCodeData`'s answer, the contracts `ParamPanel` already fetched, and the
 * upstream walk `FlowCanvas` already computed — turned into one `Catalog`.
 *
 * `contracts` covers every entry in `upstreamSteps`, not only the nearest
 * one: `ParamPanel` fetches the whole ancestor set through one
 * `useStepContracts` call already, so nothing new is requested here.
 * A step neither run nor declared contributes an empty `fields` array rather
 * than being dropped — the picker still names it, with nothing under it,
 * because "you can reach this step, it just has not told anyone what it
 * carries yet" is a fact worth showing.
 */
export function buildCodeCatalog(
  language: CodeLanguage,
  codeData: CodeDataSources,
  upstreamSteps: readonly UpstreamRef[],
  contracts: Readonly<Record<string, StepContract | undefined>>,
  manifests: Readonly<Record<string, Pick<NodeManifest, 'category' | 'kind' | 'display_name'> | undefined>>,
): Catalog {
  const [direct, ...indirect] = upstreamSteps;
  const steps: CatalogStep[] = [];

  if (direct) {
    steps.push(
      toCatalogStep(direct, manifests[direct.id], toCatalogFields(codeData.itemFields), codeData.live, true),
    );
  }
  for (const step of indirect) {
    const contract = contracts[step.id];
    steps.push(
      toCatalogStep(
        step,
        manifests[step.id],
        toCatalogFields(itemFieldsFromContract(contract)),
        contract?.sample_source != null,
        false,
      ),
    );
  }

  return { steps, snippets: [loopSnippet(language)] };
}
