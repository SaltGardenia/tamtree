/**
 * `lib/api/agents.ts` against the generated `/api` contract (see
 * `studio-contract.ts`). Type-only: nothing here runs.
 *
 * Started with the types the lead-agent follow-up touched (Save as new
 * agent, Used by). Add the rest of the module's types as they are touched.
 */

import type { AgentUsageFlow, AgentUsagePage, AgentUsageReference } from './agents';
import type { Conforms, StudioSchema } from './studio-contract';

export const agentsContract: true[] = [
  true satisfies Conforms<StudioSchema<'AgentUsagePage'>, AgentUsagePage>,
  true satisfies Conforms<StudioSchema<'AgentUsageFlow'>, AgentUsageFlow>,
  true satisfies Conforms<StudioSchema<'AgentUsageReference'>, AgentUsageReference>,
];
