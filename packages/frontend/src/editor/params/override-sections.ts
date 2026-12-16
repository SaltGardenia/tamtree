/**
 * The agent-card sections and the crew override keys behind each, from
 * the JSON the server's `OVERRIDE_SECTIONS` is tested against
 * (`test_agent_derive_api.py`). Used to name what a crew changes about an
 * agent ("changes Instructions, Tools").
 */

import shared from './override-sections.json';

export interface OverrideSection {
  id: string;
  label: string;
  keys: string[];
}

export const OVERRIDE_SECTIONS: readonly OverrideSection[] = shared.sections;

/** Keys that change nothing when empty (`tool_ids: []` hands tools back). */
export const OVERRIDE_ID_KEYS: ReadonlySet<string> = new Set(shared.id_keys);

/** Every key that belongs to some section: what Save as new agent clears. */
export const OVERRIDE_KEYS: readonly string[] = OVERRIDE_SECTIONS.flatMap((section) => section.keys);

/** A section id as the agent cards title it; an unknown id passes through. */
export function overrideSectionLabel(id: string): string {
  return OVERRIDE_SECTIONS.find((section) => section.id === id)?.label ?? id;
}

/** "Instructions, Tools" — the sections in the cards' order. */
export function overrideSectionList(ids: readonly string[]): string {
  return OVERRIDE_SECTIONS.filter((section) => ids.includes(section.id))
    .map((section) => section.label)
    .join(', ');
}
