# expense-review-kit

A second worked example, deliberately the **opposite shape** to
[`support-triage-suite/`](../support-triage-suite/): no plugin to install, no
MCP server to run, no compile step, no credentials. It is **pure config-as-code**
— and it covers **all seven git-sync resource kinds** plus **both flow types**,
so one `tamtree push` exercises the whole package layout.

| | `support-triage-suite` | `expense-review-kit` (this one) |
|---|---|---|
| Install | `pip install -e plugin`, restart the instance | `tamtree push` — nothing to install |
| Authoring | code-first (`tamtree compile` → `dist/`) | declarative YAML, pushed as-is |
| Resource kinds | flows, agents, skills, knowledge | **all seven** (+ models, personas, policies) |
| Flow types | pipeline + crew | pipeline + crew |
| Needs credentials | no | no |

## What it does

**A deterministic pipeline** (`expense-review`) — a claim arrives, a policy band
is computed from its amount, a switch routes it to one of three outcomes.

```
claim ──▶ policy ──▶ route ──┬──▶ approved    (< 50)    → queue: payouts
(trigger)  (set)    (switch) ├──▶ queued      (< 500)   → queue: finance-review
                             └──▶ escalated   (>= 500)  → queue: controller
```

Thresholds are exclusive (`<`), so exactly 50 and exactly 500 fall into the
*higher* band — the eval suite pins both boundaries.

**A conversational crew** (`expense-desk-crew`) — an Agent-root flow you talk to
instead of triggering. It answers questions about a claim's band, applying the
skill and grounded in the knowledge base, under a policy that stops it promising
approvals.

## Files — one per git-sync kind

| Path | Kind | What it demonstrates |
|---|---|---|
| `flows/expense-review.yaml` | Flow (pipeline) | Triggers, expressions, switch fan-out |
| `flows/expense-desk-crew.yaml` | Flow (crew) | An Agent-root conversational flow |
| `agents/expense-desk.yaml` | Agent | The closure hub — refs the five kinds below **by name** |
| `models/reviewer-model.yaml` | ModelProfile | A `fake`-provider profile: no key, no network |
| `personas/finance-desk.yaml` | Persona | Reusable voice, separate from task instructions |
| `skills/expense-policy.md` | Skill | Raw SKILL.md with frontmatter |
| `policies/no-approval-promises.yaml` | Policy | `mandatory` enforcement — blocks a violating answer |
| `knowledge/expense-handbook.yaml` | KnowledgeBase | Config-only; ships empty by design |
| `eval-suite.yaml` | — | Five deterministic cases over the pipeline |

The agent ties it together: every reference in `agents/expense-desk.yaml` is a
**name**, resolved against the workspace at import. That is why the whole
directory pushes in one command — and why deleting any one of those files makes
the push fail with `sync_ref_missing` rather than silently importing a
half-wired agent.

> **Skills are `.md`, not YAML.** Git sync carries a skill as raw SKILL.md and
> derives its identity from the frontmatter `name:`, which must equal the slug
> the agent's `skills:` list uses. Template packages wrap the same content in a
> YAML envelope under `spec.content_md` — the two formats are not
> interchangeable, and mixing them up is the single most common push failure.

---

## Install it yourself

### 0. Prerequisites

A running dev loop and a CLI context. If you have neither:

```bash
cd tamtree    # your clone of this repository
make infra                      # Postgres + Redis + Temporal + MailPit
uv run tamtree db upgrade
uv run tamtree seed --dev       # prints the /v1 key ONCE — copy it
uv run tamtree all              # api + webhook + BOTH workers
```

`tamtree all` matters: the eval fan-out (`EvalRunWorkflow`) runs in the
`tamtree-system` namespace, so `make dev` + a single worker leaves step 4
queued forever.

If `seed --dev` prints `already provisioned` instead of a key, the key exists
and is unrecoverable — revoke it and re-seed to get a fresh one:

```bash
uv run python -c "
import asyncio; from sqlalchemy import text
from tamtree_server.platform.settings import Settings; from tamtree_server.db import create_engine
async def m():
    e = create_engine(Settings().database_url)
    async with e.begin() as c:
        r = await c.execute(text(\"UPDATE api_keys SET revoked_at=now() WHERE name='dev (seeded)' AND revoked_at IS NULL\"))
        print('revoked', r.rowcount)
    await e.dispose()
asyncio.run(m())"
uv run tamtree seed --dev
```

Then point the CLI at it:

```bash
export TAMTREE_API_KEY=ttk_...          # from seed
tamtree login http://localhost:8000 --key "$TAMTREE_API_KEY" --context local
tamtree use local
```

### 1. Preview what the push will change

```bash
cd tamtree    # your clone of this repository
tamtree diff --dir examples/packages/expense-review-kit --context local
```

Expect eight `+ … — new, a push will create it` lines, one per resource file.
Lines marked `!` are resources that exist only on the instance — a push never
deletes, so they are informational. `diff` never writes; it exits 1 when there
is something to apply, which is what makes it usable as a CI drift check.

### 2. Push everything

```bash
tamtree push --dir examples/packages/expense-review-kit --context local
```

Expect `pushed 8 file(s): 8 created, 0 updated — as drafts`.

One command installs the whole closure. The importer resolves the agent's name
refs inside a single transaction, so either every resource lands or none does —
you cannot end up with an agent pointing at a skill that never arrived.

**It lands as drafts.** Git sync never activates anything — triggers stay inert
until a version is published. Re-running the push is safe: it upserts by name
and reports `0 created, 8 updated`.

### 3. Publish it

`tamtree eval run` scores a flow's *published* version and 409s without one.
There is no `tamtree publish` verb, so publish over `/v1`:

```bash
FLOW_ID=$(curl -fsS -H "Authorization: Bearer $TAMTREE_API_KEY" \
  "http://localhost:8000/v1/flows?limit=200" \
  | python3 -c "import sys,json;print(next(f['id'] for f in json.load(sys.stdin)['items'] if f['name']=='expense-review'))")
curl -fsS -X POST -H "Authorization: Bearer $TAMTREE_API_KEY" \
  "http://localhost:8000/v1/flows/$FLOW_ID/publish"
```

Expect `"status": "published"`. A fresh dev workspace has no promotion gate; if
you get `pending_gate`, a gate is configured and someone must approve it.

### 4. Install the eval suite and run the gate

The `/v1` eval surface is deliberately read + run only — there is no create
endpoint — so the suite is installed over the Studio API. `install-suite.sh`
does exactly that (log in, skip if present, create suite + cases):

```bash
examples/packages/expense-review-kit/install-suite.sh
tamtree eval run expense-review --flow expense-review --min-score 1.0 --context local
```

Expect `score 1.0`, `passed: true`, five green cases. Now break it on purpose —
change `500` to `5000` in `flows/expense-review.yaml`, re-push, re-publish, and
re-run: the two escalation cases go red and the command exits non-zero. That is
the whole point of a deterministic suite.

---

## What to expect in the web interface

Sign in at **http://localhost:5173/login** with the credentials `seed --dev`
printed (`dev@tamtree.local` / `tamtree dev sandbox`).

### Workflows — `/flows`

`expense-review` appears in the list with **Type** `pipeline` and **Status**
`Draft` after step 2, flipping to published after step 3. The list supports
folders, tags, and sorting by last change.

### The canvas — `/flows/<id>/edit`

Click the flow to open the editor. You should see the six nodes laid out in the
positions the YAML gives them — trigger on the left, the `switch` fanning to
three terminal nodes on the right. Available here:

- **Save** — writes a new draft.
- **Publish** — promotes the draft. The toolbar chip reads `Draft` until you do,
  and `Gate blocked` if a promotion gate is configured and unmet.
- **Test run** — runs the flow from the canvas so you can supply a claim payload
  and watch it route live.
- **Run from here** — re-runs from a chosen node, reusing recorded upstream
  outputs (the same partial-execution path `tamtree replay --from` uses).
- **Step-by-step** — walks the run one node at a time.

Click the `policy` node to see its `fields` — this is where the `{{ ... }}`
expressions live, and the panel is the intended way to edit thresholds once the
flow is in the workspace.

### Runs — `/runs` and `/runs/<id>`

Every eval case is a real run, so after step 4 expect **five new runs**. Open
one for **"What happened, step by step"** — per-node status, inputs and outputs,
timing, and token/cost columns (zero here: no model is involved). This is the
fastest way to see the switch's behaviour — the routed branch shows items, the
other two terminal nodes show none, because an unmatched item is dropped.

### Evaluations — `/evals`

`expense-review` appears with its five cases. The page shows each suite's
**Runs** history and a **Publishing gate** control — wire this suite to the flow
and a failing score blocks publish, turning the CLI gate you ran in step 4 into
an enforced rule.

### The agent and its closure

One push populates six more pages. Each should show exactly one new row:

| Page | New row | What to check |
|---|---|---|
| `/agents` → `expense-desk` | the agent | Its detail page shows the **bound** model profile, persona, skill, knowledge base and policy — proof the name refs resolved |
| `/models` | `reviewer-model` | Provider `fake`, no credential attached |
| `/personas` | `finance-desk` | The voice text, reusable across agents |
| `/skills` | `expense-policy` | The rendered SKILL.md; it passed the quarantine scan on import (a failing scan aborts the whole sync) |
| `/policies` | `no-approval-promises` | Enforcement `mandatory` |
| `/knowledge` | `expense-handbook` | **Zero documents** — config-only by design; ingest your own here |

### The crew — `/flows/<crew id>/edit`

`expense-desk-crew` opens with an **AI crew** canvas rather than a pipeline: a
single Agent root, no trigger. Use **Test chat** to talk to it. On the seeded
`fake` model the replies are canned — the point is that the wiring resolves, not
that the answers are good. Point `models/reviewer-model.yaml` at a real provider
and the same crew starts answering for real, with the skill, knowledge base and
policy already attached.

### Elsewhere

- **`/templates`** — empty; this package ships no template (see below).
- **`/plugins`** — unchanged. This kit adds no node types, which is exactly why
  no instance restart is needed.
- **`/credentials`** — untouched. Nothing here needs one.
- **`/guardrails`** — once the crew has run, policy enforcement shows up here as
  guardrail events.

---

## What this package deliberately does not do

- **No `template/`.** This kit installs by *git sync*, which is name-based:
  resources reference each other by their real workspace names and a push
  upserts by name. Templates solve the other problem — installing into a
  workspace that has none of those names yet, binding *slots* (models, plugins,
  MCP servers, knowledge) to whatever the importer already has. See
  `support-triage-suite/template/` for all four slot families.
- **No `plugin/` and no `mcp-tool/`.** Everything uses built-in nodes, which is
  what keeps install to a single `push` with no instance restart.
- **The eval suite covers the pipeline only.** The crew's answers come from a
  `fake` model, so asserting on them would pin fixture text rather than
  behaviour. Deterministic gates belong on deterministic flows.

## Uninstall

Git sync is additive and never prunes, so removing the flow is a Studio action
(archive/delete on `/flows`) or SQL against the dev database. Deleting the eval
suite is a Studio action on `/evals`.
