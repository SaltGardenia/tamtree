/**
 * Whether — and with what — a knowledge base re-ranks its results.
 *
 * Off is the default and is a real option rather than an absence, because the
 * cost is real: re-ranking over-fetches a candidate pool and spends one extra
 * model call per search. A base that never turns it on retrieves exactly as it
 * did before.
 *
 * **Not converted to `components/models/ProfileSelect`** for the same reason as
 * the embedding picker, plus one of its own: the empty value here is "Off", a
 * real and always-available answer, so the workspace-default disable rule has
 * nothing to say about it. The two groups below are the point of the control
 * and a single flat list would lose them.
 *
 * The choices are the same union the embedding picker uses, for the same
 * reason: rerank-capable `ModelProfile`s (the declarative tier — any provider
 * LiteLLM can reach) plus registered `tamtree.rerankers` (the code tier). Chat
 * profiles are offered too, and that is not a category error: the fallback
 * implementation scores candidates with one chat call, so a workspace that has
 * never set up a dedicated re-ranking model can still use the feature with a
 * model it already pays for.
 */

import { useQuery } from '@tanstack/react-query';

import { listModelProfilesByModality } from '../../lib/api/models';
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from '../ui';

/** Radix cannot hold `''` as an item value, and "off" is a choice worth naming
 *  rather than a blank row. Never stored: the API reads `''` as off. */
export const RERANK_OFF = '__off__';

export function RerankProfileSelect({
  id,
  value,
  onChange,
}: {
  id?: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const rerankers = useQuery({
    queryKey: ['model-profiles', 'rerank'],
    queryFn: () => listModelProfilesByModality('rerank'),
  });
  const chat = useQuery({
    queryKey: ['model-profiles', 'chat'],
    queryFn: () => listModelProfilesByModality('chat'),
  });

  const dedicated = rerankers.data?.items ?? [];
  const general = chat.data?.items ?? [];
  // A profile the KB names that is no longer either kind still has to appear,
  // or saving an unrelated setting on this card would silently turn re-ranking
  // off — which is exactly the sort of change nobody notices until answers
  // quietly get worse.
  const known = new Set([...dedicated, ...general].map((profile) => profile.name));
  const orphan = value && !known.has(value) ? value : null;

  return (
    <Select value={value || RERANK_OFF} onValueChange={(next) => onChange(next === RERANK_OFF ? '' : next)}>
      <SelectTrigger id={id} aria-label="Re-ranking">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={RERANK_OFF}>Off</SelectItem>
        {orphan && (
          <SelectGroup>
            <SelectLabel>Currently set</SelectLabel>
            <SelectItem value={orphan}>{orphan}</SelectItem>
          </SelectGroup>
        )}
        {dedicated.length > 0 && (
          <SelectGroup>
            <SelectLabel>Re-ranking models</SelectLabel>
            {dedicated.map((profile) => (
              <SelectItem key={profile.id} value={profile.name}>
                {profile.name}
              </SelectItem>
            ))}
          </SelectGroup>
        )}
        {general.length > 0 && (
          <SelectGroup>
            <SelectLabel>Chat models</SelectLabel>
            {general.map((profile) => (
              <SelectItem key={profile.id} value={profile.name}>
                {profile.name}
              </SelectItem>
            ))}
          </SelectGroup>
        )}
      </SelectContent>
    </Select>
  );
}
