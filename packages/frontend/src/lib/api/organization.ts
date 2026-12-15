/**
 * Flow organization: `/api/projects`, `/api/folders`, `/api/tags`
 * CRUD plus the flow-assignment call `PUT /api/flows/{id}/organization`. Field
 * names match the server's Pydantic models (`organization_api.py`, `studio.py`).
 *
 * Assignment is full-set: `folder_id: null` unfiles the flow and `tag_ids`
 * replaces the whole tag set (no tri-state merge). The call returns the updated
 * flow, so the caller refetches nothing.
 */

import { api } from './api';
import type { StudioFlowSummary } from './flows';

export interface Project {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface Folder {
  id: string;
  name: string;
  parent_id: string | null;
  project_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface Tag {
  id: string;
  name: string;
  created_at: string;
}

export const listProjects = () => api<{ items: Project[] }>('/api/projects');

export const createProject = (body: { name: string; description?: string | null }) =>
  api<Project>('/api/projects', { method: 'POST', body });

export const updateProject = (
  id: string,
  body: { name: string; description?: string | null },
) => api<Project>(`/api/projects/${id}`, { method: 'PATCH', body });

export const deleteProject = (id: string) =>
  api<void>(`/api/projects/${id}`, { method: 'DELETE' });

export const listFolders = () => api<{ items: Folder[] }>('/api/folders');

export const createFolder = (body: {
  name: string;
  parent_id?: string | null;
  project_id?: string | null;
}) => api<Folder>('/api/folders', { method: 'POST', body });

export const updateFolder = (
  id: string,
  body: { name: string; parent_id?: string | null; project_id?: string | null },
) => api<Folder>(`/api/folders/${id}`, { method: 'PATCH', body });

export const deleteFolder = (id: string) =>
  api<void>(`/api/folders/${id}`, { method: 'DELETE' });

export const listTags = () => api<{ items: Tag[] }>('/api/tags');

export const createTag = (body: { name: string }) =>
  api<Tag>('/api/tags', { method: 'POST', body });

export const deleteTag = (id: string) => api<void>(`/api/tags/${id}`, { method: 'DELETE' });

/** Replace a flow's folder + tags in one call (full-set semantics). */
export const setFlowOrganization = (
  flowId: string,
  body: { folder_id: string | null; tag_ids: string[] },
) => api<StudioFlowSummary>(`/api/flows/${flowId}/organization`, { method: 'PUT', body });
