/**
 * Projects on the Workflows page. Pure helpers, no JSX.
 *
 * A project holds root folders; a folder's subfolders and the workflows filed
 * in any of them belong to the same project. The server keeps that true
 * (`organization_api.py`): every folder carries its root's `project_id`, so a
 * flow's project is simply its folder's. An unfiled flow is in no project.
 */

import type { Folder } from '../api/organization';

/** The Project filter's value for "workflows in no project". Not a uuid, so it
 *  can never collide with a project id. */
export const NO_PROJECT = 'none';

/** Folder id → that folder's project id (`null` for none). */
export function folderProjects(folders: readonly Folder[]): Map<string, string | null> {
  return new Map(folders.map((folder) => [folder.id, folder.project_id]));
}

/** The project a flow belongs to, through its folder. */
export function projectOfFlow(
  flow: { folder_id: string | null },
  byFolder: ReadonlyMap<string, string | null>,
): string | null {
  return flow.folder_id ? (byFolder.get(flow.folder_id) ?? null) : null;
}

/** `filter`: `''` for any project, `NO_PROJECT`, or a project id. */
export function matchesProject(
  flow: { folder_id: string | null },
  filter: string,
  byFolder: ReadonlyMap<string, string | null>,
): boolean {
  if (filter === '') return true;
  const project = projectOfFlow(flow, byFolder);
  return filter === NO_PROJECT ? project === null : project === filter;
}

/** The folders a Folder filter offers under a Project filter: only that
 *  project's, so the two chips can never combine into an empty list. */
export function foldersInProject(folders: readonly Folder[], filter: string): Folder[] {
  if (filter === '') return [...folders];
  const wanted = filter === NO_PROJECT ? null : filter;
  return folders.filter((folder) => folder.project_id === wanted);
}

/** Only a root folder chooses its project; the rest inherit it. */
export function rootFolders(folders: readonly Folder[]): Folder[] {
  return folders.filter((folder) => folder.parent_id === null);
}

/** Root folder id → how many workflows are filed anywhere in its tree. */
export function workflowsPerRoot(
  folders: readonly Folder[],
  flows: readonly { folder_id: string | null }[],
): Map<string, number> {
  const parent = new Map(folders.map((folder) => [folder.id, folder.parent_id]));
  const rootOf = (id: string): string => {
    let current = id;
    const seen = new Set<string>();
    for (;;) {
      const up = parent.get(current);
      if (up == null || seen.has(up)) return current;
      seen.add(current);
      current = up;
    }
  };
  const counts = new Map<string, number>();
  for (const flow of flows) {
    if (!flow.folder_id || !parent.has(flow.folder_id)) continue;
    const root = rootOf(flow.folder_id);
    counts.set(root, (counts.get(root) ?? 0) + 1);
  }
  return counts;
}

/** Project id → its root folders and the workflows filed under them. */
export function projectSizes(
  folders: readonly Folder[],
  flows: readonly { folder_id: string | null }[],
): Map<string, { folders: number; workflows: number }> {
  const perRoot = workflowsPerRoot(folders, flows);
  const sizes = new Map<string, { folders: number; workflows: number }>();
  for (const root of rootFolders(folders)) {
    if (!root.project_id) continue;
    const entry = sizes.get(root.project_id) ?? { folders: 0, workflows: 0 };
    entry.folders += 1;
    entry.workflows += perRoot.get(root.id) ?? 0;
    sizes.set(root.project_id, entry);
  }
  return sizes;
}

/** "2 folders · 5 workflows", zero parts left out; `null` when both are zero.
 *  The caller decides what an empty project says. */
export function sizeLabel(size: { folders: number; workflows: number } | undefined): string | null {
  if (!size) return null;
  const parts = [
    size.folders > 0 ? `${size.folders} ${size.folders === 1 ? 'folder' : 'folders'}` : null,
    size.workflows > 0
      ? `${size.workflows} ${size.workflows === 1 ? 'workflow' : 'workflows'}`
      : null,
  ].filter((part): part is string => part !== null);
  return parts.length > 0 ? parts.join(' · ') : null;
}
