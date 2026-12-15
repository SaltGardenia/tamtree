/**
 * /memories — long-term memory: the durable facts agents remember
 * about the people they talk to. Inspect what's stored, filter by person or
 * text, correct a fact, or remove one. Writes happen automatically (after a
 * conversation, or via the memory.write tool); this screen is the human view.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { SquarePen, Trash2 } from 'lucide-react';
import { useState } from 'react';

import { Button, Input, LIST_PAGE_FRAME, PageHeader, RowActionButton, RowActions, Table, TableFrame, TableSkeleton, Td, Th, Tr, TdDate } from '../components/ui';
import {
  deleteMemory,
  listMemories,
  memoryScopeLabel,
  updateMemory,
  type Memory,
  type MemoryFilters,
} from '../lib/api/memories';
import { cn } from '../lib/ui/utils';

export function MemoriesPage() {
  const queryClient = useQueryClient();
  const [filters, setFilters] = useState<MemoryFilters>({});
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);

  const memories = useQuery({
    queryKey: ['memories', filters],
    queryFn: () => listMemories(filters),
  });

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['memories'] });

  const save = useMutation({
    mutationFn: ({ id, text }: { id: string; text: string }) => updateMemory(id, { text }),
    onSuccess: () => {
      setEditing(null);
      invalidate();
    },
  });

  const remove = useMutation({
    mutationFn: (id: string) => deleteMemory(id),
    onSuccess: invalidate,
  });

  const items = memories.data?.items ?? [];
  const hasFilters = Boolean(filters.scope || filters.scope_key || filters.q);

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Memory"
        lede="The durable facts your agents remember about the people they talk to."
        docs="developer-guide/embed/end-users-and-privacy"
      />

      <div className="mt-6 flex flex-wrap items-center gap-2">
        <Input
          aria-label="Search memory text"
          placeholder="Search facts…"
          className="max-w-xs"
          value={filters.q ?? ''}
          onChange={(event) =>
            setFilters((f) => ({ ...f, q: event.target.value || undefined }))
          }
        />
        <Input
          aria-label="Filter by person or key"
          placeholder="Person / key"
          className="max-w-[14rem]"
          value={filters.scope_key ?? ''}
          onChange={(event) =>
            setFilters((f) => ({ ...f, scope_key: event.target.value || undefined }))
          }
        />
        {hasFilters && (
          <Button variant="ghost" size="sm" onClick={() => setFilters({})}>
            Clear
          </Button>
        )}
      </div>

      {memories.isLoading && <TableSkeleton className="mt-6" columns={5} />}
      {memories.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load memory — refresh to try again.
        </p>
      )}

      {memories.data && items.length === 0 && (
        <div className="mt-6 flex flex-col items-center justify-center rounded border border-dashed border-line-2 bg-surface px-6 py-16 text-center">
          <p className="text-sm text-ink-2">
            {hasFilters ? 'No memory matches those filters.' : 'No memory stored yet.'}
          </p>
          <p className="mt-1 text-xs text-ink-3">
            Agents with long-term memory turned on remember durable facts after each conversation.
          </p>
        </div>
      )}

      {memories.data && items.length > 0 && (
        <TableFrame className="mt-6">
          <Table>
            <thead>
              <Tr>
                <Th fit>Scope</Th>
                <Th>Fact</Th>
                <Th fit>Recall</Th>
                <Th fit>Updated</Th>
                <Th fit aria-label="Actions" />
              </Tr>
            </thead>
            <tbody>
              {items.map((memory: Memory) => (
                <Tr key={memory.id} className="align-top">
                  <Td fit>
                    <div className="font-medium text-ink">{memoryScopeLabel(memory.scope)}</div>
                    <div className="mt-0.5 max-w-[10rem] truncate text-xs text-ink-3">
                      {memory.scope_key}
                    </div>
                  </Td>
                  <Td className="text-ink-2">
                    {editing?.id === memory.id ? (
                      <div className="flex flex-col gap-2">
                        <textarea
                          aria-label="Edit fact"
                          rows={3}
                          value={editing.text}
                          onChange={(event) =>
                            setEditing({ id: memory.id, text: event.target.value })
                          }
                          className={cn(
                            'w-full min-w-[16rem] rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-sm text-ink',
                            'placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand',
                          )}
                        />
                        {save.isError && (
                          <p className="text-xs text-danger-ink">Couldn’t save — try again.</p>
                        )}
                        <div className="flex gap-2">
                          <Button
                            size="sm"
                            disabled={save.isPending || editing.text.trim() === ''}
                            onClick={() =>
                              save.mutate({ id: memory.id, text: editing.text.trim() })
                            }
                          >
                            Save
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>
                            Cancel
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <span className="block max-w-[32rem]">{memory.text}</span>
                    )}
                  </Td>
                  <Td fit>
                    <span
                      className={cn(
                        'inline-flex rounded-full px-2 py-0.5 text-xs font-medium',
                        memory.has_embedding
                          ? 'bg-danger-soft text-danger-ink'
                          : 'bg-neutral-soft text-ink-3',
                      )}
                      title={
                        memory.has_embedding
                          ? 'Searchable by meaning during a conversation.'
                          : 'Stored, but not searchable by meaning (no embedding).'
                      }
                    >
                      {memory.has_embedding ? 'Recall-able' : 'Text only'}
                    </span>
                  </Td>
                  <TdDate iso={memory.updated_at} />
                  <RowActions>
                    {editing?.id !== memory.id && (
                      <RowActionButton
                        label="Edit this memory"
                        icon={<SquarePen size={15} aria-hidden />}
                        onClick={() => setEditing({ id: memory.id, text: memory.text })}
                      />
                    )}
                    <RowActionButton
                      danger
                      label="Remove this memory"
                      icon={<Trash2 size={15} aria-hidden />}
                      loading={remove.isPending && remove.variables === memory.id}
                      disabled={remove.isPending}
                      onClick={() => remove.mutate(memory.id)}
                    />
                  </RowActions>
                </Tr>
              ))}
            </tbody>
          </Table>
        </TableFrame>
      )}
    </div>
  );
}
