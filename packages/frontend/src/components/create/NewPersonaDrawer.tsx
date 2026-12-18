/**
 * Create-in-place drawer for a new persona — opens over the
 * agent page's "Voice & rules" Select via its "＋ New persona…" item, so
 * creating a missing persona no longer means leaving the page, creating it,
 * coming back, and re-finding it in the dropdown.
 */

import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { createPersona, type Persona } from '../../lib/api/personas';
import { Button, SlidePanel } from '../ui';
import { EMPTY_PERSONA_FORM, PersonaFields, personaFormCanSave } from './PersonaFields';

const FORM_ID = 'new-persona-drawer-form';

export function NewPersonaDrawer({
  isOpen,
  onClose,
  onCreated,
}: {
  isOpen: boolean;
  onClose: () => void;
  /** Fires after the persona is created and the catalog invalidated - the
   *  caller uses this to select the new persona in the still-open Select. */
  onCreated: (persona: Persona) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState(EMPTY_PERSONA_FORM);

  const create = useMutation({
    mutationFn: () =>
      createPersona({ name: form.name.trim(), content_md: form.contentMd.trim() }),
    onSuccess: (persona) => {
      setForm(EMPTY_PERSONA_FORM);
      void queryClient.invalidateQueries({ queryKey: ['personas'] });
      onCreated(persona);
    },
  });

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={onClose}
      title="New persona"
      subtitle="A voice and brand profile your agents can speak with."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form={FORM_ID} disabled={!personaFormCanSave(form) || create.isPending}>
            Create persona
          </Button>
        </>
      }
    >
      <PersonaFields
        formId={FORM_ID}
        autoFocus
        form={form}
        onChange={setForm}
        onSubmit={() => create.mutate()}
        error={create.isError ? (create.error instanceof Error ? create.error.message : 'Something went wrong.') : null}
      />
    </SlidePanel>
  );
}
