/**
 * Second consumer: `McpServerDetailPage`'s Tools section rows —
 * extracted from `ToolsPage`'s `All tools` table, which is the first. Both
 * risk states render as a quiet icon + tooltip, not a pill — keeps the row
 * a single line regardless of column width.
 */

import { Eye, UserCheck } from 'lucide-react';

import { Tooltip } from './tooltip';
import type { Tool } from '../../lib/api/tools';

export function ToolRiskIndicator({ tool }: { tool: Pick<Tool, 'side_effecting'> }) {
  if (!tool.side_effecting) {
    return (
      <Tooltip variant="note" content="Read-only — doesn't change anything.">
        <span tabIndex={0} className="inline-flex items-center gap-1 text-ink-3">
          <Eye size={13} aria-hidden />
          <span className="sr-only">Read-only</span>
        </span>
      </Tooltip>
    );
  }
  return (
    <Tooltip variant="note" content="Asks a person first — on chat and webhook runs. Editor and API runs aren't gated.">
      <span tabIndex={0} className="inline-flex items-center gap-1 text-ink-3">
        <UserCheck size={13} aria-hidden />
        <span className="sr-only">Asks a person first</span>
      </span>
    </Tooltip>
  );
}
