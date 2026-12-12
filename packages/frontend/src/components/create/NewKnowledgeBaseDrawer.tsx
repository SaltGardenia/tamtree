/**
 * Create-in-place drawer for a new knowledge base (task 2.4, D-AI5) — opens
 * over the agent page's Knowledge `PickerDialog` via its "Create a new
 * knowledge base" footer link. Unlike `KnowledgePage`'s own create flow this
 * never navigates away: the caller stages the new base into the still-open
 * picker instead (IA3 - the pick is confirmed only when the user clicks Add).
 */

import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { createKnowledgeBase, type KnowledgeBase } from '../../lib/knowledge';
import { Button, SlidePanel } from '../ui';
import {
  EMPTY_KNOWLEDGE_BASE_FORM,
  KnowledgeBaseFields,
  knowledgeBaseFormCanSave,
} from './KnowledgeBaseFields';

const FORM_ID = 'new-knowledge-base-drawer-form';

export function NewKnowledgeBaseDrawer({
  isOpen,
  onClose,
  onCreated,
}: {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (kb: KnowledgeBase) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState(EMPTY_KNOWLEDGE_BASE_FORM);

  const create = useMutation({
    mutationFn: () =>
      createKnowledgeBase({
        name: form.name.trim(),
        description: form.description.trim(),
        embed_profile: form.embedProfile.trim(),
        backing: 'vector_store',
        vector_store_connection_id: form.vectorStoreConnectionId,
      }),
    onSuccess: (kb) => {
      setForm(EMPTY_KNOWLEDGE_BASE_FORM);
      void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      onCreated(kb);
    },
  });

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={onClose}
      title="New knowledge base"
      subtitle="Documents your agent can search — add them once it’s created."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            form={FORM_ID}
            disabled={!knowledgeBaseFormCanSave(form) || create.isPending}
          >
            Create
          </Button>
        </>
      }
    >
      <KnowledgeBaseFields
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
      {/* 4.8: the quick path stays here, so the picker keeps its place; the
          full wizard (splitting, pipeline, sources) opens beside it. */}
      <p className="mt-4 text-sm text-ink-2">
        Need more options, such as how documents are split or where they come from?{' '}
        <a
          href="/knowledge/new"
          target="_blank"
          rel="noopener noreferrer"
          className="text-brand-ink hover:underline"
        >
          Set it up in the full wizard
        </a>
        . It opens in a new tab, and this page stays as it is.
      </p>
    </SlidePanel>
  );
}
