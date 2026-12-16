/**
 * The workspace catalogs an agent (or crew member) attaches from: models,
 * personas, policies, skills, knowledge bases. Extracted from the inline
 * `useQuery` calls in `AgentDetailPage` so the member inspector and
 * canvas config drawer read the same catalogs.
 *
 * **Tools are deliberately not here.** These five are small and bounded — a
 * workspace has a handful of personas and model profiles — so fetching them
 * whole is honest. The tool catalog is not: 40 connected MCP servers is ~600
 * tools, and every surface that mounted this hook paid for all of them. Tools
 * are read two ways now: `useAttachedTools` bulk-gets the ids something actually
 * has, and `tool-picker.ts` searches the server when the user goes looking.
 *
 * The query keys are kept EXACTLY as they were (`['models']`, `['skills']`, …):
 * `AgentReadthrough` refreshes on key identity, and a drawer save invalidates
 * `['agent', id]` — the read-through refresh trick depends on that.
 */

import { useQuery } from '@tanstack/react-query';

import { listKnowledgeBases } from '../../lib/api/knowledge';
import { listModelCollections } from '../../lib/api/model-collections';
import { listModelProfiles } from '../../lib/api/models';
import { listPersonas } from '../../lib/api/personas';
import { listPolicies } from '../../lib/api/policies';
import { listSkills } from '../../lib/api/skills';

export function useAttachmentCatalogs() {
  const models = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  /* Named collections an agent can route through. Small and bounded like the
     five below — a workspace has a handful — and it belongs here rather than
     in `AgentConfigSections` because the member inspector and the canvas
     drawer ask the same question and must get the same answer. */
  const modelCollections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
  });
  const personas = useQuery({ queryKey: ['personas'], queryFn: listPersonas });
  const policies = useQuery({ queryKey: ['policies'], queryFn: listPolicies });
  const skills = useQuery({ queryKey: ['skills'], queryFn: listSkills });
  const knowledgeBases = useQuery({ queryKey: ['knowledge-bases'], queryFn: listKnowledgeBases });
  return { models, modelCollections, personas, policies, skills, knowledgeBases };
}
