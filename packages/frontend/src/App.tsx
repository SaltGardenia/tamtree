/**
 * Route map: /login /dashboard /flows /flows/{id}/edit /runs /runs/{id}
 * /agents /agents/new /agents/{id} /tools /tools/servers/new /tools/servers/{id} /models /skills /skills/new /skills/{id} /personas /targets /widgets /widgets/new /widgets/{id} /trust
 * /trust/policies/{id} /knowledge /credentials /credentials/new /credentials/{id}/edit /evals /budgets /settings/* — everything
 * except /login and /register
 * sits behind the session gate inside the studio shell. `/policies`,
 * `/policies/{id}` and `/guardrails` permanently redirect into `/trust`
 * (one page for policies and guardrails together).
 */

import { lazy, type ComponentType, type LazyExoticComponent } from 'react';
import { Navigate, Outlet, Route, Routes, useSearchParams } from 'react-router';

import {
  extensionLanding,
  extensionRoutes,
  extensionSettingsSections,
  extensionShells,
  hasExtensionLanding,
  type ExtensionRoute,
} from './ext/registry';
import { AppShell } from './layouts/AppShell';
import { useEdition } from './lib/api/edition';
// Side-effect import: fills the `load_options_method` registry the param
// panel's dynamic dropdowns read. Here rather than in `main.tsx` so a test
// that mounts `App` gets the same dropdowns the app has.
import './lib/load-options';
// Side-effect import as well: the editor's own registered settings sections
// (Observability). `SettingsPage` imports it too, but that page now loads on
// demand, and the routes below are built from the registry at first render.
import './pages/builtin-sections';
import { RequireSession, useCan, useSession } from './lib/session';
import { startPath } from './lib/start-pages';
import { LoginPage } from './pages/LoginPage';
import { NoAccessPage } from './pages/NoAccessPage';
import { FoundationsPage } from './pages/foundations/FoundationsPage';
import { SampleFormPage } from './pages/foundations/samples/SampleFormPage';
import { SampleListPage } from './pages/foundations/samples/SampleListPage';
import { Placeholder } from './pages/Placeholder';
import { PolicyDetailRedirect } from './pages/PolicyDetailRedirect';
import { RegisterPage } from './pages/RegisterPage';

/**
 * Every page inside the shell is its own chunk, loaded when its route is
 * first visited (the shell's `Suspense` shows nothing meanwhile). One bundle
 * held the flow editor, React Flow and CodeMirror, so the sign-in page and
 * every list downloaded them before the first paint. The sign-in pages, the
 * fallbacks and the dev-only foundations pages stay in the main chunk: the
 * last are dropped from production builds by their `import.meta.env.DEV`
 * guard, which a lazy import beside it would defeat.
 */
function page<K extends string>(
  load: () => Promise<Record<K, ComponentType>>,
  name: K,
): LazyExoticComponent<ComponentType> {
  return lazy(async () => ({ default: (await load())[name] as ComponentType }));
}

const FeedbackHubPage = page(() => import('./pages/hubs'), 'FeedbackHubPage');
const ModelsHubPage = page(() => import('./pages/hubs'), 'ModelsHubPage');
const AccountPage = page(() => import('./pages/AccountPage'), 'AccountPage');
const AgentDetailPage = page(() => import('./pages/agents/AgentDetailPage'), 'AgentDetailPage');
const AgentNewPage = page(() => import('./pages/agents/AgentNewPage'), 'AgentNewPage');
const AgentsPage = page(() => import('./pages/agents/AgentsPage'), 'AgentsPage');
const AssetDetailPage = page(() => import('./pages/assets/AssetDetailPage'), 'AssetDetailPage');
const AssetOutputPage = page(() => import('./pages/assets/AssetOutputPage'), 'AssetOutputPage');
const AssetNewPage = page(() => import('./pages/assets/AssetNewPage'), 'AssetNewPage');
const AssetsPage = page(() => import('./pages/assets/AssetsPage'), 'AssetsPage');
const BudgetsPage = page(() => import('./pages/BudgetsPage'), 'BudgetsPage');
const ToolsPage = page(() => import('./pages/ToolsPage'), 'ToolsPage');
const CredentialsPage = page(() => import('./pages/credentials/CredentialsPage'), 'CredentialsPage');
const CredentialEditPage = page(() => import('./pages/credentials/CredentialEditPage'), 'CredentialEditPage');
const CredentialNewPage = page(() => import('./pages/credentials/CredentialNewPage'), 'CredentialNewPage');
const ConfirmEmailPage = page(() => import('./pages/ConfirmEmailPage'), 'ConfirmEmailPage');
const ConversationPage = page(() => import('./pages/ConversationPage'), 'ConversationPage');
const DashboardPage = page(() => import('./pages/DashboardPage'), 'DashboardPage');
const EvalSuiteDetailPage = page(() => import('./pages/EvalSuiteDetailPage'), 'EvalSuiteDetailPage');
const EvalsPage = page(() => import('./pages/EvalsPage'), 'EvalsPage');
const ExtensionsPage = page(() => import('./pages/ExtensionsPage'), 'ExtensionsPage');
const FlowEditorPage = page(() => import('./pages/flows/FlowEditorPage'), 'FlowEditorPage');
const FlowsPage = page(() => import('./pages/flows/FlowsPage'), 'FlowsPage');
const KnowledgeDetailPage = page(() => import('./pages/knowledge/KnowledgeDetailPage'), 'KnowledgeDetailPage');
const KnowledgeNewPage = page(() => import('./pages/knowledge/KnowledgeNewPage'), 'KnowledgeNewPage');
const KnowledgePage = page(() => import('./pages/knowledge/KnowledgePage'), 'KnowledgePage');
const McpServerDetailPage = page(() => import('./pages/mcp/McpServerDetailPage'), 'McpServerDetailPage');
const McpServerNewPage = page(() => import('./pages/mcp/McpServerNewPage'), 'McpServerNewPage');
const MemoriesPage = page(() => import('./pages/MemoriesPage'), 'MemoriesPage');
const ModelDetailPage = page(() => import('./pages/models/ModelDetailPage'), 'ModelDetailPage');
const ModelNewPage = page(() => import('./pages/models/ModelNewPage'), 'ModelNewPage');
const PersonaDetailPage = page(() => import('./pages/personas/PersonaDetailPage'), 'PersonaDetailPage');
const PersonaNewPage = page(() => import('./pages/personas/PersonaNewPage'), 'PersonaNewPage');
const PersonasPage = page(() => import('./pages/personas/PersonasPage'), 'PersonasPage');
const PolicyDetailPage = page(() => import('./pages/PolicyDetailPage'), 'PolicyDetailPage');
const ModelCollectionDetailPage = page(() => import('./pages/models/ModelCollectionDetailPage'), 'ModelCollectionDetailPage');
const ModelCollectionNewPage = page(() => import('./pages/models/ModelCollectionNewPage'), 'ModelCollectionNewPage');
const RunDetailPage = page(() => import('./pages/RunDetailPage'), 'RunDetailPage');
const RunsPage = page(() => import('./pages/RunsPage'), 'RunsPage');
const SearchPage = page(() => import('./pages/SearchPage'), 'SearchPage');
const SettingsPage = page(() => import('./pages/SettingsPage'), 'SettingsPage');
const SkillDetailPage = page(() => import('./pages/SkillDetailPage'), 'SkillDetailPage');
const SkillNewPage = page(() => import('./pages/SkillNewPage'), 'SkillNewPage');
const SkillsPage = page(() => import('./pages/SkillsPage'), 'SkillsPage');
const TemplateDetailPage = page(() => import('./pages/TemplateDetailPage'), 'TemplateDetailPage');
const TemplatesPage = page(() => import('./pages/TemplatesPage'), 'TemplatesPage');
const TargetsPage = page(() => import('./pages/targets/TargetsPage'), 'TargetsPage');
const TrustPage = page(() => import('./pages/TrustPage'), 'TrustPage');
const WidgetDetailPage = page(() => import('./pages/widgets/WidgetDetailPage'), 'WidgetDetailPage');
const WidgetNewPage = page(() => import('./pages/widgets/WidgetNewPage'), 'WidgetNewPage');
const WidgetsPage = page(() => import('./pages/widgets/WidgetsPage'), 'WidgetsPage');

/** `/` opens the start page the signed-in user chose for their account. */
function StartRedirect() {
  const { data: user } = useSession();
  return <Navigate to={startPath(user)} replace />;
}

/** `/` for a build whose extension chooses where a session lands. It needs the
 *  edition, so it waits for it; a build with no such extension never asks. */
function ExtensionLanding() {
  const { data: user } = useSession();
  const edition = useEdition();
  if (edition.isPending) return null;
  const to = (user && edition.data && extensionLanding(user, edition.data)) || startPath(user);
  return <Navigate to={to} replace />;
}

/** `/tools`. Credentials used to be a tab here (`?tab=credentials`); that link
 *  is bookmarked and in older docs, so it goes to the page Credentials is now.
 *  Any other `tab` is the Tools listing's own filter and stays. */
function ToolsRoute() {
  const [params] = useSearchParams();
  if (params.get('tab') === 'credentials') return <Navigate to="/credentials" replace />;
  return <ToolsPage />;
}

function Landing() {
  return hasExtensionLanding() ? <ExtensionLanding /> : <StartRedirect />;
}

/** True when `path` is inside a registered shell, i.e. outside the Studio
 *  shell, so sending a session there cannot loop back here. */
function inExtensionShell(path: string): boolean {
  return extensionShells().some(
    (shell) => path === shell.basePath || path.startsWith(`${shell.basePath}/`),
  );
}

/** Where a session the Studio has nothing for goes instead: the
 *  extension's landing, when it is in one of the extension's shells, else
 *  the plain "no access" page. */
function NoStudioRedirect() {
  const { data: user } = useSession();
  const edition = useEdition();
  if (!hasExtensionLanding()) return <NoAccessPage />;
  if (edition.isPending) return null;
  const to = user && edition.data ? extensionLanding(user, edition.data) : null;
  return to && inExtensionShell(to) ? <Navigate to={to} replace /> : <NoAccessPage />;
}

/** Keeps a session that may read nothing in the workspace out of the Studio
 *  shell: a member stored as `none` whose grants come only from an
 *  extension's own permissions. Decided from the permission list, never the
 *  role name; a project-only member holds `read:workspace` on a project and
 *  passes. The server refuses such a session every studio route anyway; this
 *  spares it a shell of 403s. */
function StudioGate() {
  return useCan('read:workspace') ? <Outlet /> : <NoStudioRedirect />;
}

/** A registered route; inside a shell, `''` is the shell's index. */
function extensionRoute(route: ExtensionRoute, prefix = '') {
  const key = `${prefix}${route.path}`;
  return route.path === '' ? (
    <Route key={key} index element={route.element} />
  ) : (
    <Route key={key} path={route.path} element={route.element} />
  );
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />
      <Route element={<RequireSession />}>
        <Route element={<StudioGate />}>
          <Route element={<AppShell />}>
            <Route path="/" element={<Landing />} />
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/flows" element={<FlowsPage />} />
            <Route path="/flows/:id/edit" element={<FlowEditorPage />} />
            <Route path="/templates" element={<TemplatesPage />} />
            <Route path="/templates/:source/:name" element={<TemplateDetailPage />} />
            <Route path="/search" element={<SearchPage />} />
            <Route path="/runs" element={<RunsPage />} />
            <Route path="/runs/:id" element={<RunDetailPage />} />
            {/* Chat run grouping: a chat read as one conversation. */}
            <Route path="/conversations/:id" element={<ConversationPage />} />
            <Route path="/agents" element={<AgentsPage />} />
            {/* Before `:id` for readability; the router ranks the static
                segment higher either way, so /agents/new is never an agent. */}
            <Route path="/agents/new" element={<AgentNewPage />} />
            <Route path="/agents/:id" element={<AgentDetailPage />} />
            <Route path="/tools" element={<ToolsRoute />} />
            {/* Before `:id`, or `new` matches the detail route as an id. */}
            <Route path="/tools/servers/new" element={<McpServerNewPage />} />
            <Route path="/tools/servers/:id" element={<McpServerDetailPage />} />
            <Route path="/extensions" element={<ExtensionsPage />} />
            {/* Linked from docs and bookmarked by operators (a permanent
                redirect, same shape as /policies -> /trust below). */}
            <Route path="/plugins" element={<Navigate to="/extensions" replace />} />
            <Route path="/models" element={<ModelsHubPage />} />
            <Route path="/models/new" element={<ModelNewPage />} />
            <Route path="/models/:id" element={<ModelDetailPage />} />
            <Route path="/model-collections" element={<Navigate to="/models?tab=collections" replace />} />
            {/* Before `:id`, or `new` matches the detail route as an id. */}
            <Route path="/model-collections/new" element={<ModelCollectionNewPage />} />
            <Route path="/model-collections/:id" element={<ModelCollectionDetailPage />} />
            {/* The three fixed tiers became ordinary collections; the page that
                edited them is gone. Bookmarked and linked from docs, so it
                redirects rather than 404s (same shape as /plugins -> /extensions). */}
            <Route path="/routing" element={<Navigate to="/models?tab=collections" replace />} />
            <Route path="/skills" element={<SkillsPage />} />
            <Route path="/skills/new" element={<SkillNewPage />} />
            <Route path="/skills/:id" element={<SkillDetailPage />} />
            <Route path="/personas" element={<PersonasPage />} />
            <Route path="/personas/new" element={<PersonaNewPage />} />
            <Route path="/personas/:id" element={<PersonaDetailPage />} />
            <Route path="/trust" element={<TrustPage />} />
            <Route path="/targets" element={<TargetsPage />} />
            <Route path="/trust/policies/:id" element={<PolicyDetailPage />} />
            <Route path="/policies" element={<Navigate to="/trust" replace />} />
            <Route path="/policies/:id" element={<PolicyDetailRedirect />} />
            <Route path="/guardrails" element={<Navigate to="/trust" replace />} />
            <Route path="/proposals" element={<Navigate to="/feedback?tab=fixes" replace />} />
            <Route path="/knowledge" element={<KnowledgePage />} />
            {/* Before `:id`, or `new` matches the detail route as an id. */}
            <Route path="/knowledge/new" element={<KnowledgeNewPage />} />
            <Route path="/knowledge/:id" element={<KnowledgeDetailPage />} />
            <Route path="/assets" element={<AssetsPage />} />
            {/* Before `:id`, or `new` matches the detail route as an id. */}
            <Route path="/assets/new" element={<AssetNewPage />} />
            <Route path="/assets/outputs/:runId" element={<AssetOutputPage />} />
            <Route path="/assets/:id" element={<AssetDetailPage />} />
            <Route path="/memories" element={<MemoriesPage />} />
            <Route path="/evals" element={<EvalsPage />} />
            <Route path="/evals/:id" element={<EvalSuiteDetailPage />} />
            <Route path="/feedback" element={<FeedbackHubPage />} />
            <Route path="/budgets" element={<BudgetsPage />} />
            <Route path="/credentials" element={<CredentialsPage />} />
            <Route path="/credentials/new" element={<CredentialNewPage />} />
            <Route path="/credentials/:id/edit" element={<CredentialEditPage />} />
            <Route path="/widgets" element={<WidgetsPage />} />
            {/* Static before `:id` for readability; the router ranks it higher
                either way, so /widgets/new is never a widget. */}
            <Route path="/widgets/new" element={<WidgetNewPage />} />
            <Route path="/widgets/:id" element={<WidgetDetailPage />} />
            {/* Ahead of the `/settings/*` catch-all, which would otherwise
                swallow it — and its own page rather than a Settings tab because
                a viewer may read it while SettingsPage is admin-only. */}
            <Route path="/account" element={<AccountPage />} />
            <Route path="/confirm-email" element={<ConfirmEmailPage />} />
            {/* Settings pages of their own, registered rather than listed here
                (`ext/registry`): Observability is the editor's own one. Ahead of
                the `/settings/*` catch-all, which would otherwise swallow them. */}
            {extensionSettingsSections().map((section) => (
              <Route
                key={section.path}
                path={`/settings/${section.path}`}
                element={section.element}
              />
            ))}
            <Route path="/settings/*" element={<SettingsPage />} />
            {/* The design-system reference, dev only. The guard is a static
                `import.meta.env.DEV` rather than a variable so Vite's define
                substitution folds it to `false` at build time and Rollup drops
                the whole subtree — verified by grepping dist/ in
                foundations-dev-only.test.tsx. */}
            {import.meta.env.DEV && (
              <Route path="/foundations" element={<FoundationsPage />} />
            )}
            {/* The sample pages, same guard. Each gets its own block rather than
                sharing one: `foundations-dev-only.test.ts` matches the guard and
                the route opener as one string, per route. */}
            {import.meta.env.DEV && (
              <Route path="/foundations/list" element={<SampleListPage />} />
            )}
            {import.meta.env.DEV && (
              <Route path="/foundations/form" element={<SampleFormPage />} />
            )}
            {extensionRoutes().map((route) => extensionRoute(route))}
            <Route path="*" element={<Placeholder title="Not found" lands="a valid route" />} />
          </Route>
        </Route>
        {/* Signed-in route trees beside the Studio shell, each under its own
            layout. None unless an extension registers one. */}
        {extensionShells().map((shell) => (
          <Route key={shell.basePath} path={shell.basePath} element={shell.layout}>
            {shell.routes.map((route) => extensionRoute(route, shell.basePath))}
          </Route>
        ))}
      </Route>
    </Routes>
  );
}
