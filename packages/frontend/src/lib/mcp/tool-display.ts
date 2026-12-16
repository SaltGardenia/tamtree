/**
 * Shared presentation helpers for tools — where a tool "comes from" and which
 * source bucket it belongs to. Kept here (not in a page) so the list and the
 * detail drawer render identical chips without a circular import.
 */

import type { Tool } from '../api/tools';

export type ToolSourceKey = 'builtin' | 'mcp' | 'workflow';

/** Which bucket a tool belongs to, derived from the API row (no field invented):
 *  MCP tools carry a server id, workflow tools carry a flow id. */
export function toolSource(tool: Tool): ToolSourceKey {
  if (tool.mcp_server_id) return 'mcp';
  if (tool.flow_id) return 'workflow';
  return 'builtin';
}

export function comesFrom(tool: Tool): string {
  if (tool.mcp_server_id) return `MCP · ${tool.mcp_server_name ?? 'server'}`;
  if (tool.flow_id) return 'Workflow as tool';
  if (tool.kind === 'code') return 'Code';
  return 'Built-in';
}
