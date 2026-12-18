/**
 * /personas — voice and brand profiles: reusable tone, style, and
 * language rules agents can attach.
 *
 * Add and edit both leave this page now. The primary used to toggle a bordered
 * box above the table — an eight-row textarea and the collection it was about
 * sharing one scroll, a form whose only heading was the page's, and no route to
 * link anyone to. Editing did not exist at all: the row offered Remove, so
 * fixing a word in a voice profile meant deleting it and retyping the rest,
 * which also threw away the version count. Both are pages: `/personas/new` and
 * `/personas/:id`.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, SquarePen, Trash2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router';

import {
  Button,
  ConfirmDialog,
  EmptyState,
  LIST_PAGE_FRAME,
  PageHeader,
  RowActionButton,
  RowActions,
  SortableTh,
  Table,
  TableFrame,
  TableSkeleton,
  Td,
  TdTitle,
  Th,
  Tr,
  useToast,
  TdDate,
} from '../../components/ui';
import { byKey, byNameThenId, timeValue, type SortValue } from '../../lib/ui/compare';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import { deletePersona, listPersonas, type Persona } from '../../lib/api/personas';

type SortKey = 'name' | 'version' | 'updated';

/** Sort only: the page has no search or filters. In the URL like every list. */
const LIST_SCHEMA: ListStateSchema<SortKey, never> = {
  sort: {
    keys: { name: 'asc', version: 'desc', updated: 'desc' },
    default: { key: 'name', direction: 'asc' },
  },
  filters: {},
};

export function PersonasPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const personas = useQuery({ queryKey: ['personas'], queryFn: listPersonas });
  const [deleting, setDeleting] = useState<Persona | null>(null);
  const { sort, toggleSort } = useListState('personas', LIST_SCHEMA);
  const rows = useMemo(() => {
    const accessor = (persona: Persona): SortValue => {
      switch (sort.key) {
        case 'name':
          return persona.name;
        case 'version':
          return persona.version;
        case 'updated':
          return timeValue(persona.updated_at);
      }
    };
    return [...(personas.data?.items ?? [])].sort(byKey(accessor, sort.direction, byNameThenId));
  }, [personas.data, sort]);

  const remove = useMutation({
    mutationFn: (id: string) => deletePersona(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['personas'] });
      setDeleting(null);
      toast('Persona deleted.', 'success');
    },
    onError: () => toast('Could not delete this persona.', 'error'),
  });

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Personas"
        lede="Voice and brand profiles your agents can speak in."
        docs="user-guide/agents-and-ai/personas-and-policies"
        actions={
          <Button
            icon={<Plus className="h-4 w-4" aria-hidden />}
            onClick={() => navigate('/personas/new')}
          >
            Add persona
          </Button>
        }
      />

      {personas.isLoading && <TableSkeleton className="mt-6" columns={4} />}
      {personas.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your personas — refresh to try again.
        </p>
      )}

      {personas.data && personas.data.items.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No personas yet."
          detail="Add a persona so your agents speak with a consistent voice."
          action={
            <Button className="mt-4" variant="secondary" onClick={() => navigate('/personas/new')}>
              Add your first persona
            </Button>
          }
        />
      )}

      {personas.data && personas.data.items.length > 0 && (
        <TableFrame className="mt-6">
          <Table>
            <thead>
              <Tr>
                <SortableTh label="Name" sortKey="name" sort={sort} onSort={toggleSort} />
                <SortableTh fit label="Version" sortKey="version" sort={sort} onSort={toggleSort} />
                <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={toggleSort} />
                <Th fit aria-label="Actions" />
              </Tr>
            </thead>
            <tbody>
              {rows.map((persona: Persona) => (
                <Tr key={persona.id}>
                  {/* The name is the way in, the way every other listing opens
                      its record — the row action beside it is the one that
                      leaves rather than the one that edits. */}
                  <TdTitle>
                    <Link to={`/personas/${persona.id}`} className="hover:underline">
                      {persona.name}
                    </Link>
                  </TdTitle>
                  <Td fit className="text-ink-2">v{persona.version}</Td>
                  <TdDate iso={persona.updated_at} />
                  <RowActions>
                    <RowActionButton
                      label={`Edit ${persona.name}`}
                      icon={<SquarePen size={15} aria-hidden />}
                      onClick={() => navigate(`/personas/${persona.id}`)}
                    />
                    <RowActionButton
                      danger
                      label={`Remove ${persona.name}`}
                      icon={<Trash2 size={15} aria-hidden />}
                      onClick={() => setDeleting(persona)}
                    />
                  </RowActions>
                </Tr>
              ))}
            </tbody>
          </Table>
        </TableFrame>
      )}

      <ConfirmDialog
        isOpen={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && remove.mutate(deleting.id)}
        title={deleting ? `Delete “${deleting.name}”?` : 'Delete this persona?'}
        description="Agents already speaking in this voice fall back to their own instructions. This cannot be undone."
        confirmLabel="Delete persona"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}
