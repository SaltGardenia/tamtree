/**
 * Workbench UX: items as a table — one row per item, one column per
 * field anyone emitted. The Output pane's third view beside Records and JSON:
 * Records answers "what is in this item", the table answers "how do these
 * items compare", which is what a step that returns twenty rows from a sheet
 * is asked. Columns are `ItemRecords`' union, so the two views never disagree
 * about which fields exist; a missing field is `—`, a present null `null`.
 */

import { unionColumns } from '../../components/runs/runtree/ItemRecords';
import { Table, Td, Th, Tr } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import type { PinnedItem } from '../types';

/** Rows past this go to the run page; a drawer table is a glance. */
const ROWS_MAX = 100;

function cellText(value: unknown): string {
  if (value === null) return 'null';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function ItemTable({ items, label }: { items: readonly PinnedItem[]; label: string }) {
  const columns = unionColumns(items);
  const rows = items.slice(0, ROWS_MAX);
  return (
    <div className="overflow-auto rounded-btn border border-line-2 bg-surface" data-testid="item-table">
      {/* The system's dense table (page conformance: no hand-rolled table).
          Field names keep their own case: "Title" is data, not a caption. */}
      <Table dense aria-label={label}>
        <thead className="sticky top-0">
          <Tr>
            <Th numeric>#</Th>
            {columns.map((column) => (
              <Th key={column} className="font-mono normal-case tracking-normal text-ink-2">
                {column}
              </Th>
            ))}
          </Tr>
        </thead>
        <tbody>
          {rows.map((item, index) => (
            <Tr key={index} className="hover:bg-surface-2">
              <Td numeric className="px-2 text-ink-3">
                {index + 1}
              </Td>
              {columns.map((column) => {
                const has = item.json && column in item.json;
                const text = has ? cellText(item.json[column]) : '—';
                return (
                  <Td
                    key={column}
                    title={has ? text : 'Not on this item'}
                    className={cn('max-w-[220px] truncate px-2 font-mono', has ? 'text-ink' : 'text-ink-3')}
                  >
                    {text}
                  </Td>
                );
              })}
            </Tr>
          ))}
        </tbody>
      </Table>
      {items.length > ROWS_MAX && (
        <p className="border-t border-line px-2 py-1.5 text-xs text-ink-3">
          Showing the first {ROWS_MAX} of {items.length}.
        </p>
      )}
    </div>
  );
}
