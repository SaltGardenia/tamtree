/**
 * Create a workspace agent from inside the editor — "＋ New agent…" in an
 * agent picker, and the Add member dialog's New agent card. Every agent
 * in a crew is a workspace agent, so creating one has to be as close as the
 * picker that needs it.
 *
 * The agent is named for its role ("<crew> lead", the member's name, the
 * step's name), not "New agent 3": a name that says what it is for is what
 * keeps the Agents list readable once every member has one. Names are unique
 * per workspace (409), so the first free "<name>", "<name> 2", … from the
 * loaded `['agents']` list is taken, and a race with someone else's create is
 * retried once with the next number.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { ApiError } from '../../lib/api/api';
import { createAgent, type Agent } from '../../lib/api/agents';

/** A new member's or Agent step's instructions until the author writes them.
 *  The server's own default is the lead's sentence, wrong for anything else. */
export const NEUTRAL_AGENT_INSTRUCTIONS = 'You are a helpful assistant.';

/** The first of `base`, `base 2`, `base 3`, … not in `taken`. */
export function freeAgentName(base: string, taken: Iterable<string>): string {
  const names = new Set(taken);
  if (!names.has(base)) return base;
  let n = 2;
  while (names.has(`${base} ${n}`)) n += 1;
  return `${base} ${n}`;
}

export interface NewAgentRequest {
  /** What the agent is for; made unique against the workspace's agents. */
  name: string;
  /** Omitted: the server's default (the lead sentence). */
  instructions?: string;
  description?: string | null;
}

function isNameTaken(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.code === 'conflict';
}

/** The create call, with the free-name pick and one retry on a 409 race. */
export async function createNamedAgent(
  request: NewAgentRequest,
  taken: readonly string[],
): Promise<Agent> {
  const base = request.name.trim() || 'New agent';
  const first = freeAgentName(base, taken);
  const body = (name: string) => ({
    name,
    ...(request.instructions === undefined ? {} : { instructions: request.instructions }),
    ...(request.description ? { description: request.description } : {}),
  });
  try {
    return await createAgent(body(first));
  } catch (error) {
    if (!isNameTaken(error)) throw error;
    return createAgent(body(freeAgentName(base, [...taken, first])));
  }
}

/** The mutation both callers share. The variables carry the tab the click
 *  opened (or null): a `window.open` after an await is no longer a user
 *  gesture, and gets blocked as a popup. */
export function useCreateAgentInPlace(options: {
  onCreated: (agent: Agent) => void;
}) {
  const queryClient = useQueryClient();
  return useMutation<Agent, Error, NewAgentRequest & { tab: Window | null }>({
    mutationFn: ({ name, instructions, description }) => {
      const cached = queryClient.getQueryData<{ items: Agent[] }>(['agents']);
      return createNamedAgent(
        { name, instructions, description },
        (cached?.items ?? []).map((agent) => agent.name),
      );
    },
    onSuccess: (agent, { tab }) => {
      void queryClient.invalidateQueries({ queryKey: ['agents'] });
      options.onCreated(agent);
      if (tab) tab.location.href = new URL(`/agents/${agent.id}`, window.location.origin).href;
    },
    onError: (_error, { tab }) => tab?.close(),
  });
}
