# Changelog

All notable changes to Tamtree are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

New entries go under **[Unreleased]**. When a release is cut, those entries
move into a dated `## [x.y.z]` section; the release automation publishes that
section as the GitHub Release notes (see `RELEASING.md`).

## [Unreleased]

### Added

- **Run tool: vetted security tools against your verified Targets.** A new
  **Run tool** step runs a tool image shipped with Tamtree (httpx, which
  probes web hosts) and turns each result into an item. Every address it is
  pointed at must be covered by a verified Target, and the tool can reach only
  those Targets: each step runs in its own container behind its own egress
  proxy, which also refuses private, loopback and cloud metadata addresses.
  Self-hosters turn it on with the new `toolbox` Compose profile, whose agent
  is the only service given the Docker socket; on Kubernetes, the Helm chart's
  `toolbox` values run each step as pods in a namespace of their own, confined
  by NetworkPolicy (with an optional sandboxed runtime class). Plugins can add images through
  the new `tamtree.toolbox_images` entry-point group (contracts 2.17.0).
- **Targets: the domains and addresses a workspace has proved it owns.** A
  new **Targets** page (under Set up) lets an admin add a domain or a web
  address and prove it with a DNS TXT record or a file at
  `/.well-known/tamtree-verify.txt`. Tamtree checks each verified target again
  every day; one that fails twice in a row lapses until it is verified again.
  Scanning steps that arrive later will act only on a verified target. Every
  member can see the list; adding, checking and removing one needs the new
  `write:targets` permission, which admins and owners hold. Turning on
  intrusive scans for a target is recorded in the audit log. The migration
  adds a `targets` table; the API process and workers now make outbound DNS
  lookups and HTTPS requests to the hosts admins add, under the same egress
  rules as other outbound calls.
- **Agents stop looping on a call that cannot change.** When a crew agent or
  an Agent step calls the same tool with the same input and gets the same
  error twice, the third call is not run: the agent is told to change course.
  The same applies to a read that returns the same result twice with nothing
  changed in between. If the agent repeats the call anyway, the step fails
  with `workflow.tool_loop`, naming the tool, instead of spending tokens until
  it hits its turn or cost limit. Nothing to configure.
- **A stopped run says who stopped it.** The run detail header shows "Stopped
  by" with the person's name, an API key, the budget limit, or a newer chat
  message. Runs stopped before this upgrade show nothing. The migration adds a
  nullable column to `runs`.
- **A reply the provider's safety filter stops now says so.** When Anthropic,
  Gemini or OpenAI withholds a reply for safety (`finish_reason:
  content_filter`), the step or crew turn fails with
  `workflow.model_request_rejected`, naming the model profile. Before, it
  arrived as an empty answer with no reason. Rephrase the request or the
  agent's instructions, or use another profile.
- **LLM Chat and Agent steps give up on a stalled stream.** A model call that
  sends nothing for 120 seconds, or runs past 10 minutes, now fails as a
  retryable provider error, as crew calls already did. Before, a provider's
  keep-alives could hold a stalled step open indefinitely.
- **Plugin SDK 2.16.0: `TargetDescribing`.** A node that says what a live run
  reaches (`describe_target`, shown in the editor before a run) can now
  subclass `TargetDescribing` and mark the method `@override`, so a type
  checker reports a misspelled hook or a wrong signature. `ProgrammaticNode`
  already does. Nodes that only define the method keep working. A hook that
  raises is now logged once per node type, instead of being dropped silently.
- **`NodeContract.test_describe_target_shape`.** If your node defines
  `describe_target`, it must be a classmethod that returns a string or `None`
  for empty params. A node that defines it as a plain method now fails this
  test: add `@classmethod`.
- **Install with one command.** `curl -fsSL
  https://raw.githubusercontent.com/tamtree-ai/tamtree/main/deploy/install.sh | sh`
  downloads the latest release into `./tamtree`, creates `.env` with two fresh
  secrets (never replacing an existing one) and starts Tamtree. `--local-ai`
  also runs Ollama, `--version` picks a release, and `--no-start` stops after
  setting up. Running it again upgrades in place.
- **Try Tamtree in GitHub Codespaces**, with nothing to install: the README's
  Codespaces button starts the latest release in your browser.
- **Ask: your own assistant, on every page.** A round button in the
  bottom-right corner opens Ask anywhere in Studio except the workflow canvas.
  Ask answers in topics: **New topic** (or type `/new`) starts a fresh one,
  and `/resume` goes back to the last. Type `@` to hand work to one of your
  published agents by name; each agent remembers its own earlier work with
  you. Published flow tools you may run are available to it too. Ask knows
  which page you are on, so "why did this run fail?" needs no pasting. Its
  turns are ordinary runs: they show in **Runs** (to you and to admins only),
  count against your budgets, and ask for approval like any crew. The suggestion chips under the Trust
  page's summary open Ask with their question typed in.
- **Ask is clearer when things go wrong, and you can stop it.** Each message
  now shows once instead of twice. An empty topic offers a few starter
  questions for the page you are on, and the agents you used lately, instead of
  listing every agent. When a turn fails because the model key was refused, the
  model is missing, or a budget ran out, Ask shows what happened with a link to
  **Models** or **Budgets** and a **Retry** button. While a turn runs, the send
  button becomes **Stop** (when the box is empty) and cancels the run.
- **Ask looks and works like a chat app.** Your questions show as soft
  bubbles and answers as plain text beside Ask's mark, with **Copy** under each
  message and **Edit** under your last question (or press ↑ in an empty box).
  The topic list is a menu under the topic's title, with search and topics
  grouped by day, next to **New chat**. The typing box grows as you write,
  formats markdown as you type (bold, italics, code, lists; **Aa** shows the
  buttons), and has Send and Stop inside it. Enter sends, Shift+Enter adds a
  line. Starter questions send straight away. While Ask works you see who is
  on it, once per agent. The thread stays where you are when you scroll up, with
  a button to jump back down. Press ⌘J (Ctrl+J) to open or close Ask.
- **Ask finds old topics, takes commands, and lets you rate answers.** Topic
  search now looks through all your topics, not just the latest ones, and
  **Show more** goes further back. Type `/` for a list of commands: `/new`,
  `/resume`, `/topics` and, while Ask is answering, `/stop`. Thumbs up or down
  under an answer rate that turn, and the rating shows on the Feedback page.
  Tool calls in Ask and in the editor's chat show the tool's name, not its id.
  `GET /api/assistant/sessions` now takes `q`, `limit` and `cursor`, and
  returns `{items, next_cursor}` instead of a plain list.
- **Ask can answer "What needs my attention?"** Ask now reads your workspace
  itself: runs waiting on an approval or a reply, runs that failed in the last
  24 hours, recent runs, and the details of one run, with a link to each. It
  sees what any editor sees in Studio, but never anyone's chats with Ask. These
  tools belong to Ask alone: other agents and workflows cannot use them. On a
  run's page, "Why did it fail?" now gets a real answer, and a flow's page
  suggests questions about its recent runs. After a longer answer, Ask suggests
  two or three things you might ask next, as buttons that send in your words.
- **Your Ask is yours alone.** Each person's Ask runs on a workflow Tamtree
  builds for them and rebuilds before every message, so fixes reach everyone
  with each release. That workflow is now out of reach of everything else: the
  workflow pages and the API (`/v1/flows/{id}` and everything under it, MCP's
  flow tools, replays, widgets, exports and new conversations) answer
  `404 not found` for it, so nobody can open, edit, publish, run or delete
  someone's Ask, and no API key can run it as a trusted caller. Ask's topics
  open only for the person they belong to. Ask's runs show in **Runs**, named
  "Ask" and without a link to an editor, only to the person they belong to and
  to whoever may read the audit log (admins and owners by default). Everyone
  else gets `404` for them, and the run lists, search and `/v1/runs` leave them
  out. An API key sees them only with the `admin` scope, minted by an admin.
  To start over, use **Reset Ask…** at the foot of the topic menu, or type
  `/reset`: Ask's settings go back to the defaults and your agents forget
  their earlier work with you. Tick **Also delete my topics** to remove them
  too; their runs stay in **Runs** (`POST /api/assistant/reset`).
- **Ask checks its model before you type.** When the model Ask would use is
  missing, has no key (a Bedrock model needs its own AWS key or role), or
  refused Ask's last message, a **Pick a model** card takes the place of the
  typing box, offering the chat models that have a key: one click sets Ask's
  own model, without changing the workspace default. A refusal such as
  Bedrock rejecting a model now shows Ask's error card with a link to
  **Models**, instead of a plain error. When the moderation model cannot run,
  Ask says so above the typing box (`GET /api/assistant/readiness`).
- **Gallery templates you installed now get updates.** When a new Tamtree
  release ships a newer version of a gallery template you installed, the
  workflow shows **Update available** next to its template name, with what the
  update changes and what you changed. **Take update** writes the new version
  as a draft (your current draft stays in draft history), **Keep mine** hides
  that version, and **Install as copy** installs it alongside. The published
  version keeps running until you publish. **Templates → Installed** lists
  waiting updates: **Update all unedited** takes every update you never
  changed, and **Publish updates automatically** also publishes them through
  your usual publish checks (gates and approvals). An update that can reach new
  endpoints or keys always asks first. Only templates installed from this
  release on are tracked; reinstall an older one to get updates for it.
- **New workspaces start with three example workflows.** Signing up, or
  creating a workspace, installs the *Data stamper*, *Lead qualifier* and
  *Content outline crew* gallery templates, so there is something to open and
  run straight away. None needs a credential, and each is an ordinary install
  you can edit or delete that gets gallery updates. Joining a workspace by
  invite installs nothing. Choose different templates, or none, with
  `TAMTREE_STARTER_WORKFLOWS` (comma-separated gallery names, empty for none;
  `config.starterWorkflows` in the Helm chart). Existing workspaces are not
  changed.
- **`make eval-ask`** runs the Ask behaviour eval suite three times against your
  own Ask and prints each case's pass rate. It makes real model calls, so it
  needs a working model key, plus `make dev` and `make worker`.
- **Crew members can remember their earlier work.** A crew's lead has a new
  setting, **Members remember**: *Nothing* (the default, as before) or
  *Their earlier work in this crew*, which gives each member one ongoing
  thread across turns and chats. A member then takes one task at a time.
- **Eval cases can hold a conversation, and see who a crew handed work to.**
  A crew's eval case may list `turns` (`[{"message": ...}, ...]`) instead of
  one `message`; each turn runs in order on the same thread, and
  `"new_topic": true` starts a turn on a fresh one. Any assertion can name the
  `turn` it checks (1-based; the last by default). A lead's hand-off to a
  member is now recorded as a `task` call, so
  `{"type": "tool_called", "tool": "task", "args": {"member": "billing"}}`
  checks the routing. In an eval run, members that remember their earlier
  work keep a memory of their own for each case, apart from your real one.
- **Run an eval suite against your own Ask assistant.**
  `POST /api/assistant/evals/run` with `{"suite_id": ...}` runs a shared suite
  against your assistant as it is now, with the agents and flow tools it can
  currently use. Results read back like any eval run. Another flow's own test
  suite cannot be run this way, and the general eval run endpoint no longer
  accepts an assistant's hidden flow. Each message in such a run reaches the
  assistant exactly as one typed in Ask would, `@mentions` included. A case
  may add `"ask": {"page": {"path": "/runs/…", "title": "…"}, "agents":
  ["billing", "research"]}` to say which page the person is on and which
  published agents (by handle) the assistant may use for that case, whatever
  your own picks are. A case naming an agent that is not published stops the
  run with an error that names it.
- **A ready-made "Ask behaviour" eval suite for development.**
  `tamtree seed --dev --ask-evals` adds five agents with distinct jobs
  (research, billing, ops, writer, support), two demo tools (a read-only inbox
  whose newest message tries to give the agent an instruction, and a simulated
  send-email) and a shared suite of cases that check how Ask routes, stays
  quiet, uses the page and ignores instructions found in tool results. Run it
  with `POST /api/assistant/evals/run`.

### Changed

- **The published host ports are configurable.** `docker-compose.yml` publishes
  the app from `TAMTREE_HTTP_PORT`/`TAMTREE_WEBHOOK_PORT` (defaults 8000/8001,
  the container side unchanged), so a second Tamtree or another dev server can
  share a box. The installer's `--port N` writes both, plus
  `TAMTREE_PUBLIC_URL=http://localhost:N`, into `.env` when those keys are not
  set already, and the closing "create your account" link follows the port that
  is actually published.
- **The runtime contract is now a workspace package.** `tamtree-runtime-proto`
  (the `tamtree/runtime/v1` gRPC contract the app and the code executor talk
  over) lives in `packages/runtime-proto`, with its `.proto` beside the
  committed stubs and a `make proto` target that regenerates them. It used to
  come from TestPyPI through an explicit index; that index is gone, so `uv lock`
  and image builds resolve from PyPI alone. The package keeps its Apache-2.0
  licence, its name and version `0.1.0`, so `import tamtree_runtime_proto` is
  unchanged.

- **Eight `/v1` schema names changed.** The model-connection test result is now
  `tamtree_ai__providers__models__TestConnectionResult` in the OpenAPI document
  (it was `tamtree_ai__models__TestConnectionResult`), the credential test result
  is `tamtree_server__credentials__api__TestConnectionResult` (it was
  `tamtree_server__credentials_api__TestConnectionResult`), and the skill schemas
  `SkillOut`, `SkillPage` and `SkillImportOut` are now
  `tamtree_server__skills__api__…` (they were `tamtree_server__skills_api__…`),
  and their `/v1` authoring twins are `tamtree_server__v1__authoring__…` (they
  were `tamtree_server__v1_authoring__…`), because the modules that define them moved. Their fields are the same. The
  Python client is unchanged; in the TypeScript client, code that names
  `components["schemas"]` by one of those keys needs the new key.
- **AI layer log names follow its new folders.** Loggers named after their module
  now include the folder, for example `tamtree_ai.crew.harness` instead of
  `tamtree_ai.harness`. Update any log filter that names one.
- **Server log names are moving into feature folders.** As the server's modules
  move into folders, loggers named after their module change with them, for
  example `tamtree_server.guardrails.api` instead of
  `tamtree_server.guardrails_api`. Moved so far: `records/`, `workspace_assets/`,
  `guardrails/`, `cli/` (`contexts`), `skills/`, `webhooks/`, `workspaces/`,
  `evals/`, `code/`, `audit/`, `apps/`, `templates/`, `models/`, `agents/`,
  `credentials/`, `knowledge/`, `tools/`, `plugins/`, `flows/`, `runs/`, `v1/`,
  `auth/`, `platform/`: every server module now sits in a folder. Update any
  log filter that names one. If you start the server with `uvicorn` yourself
  rather than `tamtree serve`, the app is now `tamtree_server.platform.app:app`. The `tamtree_server.mcp_server` import path is
  gone: import `tamtree_server.mcp.server`.
  The Studio flow routes left `tamtree_server.flows.studio` for one module per
  resource (`flows.triggers_api`, `flows.versions_api`, `flows.drafts_api`,
  `flows.draft_test_api`, `flows.step_code_api`, `runs.api`,
  `runs.conversations_api`), and log under those names.
- **Built-in node modules moved into folders.** In `tamtree_nodes`,
  `knowledge` is now `knowledge.sources`, `knowledge_node` is
  `knowledge.retrieve_check`, `rag`, `chunking` and `pipeline_builtins` moved
  into `knowledge/` under their names, and `google_identity` and
  `google_sheets` are `google.identity` and `google.sheets`. The entry points
  follow, so run `uv sync` (or reinstall `tamtree-nodes`) after upgrading. Code
  that imports these modules, or a log filter naming them, needs the new path.
- **Engine workflows split into modules.** `tamtree_engine.workflows` is now a
  package: `pipeline` (`PipelineWorkflow`, `CallbackDeliveryWorkflow`), `crew`,
  `triggers`, `jobs`, `sweeps` and `evals`. Workflow type names and patch IDs
  are unchanged, so running and recorded workflows replay as before. Import a
  workflow from `tamtree_engine` or from its new module;
  `from tamtree_engine.workflows import …` no longer works.
- **Two plugins can no longer register the same name.** If two installed
  plugins register a node, tool or other extension under the same name in the
  same group, Tamtree now refuses to start and names both plugins. Before, the
  one loaded last silently replaced the other. To fix it, uninstall one of the
  plugins, or rename the extension in the one you maintain.
- **Nodes register under their `manifest.name`.** A node no longer needs a
  `name` attribute, and one without it now registers under the type its
  manifest declares instead of the entry-point name. A node whose `name`
  differs from `manifest.name` is refused at load, naming both: remove the
  `name` attribute. `NodeContract` checks the same thing in your own tests.

### Fixed

- **The Trust page warns when your AI reviewer can't run.** A judge model
  that was deleted, or that has no key, used to skip the deeper checks without
  a word. The banner at the top of **Trust** now says the checks are skipped
  and why, and offers a working model in one click.
  `GET /api/guardrails/judge-profile` adds `status` and `message`.
- **The PII guardrail no longer redacts app paths as secrets.** A path such as
  `/runs/<run id>` or a run's storage key was read as a high-entropy key and
  replaced with `[REDACTED:secret]`, so every question asked in Ask from a run
  or workflow page showed "redacted 1 span(s): secret" and lost which page you
  were on. Keys that contain a `/` are still redacted.
- **Cancelling a workflow run now always ends it `cancelled`.** A cancel that
  arrived while a step was running, or just as the run reached an approval
  step, could end the run `failed` instead. Worse, if that step's error
  handling was set to continue or to an error output, the run kept going and
  ran the rest of the workflow. The same applied while a Loop, Execute
  Sub-workflow or crew step was running its inner workflow: a loop set to skip
  failed items went on to its next pass, and a crew agent was told its
  workflow tool had failed and carried on. Such a cancel now stops the run and
  marks it `cancelled`, like any other cancel.

### Security

- **`tamtree db provision-roles` no longer puts passwords in the database's
  statement log.** It used to send each runtime role's password in plain text
  in `ALTER ROLE ... PASSWORD`, and Postgres can record that statement (with
  `log_statement = 'ddl'` or `'all'`, or in `pg_stat_statements`). It now
  sends a SCRAM-SHA-256 verifier computed from the password, which Postgres
  stores as is, so only the verifier can reach a log. Logins work as before.
  If your database logged DDL and you ran `provision-roles` before this
  release, consider rotating the runtime role passwords.
- **LiteLLM 1.101.6** (from 1.100.5), for CVE-2026-89032. The AI layer now
  requires `litellm>=1.101.3`, which also keeps the CVE-2026-114612 fix on the
  1.101 line.
  LiteLLM 1.101 also puts its own price estimate on a streamed call's usage
  when the provider reported no cost, so a streamed step now takes its billed
  cost only from the provider's own frame. Without that, an estimate would have
  been recorded as `billed`. Costs the provider does report are unchanged.
- **pypdf 7.4.2** (from 6.21.4), for CVE-2026-150312. The nodes package and
  the MinIO connector now require `pypdf>=7.2.0`. PDF text extraction is
  unchanged.
- **wcmatch 13.0.2** (from 11.2), for CVE-2026-141598. It comes in through the
  agent harness's file tools, whose glob results are unchanged.

### Upgrading

- One database migration adds the tables Ask uses. It only adds; the
  previous release keeps working against it during a rolling upgrade.

## [0.2.0] - 2026-12-12

### Changed

- **Credentials has its own place in the sidebar.** It used to be a tab inside
  Connections; it is now its own line under **Set up**, next to **Tools & MCP**
  (the line that was called Connections). Old links to
  `/tools?tab=credentials` still open the Credentials page.
- **Simpler release bundle and first start.** `tamtree-docker.tar.gz` no
  longer carries `third-party-plugins.txt` or `.gitkeep`, which only matter
  when building from source. The Quick start now creates `.env` with one
  command that leaves an existing `.env` alone, so re-running it can't replace
  your keys; you no longer copy `.env.example` first.

### Fixed

- **A run paused for approval no longer gets stuck if it can't resume.** If
  resuming broke before the run started again (for example, a test run whose
  saved copy of the workflow had been deleted), the run stayed "Awaiting
  approval" for good, with nothing left running behind it. It now ends as
  failed, with the error shown on the run. Runs that were already stuck this
  way are not changed by the upgrade.

## [0.1.0] - 2026-12-10

First public release of the Tamtree community edition: an agent-first workflow
orchestrator you can self-host. Everything below is in it.

### Added

#### Building

- **Agents and crews.** Agents with their own instructions, model, tools,
  skills, knowledge and policies, plus crews: a lead agent that delegates to
  named member agents, running parallel delegations concurrently. Per-end-user
  memory carries what an agent learns about a user from one conversation to
  the next.
- **Personas and trust rules.** Personas give agents a consistent voice; trust
  rules check what an agent says before anyone sees it.
- **Workflows.** A node canvas of triggers, connectors, control flow, Code
  (Python and JavaScript) and a durable Wait timer, executed on Temporal for
  durable, exactly-once runs. Steps reference earlier data as inline pills, and
  AI steps pick a model from one grouped list. A failed Code step points at the
  line that broke. Describe a change in plain words and the Composer proposes
  the steps; you decide whether to keep them.
- **Code-first flows and crews.** Write workflows in Python instead of drawing
  them; they compile to the same YAML the editor saves.
- **Approvals.** A workflow can pause before a risky step, such as sending a
  refund, until a person approves or rejects it.
- **Step Workbench.** Open a step beside its input and output, **Test step**
  on its own, or **Continue from here** through the rest of the workflow.
  Steps that send, charge or post dry-run during tests unless you allow them.
  Saved test cases carry mocks and checks and can run against the draft.
- **Versions and promotion.** Publishing makes an immutable version with a
  diff view and rollback. **Export** and **Import workflow** move a tested
  workflow between instances, and a re-import updates the existing workflow
  instead of copying it, keeping its triggers, webhook URL and run history.
- **Triggers.** Webhooks (sender verification, idempotency header, sandboxed
  replies), schedules (overlap, catch-up and jitter policies), polling of any
  JSON endpoint with a durable cursor, and Digest, which collects items from
  many runs and acts on them once. Webhook and poll triggers can filter events
  before a run starts. Each trigger shows its last fire, counts and next check.

#### AI

- **Models.** LiteLLM over 100+ API and local providers, with per-workspace
  model profiles, smart-routing tiers and fallback. AWS Bedrock signs in with
  access keys or an AWS role.
- **Tools and MCP.** Register external MCP servers by URL, review and approve
  their tools, and catch a server that changes a tool after approval. Tamtree
  is an MCP server too: at `/v1/mcp` an API key lists and runs published
  workflows (`flows_list`, `flows_run`). Each tool call is an in-process `/v1`
  request made with the caller's key, so it gets the same authentication, rate
  limits, scope and project checks and audit as the REST call.
- **Knowledge bases.** Tenant-isolated retrieval with hybrid keyword and
  meaning search on pgvector by default, Qdrant as an optional extra
  (`tamtree-server[qdrant]`), your own OpenSearch cluster per workspace
  (`tamtree-server[opensearch]`), or your own knowledge service over HTTP.
- **Skills.** A listing and editor with version history and restore. Draft or
  refine a skill with AI, import one from Git (including private repositories
  through a stored credential), a file or a paste, and get an alert when an
  imported skill's repository moves. Every version passes a safety scan that
  explains its findings.
- **Guardrails and evals.** Inline and async guardrails, evaluation suites,
  and a promotion gate that blocks publishing a version that scores below its
  threshold. User feedback on an agent's answers can be turned into a proposed
  fix that has to pass your tests before it goes live.

#### Connecting

- **AWS.** One *AWS role* connection, made from a CloudFormation template, for
  Lambda functions, Bedrock models, S3 buckets, or all three, so no access keys
  are stored. S3 steps get, put and list objects and create signed URLs.
- **Cloud Functions.** Call your own functions with attachments in and out,
  a *Check first* mode, function-reported error codes and "don't retry", and
  input and output shapes the function describes itself.
- **Apps.** Publish your own Python or JavaScript code as an App and call its
  functions from a workflow step.
- **Google Sheets.** Work through a sheet one row at a time, taking the next
  row that needs doing and marking it done. Users connect a sheet by sharing
  it with the instance's Google bot, with no key to download.
- **Social video upload** (`tamtree-server[social]`). Upload a rendered video
  to YouTube Shorts, Facebook Reels, Instagram Reels and TikTok with your own
  platform apps.
- **Embeddable chat widget.** A dependency-free widget under 50 kB gzipped,
  with origin allow-listing, token authentication, streaming and file upload.
- **Public API.** A versioned `/v1` API with scoped API keys, per-key
  concurrency and budget limits, an SSE run stream, and generated Python and
  TypeScript clients. `GET /v1/me` lets a key read itself: its workspace,
  expiry, the scopes it was minted with and the scopes it holds now.

#### Running

- **Workspaces.** Per-workspace row-level isolation, concurrent-run quotas, a
  monthly budget kill-switch, Git-based configuration sync (`tamtree pull`,
  `push`, `diff`), an assets library for the files workflows make and use, and
  one search box for workflows, agents, runs, knowledge bases and settings.
- **Governance.** Workspace policies, an append-only audit log, and a
  credential store (API key, basic, bearer, OAuth2 with serialized refresh)
  whose types guide you through their setup step by step.
- **Sign-in.** Password sign-in with an optional second factor from an
  authenticator app, with ten single-use recovery codes; a workspace owner can
  reset a member's factor. Sign in with Google, GitHub, GitLab, Microsoft or
  your own OpenID Connect provider by setting its `TAMTREE_AUTH_*` variables.
  Signing in this way never opens sign-up: a new person needs an invite, or an
  email domain listed in `TAMTREE_AUTH_DOMAIN_MAP`.
- **Self-hosting.** A production Docker image, a `tamtree all` supervisor, a
  Docker Compose stack with profiles, and a Helm chart (a Deployment per role,
  KEDA worker autoscaling, bundled or external infrastructure, S3 object
  storage for multiple nodes). Each release publishes the image and chart on
  GHCR and attaches `tamtree-docker.tar.gz`, the Compose files pinned to that
  image, so a release runs without the source code; the chart pulls the GHCR
  image by default. `make setup-compose TAG=<tag>` and
  `make setup-helm TAG=<tag>` run any release side by side with an existing
  install.
- **Operations.** Run traces can go to an observability platform you already
  use (Grafana Tempo, Langfuse, Datadog, Jaeger). Every database connection
  starts with a statement timeout, an idle-in-transaction timeout and JIT off,
  tunable with `TAMTREE_DB_*` variables. The bundled Postgres preloads
  `pg_stat_statements` and logs statements slower than 500 ms, and
  `tamtree db top-queries` prints the most expensive ones.

#### Extending

- **Plugins and extensions.** The plugin SDK (`CONTRACTS_VERSION` 2.15.0),
  `tamtree new plugin` and `tamtree new extension` scaffolds, `tamtree plugin
  test`, a per-protocol interface reference, and build-time installation of
  third-party plugins. Template packages bundle workflows, agents and their
  settings for others to install and connect to their own accounts.
- **For contributors.** `make perf-seed` builds a scratch database with a
  synthetic multi-tenant dataset, and `make perf-check` checks the query plans
  of the hot list and lookup queries against it.

### Security

Secure defaults in this release:

- Sign-up closes after the first account unless `TAMTREE_ALLOW_OPEN_SIGNUP` is
  set, and changing the instance's plugin set needs an instance operator.
- In runs started from outside (webhooks, forms, polled inboxes, chat with an
  end user), agent tools with side effects wait for approval. After an agent
  reads untrusted content, sending data to an address it chose waits for
  approval too. `allow_autonomous` opts a single tool out.
- Webhook replies are served sandboxed, and webhooks can be served from a host
  of their own (`TAMTREE_WEBHOOK_PUBLIC_URL`).
- The API and webhook processes run without the schema owner's database
  credentials.
- Secure deployments use a `__Host-` session cookie.
- Second-factor secrets are sealed with `TAMTREE_ROOT_KEY`, and
  `tamtree keys rotate-root` re-seals them.
- A Python Code step with network access connects only to addresses that
  passed the private-address check.
- Bundled data services in Compose listen on `127.0.0.1` only, and the
  production overlay requires `POSTGRES_PASSWORD`.

### Deprecated

- A Cloud Function reply's files under `json._files`. Read them as attachments
  (`$binary.<name>`) instead; `json._files` will be removed in a later minor
  release.
- The `mcp_flow_tools` field on API keys. It is always `false` and key
  creation no longer takes it; run a workflow over MCP with `flows_run`.

### Known limitations

- LLM spend by crew members inside subagents is not metered separately yet.
  Budgets and per-key quotas count the lead agent's spend.
- OpenSearch Serverless is not supported yet.
- Form and button widgets, template import/export pipelines and online
  quality sampling are planned for a later release.
- Self-hosting limitations, with workarounds, are listed on the docs site's
  [Known limitations](https://docs.tamtree.io/contributing/ship-it/deployment-review/)
  page.

[Unreleased]: https://github.com/tamtree-ai/tamtree/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/tamtree-ai/tamtree/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/tamtree-ai/tamtree/releases/tag/v0.1.0
