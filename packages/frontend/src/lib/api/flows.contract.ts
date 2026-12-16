/**
 * `lib/api/flows.ts` against the generated `/api` contract (see
 * `studio-contract.ts`). Type-only: nothing here runs.
 *
 * Skipped: `definition`. The server types a flow definition as an open object
 * (it is validated by `tamtree_kernel`, not by the response model); the
 * frontend reads it as `FlowDefinition`.
 */

import type {
  DraftRevisionPage,
  EditLock,
  FlowRollup,
  FlowVersionDetail,
  FlowVersionPage,
  PublishStatus,
  RunDefinition,
  StudioFlow,
  StudioFlowPage,
  TriggerHealth,
  PromotionGate,
  AgentDrift,
} from './flows';
import type { Conforms, StudioSchema } from './studio-contract';

export const flowsContract: true[] = [
  true satisfies Conforms<StudioSchema<'StudioFlowPage'>, StudioFlowPage>,
  true satisfies Conforms<StudioSchema<'StudioFlowOut'>, StudioFlow, 'definition'>,
  true satisfies Conforms<StudioSchema<'FlowRollup'>, FlowRollup>,
  true satisfies Conforms<StudioSchema<'FlowVersionPage'>, FlowVersionPage>,
  true satisfies Conforms<StudioSchema<'FlowVersionDetailOut'>, FlowVersionDetail, 'definition'>,
  true satisfies Conforms<StudioSchema<'EditLockOut'>, EditLock>,
  true satisfies Conforms<StudioSchema<'PublishStatusOut'>, PublishStatus>,
  true satisfies Conforms<StudioSchema<'TriggerHealthPage'>['items'][number], TriggerHealth>,
  true satisfies Conforms<StudioSchema<'DraftRevisionPage'>, DraftRevisionPage>,
  true satisfies Conforms<StudioSchema<'RunDefinitionOut'>, RunDefinition, 'definition'>,
  true satisfies Conforms<StudioSchema<'AgentDriftListOut'>['items'][number], AgentDrift>,
  true satisfies Conforms<StudioSchema<'PromotionGatePage'>['items'][number], PromotionGate>,
];
