/**
 * live-triggers — what the Active switch actually turns on.
 *
 * "Active" on its own is a word people publish past: they see nothing happen
 * and never learn the workflow is off. So wherever the switch appears, a line
 * names the triggers it runs or pauses — and that line, and whether an inactive
 * workflow is worth warning about at all, both come from here.
 *
 * The names come from the **live version's definition**, not from
 * `listTriggerHealth`: health rows only exist once a trigger has been armed,
 * which is to say after activation — exactly when the warning no longer
 * matters. The manual and sub-workflow triggers are left out: nothing fires
 * either by itself, and `is_active` gates only the fires that do (schedule,
 * webhook, polling — `runstore.create_triggered_run`). A workflow whose only
 * trigger is manual has nothing for Active to switch on.
 *
 * Pure by design (no React), like `run-affordance.ts`.
 */

import { MANUAL_TRIGGER_TYPE } from './conversion';
import { SUBWORKFLOW_TRIGGER_TYPE } from './subflow/extract-loop';
import type { FlowDefinition, NodeManifest } from './types';

/**
 * The display names of the definition's self-firing triggers, in canvas order
 * and without repeats ("Schedule", "Webhook"). The manifest's display name, not
 * the step id: `schedule_1` is how an expression addresses the step, and the
 * line is read by someone deciding whether to switch a workflow on.
 *
 * A step whose manifest has not loaded is skipped rather than guessed at — it
 * might not be a trigger at all.
 */
export function liveTriggerNames(
  definition: FlowDefinition | null | undefined,
  manifests: ReadonlyMap<string, NodeManifest>,
): string[] {
  const names: string[] = [];
  for (const node of definition?.nodes ?? []) {
    if (node.type === MANUAL_TRIGGER_TYPE || node.type === SUBWORKFLOW_TRIGGER_TYPE) continue;
    const manifest = manifests.get(node.type);
    if (manifest?.kind !== 'trigger') continue;
    if (!names.includes(manifest.display_name)) names.push(manifest.display_name);
  }
  return names;
}

/** `Schedule`, `Schedule and Webhook`, `Schedule, Webhook and Email`. */
export function joinAnd(names: readonly string[]): string {
  if (names.length <= 1) return names.join('');
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * The line under the Active switch: what it is doing right now, in terms of
 * the triggers it governs. `publishedVersion` is 0 before the first publish,
 * when the switch cannot be used at all. `triggerNames` is `null` while the
 * live version loads.
 *
 * With nothing that fires by itself there is no switch while off: the line
 * sits under "Runs by hand" and says what would change that. It stays usable while on (a workflow
 * switched on before its last trigger was removed), so it can be turned off.
 */
export function activeLine(
  publishedVersion: number,
  isActive: boolean,
  triggerNames: readonly string[] | null,
): string {
  if (publishedVersion <= 0) return 'Publish first';
  if (triggerNames === null) return isActive ? `Triggers run v${publishedVersion}` : 'Triggers are paused';
  if (triggerNames.length === 0) {
    return isActive
      ? 'Nothing here fires by itself, so this has no effect'
      : 'Add a Schedule or Webhook trigger to run it on its own';
  }
  return isActive
    ? `Triggers run v${publishedVersion} · ${triggerNames.join(', ')}`
    : `Triggers are paused: ${triggerNames.join(', ')} won’t fire`;
}

/** The amber chip's hover: the warning in a sentence. */
export function pausedTriggersTitle(triggerNames: readonly string[]): string {
  return `Triggers are paused. ${joinAnd(triggerNames)} won’t fire until you activate.`;
}
