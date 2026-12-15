/**
 * Create-in-place drawer for a new model profile — opens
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

import { createModelProfile, type ModelProfile } from '../../lib/api/models';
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
}: {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (profile: ModelProfile) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState(EMPTY_MODEL_PROFILE_FORM);

  const create = useMutation({
    mutationFn: () => createModelProfile(composeModelProfileBody(form)),
    onSuccess: (profile) => {
      setForm(EMPTY_MODEL_PROFILE_FORM);
      void queryClient.invalidateQueries({ queryKey: ['models'] });
      void queryClient.invalidateQueries({ queryKey: ['model-profiles'] });
      onCreated(profile);
    },
  });

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={onClose}
      title="New model profile"
      subtitle="A model your agents and workflows can use."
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
