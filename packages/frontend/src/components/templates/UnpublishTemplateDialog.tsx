/**
 * `Manage` on a workspace-tier card, which in v1 is unpublish and
 * nothing else.
 *
 * The note about installed copies is the point of the dialog rather than
 * decoration on it: unpublishing looks like a recall, and it is not one. An
 * install is a copy that carries no link home, so every workspace that already
 * installed this keeps a working set of resources. Saying so here is what
 * stops the support ticket that otherwise follows.
 *
 * There is deliberately no "bump version" control and no disabled one —
 * has publish and unpublish and no versioning endpoint, so a control for it
 * would be a promise. Publishing a changed template is unpublish, then
 * republish.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { ConfirmDialog } from '../ui';
import { ApiError } from '../../lib/api/api';
import { unpublishTemplate, type CatalogEntry } from '../../lib/api/templates';

export function UnpublishTemplateDialog({
  entry,
  templateId,
  onClose,
  onUnpublished,
}: {
  entry: CatalogEntry;
  /** The `templates` row id. The catalog's `id` is the display form
   *  (`workspace/<slug>`); the route wants the row. */
  templateId: string;
  onClose: () => void;
  onUnpublished: () => void;
}) {
  const queryClient = useQueryClient();
  const unpublish = useMutation({
    mutationFn: () => unpublishTemplate(templateId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['template-catalog'] });
      onUnpublished();
    },
  });

  return (
    <ConfirmDialog
      isOpen
      danger
      onClose={onClose}
      onConfirm={() => unpublish.mutate()}
      title={`Unpublish ${entry.title}?`}
      confirmLabel="Unpublish"
      isConfirming={unpublish.isPending}
      error={
        unpublish.isError
          ? unpublish.error instanceof ApiError && unpublish.error.status !== 500
            ? unpublish.error.message
            : 'This template could not be unpublished.'
          : null
      }
      description={
        <>
          It leaves the workspace catalog and nobody can install it again until it is republished.
          <strong className="mt-2 block font-semibold text-ink">
            Anything already installed from it keeps working.
          </strong>
          An install is a copy, not a link — the flows, agents and knowledge bases it created stay
          exactly where they are, in whatever state they have been edited into since.
        </>
      }
    />
  );
}
