/**
 * Built-in tools: first-party tools an agent or crew
 * member switches on, with no MCP server or code to set up. Rendered above the
 * attached Tools by `AgentConfigSections` and in the crew member panel, so both
 * surfaces read the same.
 *
 * A switch, not a picker row: there is nothing to attach, only a capability to
 * allow. One compact line per tool (icon, name, switch); each one's
 * description is its tooltip. `web_search` needs a search key in the workspace; until one exists its
 * switch is off and disabled, with a link that sets one up — unless it is
 * already on, which stays switchable off. `http_request` is the one tool that
 * acts, so switching it on reveals the same "without asking" opt-out a
 * side-effecting attached tool has. `code_run` needs an admin to allow
 * running code in the workspace first, and switching it on reveals its own
 * approval mode rather than that opt-out.
 */

import { useQuery } from '@tanstack/react-query';
import { Blocks } from 'lucide-react';
import { Link, useLocation } from 'react-router';

import {
  listBuiltinToolStatus,
  type BuiltinToolStatus,
  type CodeRunApproval,
} from '../../lib/api/agents';
import {
  BUILTIN_TOOLS,
  CODE_RUN_APPROVALS,
  DEFAULT_CODE_RUN_APPROVAL,
} from '../../lib/builtin-tools';
import { cn } from '../../lib/ui/utils';
import {
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Switch,
} from '../ui';

export interface BuiltinToolRowsProps {
  /** The switched-on ids. */
  enabled: string[];
  /** Sparse-truthy approval opt-outs, keyed by id. */
  allowAutonomous: Record<string, boolean>;
  onToggle: (id: string) => void;
  onAllowAutonomous: (id: string, allowed: boolean) => void;
  /** `code_run`'s approval mode. */
  codeRunApproval?: CodeRunApproval;
  onCodeRunApproval?: (approval: CodeRunApproval) => void;
  disabled?: boolean;
  /** Inner spacing — the page `Section` frames its body and the rows used to
   *  pad themselves; the crew panels' cards do not frame it. */
  className?: string;
}

export interface BuiltinToolsSectionProps extends BuiltinToolRowsProps {
  density?: 'page' | 'compact';
  anchorId?: string;
}

/** What both the agent editor and the member panel say under the rows. */
export const BUILTIN_TOOLS_FOOTNOTE =
  'Once an agent has read a web page or search result, anything it does after that waits ' +
  'for your approval, even in a test chat. Changes apply when you save.';

export function BuiltinToolsSection({
  density = 'page',
  anchorId,
  ...rows
}: BuiltinToolsSectionProps) {
  return (
    <Section
      title="Built-in tools"
      icon={Blocks}
      description="Ready to use, with nothing to connect. Switch on what this agent may do."
      anchorId={anchorId}
      density={density}
      footnote={<span>{BUILTIN_TOOLS_FOOTNOTE}</span>}
    >
      <BuiltinToolRows {...rows} className="px-4 py-1" />
    </Section>
  );
}

/** The switch rows alone, for a surface with its own section chrome. */
export function BuiltinToolRows({
  enabled,
  allowAutonomous,
  onToggle,
  onAllowAutonomous,
  codeRunApproval = DEFAULT_CODE_RUN_APPROVAL,
  onCodeRunApproval,
  disabled = false,
  className,
}: BuiltinToolRowsProps) {
  const location = useLocation();
  const status = useQuery({
    queryKey: ['agents', 'builtin-tools'],
    queryFn: listBuiltinToolStatus,
    staleTime: 60_000,
  });
  // A list, or nothing: a failed or odd response leaves every switch usable
  // and the server's save-time check as the backstop.
  const rows: BuiltinToolStatus[] = Array.isArray(status.data) ? status.data : [];
  const byId = new Map<string, BuiltinToolStatus>(rows.map((row) => [row.id, row]));
  const setup: Record<string, { href: string; label: string }> = {
    web_search: {
      href: `/credentials/new?type=tavily&name=Tavily&return_to=${encodeURIComponent(
        location.pathname,
      )}`,
      label: 'Set up web search',
    },
    code_run: { href: '/settings/code', label: 'Open settings' },
  };

  return (
    <div className={cn('flex flex-col divide-y divide-line', className)}>
      {/* One tight line per tool — icon, name, switch. The section used to
          spend a full two-line row with an icon tile on each; what a tool does
          is now its tooltip, and only what it *needs* (a setup link) stays
          on the line. */}
      {BUILTIN_TOOLS.map((tool) => {
        const on = enabled.includes(tool.id);
        const row = byId.get(tool.id);
        // Unknown until the status loads: assume available rather than
        // flash every switch disabled.
        const blocked = !(row?.available ?? true) && !on;
        const Icon = tool.icon;
        return (
          <div key={tool.id}>
            <div className="flex min-h-10 items-center gap-2.5 py-1.5" title={tool.description}>
              <Icon
                aria-hidden
                size={16}
                strokeWidth={2}
                className={cn('shrink-0', on ? 'text-brand' : 'text-ink-3')}
              />
              <span className="min-w-0 flex-1 truncate text-sm">
                <span className={cn('font-medium', blocked ? 'text-ink-3' : 'text-ink')}>
                  {tool.label}
                </span>
                {blocked && (
                  <span className="text-xs text-ink-3">
                    {' '}
                    <span className="sr-only">{row?.hint ?? 'Not available here.'}</span>
                    {setup[tool.id] && (
                      <Link
                        to={setup[tool.id].href}
                        title={row?.hint ?? undefined}
                        className="ml-1 font-semibold text-brand-ink hover:underline"
                      >
                        {setup[tool.id].label}
                      </Link>
                    )}
                  </span>
                )}
              </span>
              <Switch
                checked={on}
                disabled={disabled || blocked}
                onCheckedChange={() => onToggle(tool.id)}
                aria-label={`${tool.label}: let this agent use ${tool.id}`}
              />
            </div>
            {/* A tool's own option sits under it, only while it is on. */}
            {tool.sideEffecting && on && (
              <div className="flex min-h-9 items-center gap-2.5 pb-1.5 pl-[26px]">
                <span
                  className="min-w-0 flex-1 truncate text-xs text-ink-2"
                  title="Sends requests without stopping for your approval on chat and webhook runs."
                >
                  Without asking
                </span>
                <Switch
                  checked={Boolean(allowAutonomous[tool.id])}
                  disabled={disabled}
                  onCheckedChange={(checked) => onAllowAutonomous(tool.id, checked)}
                  aria-label={`Let this agent use ${tool.id} without asking`}
                  title="Applies when you save"
                />
              </div>
            )}
            {tool.id === 'code_run' && on && (
              <div className="flex min-h-9 items-center gap-2.5 pb-1.5 pl-[26px]">
                <span
                  className="min-w-0 flex-1 truncate text-xs text-ink-2"
                  title="Before running code, wait for your approval: after the agent reads the web, every time, or never."
                >
                  Ask first
                </span>
                <Select
                  value={codeRunApproval}
                  disabled={disabled || !onCodeRunApproval}
                  onValueChange={(value) => onCodeRunApproval?.(value as CodeRunApproval)}
                >
                  <SelectTrigger aria-label="When code_run asks first" className="h-8 w-52">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {CODE_RUN_APPROVALS.map((option) => (
                      <SelectItem key={option.value} value={option.value}>
                        {option.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
