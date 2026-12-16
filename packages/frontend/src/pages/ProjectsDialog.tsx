/**
 * Create, rename and delete projects, and choose each root
 * folder's project, from the Workflows page. The API and the client functions
 * were built with (`organization_api.py`, `lib/api/organization.ts`); until
 * this dialog nothing called them, so no project could exist.
 *
 * Only root folders offer a project: a subfolder takes its root's project,
 * and the server rewrites the subtree when a root moves.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Check, SquarePen, Trash2, X } from 'lucide-react';
import { useMemo, useState } from 'react';

import {
  Button,
  ConfirmDialog,
  Field,
  Input,
  Label,
  Modal,
  Row,
  RowList,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../components/ui';
import { NO_PROJECT, projectSizes, rootFolders, sizeLabel, workflowsPerRoot } from '../lib/flows/flow-projects';
import type { StudioFlowSummary } from '../lib/api/flows';
import {
  createProject,
  deleteProject,
  updateFolder,
  updateProject,
  type Folder,
  type Project,
} from '../lib/api/organization';

const errorText = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : fallback;

export function ProjectsDialog({
  projects,
  folders,
  flows,
  onClose,
}: {
  projects: readonly Project[];
  folders: readonly Folder[];
  flows: readonly StudioFlowSummary[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [newName, setNewName] = useState('');
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const [deleting, setDeleting] = useState<Project | null>(null);

  const sizes = useMemo(() => projectSizes(folders, flows), [folders, flows]);
  const roots = useMemo(() => rootFolders(folders), [folders]);
  const perRoot = useMemo(() => workflowsPerRoot(folders, flows), [folders, flows]);

  /* A project change moves folders and so the flows' project; the rollup's
     scope follows the flows for a project member. */
  const invalidate = () => {
    for (const key of ['projects', 'folders', 'flows', 'flows-rollup']) {
      void queryClient.invalidateQueries({ queryKey: [key] });
    }
  };

  const create = useMutation({
    mutationFn: (name: string) => createProject({ name }),
    onSuccess: () => {
      setNewName('');
      invalidate();
    },
  });
  const rename = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) => {
      const project = projects.find((entry) => entry.id === id);
      return updateProject(id, { name, description: project?.description ?? null });
    },
    onSuccess: () => {
      setRenaming(null);
      invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteProject(id),
    onSuccess: () => {
      setDeleting(null);
      invalidate();
    },
  });
  const move = useMutation({
    mutationFn: ({ folder, projectId }: { folder: Folder; projectId: string | null }) =>
      updateFolder(folder.id, { name: folder.name, parent_id: null, project_id: projectId }),
    onSuccess: invalidate,
  });

  const trimmedNew = newName.trim();
  const trimmedRename = renaming?.name.trim() ?? '';

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Projects"
      description="A project groups top-level folders. Their subfolders and workflows belong to it too."
      maxWidth={640}
      footer={
        <Button variant="ghost" size="sm" onClick={onClose}>
          Done
        </Button>
      }
    >
      <div className="space-y-6">
        <section aria-labelledby="projects-list-label">
          <Label as="span" id="projects-list-label" className="mb-2 block">
            Projects
          </Label>
          {projects.length === 0 ? (
            <p className="text-sm text-ink-3">No projects yet. Add the first one below.</p>
          ) : (
            <RowList className="rounded border border-line">
              {projects.map((project) => {
                const editing = renaming?.id === project.id;
                return (
                  <Row
                    key={project.id}
                    title={
                      editing ? (
                        <form
                          onSubmit={(event) => {
                            event.preventDefault();
                            if (trimmedRename) rename.mutate({ id: project.id, name: trimmedRename });
                          }}
                        >
                          <Input
                            aria-label={`New name for ${project.name}`}
                            autoFocus
                            value={renaming.name}
                            onFocus={(event) => event.target.select()}
                            onChange={(event) =>
                              setRenaming({ id: project.id, name: event.target.value })
                            }
                          />
                        </form>
                      ) : (
                        project.name
                      )
                    }
                    meta={editing ? undefined : (sizeLabel(sizes.get(project.id)) ?? 'No folders yet')}
                    actions={
                      editing ? (
                        <span className="flex shrink-0 gap-1">
                          <Button
                            variant="icon"
                            size="sm"
                            aria-label={`Save name for ${project.name}`}
                            disabled={!trimmedRename || rename.isPending}
                            onClick={() => rename.mutate({ id: project.id, name: trimmedRename })}
                          >
                            <Check className="h-4 w-4" aria-hidden />
                          </Button>
                          <Button
                            variant="icon"
                            size="sm"
                            aria-label="Cancel rename"
                            onClick={() => setRenaming(null)}
                          >
                            <X className="h-4 w-4" aria-hidden />
                          </Button>
                        </span>
                      ) : (
                        <span className="flex shrink-0 gap-1">
                          <Button
                            variant="icon"
                            size="sm"
                            aria-label={`Rename ${project.name}`}
                            onClick={() => setRenaming({ id: project.id, name: project.name })}
                          >
                            <SquarePen className="h-4 w-4" aria-hidden />
                          </Button>
                          <Button
                            variant="icon"
                            size="sm"
                            aria-label={`Delete ${project.name}`}
                            onClick={() => setDeleting(project)}
                          >
                            <Trash2 className="h-4 w-4" aria-hidden />
                          </Button>
                        </span>
                      )
                    }
                  />
                );
              })}
            </RowList>
          )}
          {rename.isError && (
            <p className="mt-2 text-sm text-danger-ink">
              {errorText(rename.error, 'Could not rename the project.')}
            </p>
          )}
          <form
            className="mt-3 flex items-end gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (trimmedNew) create.mutate(trimmedNew);
            }}
          >
            <Field
              className="flex-1"
              htmlFor="new-project-name"
              label="New project"
              error={create.isError ? errorText(create.error, 'Could not create the project.') : undefined}
            >
              {(field) => (
                <Input
                  {...field}
                  placeholder="e.g. Customer support"
                  value={newName}
                  onChange={(event) => setNewName(event.target.value)}
                />
              )}
            </Field>
            <Button type="submit" variant="secondary" disabled={!trimmedNew || create.isPending}>
              {create.isPending ? 'Adding…' : 'Add project'}
            </Button>
          </form>
        </section>

        <section aria-labelledby="projects-folders-label">
          <Label as="span" id="projects-folders-label" className="mb-2 block">
            Folders
          </Label>
          {roots.length === 0 ? (
            <p className="text-sm text-ink-3">
              No folders yet. Create one from a workflow’s Organize action, then put it in a project
              here.
            </p>
          ) : (
            <RowList className="rounded border border-line">
              {roots.map((folder) => {
                const count = perRoot.get(folder.id) ?? 0;
                return (
                  <Row
                    key={folder.id}
                    title={folder.name}
                    meta={count === 0 ? 'No workflows' : `${count} ${count === 1 ? 'workflow' : 'workflows'}`}
                    actions={
                      <div className="w-48 shrink-0">
                        <Select
                          value={folder.project_id ?? NO_PROJECT}
                          disabled={move.isPending}
                          onValueChange={(value) =>
                            move.mutate({ folder, projectId: value === NO_PROJECT ? null : value })
                          }
                        >
                          <SelectTrigger aria-label={`Project for ${folder.name}`}>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value={NO_PROJECT}>No project</SelectItem>
                            {projects.map((project) => (
                              <SelectItem key={project.id} value={project.id}>
                                {project.name}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                    }
                  />
                );
              })}
            </RowList>
          )}
          {move.isError && (
            <p className="mt-2 text-sm text-danger-ink">
              {errorText(move.error, 'Could not move the folder.')}
            </p>
          )}
        </section>
      </div>

      <ConfirmDialog
        isOpen={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && remove.mutate(deleting.id)}
        danger
        title={deleting ? `Delete “${deleting.name}”?` : 'Delete project?'}
        description="Its folders and workflows stay, outside any project. Anyone whose access comes from this project loses it."
        confirmLabel="Delete project"
        isConfirming={remove.isPending}
        error={remove.isError ? errorText(remove.error, 'Could not delete the project.') : null}
      />
    </Modal>
  );
}
