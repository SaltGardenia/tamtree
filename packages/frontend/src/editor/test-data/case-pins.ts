/**
 * A test case saved from a run pins each step's output and
 * records the settings that made it (`FixtureMock.recorded`). With the case
 * picked, a pinned step's panel shows that record, read-only, and says when
 * the draft has moved on from it.
 *
 * Drift is derived, never stored: the record is compared with the draft's
 * settings each render, so a change from the Composer, a teammate or another
 * case shows up the same way as one typed here.
 */

import type { FixtureMock } from '../../lib/api/evals';
import type { NodeManifest } from '../types';

/** A pin's record, when the case replays it. An unpinned step (`replay:
 *  false`) or a stub with no record (hand-written, moved from the draft, or a
 *  case saved before records) shows the draft, editable. */
export function replayedRecord(mock: FixtureMock | undefined): Record<string, unknown> | null {
  if (!mock || mock.replay === false || !mock.recorded) return null;
  return mock.recorded.params ?? {};
}

/** A step's settings as it runs: its params over the manifest's non-null
 *  defaults, as the server records them (`_effective_params`). */
export function effectiveParams(
  manifest: NodeManifest | null | undefined,
  params: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const defaults = Object.fromEntries(
    (manifest?.params ?? [])
      .filter((field) => field.default !== undefined && field.default !== null)
      .map((field) => [field.name, field.default]),
  );
  return { ...defaults, ...(params ?? {}) };
}

/** A value's JSON with object keys sorted, so key order never reads as a change. */
function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, inner: unknown) =>
    inner && typeof inner === 'object' && !Array.isArray(inner)
      ? Object.fromEntries(Object.entries(inner as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b)))
      : inner,
  );
}

/** The settings where the draft differs from the record, by name. */
export function pinDrift(
  recorded: Record<string, unknown>,
  manifest: NodeManifest | null | undefined,
  draftParams: Record<string, unknown> | undefined,
): string[] {
  const draft = effectiveParams(manifest, draftParams);
  return [...new Set([...Object.keys(recorded), ...Object.keys(draft)])]
    .filter((name) => canonical(recorded[name]) !== canonical(draft[name]))
    .sort();
}

/** The draft's params with the recorded settings put back where they
 *  differ, so the pin is the step's output again. Only the differing names
 *  change: a setting left at its default stays unset. */
export function restoredParams(
  recorded: Record<string, unknown>,
  manifest: NodeManifest | null | undefined,
  draftParams: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const next = { ...(draftParams ?? {}) };
  for (const name of pinDrift(recorded, manifest, draftParams)) {
    if (name in recorded) next[name] = recorded[name];
    else delete next[name];
  }
  return next;
}

/** The band's line for a pinned step, before its Edit action. */
export function pinNote(caseName: string, drift: string[]): string {
  const lead = `Its output is pinned in “${caseName}”. These are the settings that made it.`;
  if (drift.length === 0) return `${lead} The workflow still has them.`;
  const count = drift.length === 1 ? '1 setting differs' : `${drift.length} settings differ`;
  return `${lead} ${count} in the workflow now (${drift.join(', ')}).`;
}
