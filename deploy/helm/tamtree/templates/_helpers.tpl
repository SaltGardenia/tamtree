{{/* Name helpers */}}
{{- define "tamtree.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "tamtree.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "tamtree.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Labels */}}
{{- define "tamtree.labels" -}}
helm.sh/chart: {{ include "tamtree.chart" . }}
{{ include "tamtree.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: tamtree
{{- end -}}

{{- define "tamtree.selectorLabels" -}}
app.kubernetes.io/name: {{ include "tamtree.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "tamtree.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "tamtree.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "tamtree.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) -}}
{{- end -}}

{{/* Secret holding sensitive env — an operator-supplied existing secret or the
     chart-created one (both expose the same keys, consumed via envFrom). */}}
{{- define "tamtree.secretName" -}}
{{- if .Values.secrets.existingSecret -}}
{{- .Values.secrets.existingSecret -}}
{{- else -}}
{{- printf "%s-secret" (include "tamtree.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/* Pod-level security context.

     The UID must match the image's `tamtree` user, which is **999** (the uid
     `useradd --system` assigns in deploy/docker/Dockerfile). This used to say
     1000, and 1000 exists in no passwd entry in the image — so every pod
     ran as a user the container did not know about. Reads still worked (the
     venv and static assets are world-readable, which is why the kind smoke
     stayed green), but anything resolving a home directory or depending on
     ownership of an image-created path did not. The concrete casualty was the
     JavaScript Code node: Deno resolves its cache directory from the passwd
     entry, found none, and failed before it ran a line of user code.

     Override via `podSecurityContext` if you rebuild the image with a
     different uid. */}}
{{- define "tamtree.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 999
runAsGroup: 999
fsGroup: 999
seccompProfile:
  type: RuntimeDefault
{{- with .Values.podSecurityContext }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Pod security context for a pod running a **third-party** image (the Temporal
     admin-tools Job). Same hardening, minus the uid: 999 is the uid *our* image
     creates, and pinning it onto someone else's image means a container whose
     own user is a different uid runs as a user it has no passwd entry for. That
     is precisely the bug this chart once shipped for its own pods —
     worth not reintroducing one image over. `runAsNonRoot` still holds the
     line that matters. */}}
     The uid must still be **numeric and correct for that image**. `runAsNonRoot`
     alone is not enough: the kubelet refuses to start a container it cannot
     prove is non-root, and it cannot prove it from a named user, so an image
     declaring `USER temporal` fails with

       container has runAsNonRoot and image has non-numeric user (temporal),
       cannot verify user is non-root

     Find it without running the image (its entrypoint may not cooperate):

       cid=$(docker create <image>) && docker cp "$cid:/etc/passwd" - | tar -xO

     Call with (dict "root" $ "uid" <n>). */}}
{{- define "tamtree.thirdPartyPodSecurityContext" -}}
{{- $root := .root -}}
runAsNonRoot: true
runAsUser: {{ .uid }}
runAsGroup: {{ .uid }}
fsGroup: {{ .uid }}
seccompProfile:
  type: RuntimeDefault
{{- with $root.Values.podSecurityContext }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Container-level security context: readOnlyRootFilesystem + no
     privilege escalation + drop ALL capabilities. Writable paths are provided
     as emptyDir mounts (see tamtree.writableVolumes / VolumeMounts). */}}
{{- define "tamtree.containerSecurityContext" -}}
runAsNonRoot: true
readOnlyRootFilesystem: true
allowPrivilegeEscalation: false
capabilities:
  drop:
    - ALL
{{- with .Values.securityContext }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Writable emptyDirs for a readOnlyRootFilesystem app pod: /tmp (general +
     tempfiles) and the agent filesystem sandbox scratch dir.

     `/tmp` carries the code-package cache (`config.codePackages.cacheDir`,
     default `/tmp/tamtree-packages`) at up to `setMaxMb` per package set, plus
     every per-invocation sandbox workdir. An emptyDir with no sizeLimit draws
     from the node's ephemeral storage without a ceiling, so one pod filling it
     evicts every pod on that node, not just itself. `ephemeral.tmpSizeLimit`
     bounds it: the kubelet evicts the offending pod alone once it is crossed.

     Size it at `setMaxMb` x the package sets you expect resident, plus room for
     sandbox scratch. */}}
{{- define "tamtree.writableVolumes" -}}
- name: tmp
  emptyDir:
    sizeLimit: {{ .Values.ephemeral.tmpSizeLimit }}
- name: sandbox
  emptyDir:
    sizeLimit: {{ .Values.ephemeral.sandboxSizeLimit }}
{{- end -}}

{{- define "tamtree.writableVolumeMounts" -}}
- name: tmp
  mountPath: /tmp
- name: sandbox
  mountPath: /var/tamtree/sandbox
{{- end -}}

{{/* Derived connection strings (bundled infra service names, or BYO override). */}}
{{- define "tamtree.databaseUrl" -}}
{{- if .Values.externalDatabase.url -}}
{{- .Values.externalDatabase.url -}}
{{- else if .Values.postgresql.enabled -}}
{{- $pg := .Values.postgresql.auth -}}
{{- printf "postgresql+asyncpg://%s:%s@%s-postgresql:5432/%s" $pg.username $pg.password (include "tamtree.fullname" .) $pg.database -}}
{{- end -}}
{{- end -}}

{{/* Runtime connection: the non-owner tamtree_app role (api/webhook).
     Explicit override wins; else derived from the bundled Postgres. */}}
{{- define "tamtree.runtimeDatabaseUrl" -}}
{{- if .Values.externalDatabase.runtimeUrl -}}
{{- .Values.externalDatabase.runtimeUrl -}}
{{- else if .Values.postgresql.enabled -}}
{{- $pg := .Values.postgresql.auth -}}
{{- printf "postgresql+asyncpg://tamtree_app:%s@%s-postgresql:5432/%s" $pg.appPassword (include "tamtree.fullname" .) $pg.database -}}
{{- end -}}
{{- end -}}

{{/* Worker connection: the non-owner tamtree_engine role. */}}
{{- define "tamtree.engineDatabaseUrl" -}}
{{- if .Values.externalDatabase.engineUrl -}}
{{- .Values.externalDatabase.engineUrl -}}
{{- else if .Values.postgresql.enabled -}}
{{- $pg := .Values.postgresql.auth -}}
{{- printf "postgresql+asyncpg://tamtree_engine:%s@%s-postgresql:5432/%s" $pg.enginePassword (include "tamtree.fullname" .) $pg.database -}}
{{- end -}}
{{- end -}}

{{/* Thread-store connection: the dedicated tamtree_threads role. */}}
{{- define "tamtree.threadsDatabaseUrl" -}}
{{- if .Values.externalDatabase.threadsUrl -}}
{{- .Values.externalDatabase.threadsUrl -}}
{{- else if .Values.postgresql.enabled -}}
{{- $pg := .Values.postgresql.auth -}}
{{- printf "postgresql+asyncpg://tamtree_threads:%s@%s-postgresql:5432/%s" $pg.threadsPassword (include "tamtree.fullname" .) $pg.database -}}
{{- end -}}
{{- end -}}

{{- define "tamtree.redisUrl" -}}
{{- if .Values.externalRedis.url -}}
{{- .Values.externalRedis.url -}}
{{- else if .Values.redis.enabled -}}
{{- printf "redis://%s-redis:6379/0" (include "tamtree.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "tamtree.temporalAddress" -}}
{{- if .Values.config.temporal.address -}}
{{- .Values.config.temporal.address -}}
{{- else if .Values.temporal.enabled -}}
{{- printf "%s-temporal:7233" (include "tamtree.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "tamtree.objectStoreUrl" -}}
{{- $os := .Values.config.objectStore -}}
{{- if $os.prefix -}}
{{- printf "s3://%s/%s" $os.bucket $os.prefix -}}
{{- else -}}
{{- printf "s3://%s" $os.bucket -}}
{{- end -}}
{{- end -}}

{{- define "tamtree.s3EndpointUrl" -}}
{{- if .Values.config.objectStore.endpointUrl -}}
{{- .Values.config.objectStore.endpointUrl -}}
{{- else if .Values.minio.enabled -}}
{{- printf "http://%s-minio:9000" (include "tamtree.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/* Bundled-MinIO root password.

     `tamtree-minio-dev` used to be the default, which meant every install that
     did not think about it shipped the same known credential on its object
     store — and the object store holds run assets and step payloads. The value
     is now empty by default and a password is **generated** instead.

     `lookup` is what makes that safe across upgrades: `randAlphaNum` alone
     would mint a new password on every `helm upgrade`, and MinIO's data volume
     still holds the old one, so the bundled store would lock itself out on the
     second release. Reading back the Secret keeps a generated password stable
     for the life of the release.

     `lookup` returns empty during `helm template` and `--dry-run` (there is no
     cluster to read), so a rendered manifest shows a throwaway value. That is
     expected: the generated password only becomes real at install time. */}}
{{- define "tamtree.minioRootPassword" -}}
{{- if .Values.minio.auth.rootPassword -}}
{{- .Values.minio.auth.rootPassword -}}
{{- else if .Values.secrets.awsSecretAccessKey -}}
{{- .Values.secrets.awsSecretAccessKey -}}
{{- else -}}
{{- $name := printf "%s-secret" (include "tamtree.fullname" .) -}}
{{- $existing := lookup "v1" "Secret" .Release.Namespace $name -}}
{{- if and $existing (index ($existing.data | default dict) "AWS_SECRET_ACCESS_KEY") -}}
{{- index $existing.data "AWS_SECRET_ACCESS_KEY" | b64dec -}}
{{- else -}}
{{- randAlphaNum 24 -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Pod annotations for every Tamtree Deployment.

     `tamtree.dev/plugin-set-hash` is what makes a plugin rollout a *rolling
     update* rather than a manual restart: after CI builds an image from the
     exported requirements, `helm upgrade --set plugins.setHash=<hash>` changes
     the pod template, and Kubernetes drains and replaces each Deployment with
     its own machinery. Nothing here watches or reconciles — drain-and-replace
     is native behaviour, and the plugin rollout deliberately adds no controller.

     Defaults to "none", so a chart that never sets it renders a stable value
     and never rolls on its own. Operator `podAnnotations` merge on top. */}}
{{- define "tamtree.podAnnotations" -}}
tamtree.dev/plugin-set-hash: {{ .Values.plugins.setHash | default "none" | quote }}
{{- with .Values.podAnnotations }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Wait for the bundled Postgres before an app process starts.

     The app Deployments are created before the migrate/provision-roles hooks
     run, so without this the api comes up while Postgres is still starting,
     fails its first connection, and **does not recover** — `/api/health` keeps
     returning 200 (so the pod is Ready and `kubectl rollout status` is happy)
     while every request that touches the database 500s, until something
     restarts the pod. Healthy and not working, which is the failure mode this
     chart keeps producing.

     Only rendered for the bundled Postgres, matching the migrate Job: an
     external database is the operator's to have ready. The non-recovery itself
     is an application behaviour and is referred, not fixed here — this only
     removes the deterministic race. */}}
     Waiting for the *port* is not enough, which is the trap here. Helm creates
     Deployments before post-install hooks, so on every fresh install the api
     starts before `provision-roles` has given `tamtree_app` a LOGIN — it fails
     with `InvalidPasswordError`, and **it never recovers**, even once the role
     is valid. Verified: `psql` authenticates while the api is still 500ing 90
     seconds later, no restart. So this gates on the runtime credential actually
     authenticating, not on the socket being open. */}}
{{- define "tamtree.waitForPostgres" -}}
{{- if .Values.postgresql.enabled }}
initContainers:
  - name: wait-db
    image: {{ include "tamtree.image" . }}
    command:
      - python
      - -c
      - |
        import asyncio, os, sys, asyncpg
        url = os.environ["TAMTREE_DATABASE_URL_RUNTIME"].replace("+asyncpg", "")
        async def main() -> None:
            for _ in range(150):
                try:
                    conn = await asyncpg.connect(url, timeout=5)
                except Exception as exc:
                    print(f"waiting for the runtime role: {type(exc).__name__}", flush=True)
                    await asyncio.sleep(2)
                else:
                    await conn.close()
                    print("runtime role authenticates", flush=True)
                    return
            sys.exit("runtime role never became usable")
        asyncio.run(main())
    envFrom:
      {{- include "tamtree.envFrom" . | nindent 6 }}
    securityContext:
      {{- include "tamtree.containerSecurityContext" . | nindent 6 }}
{{- end }}
{{- end -}}

{{/* Zone-level spread for a role's pods. `ScheduleAnyway` by default, and that
     default is load-bearing: `DoNotSchedule` on a single-zone or single-node
     cluster leaves pods Pending forever rather than merely unbalanced, which
     turns an availability nicety into an outage. Call with
     (dict "root" $ "component" "api"). */}}
{{- define "tamtree.topologySpread" -}}
{{- $root := .root -}}
{{- if $root.Values.topologySpread.enabled -}}
topologySpreadConstraints:
  - maxSkew: {{ $root.Values.topologySpread.maxSkew }}
    topologyKey: {{ $root.Values.topologySpread.topologyKey }}
    whenUnsatisfiable: {{ $root.Values.topologySpread.whenUnsatisfiable }}
    labelSelector:
      matchLabels:
        {{- include "tamtree.selectorLabels" $root | nindent 8 }}
        app.kubernetes.io/component: {{ .component }}
{{- end -}}
{{- end -}}

{{/* Shared envFrom for every Tamtree role: non-secret ConfigMap + secret, then
     any operator-supplied ConfigMap/Secret refs (`extraEnvFrom`).

     Order matters: `extraEnvFrom` comes last, so a key an operator supplies wins
     over the chart's own. That is the point of an escape hatch — if it lost, it
     would not be one. */}}
{{- define "tamtree.envFrom" -}}
- configMapRef:
    name: {{ include "tamtree.fullname" . }}-env
- secretRef:
    name: {{ include "tamtree.secretName" . }}
{{- with .Values.extraEnvFrom }}
{{ toYaml . | trim }}
{{- end }}
{{- end -}}

{{/* Operator-supplied literal env vars, applied to every Tamtree role.

     The chart's ConfigMap enumerates the settings it knows about, and that list
     can never be complete: settings land in the application faster than deploy
     artifacts learn about them. The observability merge made this concrete —
     `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` and friends are read straight from the
     process environment and were unreachable through the chart at any price
     short of editing templates.

     Container `env` beats `envFrom`, so anything set here overrides both the
     ConfigMap and the Secret. */}}
{{/* The env for a role that takes traffic from
     the internet (api, webhook). It blanks the schema owner's URL, which the
     shared Secret carries for the migrate job and the worker: these roles run
     on their runtime URLs, and `tamtree db upgrade` creates the default
     workspace. The api's error-detail view is the one reader of the owner
     URL; an operator who turns TAMTREE_SHOW_ERROR_DETAILS on sets
     TAMTREE_DATABASE_URL again in extraEnv, which comes after and wins. */}}
{{- define "tamtree.servingEnv" -}}
env:
  - name: TAMTREE_DATABASE_URL
    value: ""
{{- with .Values.extraEnv }}
{{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "tamtree.extraEnv" -}}
{{- with .Values.extraEnv }}
env:
{{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* The namespace Toolbox steps run in: `toolbox.namespace`, else
     `<release namespace>-toolbox`. */}}
{{- define "tamtree.toolboxNamespace" -}}
{{- default (printf "%s-toolbox" .Release.Namespace) .Values.toolbox.namespace | trunc 63 | trimSuffix "-" -}}
{{- end -}}
