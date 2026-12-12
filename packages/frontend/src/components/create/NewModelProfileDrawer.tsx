/**
 * Create-in-place drawer for a new model profile (task 2.4, D-AI5) — opens
 * over the agent page's Advanced-settings model Select via its "＋ New model
 * profile…" item.
 *
 * **Query-key gotcha, fixed here:** `useAttachmentCatalogs` (and this agent
 * page's model Select) reads model profiles under `['models']`; `ModelsPage`
 * itself invalidates only `['model-profiles']` — a different key for the
 * same data. Copying `ModelsPage`'s invalidation here would create a profile
 * that never appears in the Select it was just created for. Both keys are
 * invalidated below so the auto-select actually has something to select.
 */

import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { createModelProfile, type ModelProfile } from '../../lib/models';
import { Button, SlidePanel } from '../ui';
import {
  EMPTY_MODEL_PROFILE_FORM,
  ModelProfileFields,
  composeModelProfileBody,
  modelProfileFormCanSave,
} from './ModelProfileFields';

const FORM_ID = 'new-model-profile-drawer-form';

export function NewModelProfileDrawer({
  isOpen,
  onClose,
  onCreated,
  modality,
}: {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (profile: ModelProfile) => void;
  /** 4.8: start as this kind of model (the knowledge wizard asks for an
   *  embedding model). The person can still change it. */
  modality?: string;
}) {
  const queryClient = useQueryClient();
  const initial = modality ? { ...EMPTY_MODEL_PROFILE_FORM, modality } : EMPTY_MODEL_PROFILE_FORM;
  const [form, setForm] = useState(initial);

  const create = useMutation({
    mutationFn: () => createModelProfile(composeModelProfileBody(form)),
    onSuccess: (profile) => {
      setForm(initial);
      void queryClient.invalidateQueries({ queryKey: ['models'] });
      void queryClient.invalidateQueries({ queryKey: ['model-profiles'] });
      onCreated(profile);
    },
  });

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={onClose}
      title={modality === 'embedding' ? 'New embedding model' : 'New model profile'}
      subtitle={
        modality === 'embedding'
          ? 'The model that turns documents and questions into vectors.'
          : 'A model your agents and workflows can use.'
      }
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            form={FORM_ID}
            disabled={!modelProfileFormCanSave(form) || create.isPending}
          >
            Create
          </Button>
        </>
      }
    >
      <ModelProfileFields
        formId={FORM_ID}
        form={form}
        onChange={setForm}
        onSubmit={() => create.mutate()}
        error={
          create.isError
            ? create.error instanceof Error
              ? create.error.message
              : 'Something went wrong.'
            : null
        }
      />
      {/* No collections picker here on purpose: this drawer is the shortest
          path to a working model, opened from the middle of configuring
          something else, and "which collections should this be in" is a
          question you have no context for yet.

          Said before Create rather than in a toast after it, because the
          consequence is easier to act on while you are still here — and
          because the toast would have to be plumbed through three callers who
          each own their own aftermath. */}
      <p className="mt-4 text-sm text-ink-3">
        Models made here join no collection.{' '}
        <Link to="/model-collections" className="font-semibold text-brand-ink hover:underline">
          Add it to one later →
        </Link>
      </p>
    </SlidePanel>
  );
}
