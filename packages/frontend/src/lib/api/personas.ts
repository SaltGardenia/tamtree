/**
 * Personas API mirrors: `/api/personas` CRUD. Voice and brand profiles
 * compiled into prompt-assembly slot ②. Field names match the server's Pydantic
 * models — the JSON is the contract.
 */

import { api } from './api';

export interface Persona {
  id: string;
  name: string;
  content_md: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface PersonaCreate {
  name: string;
  content_md: string;
}

export interface PersonaUpdate {
  name?: string;
  content_md?: string;
}

export const listPersonas = () => api<{ items: Persona[] }>('/api/personas');

export const createPersona = (body: PersonaCreate) =>
  api<Persona>('/api/personas', { method: 'POST', body });

export const updatePersona = (id: string, body: PersonaUpdate) =>
  api<Persona>(`/api/personas/${id}`, { method: 'PATCH', body });

export const deletePersona = (id: string) =>
  api<void>(`/api/personas/${id}`, { method: 'DELETE' });
