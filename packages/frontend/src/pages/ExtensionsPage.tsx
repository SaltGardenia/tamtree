/**
 * /extensions — one home for everything that extends this
 * instance, replacing `/plugins`'s single-family node table.
 *
 * The page **shows and declares; it never installs** (puts code entry
 * into a deployment at image-build time, outside the running service).
 *
 * - **Installed** — what this build actually loaded. Code nodes keep their
 *   own section sourced from `/api/plugins`, because `workspace_plugins`
 *   (migration 0012) is the only family with a real enable/disable record;
 *   every other family, *including declarative nodes* (which have no such
 *   record), comes's all-families `GET /api/extensions` and shows its
 *   tier as a badge instead of a switch (the tier field exists precisely so the
 *   UI can show provenance without branching on vendor).
 * - **Declared** — the desired plugin set and its rollout, over
 *   `/api/admin/plugin-set`. Self-host only: the hosted profile refuses that
 *   whole surface, and the tab is **hidden** rather than rendered-then-errored.
 *   Declaring a revision is not installing it; the form says so, and
 *   that sentence is normative, not copy polish.
 * - **Develop** — which families accept which authoring tier, and the exact
 *   `tamtree new …` command for each, over `GET /api/extensions/scaffolds`.
 *   Deliberately thin: a documentation surface, not a builder. Scaffolding is a
 *   CLI act and nothing here invokes it. Not profile-gated — the reference
 *   material is true on every instance even where the code tier is not
 *   installable, and the response says which tier is which.
 *
 * **The family/tier matrix is never hardcoded here.** It is derived server-side
 * from `SUPPORTED_TIERS` via `scaffold_extension.py`, because a plausible-looking
 * matrix that is subtly wrong is worse than no tab and no test in either suite
 * would catch one. See `lib/api/scaffolds.ts`.
 */

import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import { useRef, useState } from 'react';

import {
  Badge,
  Button,
  Identifier,
  Input,
  Label,
  LIST_PAGE_FRAME,
  Notice,
  PageHeader,
  Section,
  Skeleton,
  StatusDot,
  Switch,
  TabCount,
  Table,
  TableFrame,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Td,
  Textarea,
  Th,
  Timestamp,
  Tr,
  TdDate,
} from '../components/ui';
import { ApiError } from '../lib/api/api';
import { listExtensions, type Extension, type ExtensionTier } from '../lib/api/extensions';
import { listPlugins, patchPlugin, type Plugin } from '../lib/api/plugins';
import {
  declarePluginSet,
  getPluginSet,
  getPluginSetRollout,
  isHostedRefusal,
  isRoleRefusal,
  type PluginSet,
  type PluginSetRevision,
  type Rollout,
} from '../lib/api/plugin-set';
import {
  listScaffoldFamilies,
  type ScaffoldFamily,
  type ScaffoldFamilyPage,
  type ScaffoldTier,
} from '../lib/api/scaffolds';
import { useCan } from '../lib/session';

const FAMILY_LABEL: Record<string, string> = {
  nodes: 'Nodes',
  tools: 'Tools',
  guardrails: 'Guardrails',
  eval_judges: 'Eval judges',
  memory_stores: 'Memory stores',
  skill_sources: 'Skill sources',
  knowledge_sources: 'Knowledge sources',
  vector_stores: 'Vector stores',
  embedding_providers: 'Embedding providers',
  rerankers: 'Rerankers',
  credential_providers: 'Credential providers',
  credential_types: 'Credential types',
  telemetry_exporters: 'Telemetry exporters',
};

function familyLabel(family: string): string {
  return FAMILY_LABEL[family] ?? family;
}

/** The Installed tab's labels only. Code nodes are excluded from that tab's
 *  grouping (they have their own section, sourced from `/api/plugins`) — a
 *  declarative node has no such record, so it still needs a home there, labelled
 *  to make clear it is a second, differently-sourced list rather than a
 *  duplicate of the section above. Everywhere else — Develop, where `nodes`
 *  carries both tiers — the family is just "Nodes". */
function installedFamilyLabel(family: string): string {
  return family === 'nodes' ? 'Nodes (declarative)' : familyLabel(family);
}

function errorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError && cause.status !== 500) return cause.message;
  return fallback;
}

/** The one or two family-specific facts the manifest doesn't carry — native
 *  hybrid/keyword search for a vector store, embedding width for a provider.
 *  `null` only when the family has no capability data at all (the server
 *  never populates `capabilities` outside vector_stores/embedding_providers) —
 *  a dense-only vector store still has capability data, it's just all-false,
 *  so that renders "dense only" rather than falling through to something else
 *  in this column. */
function capabilitySummary(capabilities: Record<string, unknown> | null): string | null {
  if (!capabilities) return null;
  if (typeof capabilities.dim === 'number') return `${capabilities.dim}-dim`;
  const flags: string[] = [];
  if (capabilities.native_hybrid) flags.push('native hybrid');
  if (capabilities.native_keyword) flags.push('native keyword');
  return flags.length > 0 ? flags.join(', ') : 'dense only';
}

function PluginRow({
  plugin,
  onToggle,
  busy,
}: {
  plugin: Plugin;
  onToggle: (enabled: boolean) => void;
  busy: boolean;
}) {
  return (
    <Tr>
      <Td className="font-medium text-ink">
        {plugin.name}
        {plugin.status === 'failed' && (
          <span className="block text-xs font-normal text-danger-ink">
            Failed to load{plugin.error ? `: ${plugin.error}` : ''}
          </span>
        )}
      </Td>
      <Td fit>{plugin.version ? `v${plugin.version}` : '—'}</Td>
      <Td>{plugin.kinds.join(', ')}</Td>
      <Td fit>{plugin.node_count}</Td>
      <Td fit>
        {/* A quarantined plugin has nothing loaded to switch on or off. */}
        <Switch
          checked={plugin.enabled}
          disabled={busy || plugin.status === 'failed'}
          onCheckedChange={onToggle}
          aria-label={`${plugin.enabled ? 'Disable' : 'Enable'} ${plugin.name}`}
        />
      </Td>
    </Tr>
  );
}

function NodesSection({
  plugins,
  toggle,
}: {
  plugins: ReturnType<typeof useQuery<{ items: Plugin[] }>>;
  toggle: ReturnType<typeof useMutation<Plugin, unknown, { name: string; enabled: boolean }>>;
}) {
  if (plugins.isLoading) {
    return (
      <Section title="Nodes" density="page">
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
        </div>
      </Section>
    );
  }
  if (plugins.isError) {
    return (
      <Section title="Nodes" density="page">
        <p className="p-4 text-sm text-danger-ink">
          Couldn&apos;t load your node plugins — refresh to try again.
        </p>
      </Section>
    );
  }
  const items = plugins.data?.items ?? [];
  if (items.length === 0) {
    return (
      <Section title="Nodes" density="page">
        <div className="flex flex-col items-center justify-center px-6 py-16 text-center">
          <p className="text-sm text-ink-2">No plugins installed.</p>
          <p className="mt-1 text-xs text-ink-3">
            Plugins installed on the server appear here after a restart.
          </p>
        </div>
      </Section>
    );
  }
  return (
    <Section title="Nodes" count={`· ${items.length}`} density="page">
      {toggle.isError && (
        <p className="border-b border-line p-3 text-sm text-danger-ink">
          Couldn&apos;t update that plugin — refresh and try again.
        </p>
      )}
      <TableFrame label="Installed node plugins">
        <Table>
          <thead>
            <tr>
              <Th>Plugin</Th>
              <Th fit>Version</Th>
              <Th>Kinds</Th>
              <Th fit>Steps</Th>
              <Th fit>Enabled</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((plugin) => (
              <PluginRow
                key={plugin.name}
                plugin={plugin}
                busy={toggle.isPending}
                onToggle={(enabled) => toggle.mutate({ name: plugin.name, enabled })}
              />
            ))}
          </tbody>
        </Table>
      </TableFrame>
    </Section>
  );
}

function ExtensionRow({ extension }: { extension: Extension }) {
  // Capabilities are the family-specific facts the manifest doesn't carry
  // (native hybrid/keyword search, embedding width) — server-populated only
  // for the code-tier vector-store/embedding-provider families today, so this
  // falls back to the distribution name for every other code extension, and
  // to an em dash for declarative ones (which have neither).
  const detail = capabilitySummary(extension.capabilities) ?? extension.plugin ?? '—';
  return (
    <Tr>
      <Td className="font-medium text-ink" title={extension.manifest.description || undefined}>
        {extension.manifest.display_name}
      </Td>
      {/* An undeclared implementation's whole manifest — version included —
          is synthesized, not measured (`declared: false`); showing "v1" next
          to it would read as a real, author-set number. */}
      <Td fit>{extension.declared ? `v${extension.manifest.version}` : '—'}</Td>
      <Td fit>
        <Badge tone={extension.tier === 'code' ? 'neutral' : 'brand'}>
          {extension.tier === 'code' ? 'Code' : 'Declarative'}
        </Badge>
      </Td>
      <Td>{detail}</Td>
    </Tr>
  );
}

function FamilySection({ family, items }: { family: string; items: Extension[] }) {
  return (
    <Section title={installedFamilyLabel(family)} count={`· ${items.length}`} density="page">
      <TableFrame label={`${installedFamilyLabel(family)} extensions`}>
        <Table>
          <thead>
            <tr>
              <Th>Name</Th>
              <Th fit>Version</Th>
              <Th fit>Tier</Th>
              <Th>Detail</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((extension) => (
              <ExtensionRow key={`${extension.family}:${extension.name}`} extension={extension} />
            ))}
          </tbody>
        </Table>
      </TableFrame>
    </Section>
  );
}

/* ---------------------------------------------------------------- Declared */

/** Enough of a sha256 to compare two by eye; the full value is in the title. */
function shortHash(hash: string): string {
  return hash.slice(0, 12);
}

/** Requirement lines are typed one-per-line. Blanks are dropped here; the
 *  server normalizes and sorts what survives. */
function parseRequirementLines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

function RequirementList({ requirements }: { requirements: string[] }) {
  if (requirements.length === 0) {
    return (
      <p className="px-4.5 py-4 text-sm text-ink-2">
        No third-party distributions are declared — an empty set is a desired state like any
        other, not a missing answer.
      </p>
    );
  }
  return (
    <ul className="divide-y divide-line">
      {requirements.map((line) => (
        <li key={line} className="px-4.5 py-2.5 font-mono text-sm text-ink">
          {line}
        </li>
      ))}
    </ul>
  );
}

function RevisionMeta({ revision }: { revision: PluginSetRevision }) {
  return (
    <>
      Revision {revision.revision} · <Timestamp iso={revision.created_at} /> ·{' '}
      <span className="font-mono">{revision.created_by}</span>
    </>
  );
}

function CurrentRevisionSection({ pluginSet }: { pluginSet: PluginSet }) {
  const current = pluginSet.current;
  return (
    <Section
      title="Declared plugin set"
      description="The pinned requirement lines this instance is meant to be built from. Recorded here; installed only by an image build."
      count={current ? `· ${current.requirements.length}` : undefined}
      density="page"
      footnote={
        <>
          Set hash <span className="font-mono">{shortHash(pluginSet.set_hash)}</span> — what a
          component reports at boot so the rollout below can compare.
        </>
      }
    >
      {current ? (
        <>
          <div className="border-b border-line px-4.5 py-3">
            <p className="text-xs text-ink-3">
              <RevisionMeta revision={current} />
            </p>
            {current.note && <p className="mt-1 text-sm text-ink-2">{current.note}</p>}
          </div>
          <RequirementList requirements={current.requirements} />
        </>
      ) : (
        <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
          <p className="text-sm text-ink-2">No plugin set has been declared.</p>
          <p className="mt-1 max-w-md text-xs text-ink-3">
            Nothing has been written yet, so there is no desired state to compare a running
            component against. Declaring one below does not change what is running.
          </p>
        </div>
      )}
    </Section>
  );
}

function RolloutSection({ rollout }: { rollout: UseQueryResult<Rollout> }) {
  if (rollout.isPending) {
    return (
      <Section title="Rollout" density="page">
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
        </div>
      </Section>
    );
  }
  if (rollout.isError) {
    return (
      <Section title="Rollout" density="page">
        <p className="p-4 text-sm text-danger-ink">
          Couldn&apos;t load the rollout — refresh to try again.
        </p>
      </Section>
    );
  }
  const { components, converged, desired_set_hash: desiredHash } = rollout.data;
  return (
    <Section
      title="Rollout"
      description="Which components have booted an image built from the declared set. Report-only — a component whose hash differs keeps serving."
      density="page"
      actions={
        <StatusDot
          tone={converged ? 'good' : 'warn'}
          label={converged ? 'Every component converged' : 'Not converged'}
        />
      }
    >
      {components.length === 0 ? (
        // The server reports `converged: false` here deliberately: nothing has
        // confirmed anything, and "no evidence of divergence" is not
        // convergence. Say that, rather than showing an empty green table.
        <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
          <p className="text-sm text-ink-2">No component has reported its plugin set.</p>
          <p className="mt-1 max-w-md text-xs text-ink-3">
            Nothing has confirmed what it is running, so this instance counts as not converged —
            not as converged with nothing to check. Components report at boot.
          </p>
        </div>
      ) : (
        <TableFrame label="What each component is running">
          <Table>
            <thead>
              <tr>
                <Th>Component</Th>
                <Th fit>Running</Th>
                <Th>Set hash</Th>
                <Th fit>Booted</Th>
              </tr>
            </thead>
            <tbody>
              {components.map((component) => (
                <Tr key={component.component}>
                  <Td className="font-medium text-ink">{component.component}</Td>
                  <Td fit>
                    <StatusDot
                      tone={component.converged ? 'good' : 'warn'}
                      label={component.converged ? 'Declared set' : 'An older set'}
                    />
                  </Td>
                  <Td className="font-mono text-ink-3">
                    {component.set_hash ? shortHash(component.set_hash) : '—'}
                  </Td>
                  <TdDate iso={component.booted_at} />
                </Tr>
              ))}
            </tbody>
          </Table>
        </TableFrame>
      )}
      <p className="border-t border-line px-4.5 py-2.5 text-xs text-ink-3">
        Target hash <span className="font-mono">{shortHash(desiredHash)}</span>
      </p>
    </Section>
  );
}

function DeclareRevisionForm({
  current,
  canDeclare,
  onDeclared,
}: {
  current: PluginSetRevision | null;
  canDeclare: boolean;
  onDeclared: (revision: PluginSetRevision) => void;
}) {
  const queryClient = useQueryClient();
  // A revision is the **whole** desired set, not a delta — so the box starts
  // from the current lines. An operator adding one plugin to an empty box
  // would otherwise un-declare everything else without being told.
  const [requirements, setRequirements] = useState(() =>
    (current?.requirements ?? []).join('\n'),
  );
  const [note, setNote] = useState('');
  // The box is seeded once, on mount — but `pluginSet` is a plain react-query
  // read that can refetch in the background (window focus, another tab) while
  // this form sits open. If a second operator declares a revision in the
  // meantime, this form is now seeded from a stale one; submitting it would
  // silently discard whatever they just recorded, which is exactly the harm
  // the whole-set prefill above exists to prevent, just from a different
  // direction. `baseline` pins the hash this form was actually seeded from,
  // independent of `current` re-rendering with fresher data.
  const baseline = useRef(current?.set_hash ?? null);
  const stale = current?.set_hash !== undefined && current.set_hash !== baseline.current;

  const declare = useMutation({
    mutationFn: () =>
      declarePluginSet({ requirements: parseRequirementLines(requirements), note: note.trim() }),
    onSuccess: (revision) => {
      // Re-seed from the server's normalized, sorted lines rather than leaving
      // the operator's raw typing in the box — the next revision starts from
      // what was actually stored.
      setRequirements(revision.requirements.join('\n'));
      setNote('');
      baseline.current = revision.set_hash;
      // Prefix match: invalidates the plugin set and its rollout together.
      void queryClient.invalidateQueries({ queryKey: ['plugin-set'] });
      onDeclared(revision);
    },
  });

  const reloadCurrent = () => {
    setRequirements((current?.requirements ?? []).join('\n'));
    baseline.current = current?.set_hash ?? null;
  };

  return (
    <form
      className="flex flex-col gap-4 p-4.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (canDeclare && !declare.isPending && !stale) declare.mutate();
      }}
    >
      {/* Normative: the form must state that writing a revision changes
          nothing until an image is built from it. A UI that implies
          "saved = installed" misrepresents, which is the property that
          makes exposing this API safe to show at all. Not a tooltip. */}
      <Notice tone="info" title="Declaring is not installing">
        <p>Writing a revision changes nothing until an operator builds an image from it.</p>
        <p className="mt-1.5">
          A revision only records pinned lines in a table. Code enters this deployment at
          image-build time, outside the running service: an operator runs{' '}
          <code className="font-mono">tamtree plugins export-requirements</code>, builds a new
          image from these lines and redeploys. Until then every component keeps running what it
          booted with.
        </p>
      </Notice>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="plugin-set-requirements">Pinned requirements</Label>
        <Textarea
          id="plugin-set-requirements"
          rows={6}
          value={requirements}
          disabled={!canDeclare}
          onChange={(event) => setRequirements(event.target.value)}
          placeholder={'acme-tamtree-confluence==1.2.0\nacme-tamtree-jira==0.4.1'}
          className="font-mono"
        />
        <p className="text-xs text-ink-3">
          One pinned pip requirement per line. This replaces the whole declared set rather than
          adding to it, so the current lines start out filled in — delete one to drop that
          distribution from the next image. An empty box declares no third-party plugins.
        </p>
      </div>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="plugin-set-note">Note</Label>
        <Input
          id="plugin-set-note"
          value={note}
          disabled={!canDeclare}
          onChange={(event) => setNote(event.target.value)}
          placeholder="Why this changed — one line, for the history."
        />
      </div>

      {stale && (
        <p className="text-sm text-warn-ink">
          Someone declared a newer revision while this form was open. Recording now would
          overwrite it.{' '}
          <button type="button" className="underline" onClick={reloadCurrent}>
            Reload the current lines
          </button>{' '}
          before recording.
        </p>
      )}

      {declare.isError && (
        <p className="text-sm text-danger-ink">
          {errorMessage(declare.error, "Couldn't record that revision — try again.")}
        </p>
      )}

      <div className="flex items-center justify-between gap-4">
        <p className="text-xs text-ink-3">
          {canDeclare
            ? 'Recorded against your account in the workspace audit trail.'
            : 'Only a workspace owner can declare a revision. You can read the set and its rollout here.'}
        </p>
        <Button type="submit" disabled={!canDeclare || stale} loading={declare.isPending}>
          {declare.isPending ? 'Recording…' : 'Record revision'}
        </Button>
      </div>
    </form>
  );
}

function HistorySection({ history }: { history: PluginSetRevision[] }) {
  if (history.length === 0) return null;
  return (
    <Section
      title="History"
      count={`· ${history.length}`}
      description="Earlier revisions, newest first."
      density="page"
    >
      <ul className="divide-y divide-line">
        {history.map((revision) => (
          <li key={revision.revision} className="px-4.5 py-3">
            <p className="text-xs text-ink-3">
              <RevisionMeta revision={revision} />
            </p>
            <p className="mt-1 text-sm text-ink-2">
              {revision.note || <span className="text-ink-3">No note.</span>}
            </p>
            <p className="mt-1 text-xs text-ink-3">
              {revision.requirements.length === 1
                ? '1 pinned line'
                : `${revision.requirements.length} pinned lines`}{' '}
              · <span className="font-mono">{shortHash(revision.set_hash)}</span>
            </p>
          </li>
        ))}
      </ul>
    </Section>
  );
}

function DeclaredTab({
  pluginSet,
  rollout,
  canDeclare,
}: {
  pluginSet: UseQueryResult<PluginSet>;
  rollout: UseQueryResult<Rollout>;
  canDeclare: boolean;
}) {
  const [declared, setDeclared] = useState<PluginSetRevision | null>(null);

  if (pluginSet.isPending) {
    return (
      <div className="flex flex-col gap-2">
        <Skeleton className="h-8 w-full" />
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }
  if (pluginSet.isError) {
    // A hosted refusal never reaches here — the tab isn't rendered at all in
    // that case. A role refusal is a fact about this account, so it gets its
    // own line rather than the generic "refresh to try again".
    return isRoleRefusal(pluginSet.error) ? (
      <p className="text-sm text-ink-2">
        Only an admin or owner can see the declared plugin set for this instance.
      </p>
    ) : (
      <p className="text-sm text-danger-ink">
        Couldn&apos;t load the declared plugin set — refresh to try again.
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <CurrentRevisionSection pluginSet={pluginSet.data} />
      <RolloutSection rollout={rollout} />
      <Section
        title="Declare a revision"
        description="Append a new desired state. This is a record, not an install."
        density="page"
      >
        {declared && (
          <div className="border-b border-line p-4.5">
            <Notice
              tone="success"
              title={`Revision ${declared.revision} recorded — nothing is installed yet`}
            >
              The pinned lines are stored. An operator still has to build an image from them and
              redeploy before any of this code runs; the rollout above will show each component
              picking it up.
            </Notice>
          </div>
        )}
        <DeclareRevisionForm
          current={pluginSet.data.current}
          canDeclare={canDeclare}
          onDeclared={setDeclared}
        />
      </Section>
      <HistorySection history={pluginSet.data.history} />
    </div>
  );
}

/* ---------------------------------------------------------------- Develop */

/** Where the two documents this tab points at live.
 *
 *  Plain repo-relative paths, deliberately not links: `tamtree.dev` — the one
 *  domain this app has ever pointed at for docs (`AppShell.tsx`'s Help link) —
 *  is unregistered (`README.md`'s own domain-availability table: "RDAP 404",
 *  "available"), and `mkdocs.yml` has no `site_url`, so there is no live base
 *  this app can honestly link to. An exact, checkable repo path beats a link
 *  that may 404 — and it works for an operator on an air-gapped instance or
 *  reading a fork, where a hosted-docs link never would anyway. The docs moved
 *  to their own repo (tamtree-ai/tamtree-docs), so each path names that repo. */
const DOCS: { title: string; blurb: string; path: string }[] = [
  {
    title: 'Authoring nodes & tools',
    blurb: 'The code tier end to end: the SDK Protocols, the manifest, entry points, contract tests.',
    path: 'tamtree-docs/docs/developer-guide/add-capabilities/nodes-and-tools.md',
  },
  {
    title: 'Declarative extensions (YAML)',
    blurb: 'The declarative tier: the resource schema, how it ships in a template package, what it can express.',
    path: 'tamtree-docs/docs/developer-guide/package/declarative-extensions.md',
  },
];

const TIER_LABEL: Record<ExtensionTier, string> = {
  declarative: 'Declarative',
  code: 'Code',
};

/** Declarative first: it is the tier that installs at runtime and works on every
 *  profile, so it is the one most readers can act on. Independent of the order
 *  the API returns, which is sorted rather than editorial. */
const TIER_ORDER: ExtensionTier[] = ['declarative', 'code'];

function orderedTiers(tiers: ScaffoldTier[]): ScaffoldTier[] {
  return [...tiers].sort((a, b) => TIER_ORDER.indexOf(a.tier) - TIER_ORDER.indexOf(b.tier));
}

function CommandLine({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(command).then(
      () => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      },
      () => setCopied(false),
    );
  };
  return (
    <div className="flex items-center gap-2">
      <pre className="min-w-0 flex-1 overflow-x-auto rounded-btn bg-surface-2 px-2.5 py-1.5 text-xs leading-relaxed text-ink">
        <code>{command}</code>
      </pre>
      <Button variant="ghost" size="sm" onClick={copy} aria-label={`Copy: ${command}`}>
        {copied ? 'Copied' : 'Copy'}
      </Button>
    </div>
  );
}

function ScaffoldFamilyRow({ item }: { item: ScaffoldFamily }) {
  const tiers = orderedTiers(item.tiers);
  const accepted = tiers.filter((tier) => tier.supported);
  return (
    <li className="px-4.5 py-3.5">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span className="text-sm font-medium text-ink">{familyLabel(item.family)}</span>
        <Identifier>{item.family}</Identifier>
        <span className="ml-auto flex items-center gap-1.5">
          {/* The badge set *is* the matrix row: a tier with no badge is one
              The capability matrix does not grant this family. Same tones as the Installed
              tab's tier column, so one vocabulary reads across both. */}
          {accepted.map((tier) => (
            <Badge key={tier.tier} tone={tier.tier === 'code' ? 'neutral' : 'brand'}>
              {TIER_LABEL[tier.tier]}
            </Badge>
          ))}
        </span>
      </div>
      <div className="mt-2.5 flex flex-col gap-2">
        {accepted.map((tier) => (
          <div key={tier.tier} className="flex flex-col gap-1">
            <span className="text-xs font-semibold uppercase tracking-wide text-ink-3">
              {TIER_LABEL[tier.tier]}
            </span>
            {tier.command ? (
              <CommandLine command={tier.command} />
            ) : (
              // Accepted by the matrix, with nothing to run yet. Both halves
              // are true at once — `nodes` carries the declarative tier in full
              // and still has no resource schema — so the reason is
              // shown rather than the badge quietly dropped or a command that
              // would fail printed in its place.
              <p className="text-xs text-ink-3">{tier.unavailable}</p>
            )}
          </div>
        ))}
      </div>
    </li>
  );
}

function DevelopTab({ scaffolds }: { scaffolds: UseQueryResult<ScaffoldFamilyPage> }) {
  return (
    <div className="flex flex-col gap-6">
      <Section
        title="Two authoring tiers"
        description="Every extension is a manifest plus an implementation. The tiers differ only in what the implementation is."
        density="page"
      >
        <dl className="divide-y divide-line">
          <div className="px-4.5 py-3.5">
            <dt className="flex items-center gap-2">
              <Badge tone="brand">Declarative</Badge>
              <span className="text-sm font-medium text-ink">YAML, no Python</span>
            </dt>
            <dd className="mt-1.5 text-sm text-ink-2">
              A spec the core runtime interprets, shipped inside a template package and installed
              through the ordinary template-import pipeline. No tenant code executes, so it is the
              one authoring path that works on a hosted, multi-tenant install.
            </dd>
          </div>
          <div className="px-4.5 py-3.5">
            <dt className="flex items-center gap-2">
              <Badge tone="neutral">Code</Badge>
              <span className="text-sm font-medium text-ink">A Python class behind an SDK Protocol</span>
            </dt>
            <dd className="mt-1.5 text-sm text-ink-2">
              Discovered through entry points at boot and run in-process. Self-host or a verified
              image only: code enters a deployment at image-build time, not from this
              page — on a self-host instance, declare the distribution on the Declared tab, then
              build an image from it.
            </dd>
          </div>
        </dl>
      </Section>

      <Section
        title="Families and tiers"
        description="Which tier each family accepts, and the command that scaffolds it. Read from the CLI's own capability matrix, so this page cannot drift from what `tamtree new` accepts."
        count={scaffolds.data ? `· ${scaffolds.data.items.length}` : undefined}
        density="page"
      >
        {scaffolds.isPending && (
          <div className="flex flex-col gap-2 p-4">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
          </div>
        )}
        {scaffolds.isError && (
          <p className="p-4 text-sm text-danger-ink">
            Couldn&apos;t load the scaffold matrix — refresh to try again. It is deliberately not
            duplicated in this page, so there is nothing to fall back to.
          </p>
        )}
        {scaffolds.data && (
          <ul aria-label="Families and tiers" className="divide-y divide-line">
            {scaffolds.data.items.map((item) => (
              <ScaffoldFamilyRow key={item.family} item={item} />
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Reference"
        description="The two documents that cover authoring end to end. They ship in the Tamtree repo under docs/."
        density="page"
      >
        <ul className="divide-y divide-line">
          {DOCS.map((doc) => (
            <li key={doc.path} className="px-4.5 py-3.5">
              <p className="text-sm font-medium text-ink">{doc.title}</p>
              <p className="mt-1 text-sm text-ink-2">{doc.blurb}</p>
              <p className="mt-1">
                <Identifier>{doc.path}</Identifier>
              </p>
            </li>
          ))}
        </ul>
      </Section>
    </div>
  );
}

/* -------------------------------------------------------------------- Page */

export function ExtensionsPage() {
  const queryClient = useQueryClient();
  const [tab, setTab] = useState('installed');
  // Built-ins ship with the product: nobody adds or removes them, so the list
  // starts as "what you added" (nav-focus). One switch brings them back.
  const [showBuiltIn, setShowBuiltIn] = useState(false);

  const plugins = useQuery({ queryKey: ['plugins'], queryFn: listPlugins });
  const toggle = useMutation({
    mutationFn: ({ name, enabled }: { name: string; enabled: boolean }) =>
      patchPlugin(name, enabled),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['plugins'] });
      void queryClient.invalidateQueries({ queryKey: ['node-types'] });
      // A distribution can register more than a node (`PluginRegistry` tracks
      // membership per group, not per family) — disabling it can drop that
      // plugin's rows from other families' sections on this same page too.
      void queryClient.invalidateQueries({ queryKey: ['extensions'] });
    },
  });

  // Code nodes are excluded from this fetch's grouping — they have their own
  // record (`workspace_plugins`) and their own section above, sourced from
  // `/api/plugins` instead so a disabled one still shows up to re-enable.
  // Declarative nodes have no such record, so they stay in the union and get
  // their own "Nodes (declarative)" section from the loop below.
  const extensions = useQuery({
    queryKey: ['extensions', 'all'],
    queryFn: () => listExtensions(),
  });

  // Fetched eagerly on mount, not on first click, because its **response** is
  // what decides whether the tab exists: nothing in the frontend exposes the
  // hosted/self-host profile ahead of time, so a `403 not_available` is the
  // signal (see `lib/api/plugin-set.ts`). `retry: false` because a refusal is a
  // settled answer, not a flake — retrying it only delays the decision.
  const pluginSet = useQuery({
    queryKey: ['plugin-set'],
    queryFn: getPluginSet,
    retry: false,
  });

  // `GET /api/admin/plugin-set` is admin-gated server-side, and that role check
  // runs *before* the hosted-profile refusal — so a viewer/editor account gets
  // `403 forbidden` on every profile, hosted included, never `not_available`.
  // A plain `!isHostedRefusal` read of that response can't tell "you personally
  // lack admin" from "this instance doesn't have this surface at all", and on
  // hosted the honest answer is always the latter regardless of role. Below
  // admin, hide unconditionally rather than guess; only an admin/owner account
  // actually reaches `_refuse_on_hosted()` server-side, so only for them is
  // `not_available` a reliable signal.
  const isAdminOrOwner = useCan('write:settings'); // reading the plugin set

  // The tab is withheld until that first response has settled rather than shown
  // optimistically and pulled: a hosted operator must never get as far as
  // clicking a tab that then errors ("hidden rather than rendered-then-errored").
  const declaredVisible =
    isAdminOrOwner && !pluginSet.isPending && !isHostedRefusal(pluginSet.error);

  const rollout = useQuery({
    queryKey: ['plugin-set', 'rollout'],
    queryFn: getPluginSetRollout,
    retry: false,
    enabled: declaredVisible,
  });

  // `POST /api/admin/plugin-set` is owner-only in `STUDIO_AUTHZ_MATRIX`, while
  // the GET is admin — so an admin can legitimately read this tab and not
  // write to it. Disabling the form beats a 403 on submit; the server is still
  // the boundary.
  const canDeclare = useCan('declare:plugins');

  // Static reference content, fetched only once the tab is opened: it is a
  // documentation surface nobody lands on, and unlike the plugin set its
  // response decides nothing about the tab bar — Develop is always offered.
  // Scaffolding is CLI-only and self-host-relevant, but *what the CLI can
  // scaffold* is true on every profile, and hiding it would leave a hosted
  // author with no answer at all.
  const scaffolds = useQuery({
    queryKey: ['extension-scaffolds'],
    queryFn: listScaffoldFamilies,
    enabled: tab === 'develop',
    staleTime: Infinity,
  });

  const families = new Map<string, Extension[]>();
  for (const item of extensions.data?.items ?? []) {
    if (item.family === 'nodes' && item.tier === 'code') continue;
    if (!showBuiltIn && item.manifest.group_label === 'Built-in') continue;
    const group = families.get(item.family) ?? [];
    group.push(item);
    families.set(item.family, group);
  }
  const familyKeys = [...families.keys()].sort((a, b) =>
    installedFamilyLabel(a).localeCompare(installedFamilyLabel(b)),
  );

  const installedCount =
    (plugins.data?.items.length ?? 0) +
    [...families.values()].reduce((total, group) => total + group.length, 0);
  // `undefined` rather than a fabricated `0` when the fetch hasn't actually
  // succeeded — a `0` beside "Declared" reads as "nothing declared", not
  // "still loading" or "couldn't load", and this tab only ever renders once
  // `pluginSet` has settled at all (`declaredVisible`), so a failed fetch here
  // is a real possibility, not just the pending state.
  const declaredCount = pluginSet.data ? pluginSet.data.current?.requirements.length ?? 0 : undefined;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Extensions"
        lede="Everything installed here — nodes, tools, guardrails, and more."
        docs="developer-guide/package"
      />

      <Tabs className="mt-5" value={tab} onValueChange={setTab}>
        <TabsList aria-label="Extensions view" variant="underline">
          <TabsTrigger value="installed">
            Installed <TabCount count={installedCount} active={tab === 'installed'} />
          </TabsTrigger>
          {declaredVisible && (
            <TabsTrigger value="declared">
              Declared
              {declaredCount !== undefined && (
                <TabCount count={declaredCount} active={tab === 'declared'} />
              )}
            </TabsTrigger>
          )}
          {/* No count: this tab is reference material, not an inventory of
              anything this instance has. A "13" beside it would read as a
              thing-count like the two on its left. */}
          <TabsTrigger value="develop">Develop</TabsTrigger>
        </TabsList>

        <TabsContent value="installed" className="mt-6">
          <div className="flex flex-col gap-6">
            <Label variant="row" className="flex items-center gap-2">
              <Switch
                checked={showBuiltIn}
                onCheckedChange={setShowBuiltIn}
                aria-label="Show built-in"
              />
              Show built-in
              <span className="text-xs text-ink-3">
                Ships with Tamtree. Hidden unless you want to check what is available.
              </span>
            </Label>
            <NodesSection plugins={plugins} toggle={toggle} />

            {extensions.isLoading && (
              <div className="flex flex-col gap-2">
                <Skeleton className="h-8 w-full" />
                <Skeleton className="h-24 w-full" />
              </div>
            )}
            {extensions.isError && (
              <p className="text-sm text-danger-ink">
                Couldn&apos;t load your extensions — refresh to try again.
              </p>
            )}
            {familyKeys.map((family) => (
              <FamilySection key={family} family={family} items={families.get(family)!} />
            ))}
          </div>
        </TabsContent>

        {declaredVisible && (
          <TabsContent value="declared" className="mt-6">
            <DeclaredTab pluginSet={pluginSet} rollout={rollout} canDeclare={canDeclare} />
          </TabsContent>
        )}

        <TabsContent value="develop" className="mt-6">
          <DevelopTab scaffolds={scaffolds} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
