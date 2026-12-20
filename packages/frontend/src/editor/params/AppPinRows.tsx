import { useQuery } from '@tanstack/react-query';

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue, noticeBox } from '../../components/ui';
import { getAppRuntime } from '../../lib/api/app-runtime';
import { listAppVersions, listApps } from '../../lib/api/apps';
import { cn } from '../../lib/ui/utils';
import { PanelField } from './PanelField';

/** App node: the pin — App, version, entrypoint — as three
 *  dependent pickers rather than three ids typed by hand.
 *
 *  Dependent is the whole reason this is a component and not three manifest
 *  fields: the versions belong to the chosen App and the entrypoints belong to
 *  the chosen version, and the `load_options_method` registry's loaders take no
 *  arguments, so it can populate the first and neither of the others.
 *
 *  **The upgrade prompt lives here**. A pin does not follow the App —
 *  that is what stops a merge to main from changing a live flow — so a newer
 *  version is offered as a sentence with a button, never applied. Moving is one
 *  click and it is the author's click.
 */
export function AppPinRows({
  values,
  onChange,
}: {
  values: Record<string, unknown>;
  onChange: (name: string, value: unknown) => void;
}) {
  const apps = useQuery({ queryKey: ['apps'], queryFn: listApps });
  const appId = typeof values.app_id === 'string' ? values.app_id : '';
  const versions = useQuery({
    queryKey: ['app-versions', appId],
    queryFn: () => listAppVersions(appId),
    enabled: Boolean(appId),
  });
  const rows = versions.data ?? [];
  const pinned = values.app_version == null ? '' : String(values.app_version);
  const selected = rows.find((row) => String(row.version) === pinned) ?? null;
  const newest = rows[0] ?? null; // the API returns newest first
  const entrypoint = typeof values.entrypoint === 'string' ? values.entrypoint : '';
  const offered = selected?.entrypoints ?? [];

  /* Choosing an App abandons a version and an entrypoint that belonged to a
     different App — keeping them would leave a pin that reads as configured
     and resolves to nothing at save. */
  const chooseApp = (next: string) => {
    onChange('app_id', next);
    onChange('app_version', '');
    onChange('entrypoint', '');
  };
  const chooseVersion = (next: string) => {
    onChange('app_version', next);
    const version = rows.find((row) => String(row.version) === next);
    if (entrypoint && version && !version.entrypoints.includes(entrypoint)) {
      onChange('entrypoint', '');
    }
  };

  /* Three rows of the card, not one: each picker is a param of its own. */
  return (
    <>
      <PanelField label="App">
        <Select value={appId || undefined} onValueChange={chooseApp}>
          <SelectTrigger aria-label="App">
            <SelectValue placeholder="Choose an App" />
          </SelectTrigger>
          <SelectContent>
            {(apps.data ?? []).map((app) => (
              <SelectItem key={app.id} value={app.id}>
                {app.name} ({app.slug})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {apps.data?.length === 0 && (
          <p className="text-sm text-ink-3">
            No Apps published yet. An App is published from your terminal or your CI —
            <code className="px-1 font-mono">tamtree publish</code>— and this step runs one of
            its entrypoints.
          </p>
        )}
      </PanelField>

      <PanelField label="Version">
        <Select
          value={pinned || undefined}
          onValueChange={chooseVersion}
          disabled={!appId || rows.length === 0}
        >
          <SelectTrigger aria-label="Version">
            <SelectValue placeholder={appId ? 'Choose a version' : 'Choose an App first'} />
          </SelectTrigger>
          <SelectContent>
            {rows.map((row) => (
              <SelectItem key={row.id} value={String(row.version)}>
                v{row.version}
                {row.label ? ` · ${row.label}` : ''}
                {row.status === 'ready' ? '' : ` · ${row.status}`}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {appId && !versions.isPending && rows.length === 0 && (
          <p className="text-sm text-ink-3">
            This App has no published versions yet, so there is nothing to pin.
          </p>
        )}
        {pinned && !versions.isPending && rows.length > 0 && !selected && (
          <p className="text-sm text-warn-ink">
            Version {pinned} is not in this App any more — choose one that is.
          </p>
        )}
        {selected?.status === 'failed' && (
          <p className="text-sm text-warn-ink">
            v{selected.version} failed to build, so it can never run. Publish a new version.
          </p>
        )}
        {selected && (selected.status === 'pending' || selected.status === 'building') && (
          <p className="text-sm text-ink-3">
            v{selected.version} is still building. You can save this step now; it runs once the
            build finishes.
          </p>
        )}
        {selected && newest && newest.version > selected.version && (
          <p className={cn('flex flex-wrap items-center gap-1.5 rounded-btn border px-2.5 py-1.5 text-sm text-ink-2', noticeBox('info'))}>
            v{newest.version} is available. This step stays on v{selected.version} until you move
            it.
            <button
              type="button"
              className="touch-target rounded-btn border border-line-2 px-2 py-0.5 font-semibold text-ink-2 hover:bg-surface-2"
              onClick={() => chooseVersion(String(newest.version))}
            >
              Move to v{newest.version}
            </button>
          </p>
        )}
      </PanelField>

      <PanelField label="Entrypoint">
        <Select
          value={entrypoint || undefined}
          onValueChange={(next) => onChange('entrypoint', next)}
          disabled={offered.length === 0}
        >
          <SelectTrigger aria-label="Entrypoint">
            <SelectValue placeholder={selected ? 'Choose an entrypoint' : 'Choose a version first'} />
          </SelectTrigger>
          <SelectContent>
            {offered.map((name) => (
              <SelectItem key={name} value={name}>
                {name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {selected && entrypoint && !offered.includes(entrypoint) && (
          <p className="text-sm text-warn-ink">
            v{selected.version} has no <span className="font-mono">{entrypoint}</span> — it offers{' '}
            {offered.join(', ')}.
          </p>
        )}
      </PanelField>
    </>
  );
}

/** The App Runtime tier, said in the one place an author meets it.
 *
 *  The server already refuses an App step at publish on a workspace without the
 *  entitlement, and a 403 arriving after ten steps have been wired is the worst
 *  moment to learn it. Deliberately not a disabled panel: what is configured
 *  here stays configured, because a plan can change and re-typing a pin
 *  afterwards would be a second punishment for the same state. */
export function AppTierNotice() {
  const runtime = useQuery({ queryKey: ['app-runtime'], queryFn: getAppRuntime });
  if (runtime.isPending || runtime.data?.entitled !== false) return null;
  return (
    <p className="rounded-btn bg-surface-2 px-3 py-2 text-sm text-ink-2">
      App steps run in your workspace’s own App Runtime, which this plan doesn’t include. You can
      configure this step, but the flow won’t publish until the App Runtime is on.
    </p>
  );
}
