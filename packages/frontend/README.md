# `packages/frontend` (`@tamtree/frontend`)

The Studio — the React app every non-CLI user drives. 37 routes over one
FastAPI-backed session, a flow canvas editor, and 393 files (~71,800 lines)
of TypeScript. React 19, `react-router` 8, TanStack Query 5 for server state,
Vite 8 + Tailwind 4, `@xyflow/react` for the canvas, `@tiptap` and CodeMirror 6
for editing surfaces, Radix UI primitives.

## What's here

- `src/pages/` — one file per route. A feature with several pages has its own
  folder, matching `components/`: `agents/AgentsPage.tsx`,
  `agents/AgentDetailPage.tsx`, and so on. A single-page feature stays at the
  top. `scripts/check_folder_size.py` caps the top level, so a new feature's
  pages go in a folder.
- `src/components/` — `ui/` is the shared design-system library (50 modules)
  and the single import surface: `import { Button, Badge } from
  '../components/ui'`, never a deep path. Everything else is a feature folder
  (`agents/`, `attachments/`, `auth/`, `create/`, `dashboard/`, `fields/`,
  `flows/`, `instructions/`, `knowledge/`, `runs/`, `skills/`, `upload/`). Nothing
  sits loose at the top level: if a component has one consumer it belongs to
  that feature, so "is this safe to reuse?" is answerable from the path.
- `src/layouts/AppShell.tsx` — owns the page `<h1>` and nav via
  `usePageHeader(...)`; pages never render their own back-link or duplicate
  heading.
- `src/lib/` — code that renders nothing:
  - `api/`: one pure, typed fetch module per resource (mirrors the API, e.g.
    `agents.ts`, `flows.ts`), plus `api.ts` (fetch wrapper, cookie session
    auth, `X-Tamtree-Client: studio` header, typed `ApiError`) and the
    generated `studio-api.gen.ts`.
  - `ui/`: shared UI helpers (`theme.ts`, `dialog-stack.ts`, `focus-trap.ts`,
    `format.ts`, `use-cursor-pager.ts`, the list-page state).
  - `<feature>/`: helpers only one feature uses, named like `components/`
    (`flows/flow-hierarchy.ts`).
  - At the top: app-wide modules such as `session.tsx`.
  File names are kebab-case.
- `src/hooks/` — currently just `useRunStream.ts`, the run-log SSE hook.
- `src/editor/` — the flow editor, by area: `canvas/` (`FlowCanvas.tsx`, nodes,
  edges, tiles), `params/` (`ParamPanel.tsx` and its fields), `run/`,
  `members/` (crew members), `subflow/`, `test-data/`, `history/`, `publish/`,
  `code/`, and the existing `steppanel/`, `insertpicker/`, `rundrawer/`,
  `chat/`, `composer/`. Modules that serve the whole editor (`types.ts`,
  `flow-lint.ts`, `CommandPalette.tsx`, …) stay at the top, which
  `scripts/check_folder_size.py` caps.
- `src/ask/`, `src/trust/` — feature-specific subtrees.
- `App.tsx` — the 37-route table.

## The design system

Enforced, not just conventional — two Claude Code skills (`detail-page`,
`listing-page`) codify it against this package directly. The benchmarks:
`AgentDetailPage.tsx` (`/agents/:id`) for detail pages, `AgentsPage.tsx`
(`/agents`) for listing pages. Not every page has been retrofitted to match
yet — `KnowledgeDetailPage`, `PolicyDetailPage`, `RunDetailPage`,
`SkillDetailPage` are the named non-conforming detail pages; most listing
pages besides `AgentsPage` are partial or unmigrated. See
<https://docs.tamtree.io/contributing/deep-dives/frontend/> for the fuller
design-system writeup.

Shared primitives live in `src/components/ui/` and are re-exported from
`index.ts`: `page-header.tsx`, `section.tsx`, `sticky-action-bar.tsx`,
`rail-widget.tsx`, `meta-bar.tsx`, `stat-strip.tsx`/`stat-tile.tsx`,
`card-grid.tsx`, `entity-card.tsx`, `list-toolbar.tsx`, `row-list.tsx`,
`tabs.tsx`, `filter-chip.tsx`, `view-toggle.tsx`, `empty-state.tsx`,
`status-edge.tsx`, `meter.tsx`, `timeline.tsx`, `log-block.tsx`,
`choice.tsx`, and more.

The system is **Meridian v3.0** (`src/index.css` owns every token). It is
hairline-first: a panel rests flat on a 1px `--line` border and the only
shadows are `shadow-pop` (things that float) and `shadow-bar` (the save bar).
Four radii, six type steps, one hue per state, and an 11px uppercase
micro-label everywhere a label appears. Tokens are normative — no raw hex, no
bare Tailwind palette classes, and no arbitrary `text-[13px]`/`rounded-[10px]`
values. `src/editor/tokens.test.ts` enforces the parts that can be checked
from source, including that every `var(--…)` in `src` names a declared
token.

## State/API pattern

TanStack Query is used directly in page components (`useQuery`/`useMutation`)
— there is no per-resource custom-hook wrapper layer. Instead, `src/lib/api/*.ts`
files hold pure typed fetch functions the pages call inside `useQuery`
themselves. Derived/presentational logic (card summaries, rollups) lives in
dedicated pure `lib/*-card.ts`/`*-rollup.ts` files.

## Testing

Vitest + Testing Library for unit/component tests, colocated as
`*.test.tsx` next to source. Playwright e2e specs live in the repo-root
`e2e/` directory (33 specs), including screenshot/visual specs
(`*-shots.spec.ts`); they run `--workers=1` against a shared dev workspace.

## Depends on / depended on by

Talks only to the server's HTTP API — no other `packages/*` is a runtime
dependency. `packages/widget` shares no code with it (see that package's
README).

## Start here

`App.tsx` for the route table, then `AgentsPage.tsx` + `AgentDetailPage.tsx`
as the design-system benchmarks before touching any other page.
