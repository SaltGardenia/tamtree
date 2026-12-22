<p align="center">
  <img src="packages/frontend/public/favicon.svg" alt="Tamtree logo" width="88" height="88">
</p>

<h1 align="center">Tamtree</h1>

<p align="center">
  <strong>Self-hosted workflow automation for AI agents that need a person in the loop.</strong><br>
  Durable runs, approvals, guardrails, evals and MCP, in a visual editor.
</p>

<p align="center">
  <a href="https://github.com/tamtree-ai/tamtree/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/tamtree-ai/tamtree?label=release"></a>
  <a href="https://github.com/tamtree-ai/tamtree/pkgs/container/tamtree"><img alt="Docker image on GHCR" src="https://img.shields.io/badge/image-ghcr.io%2Ftamtree--ai%2Ftamtree-2496ed?logo=docker&logoColor=white"></a>
  <a href="https://github.com/tamtree-ai/tamtree/actions/workflows/ci.yml?query=branch%3Amain"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/tamtree-ai/tamtree/ci.yml?branch=main&label=CI"></a>
  <a href="#license"><img alt="License: FSL-1.1-ALv2, Apache-2.0 after two years" src="https://img.shields.io/badge/license-FSL--1.1--ALv2%20%E2%86%92%20Apache--2.0-blue"></a>
  <a href="https://github.com/tamtree-ai/tamtree/discussions"><img alt="GitHub Discussions" src="https://img.shields.io/github/discussions/tamtree-ai/tamtree"></a>
  <a href="https://codespaces.new/tamtree-ai/tamtree?devcontainer_path=.devcontainer%2Ftry%2Fdevcontainer.json"><img alt="Try it in GitHub Codespaces" src="https://img.shields.io/badge/try%20it-Codespaces-181717?logo=github"></a>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="https://docs.tamtree.io/"><b>Docs</b></a> ·
  <a href="#see-it"><b>Screenshots</b></a> ·
  <a href="https://github.com/tamtree-ai/tamtree/discussions"><b>Discussions</b></a> ·
  <a href="https://www.tamtree.io/"><b>Website</b></a>
</p>

<p align="center">
  <img alt="A refund workflow runs in the Tamtree editor, stops at an approval step and waits. A person types a note and clicks Yes, approve, and the run finishes down the approved branch." src=".github/assets/readme/demo.gif" width="900">
</p>

**Tamtree** is an agent-first workflow orchestrator. Build pipelines and AI
agent crews in a visual editor, stop for a person wherever it matters, check
every run with guardrails and evaluations, and embed the result in your own
product. Runs are durable: they survive restarts and can wait days for a
webhook or an answer. Free to self-host, with nothing capped or locked.

## Quick start

One command, if you have Docker with Compose v2:

```sh
curl -fsSL https://raw.githubusercontent.com/tamtree-ai/tamtree/main/deploy/install.sh | sh
```

It downloads the latest release into `./tamtree`, creates your settings file
with two fresh secrets and starts Tamtree. Add `-s -- --local-ai` after `sh` to
also run Ollama, so you can use AI models with no API key. Then open
<http://localhost:8000/register>. Rather read before you run? The script is
[deploy/install.sh](deploy/install.sh), and the steps below do the same thing
by hand. No Docker? [Try it in GitHub Codespaces](https://codespaces.new/tamtree-ai/tamtree?devcontainer_path=.devcontainer%2Ftry%2Fdevcontainer.json).

### Step by step

You need **Docker with Compose v2** (`docker compose version`), `curl` and
`openssl`, and about 4 GB of free memory. On Windows, run these in WSL or Git
Bash.

**1. Download the latest release.** No clone and no build: the bundle holds
the Compose files, pinned to the published image.

```sh
curl -fsSL https://github.com/tamtree-ai/tamtree/releases/latest/download/tamtree-docker.tar.gz | tar xz
cd tamtree/deploy/docker
```

**2. Create your settings file with its two secrets.**

```sh
test -f .env || printf 'TAMTREE_ROOT_KEY=%s\nTAMTREE_JWT_SECRET=%s\n' \
  "$(openssl rand -base64 32)" "$(openssl rand -base64 32)" > .env
```

It writes `.env` only if there isn't one yet, so running it again never
replaces your keys. Keep `.env` safe: `TAMTREE_ROOT_KEY` encrypts every
credential you store, and they can't be recovered without it. Every other
setting is optional; `.env.example` lists them all.

**3. Start Tamtree.**

```sh
docker compose up -d --wait
```

The first start pulls the images and sets up the database. It takes a minute
or two, and the command returns when everything is healthy.

**4. Create your account.** Open <http://localhost:8000/register>. The first
account becomes the owner of the instance; after that, people join by
invitation.

**5. Add a model.** In the app, go to **Set up → Models** and add a profile
for the provider you use (OpenAI, Anthropic, OpenRouter or AWS Bedrock)
with its API key. To run models on your own machine with no key, turn on the
bundled Ollama: see
[Optional extras](https://docs.tamtree.io/get-started/try-it/#optional-extras).
Workflows without AI steps need no model.

**6. Run your first workflow.** Go to **Library → Templates**, install one
(*Onboarding router* needs no model at all), open it and click **Plan run**.
Or click **New workflow** and describe what you want: the Composer draws it
for you.

### Everyday commands

From `tamtree/deploy/docker`:

```sh
docker compose up -d --wait      # start, or apply changes to .env
docker compose down              # stop; your data is kept
docker compose logs -f tamtree   # follow the app's logs
```

To upgrade, back up, run step 1 again, then start. Upgrades, backups and
monitoring are covered in
[Keep it running](https://docs.tamtree.io/self-hosting/keep-it-running/).
To run it on a server with a domain and HTTPS, on Kubernetes, or from
source, see [Choose a setup](https://docs.tamtree.io/self-hosting/choose-a-setup/).

## See it

<table>
  <tr>
    <td width="50%" valign="top">
      <img alt="A refund desk workflow: an AI step classifies a customer message, a branch picks refunds, and the run waits at an approval step, with a PII check before the reply goes out." src=".github/assets/readme/hero.png">
      <p><b>AI and people in one flow.</b> An AI step reads the request, a person approves the refund, and a guardrail checks the reply before it is sent. A run can wait for minutes or days.</p>
    </td>
    <td width="50%" valign="top">
      <img alt="The refund workflow after a finished run. Each step shows a green tick and how many items passed through it; the branches that did not run are greyed out." src=".github/assets/readme/run-canvas.png">
      <p><b>Every run on the canvas.</b> See the path a run took, what each step received and produced, and what it cost.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img alt="An agent crew in the editor: a lead agent that delegates to a billing analyst and a tech investigator, with the Composer panel beside it." src=".github/assets/readme/crew.png">
      <p><b>Agent crews.</b> A lead agent delegates to member agents, each with its own tools, skills, knowledge and model.</p>
    </td>
    <td width="50%" valign="top">
      <p><b>Also in the box</b></p>
      <ul>
        <li>Triggers: webhooks, schedules, polling, digests, chat</li>
        <li>Code steps in Python and JavaScript</li>
        <li>Knowledge bases and agent memory</li>
        <li>A chat widget, a REST API, and Python and TypeScript clients</li>
        <li>Plugins built with the <a href="packages/plugin-sdk/">plugin SDK</a></li>
        <li>Versions, Git sync, roles, audit log, metrics and traces</li>
      </ul>
    </td>
  </tr>
</table>

## Why Tamtree

Coming from n8n, Dify or Flowise? The editor will feel familiar: triggers,
steps, branches, code steps and credentials. Tamtree is built for the part
that gets hard once AI is in the loop.

- **Runs that don't get lost.** Every workflow runs on
  [Temporal](https://temporal.io/), so a run survives restarts and deploys,
  and can wait days for a webhook or a person.
- **Pipelines and agent crews in one engine.** Mix fixed steps and AI agents
  in the same flow, with the same triggers, retries, logs and costs.
- **Evaluations that gate releases.** Guardrails check inputs and outputs, and
  a version whose evaluation suite fails does not go live.
- **MCP both ways.** Agents use MCP servers as tools, and Tamtree serves your
  flows to other agents as an MCP server.
- **Agents ask before they act.** In a run something outside triggered (a
  webhook, a chat message), an agent waits for approval before a tool with
  side effects, unless you mark that tool safe.
- **Yours to run.** Self-hosted, any model provider (local models included),
  nothing capped or locked.

**Status:** before 1.0. The `/v1` API and plugin contracts change only by
addition ([compatibility](https://docs.tamtree.io/self-hosting/keep-it-running/compatibility/),
[changelog](CHANGELOG.md)). How it all fits together:
[Architecture](https://docs.tamtree.io/architecture/).

## Contributing

Bug reports, ideas and pull requests are welcome. Start with
[CONTRIBUTING.md](CONTRIBUTING.md) and the
[good first issues](https://github.com/tamtree-ai/tamtree/labels/good%20first%20issue).
You accept the [CLA](CONTRIBUTOR_LICENSE_AGREEMENT.md) once, on your first
pull request, and follow the [Code of Conduct](CODE_OF_CONDUCT.md).

**Found a security problem?** Please report it privately, as
[SECURITY.md](SECURITY.md) describes, not in a public issue.

## Community

- **Questions and ideas:** [GitHub Discussions](https://github.com/tamtree-ai/tamtree/discussions)
- **Bugs and feature requests:** [Issues](https://github.com/tamtree-ai/tamtree/issues/new/choose)
- **Docs:** <https://docs.tamtree.io/>
- **Website:** <https://www.tamtree.io/>

If Tamtree is useful to you, star the repository to follow new releases.

## License

Tamtree is **fair source**: free to install, modify and run, including in
production and for commercial work, with nothing capped or locked. You may not
offer it, or a fork of it, as a competing product or service. Every release
becomes Apache-2.0 two years after it is published. It is not open source in
the OSI sense, and we do not call it that.

You can run Tamtree for your business, build workflows for paying clients, and
use it as the engine behind a product you sell. You can't host it so that your
customers build their own workflows, and you can't resell it. The examples in
`LICENSE` that say "non-commercial" are examples only, not the full list of
what is allowed. Allowed and not-allowed uses are listed in the
[Licensing FAQ](https://docs.tamtree.io/get-started/licensing/#what-you-can-and-cant-do);
for anything else, email tamtreeio@gmail.com.

| Part | License |
|---|---|
| Everything not listed below (engine, server, editor, AI, nodes, `deploy/`) | [FSL-1.1-ALv2](LICENSE) |
| `packages/plugin-sdk/`, `packages/runtime-proto/`, `packages/widget/`, `clients/`, `examples/`, `plugins/`, `schemas/` | Apache-2.0 (a `LICENSE` in each folder) |

The name and logo are trademarks: see [TRADEMARKS.md](TRADEMARKS.md).
Plain-language answers for companies, agencies, plugin authors and embedders:
[Licensing FAQ](https://docs.tamtree.io/get-started/licensing/).

## Star history

<a href="https://star-history.com/#tamtree-ai/tamtree&Date"><img alt="Star history of tamtree-ai/tamtree" src="https://api.star-history.com/svg?repos=tamtree-ai/tamtree&type=Date" width="600"></a>
