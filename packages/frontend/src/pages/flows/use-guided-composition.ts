import { useMutation } from '@tanstack/react-query';
import { useNavigate } from 'react-router';

import {
  crewFromPipelineDefinition,
  pipelineFromCrewDefinition,
  pipelineRunnerAgent,
} from '../../editor/conversion';
import type { NodeManifest } from '../../editor/types';
import { createAgent, deleteAgent } from '../../lib/api/agents';
import { ApiError } from '../../lib/api/api';
import { createFlow, type StudioFlow } from '../../lib/api/flows';

/** What the editor page hands the guided compositions. */
export interface GuidedCompositionInput {
  flowId: string;
  flow: StudioFlow | undefined;
  manifests: Map<string, NodeManifest>;
  /** Called once the new flow exists, before navigating to it. */
  onComposed: () => void;
}

/** The two guided compositions the settings dialog offers, each creating a new
 *  flow around this one and opening it: a pipeline that runs this crew as one
 *  step, or a crew whose lead agent can run this pipeline. */
export function useGuidedComposition({ flowId: id, flow, manifests, onComposed }: GuidedCompositionInput) {
  const navigate = useNavigate();

  // Guided composition — crew → pipeline: a new pipeline that runs this crew as
  // one step. Non-destructive; the original crew is untouched.
  const composePipelineFromCrew = useMutation({
    mutationFn: async () => {
      const definition = pipelineFromCrewDefinition(id, manifests);
      if (!definition) throw new Error('Node types are still loading — try again.');
      return createFlow(`Run “${flow!.name}” as a step`, definition, 'pipeline');
    },
    onSuccess: (created) => {
      onComposed();
      void navigate(`/flows/${created.id}/edit`, {
        state: { toast: `Created “${created.name}” — it runs this crew as one step.` },
      });
    },
  });

  // Guided composition — pipeline → crew: create a lead agent whose instructions
  // name this pipeline for the run_pipeline tool, then a crew that references it.
  const composeCrewFromPipeline = useMutation({
    mutationFn: async () => {
      // Agent names are unique per workspace (409 on collision), and the runner
      // name is derived from the pipeline — composing the same pipeline twice, or
      // a pre-existing same-named agent, would collide. Disambiguate on conflict.
      const base = pipelineRunnerAgent(flow!.name, id);
      const createLead = async () => {
        for (let attempt = 1; attempt <= 25; attempt++) {
          const name = attempt === 1 ? base.name : `${base.name} ${attempt}`;
          try {
            return await createAgent({ ...base, name });
          } catch (error) {
            if (error instanceof ApiError && error.status === 409) continue;
            throw error;
          }
        }
        throw new Error(`Couldn’t name a lead agent — “${base.name}” and its variants are taken.`);
      };
      const lead = await createLead();
      try {
        const definition = crewFromPipelineDefinition(lead.id, manifests);
        if (!definition) throw new Error('Node types are still loading — try again.');
        const crew = await createFlow(`${flow!.name} crew`, definition, 'crew');
        return { crew, lead };
      } catch (error) {
        // Don't strand the just-created lead agent if the crew never lands.
        await deleteAgent(lead.id).catch(() => {});
        throw error;
      }
    },
    onSuccess: ({ crew, lead }) => {
      onComposed();
      void navigate(`/flows/${crew.id}/edit`, {
        state: {
          toast: `Created crew “${crew.name}” with lead “${lead.name}” — it can run this pipeline.`,
        },
      });
    },
  });

  return { composePipelineFromCrew, composeCrewFromPipeline };
}
