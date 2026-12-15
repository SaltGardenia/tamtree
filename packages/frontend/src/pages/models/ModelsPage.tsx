/**
 * /models — the model profiles page: every AI model the workspace
 * can use, in plain language. Pick the workspace default, remove ones you no
 * longer need, and open one to change or test it.
 *
 * Add and edit both leave this page. There used to be one bordered box above
 * the table serving as both: pressing Edit on a row loaded it into the *create*
 * form, so the form's meaning depended on state the row could not show, the
 * primary flipped between "Add model" and "Cancel", and nothing here had a URL.
 * They are `/models/new` and `/models/:id` now, and Test connection went with
 * them — a probe result belongs beside the profile it measured, not in a cell
 * that clears on the next render.
 *
 * Keys are still write-only: this page only ever shows "Key saved".
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MoreVertical, Plus, SquarePen, Star, Trash2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router';

import {
  Button,
  ConfirmDialog,
  EmptyState,
  IdentityTile,
  LIST_PAGE_FRAME,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  PageHeader,
  SortableTh,
  Table,
  TableFrame,
  TableSkeleton,
  Td,
  TdDate,
  TdTitle,
  Th,
  Tr,
  useToast,
} from '../../components/ui';
import { byKey, byNameThenId, timeValue, type SortValue } from '../../lib/ui/compare';
import { type ListStateSchema, useListState } from '../../lib/ui/list-state';
import { providerLabel } from '../../lib/model-providers';
import {
  deleteModelProfile,
  listModelProfiles,
  modalityLabel,
  updateModelProfile,
  type ModelProfile,
} from '../../lib/api/models';

type SortKey = 'name' | 'model' | 'for' | 'updated';

/** Sort only: the page has no search or filters. In the URL like every list. */
const LIST_SCHEMA: ListStateSchema<SortKey, never> = {
  sort: {
    keys: { name: 'asc', model: 'asc', for: 'asc', updated: 'desc' },
    default: { key: 'name', direction: 'asc' },
  },
  filters: {},
};

export function ModelsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const [deleting, setDeleting] = useState<ModelProfile | null>(null);
  const { sort, toggleSort } = useListState('models', LIST_SCHEMA);
  const rows = useMemo(() => {
    const accessor = (profile: ModelProfile): SortValue => {
      switch (sort.key) {
        case 'name':
          return profile.name;
        case 'model':
          return `${providerLabel(profile.provider)} · ${profile.model}`;
        case 'for':
          return modalityLabel(profile.modality);
        case 'updated':
          return timeValue(profile.updated_at);
      }
    };
    return [...(profiles.data?.items ?? [])].sort(byKey(accessor, sort.direction, byNameThenId));
  }, [profiles.data, sort]);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['model-profiles'] });
    void queryClient.invalidateQueries({ queryKey: ['models'] });
  };

  const setDefault = useMutation({
    mutationFn: ({ id, isDefault }: { id: string; isDefault: boolean }) =>
      updateModelProfile(id, { is_default: isDefault }),
    onSuccess: invalidate,
    onError: () => toast('Could not change the workspace default.', 'error'),
  });

  const remove = useMutation({
    mutationFn: (id: string) => deleteModelProfile(id),
    onSuccess: () => {
      invalidate();
      setDeleting(null);
      toast('Model removed.', 'success');
    },
    onError: () => toast('Could not remove this model.', 'error'),
  });

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Models"
        lede="The AI models your workflows and agents can use."
        docs="user-guide/models/add-a-model"
        actions={
          <Button
            icon={<Plus className="h-4 w-4" aria-hidden />}
            onClick={() => navigate('/models/new')}
          >
            Add model
          </Button>
        }
      />

      {profiles.isLoading && <TableSkeleton className="mt-6" columns={6} />}
      {profiles.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your models — refresh to try again.
        </p>
      )}

      {profiles.data && profiles.data.items.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No models yet."
          detail="Add a model so your workflows and agents have something to think with."
          action={
            <Button className="mt-4" variant="secondary" onClick={() => navigate('/models/new')}>
              Add your first model
            </Button>
          }
        />
      )}

      {profiles.data && profiles.data.items.length > 0 && (
        <TableFrame className="mt-6" label="Models">
          <Table>
            <thead>
              <Tr>
                <SortableTh label="Name" sortKey="name" sort={sort} onSort={toggleSort} />
                <SortableTh label="Model" sortKey="model" sort={sort} onSort={toggleSort} />
                <SortableTh fit label="For" sortKey="for" sort={sort} onSort={toggleSort} />
                <Th fit>Key</Th>
                <Th fit>Default</Th>
                <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={toggleSort} />
                <Th fit aria-label="Actions" />
              </Tr>
            </thead>
            <tbody>
              {rows.map((profile: ModelProfile) => (
                <Tr
                  key={profile.id}
                  interactive
                  onClick={() => navigate(`/models/${profile.id}`)}
                >
                  {/* The common table row (Agents, Flows): hued tile + name,
                      the whole row opens the record, quiet words rather than a
                      badge on every row, and the ⋯ menu for the rest. */}
                  <TdTitle>
                    <span className="flex items-center gap-2.5">
                      <IdentityTile id={profile.id} label={profile.name} size="sm" />
                      <Link
                        to={`/models/${profile.id}`}
                        className="truncate"
                        onClick={(event) => event.stopPropagation()}
                      >
                        {profile.name}
                      </Link>
                    </span>
                  </TdTitle>
                  <Td className="text-ink-2">
                    {providerLabel(profile.provider)} · {profile.model}
                  </Td>
                  <Td fit className="text-ink-2">
                    {modalityLabel(profile.modality)}
                  </Td>
                  <Td fit className={profile.has_credential ? 'text-ink-2' : 'text-ink-3'}>
                    {profile.has_credential ? 'Key saved' : 'No key'}
                  </Td>
                  <Td fit className="text-ink-2">
                    {profile.is_default ? 'Default' : <span className="text-ink-3">—</span>}
                  </Td>
                  <TdDate iso={profile.updated_at} />
                  <Td fit numeric onClick={(event) => event.stopPropagation()}>
                    <ModelActionsMenu
                      profile={profile}
                      busy={setDefault.isPending || remove.isPending}
                      onOpen={() => navigate(`/models/${profile.id}`)}
                      onToggleDefault={() =>
                        setDefault.mutate({ id: profile.id, isDefault: !profile.is_default })
                      }
                      onRemove={() => setDeleting(profile)}
                    />
                  </Td>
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
        title={deleting ? `Remove “${deleting.name}”?` : 'Remove this model?'}
        description="Anything still pointing at this profile falls back to the workspace default. The stored key is deleted with it."
        confirmLabel="Remove model"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

/** The row's ⋯ menu: the same shape as every other listing's (Open, state
 *  toggles, separator, the destructive item last and confirmed). */
function ModelActionsMenu({
  profile,
  busy,
  onOpen,
  onToggleDefault,
  onRemove,
}: {
  profile: ModelProfile;
  busy: boolean;
  onOpen: () => void;
  onToggleDefault: () => void;
  onRemove: () => void;
}) {
  return (
    <Menu>
      <MenuTrigger
        aria-label={`Actions for ${profile.name}`}
        className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
      >
        <MoreVertical size={15} aria-hidden />
      </MenuTrigger>
      <MenuContent>
        <MenuItem icon={<SquarePen className="h-4 w-4" aria-hidden />} onSelect={onOpen}>
          Open
        </MenuItem>
        <MenuItem
          icon={<Star className="h-4 w-4" aria-hidden />}
          disabled={busy}
          onSelect={onToggleDefault}
        >
          {profile.is_default ? 'Stop using by default' : 'Use by default'}
        </MenuItem>
        <MenuSeparator />
        <MenuItem
          danger
          disabled={busy}
          icon={<Trash2 className="h-4 w-4" aria-hidden />}
          onSelect={onRemove}
        >
          Remove model
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
