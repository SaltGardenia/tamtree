/**
 * Which side-effecting steps an editor run sends for real.
 *
 * Sending is a step's own choice, never a flow setting.
 * The run panel's rows compile to `live` (the steps whose row says Send) with
 * `dry_run: true`, and Test step sends its step only when Send is its choice.
 * The session send setting, its presets, the Sends control and the confirm
 * dialog that read this module are gone. What is left is what the graph says
 * about sending: which steps can send and which cannot dry-run.
 */

import { isSideEffecting, type NodeManifest } from '../types';

/** The steps of a definition that touch the outside world, in its order. */
export function sendingSteps(
  nodes: ReadonlyArray<{ id: string; type: string; params?: Record<string, unknown> }>,
  manifests: ReadonlyMap<string, NodeManifest>,
): string[] {
  return nodes
    .filter((node) => {
      const manifest = manifests.get(node.type);
      return manifest !== undefined && isSideEffecting(manifest, node.params ?? {});
    })
    .map((node) => node.id);
}

/** The side-effecting steps whose node cannot dry-run: left dry, they are
 *  refused before they execute, and the run stops there. */
export function cannotDryRun(
  nodes: ReadonlyArray<{ id: string; type: string; params?: Record<string, unknown> }>,
  manifests: ReadonlyMap<string, NodeManifest>,
): string[] {
  return nodes
    .filter((node) => {
      const manifest = manifests.get(node.type);
      return (
        manifest !== undefined &&
        isSideEffecting(manifest, node.params ?? {}) &&
        !manifest.supports_dry_run
      );
    })
    .map((node) => node.id);
}

/** What the step panel needs from the graph: which steps can send, and which
 *  cannot dry-run (so cannot preview). */
export interface SendPlanSteps {
  sending: string[];
  blocked: string[];
}
