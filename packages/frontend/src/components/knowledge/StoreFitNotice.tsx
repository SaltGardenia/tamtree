/**
 * Knowledge indexing 4.8 (3.3): "Ready to index: 1536-d cosine into Qdrant
 * prod", or why not, before anything is indexed. The width comes from the
 * embedding model itself and the limits from the store's probe, so a model
 * too wide for the store is caught here rather than on the first document.
 */

import { useQuery } from '@tanstack/react-query';
import { useEffect } from 'react';

import { ApiError } from '../../lib/api';
import { checkStoreFit } from '../../lib/vectorStores';
import { Notice } from '../ui';

export function StoreFitNotice({
  connectionId,
  embedProfile,
  distanceMetric = 'cosine',
  onVerdict,
}: {
  connectionId: string | null;
  /** The profile's name; empty is the workspace default. */
  embedProfile: string;
  distanceMetric?: string;
  /** `false` when the vectors cannot fit, so the caller can hold its Finish. */
  onVerdict?: (ok: boolean | null) => void;
}) {
  const fit = useQuery({
    queryKey: ['store-fit', connectionId, embedProfile, distanceMetric],
    queryFn: () =>
      checkStoreFit(connectionId!, { embed_profile: embedProfile, distance_metric: distanceMetric }),
    enabled: connectionId !== null,
    staleTime: 5 * 60_000,
    retry: false,
  });
  const verdict = fit.data?.ok ?? null;
  useEffect(() => onVerdict?.(verdict), [verdict, onVerdict]);

  if (connectionId === null) return null;
  if (fit.isPending) {
    return <p className="text-xs text-ink-3">Checking the embedding model against the store…</p>;
  }
  if (fit.isError) {
    return (
      <Notice tone="warn" title="Couldn’t check the fit">
        {fit.error instanceof ApiError ? fit.error.message : 'The check didn’t answer.'}
      </Notice>
    );
  }
  const { ok, message } = fit.data;
  return (
    <Notice
      tone={ok === true ? 'success' : ok === false ? 'error' : 'info'}
      title={ok === false ? 'These vectors won’t fit this store' : message}
    >
      {ok === false ? message : null}
    </Notice>
  );
}
