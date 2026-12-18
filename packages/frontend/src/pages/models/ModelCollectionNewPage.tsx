/**
 * /model-collections/new — the collection form, before the collection exists.
 *
 * Two of the three fields are permanent, which is why this is a page rather
 * than an inline box on the listing. The **identifier** is derived from the
 * name and then frozen — it is what agents and published workflow steps
 * store, and a flow definition is opaque JSON, so a slug that could move would
 * break references nothing could even warn about. The **purpose** is frozen
 * too: membership is constrained to it, so changing it later would strand every
 * model in the collection.
 *
 * So the form shows the identifier it is about to mint, live, and says it is
 * permanent — which needs more room than a three-field box under a header.
 *
 * Two columns, like the page it becomes: same `DETAIL_GRID`, same rail
 * component, its widgets in the empty state `/model-collections/:id` fills in a
 * second later.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Layers, Tag } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import { Button, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, Field, Identifier, Input, PageHeader, RadioGroup, Section, Textarea, useToast } from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import {
  createModelCollection,
  invalidateModelData,
  type ModelCollection,
} from '../../lib/api/model-collections';
import { MODALITIES, MODALITY_HINT, MODALITY_LABEL, type Modality } from '../../lib/api/models';
import { ModelCollectionRailEmpty } from './ModelCollectionRail';

/**
 * The server's slug derivation, mirrored so the form can show what it is about
 * to mint. Deliberately **not** the authority: the server owns collision
 * suffixes (`-2`, `-3`) and the reserved set, which need the workspace's whole
 * list, so this preview is what you get *if the name is free*. The field says
 * as much rather than promising an exact string.
 */
export function previewSlug(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
    .replace(/-+$/g, '');
  if (slug === '') return 'collection';
  return slug.length > 1 ? slug : `${slug}-collection`;
}

export function ModelCollectionNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [modality, setModality] = useState<Modality>('chat');

  const create = useMutation({
    mutationFn: () =>
      createModelCollection({
        name: name.trim(),
        description: description.trim(),
        modality,
      }),
    onSuccess: (collection: ModelCollection) => {
      invalidateModelData(queryClient);
      toast(`Created “${collection.name}”.`, 'success');
      // `replace`, so Back from the detail page returns to the listing rather
      // than to a create form for a collection that now exists.
      navigate(`/model-collections/${collection.id}`, { replace: true });
    },
    onError: () => toast('Couldn’t create this collection.', 'error'),
  });

  /* Typed-but-unsaved work is still work. `create.isSuccess` gates both guards
     off once the POST lands, or navigating away on success would prompt about
     the very form we just saved. */
  const dirty = !create.isSuccess && (name.trim() !== '' || description.trim() !== '');
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Model Collection', icon: Layers, back: '/model-collections' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this collection?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  const canSave = name.trim() !== '';

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{
            to: '/model-collections',
            label: 'Model collections',
            onClick: guardLeave ?? undefined,
          }}
          title="New model collection"
          lede="A named group of models. Agents and steps use the name, so its models can change freely."
          docs="user-guide/models/add-a-model"
          actions={
            /* Disabled while incomplete rather than absent: a primary that
               materialises once you type is a primary you cannot find before
               you type. */
            <Button disabled={!canSave || create.isPending} onClick={() => create.mutate()}>
              {create.isPending ? 'Creating…' : 'Create collection'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Tag}
              title="Identity"
              description="The name is a label you can change whenever you like. The identifier under it is stamped once and kept forever, because that is what agents and workflow steps store."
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
                      autoFocus
                      placeholder="Cheap and fast"
                      value={name}
                      onChange={(event) => setName(event.target.value)}
                    />
                  )}
                </Field>
                <div>
                  <p className="text-sm text-ink-2">
                    Identifier: <Identifier>{previewSlug(name)}</Identifier>
                  </p>
                  <p className="mt-1 text-xs text-ink-3">
                    Made from the name and then permanent — you can rename the collection later,
                    but not this. If something already holds that identifier, a number is added to
                    the end.
                  </p>
                </div>
                <Field
                  htmlFor="collection-description"
                  label="What is it for?"
                  hint="Optional — one line, so the next person knows when to reach for it."
                >
                  {(field) => (
                    <Textarea
                      {...field}
                      rows={2}
                      placeholder="Drafting and classifying, where the answer doesn’t have to be perfect."
                      value={description}
                      onChange={(event) => setDescription(event.target.value)}
                    />
                  )}
                </Field>
              </div>
            </Section>

            <Section
              density="page"
              icon={Layers}
              title="Purpose"
              description="What kind of model this collection holds. Only models of the matching kind can join it, and this cannot be changed later — a collection that switched purpose would strand everything already in it."
            >
              <div className="p-5">
                <RadioGroup
                  legend="Purpose"
                  hint="Most collections are chat models. Pick another only if you are grouping embedding or re-ranking models."
                  value={modality}
                  onChange={(value) => setModality(value as Modality)}
                  options={MODALITIES.map((entry) => ({
                    value: entry,
                    name: MODALITY_LABEL[entry],
                    description: MODALITY_HINT[entry],
                  }))}
                />
              </div>
            </Section>

            {create.isError && (
              <p className="text-sm text-danger-ink">
                {create.error instanceof Error
                  ? create.error.message
                  : 'Couldn’t create the collection.'}
              </p>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <ModelCollectionRailEmpty modality={modality} />
          </div>
        </div>
      </div>
    </div>
  );
}
