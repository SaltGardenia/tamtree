import { describe, expect, it } from 'vitest';

import {
  folderProjects,
  foldersInProject,
  matchesProject,
  NO_PROJECT,
  projectOfFlow,
  projectSizes,
  rootFolders,
  sizeLabel,
  workflowsPerRoot,
} from './flow-projects';
import type { Folder } from '../api/organization';

function folder(id: string, parent_id: string | null, project_id: string | null): Folder {
  return {
    id,
    name: id,
    parent_id,
    project_id,
    created_at: '2026-11-16T00:00:00Z',
    updated_at: '2026-11-16T00:00:00Z',
  };
}

// ops (project p1) > ops-eu (inherits p1); sales (no project).
const FOLDERS = [folder('ops', null, 'p1'), folder('ops-eu', 'ops', 'p1'), folder('sales', null, null)];
const FLOWS = [
  { folder_id: 'ops' },
  { folder_id: 'ops-eu' },
  { folder_id: 'ops-eu' },
  { folder_id: 'sales' },
  { folder_id: null },
];

describe('flow projects', () => {
  const byFolder = folderProjects(FOLDERS);

  it('takes a flow’s project from its folder, and none when unfiled', () => {
    expect(projectOfFlow({ folder_id: 'ops-eu' }, byFolder)).toBe('p1');
    expect(projectOfFlow({ folder_id: 'sales' }, byFolder)).toBeNull();
    expect(projectOfFlow({ folder_id: null }, byFolder)).toBeNull();
    expect(projectOfFlow({ folder_id: 'gone' }, byFolder)).toBeNull();
  });

  it('matches any project, no project, or one project', () => {
    expect(FLOWS.filter((f) => matchesProject(f, '', byFolder))).toHaveLength(5);
    expect(FLOWS.filter((f) => matchesProject(f, 'p1', byFolder))).toHaveLength(3);
    expect(FLOWS.filter((f) => matchesProject(f, NO_PROJECT, byFolder))).toHaveLength(2);
  });

  it('offers only the chosen project’s folders', () => {
    expect(foldersInProject(FOLDERS, '').map((f) => f.id)).toEqual(['ops', 'ops-eu', 'sales']);
    expect(foldersInProject(FOLDERS, 'p1').map((f) => f.id)).toEqual(['ops', 'ops-eu']);
    expect(foldersInProject(FOLDERS, NO_PROJECT).map((f) => f.id)).toEqual(['sales']);
  });

  it('lists root folders only, and counts each tree’s workflows', () => {
    expect(rootFolders(FOLDERS).map((f) => f.id)).toEqual(['ops', 'sales']);
    expect(workflowsPerRoot(FOLDERS, FLOWS)).toEqual(
      new Map([
        ['ops', 3],
        ['sales', 1],
      ]),
    );
  });

  it('survives a parent cycle rather than looping', () => {
    const cyclic = [folder('a', 'b', null), folder('b', 'a', null)];
    expect(workflowsPerRoot(cyclic, [{ folder_id: 'a' }]).size).toBe(1);
  });

  it('sizes a project by its root folders and their workflows', () => {
    expect(projectSizes(FOLDERS, FLOWS)).toEqual(new Map([['p1', { folders: 1, workflows: 3 }]]));
  });

  it('labels a size, leaving zero parts out', () => {
    expect(sizeLabel({ folders: 1, workflows: 3 })).toBe('1 folder · 3 workflows');
    expect(sizeLabel({ folders: 2, workflows: 0 })).toBe('2 folders');
    expect(sizeLabel({ folders: 0, workflows: 0 })).toBeNull();
    expect(sizeLabel(undefined)).toBeNull();
  });
});
