/**
 * Which edition this instance runs and which features it turned on
 * (`GET /api/edition`). An instance with nothing added answers `community` and
 * an empty list; the editor shows what is installed and nothing else.
 */

import { useQuery } from '@tanstack/react-query';

import { api } from './api';

export interface Edition {
  edition: string;
  features: string[];
  ext_version: string;
}

export function useEdition() {
  return useQuery<Edition>({
    queryKey: ['edition'],
    // Fixed for the life of the process that serves it.
    staleTime: Infinity,
    queryFn: () => api<Edition>('/api/edition'),
  });
}

/** True when the running edition turned `feature` on. False while loading. */
export function hasFeature(edition: Edition | undefined, feature: string): boolean {
  return edition?.features.includes(feature) ?? false;
}
