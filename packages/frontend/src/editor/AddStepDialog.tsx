/**
 * The add-step dialog — the **only** way to add a step (phase-4 T4.3).
 *
 * There used to be two surfaces. `NodeLibraryRail` was the shelf: a ~170px
 * strip docked above the canvas, always open, with a header row, a tab row that
 * wrapped to two lines at 1440px and a tile strip — whether or not you were
 * adding anything. `NodePickerPopover` was the browser behind its "More" tile.
 * The rail is deleted (user decision, 2026-08-14); this is what is left, and it
 * is now reached from every `+`: an edge's insert, the floating Add step
 * button, the empty-canvas CTA, `/`, and ⌘K.
 *
 * Since CF1.1 the *frame* — scrim, focus trap, 880×70vh, search, category panel
 * with live counts, recents row, cards that disable with a reason — lives in
 * `CataloguePicker`, because none of that reasoning was about steps. What is
 * left here is the part that is: **manifests → sections**, in the palette's
 * category order, plus the curated agentic collection and the crew-lead
 * exclusion. The arguments for the frame's shape are in that file's header;
 * the two that still belong to this catalogue:
 *
 * - **A vertical category panel, not a chip row**, and **counts that ignore the
 *   active category** — they answer "where are my matches", a question you ask
 *   *before* picking one.
 * - **Ineligible steps are disabled with a reason, never hidden.** "Why can't I
 *   put a trigger here?" has to have an answer on screen; a silently shorter
 *   list makes you doubt the search instead.
 */

import { useMemo } from 'react';

import { agenticSections, isAgentic } from './agentic-collection';
import {
  CataloguePicker,
  type CatalogueCollection,
  type CatalogueItem,
  type CatalogueSection,
} from './CataloguePicker';
import { RECENT_STEPS_KEY } from './editor-prefs';
import { NodeIcon } from './node-icons';
import { groupByCategory } from './palette-mode';
import { tileFor } from './tiles';
import type { NodeManifest } from './types';
import { HIDDEN_FROM_PALETTE } from './knowledge-shape';

/** The curated agentic collection, which is a collection and not a category —
 *  see `agentic-collection.ts`. It gets its own row because the agent story
 *  spans four categories and none of them can tell it alone. */
const AGENTIC = '__agentic__';

/** Why a step can't be added here, or null when it can. */
export type EligibilityCheck = (manifest: NodeManifest) => string | null;

export interface AddStepDialogProps {
  open: boolean;
  onClose: () => void;
  manifests: Map<string, NodeManifest>;
  /** Types never offered at all (the crew lead in a pipeline). Distinct from
   *  ineligibility: these aren't refused, they simply aren't part of this
   *  flow's vocabulary. */
  excludeTypes?: ReadonlySet<string>;
  onPick: (manifest: NodeManifest) => void;
  /** Insert mode: why each step can or can't go in this position. */
  eligibility?: EligibilityCheck;
  /** Replaces the default heading, e.g. "Insert a step between A and B". */
  title?: string;
  /** Search text to open with. ⌘K hands over whatever you typed when it
   *  matched no command, so "I typed a word and pressed Enter" carries
   *  through to the one surface that can act on it. Read once, on open. */
  initialQuery?: string;
}

/** Words a step is looked for by that its name and description never say —
 *  "spreadsheet", "row", "queue" for the Google Sheets Records steps, whose
 *  names speak of records. Search matches the whole query as one substring, so
 *  each phrase is written the way it is typed. */
const SEARCH_ALIASES: Record<string, string> = {
  'tamtree.records_find': 'google sheets spreadsheet rows lookup read table',
  'tamtree.records_claim': 'google sheets spreadsheet rows queue claim next row table',
  'tamtree.records_update': 'google sheets spreadsheet rows update row write table',
  'tamtree.records_add': 'google sheets spreadsheet rows append row insert table',
  'tamtree.records_trigger': 'google sheets spreadsheet rows new row queue table',
};

/** One manifest as a catalogue card. `keywords` carries the type name, which is
 *  what the palette's search always matched beyond the display name — it is how
 *  you find `Respond to Webhook` by typing `webhook`. */
function stepItem(
  manifest: NodeManifest,
  eligibility?: EligibilityCheck,
): CatalogueItem<NodeManifest> {
  return {
    key: manifest.name,
    title: manifest.display_name,
    description: manifest.description,
    keywords: [manifest.name, SEARCH_ALIASES[manifest.name]].filter(Boolean).join(' '),
    tile: tileFor(manifest),
    icon: <NodeIcon type={manifest.name} manifest={manifest} size={22} />,
    starred: isAgentic(manifest.name),
    // H6/G9: provenance, not capability. A declarative node drags, drops,
    // configures and runs exactly like the one above it — the badge says where
    // it came from, which is the thing you cannot tell by looking. It used to
    // live only on the palette row; CF1.3 deletes the palette, so it moves here
    // rather than disappearing with it.
    ...(manifest.tier === 'declarative' ? { badge: 'YAML' } : {}),
    disabledReason: eligibility?.(manifest) ?? null,
    value: manifest,
  };
}

export function AddStepDialog({
  open,
  onClose,
  manifests,
  excludeTypes,
  onPick,
  eligibility,
  title,
  initialQuery,
}: AddStepDialogProps) {
  const offered = useMemo(
    () =>
      [...manifests.values()].filter(
        // 5.7: low-level steps still run where used, but are not offered.
        (manifest) => !excludeTypes?.has(manifest.name) && !HIDDEN_FROM_PALETTE.has(manifest.name),
      ),
    [manifests, excludeTypes],
  );

  /* IC3: the same grouping the palette used, so the catalogue's order is one
     decision in one place — a learner's ladder, not alphabetical. */
  const sections = useMemo(
    (): CatalogueSection<NodeManifest>[] =>
      groupByCategory(offered).map(([category, items]) => ({
        key: category,
        title: category,
        items: items.map((manifest) => stepItem(manifest, eligibility)),
      })),
    [offered, eligibility],
  );

  const collections = useMemo((): CatalogueCollection<NodeManifest>[] => {
    const chapters = agenticSections(offered);
    if (chapters.length === 0) return [];
    return [
      {
        key: AGENTIC,
        label: 'Agentic AI',
        accent: true,
        sections: chapters.map(([chapter, items]) => ({
          key: `${AGENTIC}:${chapter}`,
          title: chapter,
          items: items.map((manifest) => stepItem(manifest, eligibility)),
        })),
      },
    ];
  }, [offered, eligibility]);

  return (
    <CataloguePicker
      open={open}
      onClose={onClose}
      sections={sections}
      collections={collections}
      onPick={(item) => onPick(item.value)}
      title={title}
      defaultTitle="Add a step"
      /* Not the title, even in insert mode: the dialog already carries it, and
         a search box announced as "Insert a step between A and B" says nothing
         about what typing into it does. */
      searchLabel="Search all steps"
      searchPlaceholder="Search all steps…"
      allLabel="All steps"
      countNoun="step"
      testId="add-step-dialog"
      recentKey={RECENT_STEPS_KEY}
      initialQuery={initialQuery}
    />
  );
}
