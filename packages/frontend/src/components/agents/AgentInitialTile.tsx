/**
 * A thin wrapper over `IdentityTile`. The
 * tile no longer turns amber for `agentAttentionTone`: the card's edge and
 * "needs review" chip, and the table's first-cell tone, carry the warning,
 * and the tile keeps the agent's own colour (the common card).
 *
 * Shared by the listing (cards + table) and the agent detail page header so
 * the same agent reads the same everywhere. Hued monogram like every other
 * list (replacing the earlier neutral initial). A
 * user-chosen avatar can replace it later.
 */

import type { Agent } from '../../lib/api/agents';
import { IdentityTile } from '../ui';

export function AgentInitialTile({
  agent,
  size,
  className,
}: {
  agent: Agent;
  size?: 'md' | 'sm';
  className?: string;
}) {
  return (
    <IdentityTile
      id={agent.id}
      label={agent.name}
      size={size}
      className={className}
    />
  );
}
