import type { ParamField } from '../types';

/** One-line hints for the panel — the manifest description stays for tooltips
 *  and docs; the inspector shows only what fits beside the control. */
const SHORT_HINTS: Record<string, string> = {
  agent_id: 'Its instructions, skills & model define the call.',
  dry_run: 'Emit the input as output — no model call.',
  max_tool_calls: 'Read-only calls before it must answer.',
  model_tier: "Override the agent's tier for this step only.",
  timeout_s: 'Seconds to wait; 0 waits forever.',
  on_timeout: 'Silence rejects by default.',
};

export function shortFieldHint(field: ParamField): string | null {
  return SHORT_HINTS[field.name] ?? null;
}

/** Setup params that belong in the compact settings card, not as full blocks. */
export function isSettingsListField(
  field: ParamField,
  nodeType?: string,
  siblings: readonly ParamField[] = [],
): boolean {
  if (nodeType === 'tamtree.knowledge_search' && field.name === 'alpha') return false;
  // Approval gate: timeout policy reads as one compact card (Wait for + If
  // nobody answers), not a full-width dropdown under an uppercase micro-label.
  if (nodeType === 'tamtree.approval' && field.name === 'on_timeout') return true;
  // Crew lead: each policy sits beside the limit it answers.
  if (
    nodeType === 'tamtree.agent' &&
    (field.name === 'on_max_iterations' || field.name === 'on_human_timeout')
  ) {
    return true;
  }
  if (
    field.name === 'model_tier' &&
    !siblings.some((sibling) => sibling.name === 'model_profile')
  ) {
    return true;
  }
  if (field.type === 'boolean') return true;
  if (field.type === 'number') return true;
  return false;
}

export function partitionSettingsFields(
  fields: ParamField[],
  nodeType?: string,
): {
  primary: ParamField[];
  settings: ParamField[];
} {
  const primary: ParamField[] = [];
  const settings: ParamField[] = [];
  for (const field of fields) {
    if (isSettingsListField(field, nodeType, fields)) settings.push(field);
    else primary.push(field);
  }
  return { primary, settings };
}
