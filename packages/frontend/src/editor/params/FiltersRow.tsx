import { JsonControl } from '../../components/fields/param-fields';
import { FilterBuilder, type FilterMap } from '../../components/knowledge/FilterBuilder';
import type { ParamField } from '../types';
import { PanelField } from './PanelField';

/** The RAG node's `filters` renders as the same key/value builder
 *  the knowledge base's own retrieval card and the playground use, fed by that
 *  KB's real metadata keys.
 *
 *  The JSON editor stays reachable rather than being replaced. A filter is
 *  often the one thing in a flow that *should* come from upstream data —
 *  `{"customer": "{{ steps.lookup.id }}"}` — and a key/value builder cannot
 *  express an expression that produces the whole object. So the two modes are
 *  explicit: an object edits as rows, a string edits as text, and the toggle
 *  says which is which rather than leaving the author to discover that typing a
 *  brace made the rows disappear. */
export function FiltersRow({
  field,
  kbId,
  value,
  onChange,
}: {
  field: ParamField;
  kbId: string | null;
  value: unknown;
  onChange: (name: string, value: unknown) => void;
}) {
  const asExpression = typeof value === 'string';
  const filters =
    !asExpression && value !== null && typeof value === 'object' && !Array.isArray(value)
      ? (value as FilterMap)
      : {};

  return (
    <PanelField
      label={field.label}
      hint={field.description}
      accessory={
        <button
          type="button"
          onClick={() => onChange('filters', asExpression ? {} : '')}
          className="touch-target text-xs font-semibold text-brand-ink hover:underline"
        >
          {asExpression ? 'Use the filter builder' : 'Use an expression'}
        </button>
      }
    >
      {asExpression ? (
        <JsonControl field={field} value={value} onChange={(next) => onChange('filters', next)} />
      ) : (
        <FilterBuilder
          // Remounted per knowledge base: the builder seeds its rows once, and
          // carrying another KB's half-typed keys across the switch would
          // suggest fields this one has never had.
          key={kbId ?? 'no-kb'}
          value={filters}
          onChange={(next) => onChange('filters', next)}
          kbId={kbId}
          idPrefix="node-filter"
        />
      )}
    </PanelField>
  );
}
