/**
 * The rail beside the model-profile form, in both of its states.
 *
 * The empty variant sits next to the real one so a widget added to one is a
 * visibly missing widget in the other.
 *
 * Everything here is a measurement of a profile that exists — whether the
 * credential reaches the provider, and who is thinking with it — so on
 * `/models/new` every body is `RailEmpty` rather than a zero. The
 * exception is the modality, which the form has already told us and which the
 * detail page reads back identically.
 */

import { useQuery } from '@tanstack/react-query';
import { Bot, KeyRound, Layers, PlugZap } from 'lucide-react';
import { Link } from 'react-router';

import { Badge, RailEmpty, RailStat, RailWidget } from '../../components/ui';
import type { Agent } from '../../lib/api/agents';
import { listModelCollections, type ModelCollection } from '../../lib/api/model-collections';
import { modalityLabel, type ModelProfile, type TestConnectionResult } from '../../lib/api/models';

/**
 * Where this profile sits in each collection it belongs to.
 *
 * Read from the collections list rather than the profile's own
 * `collection_ids`, because that field is a flat set by design — it cannot say
 * *position*, and position is the only thing that makes "Default" true. The
 * list response inlines members, so this costs no extra request.
 */
export function collectionStandings(
  collections: ModelCollection[] | undefined,
  profileId: string,
): { collection: ModelCollection; position: number }[] {
  return (collections ?? [])
    .map((collection) => ({
      collection,
      position: collection.members.findIndex((member) => member.profile_id === profileId),
    }))
    .filter((entry) => entry.position >= 0);
}

/** Every agent thinking with this profile. Derived from the agents already in
 *  cache — `/api/models` reports no usage, and a figure that needed a new route
 *  would have been a placeholder here until someone added one. */
export function agentsUsingProfile(agents: Agent[] | undefined, profileId: string): Agent[] {
  return (agents ?? []).filter((agent) => agent.model_profile_id === profileId);
}

export function ModelRail({
  profile,
  result,
  testing,
  agents,
  agentsLoaded,
}: {
  profile: ModelProfile;
  /** The last `POST /api/models/{id}/test` this session returned — the hero's
   *  "Test connection" is the only thing that writes it, and nothing fabricates
   *  one on load. */
  result: TestConnectionResult | undefined;
  testing: boolean;
  agents: Agent[] | undefined;
  agentsLoaded: boolean;
}) {
  const users = agentsUsingProfile(agents, profile.id);
  const collections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
  });
  const standings = collectionStandings(collections.data?.items, profile.id);
  // A role-backed Bedrock model signs in through a shared connection: a failed
  // test is usually the role's setup, which lives on the connection's page.
  const role = profile.credential?.type === 'aws_role' ? profile.credential : null;
  const roleLink = role && (
    <Link
      to={`/credentials/${role.id}/edit?step=create-role&choice=bedrock`}
      className="font-semibold text-brand-ink hover:underline"
    >
      {role.name}
    </Link>
  );

  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={PlugZap} label="Connection" right="This session">
        {testing ? (
          <RailEmpty>Testing…</RailEmpty>
        ) : !result ? (
          <RailEmpty>Not tested yet — use Test connection above</RailEmpty>
        ) : result.ok ? (
          <>
            <RailStat label="Reached" value={<span className="text-good-ink">Yes</span>} />
            <RailStat
              label="Round trip"
              value={<span className="tabular-nums">{result.latency_ms} ms</span>}
            />
            {/* The width is the whole reason an embedding probe is worth
                running: a profile swap that changes it is what the drift
                guard refuses, and seeing it here makes that predictable rather
                than a surprise at re-index. */}
            {result.dim != null && (
              <RailStat
                label="Dimensions"
                value={<span className="tabular-nums">{result.dim}</span>}
              />
            )}
          </>
        ) : (
          <>
            <p className="text-xs text-danger-ink">{result.message}</p>
            {roleLink && (
              <p className="mt-1.5 text-xs text-ink-3">
                This model signs in through the shared AWS role connection {roleLink}. Its page has
                the role’s setup and a Test of its own.
              </p>
            )}
          </>
        )}
      </RailWidget>

      <RailWidget icon={KeyRound} label="Credential">
        {roleLink ? (
          <RailStat label="Signs in with" value={roleLink} />
        ) : (
          <RailStat
            label="Stored key"
            value={
              profile.has_credential ? (
                <span className="text-good-ink">Saved</span>
              ) : (
                <span className="text-ink-3">None</span>
              )
            }
          />
        )}
        <RailStat label="Used for" value={modalityLabel(profile.modality)} />
        <RailStat label="Workspace default" value={profile.is_default ? 'Yes' : 'No'} />
      </RailWidget>

      {/* Read-only: which collections hold this model, and whether it is the one
          any of them reaches for first. Editing membership is the form's job
          and editing *order* is the collection page's — this is the answer to
          "what does saving here affect", which neither of those shows. */}
      <RailWidget icon={Layers} label="In collections">
        {!collections.data ? (
          <RailEmpty>Checking collections…</RailEmpty>
        ) : standings.length === 0 ? (
          <RailEmpty>Not in any collection</RailEmpty>
        ) : (
          standings.map(({ collection, position }) => (
            <RailStat
              key={collection.id}
              label={
                <Link
                  to={`/model-collections/${collection.id}`}
                  className="truncate text-brand-ink hover:underline"
                >
                  {collection.name}
                </Link>
              }
              value={
                position === 0 ? (
                  <Badge tone="brand">Default</Badge>
                ) : (
                  /* 1-based: "2nd of 3" is what someone reading a failover
                     order expects, and position 0 is already named "Default". */
                  <span className="tabular-nums text-ink-3">
                    #{position + 1} of {collection.members.length}
                  </span>
                )
              }
            />
          ))
        )}
      </RailWidget>

      <RailWidget icon={Bot} label="Thinking with it" right="Agents">
        {!agentsLoaded ? (
          <RailEmpty>Checking which agents use this…</RailEmpty>
        ) : users.length === 0 ? (
          <RailEmpty>No agent uses this profile yet</RailEmpty>
        ) : (
          users.map((agent) => (
            <RailStat
              key={agent.id}
              label={
                <Link to={`/agents/${agent.id}`} className="truncate text-brand-ink hover:underline">
                  {agent.name}
                </Link>
              }
              value={<span className="tabular-nums">v{agent.version}</span>}
            />
          ))
        )}
      </RailWidget>
    </div>
  );
}

export function ModelRailEmpty({ modality }: { modality: string }) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={PlugZap} label="Connection" right="This session">
        <RailEmpty>Testable once the profile is saved</RailEmpty>
      </RailWidget>

      <RailWidget icon={KeyRound} label="Credential">
        {/* Already knowable, so shown for real — the rail is only empty where
            the record is. */}
        <RailStat label="Used for" value={modalityLabel(modality)} />
        <RailEmpty>Nothing stored until you save</RailEmpty>
      </RailWidget>

      <RailWidget icon={Layers} label="In collections">
        <RailEmpty>Pick its collections below, then save</RailEmpty>
      </RailWidget>

      <RailWidget icon={Bot} label="Thinking with it" right="Agents">
        <RailEmpty>Attach it to an agent once it exists</RailEmpty>
      </RailWidget>
    </div>
  );
}
