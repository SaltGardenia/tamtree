import type { MutableRefObject } from 'react';
import { useMutation } from '@tanstack/react-query';

import { conversionEligibility, oppositeKind } from '../../editor/conversion';
import type { FlowConversion } from '../../editor/FlowSettingsDialog';
import type { FlowDefinition, NodeManifest } from '../../editor/types';
import { updateFlow, type StudioFlow } from '../../lib/api/flows';
import { starterDefinitionFor } from './FlowsPage';
import { useGuidedComposition } from './use-guided-composition';

/** What the editor page hands its type conversion. */
export interface FlowConversionInput {
  flowId: string;
  flow: StudioFlow | undefined;
  manifests: Map<string, NodeManifest>;
  /** The canvas's latest definition; a type switch replaces it. */
  draft: MutableRefObject<FlowDefinition | null>;
  editorDefinition: FlowDefinition | null;
  baseFor: () => { base_revision_id?: string | null };
  adoptBase: (flow: StudioFlow) => void;
  /** Cleared so the re-mounted canvas's first emission reseeds the clean baseline. */
  seededRef: MutableRefObject<boolean>;
  setDirty: (dirty: boolean) => void;
  setSettingsOpen: (open: boolean) => void;
  onFlowChanged: (flow: StudioFlow) => void;
}

/** Flow settings' conversion section: switching a still-empty flow's type, or
 *  composing a new flow of the other type that runs this one. */
export function useFlowConversion({
  flowId,
  flow,
  manifests,
  draft,
  editorDefinition,
  baseFor,
  adoptBase,
  seededRef,
  setDirty,
  setSettingsOpen,
  onFlowChanged,
}: FlowConversionInput) {
  // Type conversion. A still-empty flow switches type by swapping in
  // the opposite starter; the server re-derives flow_type + task_queue from the
  // posted definition, so the canvas must re-mount to pick up the new starter
  // (keyed by flow_type in the page). Any error-handler choice carries over.
  const changeType = useMutation({
    mutationFn: () => {
      const base = draft.current ?? editorDefinition;
      const next = oppositeKind(flow!.flow_type);
      const definition: FlowDefinition = {
        ...starterDefinitionFor(next, manifests),
        ...(base?.settings ? { settings: base.settings } : {}),
      };
      return updateFlow(flowId, { definition, ...baseFor() });
    },
    onSuccess: (updated) => {
      adoptBase(updated);
      draft.current = null;
      // The canvas re-mounts on the new flow_type (keyed in the page), so its next
      // emission is a fresh mount echo — let the page's `onDefinitionChange` reseed the
      // baseline from *that* rather than from `updated.definition` directly
      // (same normalization mismatch `seededRef` exists to avoid).
      seededRef.current = false;
      setDirty(false);
      setSettingsOpen(false);
      onFlowChanged(updated);
    },
  });

  /* Crew → pipeline and pipeline → crew, each a new flow (`use-guided-composition`). */
  const { composePipelineFromCrew, composeCrewFromPipeline } = useGuidedComposition({
    flowId,
    flow,
    manifests,
    onComposed: () => setSettingsOpen(false),
  });

  /** The settings dialog's `conversion`, for the loaded flow and the definition on screen. */
  const conversionFor = (loaded: StudioFlow, shown: FlowDefinition): FlowConversion => ({
    flowType: loaded.flow_type,
    eligibility: conversionEligibility(draft.current ?? shown),
    published: loaded.published_version > 0,
    pending: changeType.isPending || composePipelineFromCrew.isPending || composeCrewFromPipeline.isPending,
    onChangeType: () => changeType.mutate(),
    onCompose: () =>
      loaded.flow_type === 'crew' ? composePipelineFromCrew.mutate() : composeCrewFromPipeline.mutate(),
  });

  return { conversionFor };
}
