/**
 * /model-collections/:id — one collection: what it is called, and the ordered
 * list of models it resolves to.
 *
 * **The order is the whole record.** Position 0 is the default; everything
 * after it is failover, tried in order. There is no "default" switch, because
 * a second place to say which model wins is a second place for it to disagree
 * with the list — so "Make default" moves a row to the top and nothing else.
 *
 * The slug is shown and disabled. It is what agents and published workflow
 * steps store, and a rename that moved it would break every one of them
 * silently — flow definitions are opaque JSON, so nothing could even warn.
 *
 * Non-chat collections grey everything past the head: failing over between
 * embedding models produces vectors in an unrelated space, and the query side
 * has no drift guard, so it would return plausible nonsense that nothing
 * reports. The rows stay — they are spares you promote by hand.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Layers, ListOrdered, MoreHorizontal, Star, Tag, Trash2, X } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router';

import { Badge, Button, Combobox, ConfirmDialog, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, Field, Identifier, IdentityTile, Input, MetaBar, Menu, MenuContent, MenuItem, MenuTrigger, Notice, PageHeader, Row, RowList, Section, Skeleton, StickyActionBar, Textarea, useToast } from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import {
  cascades,
  deleteModelCollection,
  invalidateModelData,
  listModelCollections,
  setCollectionMembers,
  updateModelCollection,
  type ModelCollectionMember,
} from '../../lib/api/model-collections';
import { listModelProfiles, modalityLabel, type ModelProfile } from '../../lib/api/models';
import { ModelCollectionRail } from './ModelCollectionRail';

export function ModelCollectionDetailPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const collections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
  });
  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });

  const collection = collections.data?.items.find((entry) => entry.id === id);

  /* Local drafts, `null` while untouched. Reflecting the server value until the
     user types is what lets a background refetch land without overwriting an
     edit in progress. */
  const [name, setName] = useState<string | null>(null);
  const [description, setDescription] = useState<string | null>(null);
  const [order, setOrder] = useState<string[] | null>(null);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const savedOrder = useMemo(
    () => (collection?.members ?? []).map((member) => member.profile_id),
    [collection],
  );
  const currentOrder = order ?? savedOrder;
  const currentName = name ?? collection?.name ?? '';
  const currentDescription = description ?? collection?.description ?? '';

  const dirty =
    collection !== undefined &&
    (currentName.trim() !== collection.name ||
      currentDescription !== collection.description ||
      currentOrder.join(',') !== savedOrder.join(','));

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'Model Collection', icon: Layers, back: '/model-collections' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard your changes to this collection?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  const save = useMutation({
    mutationFn: async () => {
      if (!collection) return;
      if (
        currentName.trim() !== collection.name ||
        currentDescription !== collection.description
      ) {
        await updateModelCollection(collection.id, {
          name: currentName.trim(),
          description: currentDescription,
        });
      }
      // Order last: a failed rename should not leave the list rewritten.
      if (currentOrder.join(',') !== savedOrder.join(',')) {
        await setCollectionMembers(collection.id, currentOrder);
      }
    },
    onSuccess: () => {
      setName(null);
      setDescription(null);
      setOrder(null);
      invalidateModelData(queryClient);
      toast('Saved.', 'success');
    },
    onError: () => toast('Couldn’t save this collection.', 'error'),
  });

  const remove = useMutation({
    mutationFn: () => deleteModelCollection(id, true),
    onSuccess: () => {
      invalidateModelData(queryClient);
      toast(`Deleted “${collection?.name ?? 'collection'}”.`, 'success');
      navigate('/model-collections', { replace: true });
    },
    onError: () => toast('Couldn’t delete this collection.', 'error'),
  });

  if (collections.isLoading) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <Skeleton className="h-9 w-64" />
          <div className={DETAIL_GRID}>
            <div className={DETAIL_COLUMN}>
              <Skeleton className="h-48 w-full" />
              <Skeleton className="h-64 w-full" />
            </div>
            <div className={DETAIL_RAIL_SCROLLING}>
              <Skeleton className="h-40 w-full" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (collections.isError || !collection) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this collection.</p>
        <Button variant="ghost" onClick={() => navigate('/model-collections')}>
          Back to collections
        </Button>
      </div>
    );
  }

  const byId = new Map((profiles.data?.items ?? []).map((profile) => [profile.id, profile]));
  const rows = currentOrder.map((profileId) => ({
    profileId,
    profile: byId.get(profileId),
    saved: collection.members.find((member) => member.profile_id === profileId),
  }));

  /* Only profiles of the collection's own modality can join — the server
     refuses the rest with `modality_mismatch`, and offering them here would be
     offering a save that cannot succeed. */
  const available = (profiles.data?.items ?? []).filter(
    (profile) => profile.modality === collection.modality && !currentOrder.includes(profile.id),
  );

  const move = (from: number, to: number) => {
    if (to < 0 || to >= currentOrder.length) return;
    const next = [...currentOrder];
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    setOrder(next);
  };

  const cascading = cascades(collection);

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{
            to: '/model-collections',
            label: 'Model collections',
            onClick: guardLeave ?? undefined,
          }}
          eyebrow={
            <MetaBar
              items={[
                <Identifier key="slug">{collection.slug}</Identifier>,
                modalityLabel(collection.modality),
                collection.members.length === 0
                  ? 'No models'
                  : `${collection.members.length} model${
                      collection.members.length === 1 ? '' : 's'
                    }`,
                ...(collection.builtin ? ['Predefined'] : []),
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={collection.id} label={collection.name} />
              {collection.name}
            </span>
          }
          lede={
            collection.description || <span className="text-ink-3 italic">No description yet</span>
          }
          actions={
            <>
              <Menu>
                <MenuTrigger aria-label={`More actions for ${collection.name}`}>
                  <MoreHorizontal size={15} aria-hidden />
                </MenuTrigger>
                <MenuContent>
                  <MenuItem
                    danger
                    disabled={collection.builtin !== null || remove.isPending}
                    icon={<Trash2 className="h-4 w-4" aria-hidden />}
                    onSelect={() => setConfirmingDelete(true)}
                  >
                    {collection.builtin ? 'Predefined — can’t delete' : 'Delete collection'}
                  </MenuItem>
                </MenuContent>
              </Menu>
              <Button
                disabled={!dirty || currentName.trim() === '' || save.isPending}
                onClick={() => save.mutate()}
              >
                {save.isPending ? 'Saving…' : 'Save changes'}
              </Button>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {profiles.isError && (
              <Notice tone="warn" title="Couldn’t load your model profiles">
                The list below can’t be changed until they load. Refresh to try again.
              </Notice>
            )}

            <Section
              density="page"
              icon={Tag}
              title="Identity"
              description="The name is a label you can change whenever you like. The identifier under it is what agents and workflow steps actually store, so it is fixed."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field
                  htmlFor="collection-name"
                  label="Name"
                  hint="Shown wherever this collection appears."
                >
                  {(field) => (
                    <Input
                      {...field}
                      value={currentName}
                      onChange={(event) => setName(event.target.value)}
                    />
                  )}
                </Field>
                <Field
                  htmlFor="collection-slug"
                  label="Identifier"
                  hint="Fixed — agents and steps refer to it."
                >
                  {(field) => (
                    <Input {...field} className="font-mono" value={collection.slug} disabled />
                  )}
                </Field>
                <Field
                  htmlFor="collection-description"
                  label="What is it for?"
                  hint="Optional — one line, so the next person knows when to reach for it."
                >
                  {(field) => (
                    <Textarea
                      {...field}
                      rows={2}
                      value={currentDescription}
                      onChange={(event) => setDescription(event.target.value)}
                    />
                  )}
                </Field>
              </div>
            </Section>

            <Section
              density="page"
              icon={ListOrdered}
              title="Models"
              count={rows.length > 0 ? <>· {rows.length}</> : undefined}
              description={
                cascading
                  ? 'Tried in order: the first one runs, and a failure moves to the next. The top of the list is this collection’s default.'
                  : `Only the top model is used. ${modalityLabel(
                      collection.modality,
                    )} can’t fail over — a second model would produce results in an unrelated space, and nothing downstream would report it. The rest are spares you promote by hand.`
              }
            >
              {rows.length === 0 ? (
                <div className="p-5 text-sm text-ink-2">
                  <p>
                    This collection is empty, so nothing can select it — an agent or step naming it
                    would fall back to the workspace default instead.
                  </p>
                  <p className="mt-1 text-ink-3">Add a model below to make it usable.</p>
                </div>
              ) : (
                <RowList>
                  {rows.map((row, index) => {
                    const label = row.profile?.name ?? row.saved?.name ?? 'Unknown model';
                    const inactive = !cascading && index > 0;
                    return (
                      <Row
                        key={row.profileId}
                        className={inactive ? 'opacity-60' : undefined}
                        title={
                          <span className="flex items-center gap-2">
                            <span className="tabular-nums text-ink-3">{index + 1}</span>
                            <span className="truncate">{label}</span>
                          </span>
                        }
                        meta={
                          inactive
                            ? 'Not used — embeddings can’t fail over'
                            : describeProfile(row.profile, row.saved)
                        }
                        badge={
                          index === 0 ? (
                            <Badge tone="brand">Default</Badge>
                          ) : cascading ? (
                            <Badge tone="neutral">Backup {index}</Badge>
                          ) : (
                            <Badge tone="neutral">Spare</Badge>
                          )
                        }
                        actions={
                          <span className="flex items-center gap-1">
                            <Button
                              variant="icon"
                              size="sm"
                              aria-label={`Make ${label} the default`}
                              disabled={index === 0}
                              onClick={() => move(index, 0)}
                            >
                              <Star className="h-4 w-4" aria-hidden />
                            </Button>
                            <Button
                              variant="icon"
                              size="sm"
                              aria-label={`Move ${label} up`}
                              disabled={index === 0}
                              onClick={() => move(index, index - 1)}
                            >
                              <ArrowUp className="h-4 w-4" aria-hidden />
                            </Button>
                            <Button
                              variant="icon"
                              size="sm"
                              aria-label={`Move ${label} down`}
                              disabled={index === rows.length - 1}
                              onClick={() => move(index, index + 1)}
                            >
                              <ArrowDown className="h-4 w-4" aria-hidden />
                            </Button>
                            <Button
                              variant="icon"
                              size="sm"
                              aria-label={`Remove ${label}`}
                              onClick={() =>
                                setOrder(currentOrder.filter((entry) => entry !== row.profileId))
                              }
                            >
                              <X className="h-4 w-4" aria-hidden />
                            </Button>
                          </span>
                        }
                      />
                    );
                  })}
                </RowList>
              )}

              <div className="border-t border-line p-5">
                <Field
                  htmlFor="collection-add-model"
                  label="Add a model"
                  hint={
                    available.length === 0
                      ? `Every ${modalityLabel(
                          collection.modality,
                        ).toLowerCase()} model you have is already in this collection.`
                      : `Only ${modalityLabel(
                          collection.modality,
                        ).toLowerCase()} models can join — that is what this collection is for.`
                  }
                >
                  <Combobox
                    id="collection-add-model"
                    value=""
                    allowCustom={false}
                    disabled={available.length === 0}
                    placeholder="Choose a model…"
                    aria-label="Add a model to this collection"
                    options={available.map((profile) => ({
                      value: profile.id,
                      label: profile.name,
                      hint: `${profile.provider} · ${profile.model}`,
                    }))}
                    onChange={(profileId) => {
                      if (profileId) setOrder([...currentOrder, profileId]);
                    }}
                  />
                </Field>
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <ModelCollectionRail collection={collection} />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          <span>
            You have unsaved changes.
            {currentName.trim() === '' && ' Give the collection a name before saving.'}
            {save.isError && ' Saving failed — try again.'}
          </span>
        }
        actions={
          <Button
            variant="ghost"
            onClick={() => {
              setName(null);
              setDescription(null);
              setOrder(null);
            }}
          >
            Discard
          </Button>
        }
      />

      <ConfirmDialog
        isOpen={confirmingDelete}
        onClose={() => setConfirmingDelete(false)}
        onConfirm={() => {
          setConfirmingDelete(false);
          remove.mutate();
        }}
        title={`Delete “${collection.name}”?`}
        description={`${
          collection.used_by_agents === 0
            ? 'No agent uses it.'
            : `${collection.used_by_agents} agent${
                collection.used_by_agents === 1 ? '' : 's'
              } use it.`
        } Workflow steps may name it too — those can’t be counted. Anything still pointing here falls back to the workspace default.`}
        confirmLabel="Delete"
        danger
        requireTypedConfirmation={collection.used_by_agents > 0 ? collection.name : undefined}
        isConfirming={remove.isPending}
      />
    </div>
  );
}

/** What the row says under the model's name. Falls back to the membership row's
 *  own copy of the name when the profiles query has not landed — and to nothing
 *  at all rather than inventing a provider it does not know. */
function describeProfile(
  profile: ModelProfile | undefined,
  saved: ModelCollectionMember | undefined,
): string | undefined {
  const provider = profile?.provider ?? saved?.provider;
  const model = profile?.model ?? saved?.model;
  return provider && model ? `${provider} · ${model}` : undefined;
}
