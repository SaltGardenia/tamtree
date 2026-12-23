/**
 * Verified targets API mirrors: `/api/targets`. A Target is a domain or URL
 * the workspace has proved it controls; steps that probe a host act only on
 * one a verified Target covers. Field names match the server's Pydantic
 * models — the JSON is the contract.
 */

import { api } from './api';

export type TargetKind = 'domain' | 'url';
export type TargetMethod = 'dns' | 'http';
export type TargetState = 'pending' | 'verified' | 'lapsed';
export type TargetPacing = 'gentle' | 'standard';

export interface TargetInstructions {
  /** DNS: the name the TXT record goes on. HTTP: the file's full URL. */
  location: string;
  content: string;
}

export interface Target {
  id: string;
  kind: TargetKind;
  value: string;
  include_subdomains: boolean;
  method: TargetMethod;
  state: TargetState;
  failures: number;
  last_error: string | null;
  verified_at: string | null;
  last_checked_at: string | null;
  intrusive: boolean;
  pacing: TargetPacing;
  instructions: TargetInstructions;
  created_at: string;
  updated_at: string;
}

export interface TargetCreate {
  kind: TargetKind;
  value: string;
  method: TargetMethod;
  include_subdomains: boolean;
}

export interface TargetUpdate {
  intrusive?: boolean;
  pacing?: TargetPacing;
}

export const listTargets = () => api<{ items: Target[] }>('/api/targets');

export const createTarget = (body: TargetCreate) =>
  api<Target>('/api/targets', { method: 'POST', body });

export const verifyTarget = (id: string) =>
  api<Target>(`/api/targets/${id}/verify`, { method: 'POST' });

export const updateTarget = (id: string, body: TargetUpdate) =>
  api<Target>(`/api/targets/${id}`, { method: 'PATCH', body });

export const deleteTarget = (id: string) =>
  api<void>(`/api/targets/${id}`, { method: 'DELETE' });
