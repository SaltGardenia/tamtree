/**
 * /models/new — the model-profile form, before the profile exists.
 *
 * The listing's primary used to toggle a bordered box above the table, and the
 * same box doubled as the edit form for whichever row you pressed Edit on — so
 * the page had one form with two meanings, a primary that read "Cancel" half
 * the time, and no route you could link anyone to. Create is this page; edit is
 * `/models/:id`.
 *
 * Two columns, like the page it becomes: same `DETAIL_GRID`, same rail
 * component, its widgets in the empty state `/models/:id` fills in a moment
 * later — except the modality, which the form has already been told and which
 * the detail page reads back identically.
 *
 * No `StickyActionBar` — nothing is saved to be dirty against.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Cpu } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  PageHeader,
  Section,
  useToast,
} from '../../components/ui';
import {
  EMPTY_MODEL_PROFILE_FORM,
  ModelProfileFields,
  composeModelProfileBody,
  modelProfileFormCanSave,
  takeModelDraft,
  withReturnedConnection,
} from '../../components/create/ModelProfileFields';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { createModelProfile, type ModelProfile } from '../../lib/api/models';
import { ModelRailEmpty } from './ModelRail';

const FORM_ID = 'model-new-form';
const PATH = '/models/new';

export function ModelNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  /* Back from "Create new AWS role connection" with `?connection=`: pick up
     what was typed before leaving, with the new connection chosen. */
  const [searchParams, setSearchParams] = useSearchParams();
  const returned = searchParams.get('connection');
  const [form, setForm] = useState(() =>
    returned
      ? withReturnedConnection(takeModelDraft(PATH) ?? EMPTY_MODEL_PROFILE_FORM, returned)
      : EMPTY_MODEL_PROFILE_FORM,
  );
  useEffect(() => {
    if (returned) setSearchParams({}, { replace: true });
  }, [returned, setSearchParams]);

  const create = useMutation({
    mutationFn: () => createModelProfile(composeModelProfileBody(form, { collections: true })),
    onSuccess: (profile: ModelProfile) => {
      /* Both keys, deliberately. The agent page's model Select and
         `useAttachmentCatalogs` read profiles under `['models']`; this page's
         own listing uses `['model-profiles']` — the same data behind two keys,
         and invalidating one leaves the other stale. */
      void queryClient.invalidateQueries({ queryKey: ['models'] });
      void queryClient.invalidateQueries({ queryKey: ['model-profiles'] });
      toast(`Added “${profile.name}”.`, 'success');
      // `replace`, so Back from the detail page returns to the listing rather
      // than to a create form for a profile that now exists.
      navigate(`/models/${profile.id}`, { replace: true });
    },
    onError: () => toast('Could not add this model.', 'error'),
  });

  const dirty = !create.isSuccess && (form.name.trim() !== '' || form.model.trim() !== '');
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Model', icon: Cpu, back: '/models' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this model?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/models', label: 'Models', onClick: guardLeave ?? undefined }}
          title="Add a model"
          lede="Point Tamtree at a model your workflows and agents can think with."
          docs="user-guide/models/add-a-model"
          actions={
            <Button
              disabled={!modelProfileFormCanSave(form) || create.isPending}
              onClick={() => create.mutate()}
            >
              {create.isPending ? 'Adding…' : 'Add model'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Cpu}
              title="The model"
              description="Which provider to call, which model to ask for, and the credential that gets you in. Keys are write-only — once saved, this page only ever says a key is stored."
            >
              <div className="p-5">
                <ModelProfileFields
                  formId={FORM_ID}
                  form={form}
                  onChange={setForm}
                  onSubmit={() => create.mutate()}
                  showCollections
                  returnTo={PATH}
                  error={
                    create.isError
                      ? create.error instanceof Error
                        ? create.error.message
                        : 'Something went wrong.'
                      : null
                  }
                />
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <ModelRailEmpty modality={form.modality} />
          </div>
        </div>
      </div>
    </div>
  );
}
