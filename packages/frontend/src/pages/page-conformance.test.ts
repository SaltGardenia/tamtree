/**
 * The two page benchmarks, as a test that fails when the old shape comes back.
 *
 * `/foundations/list` and `/foundations/form` say what a listing and a detail
 * page are, and the two skills write that down. Nothing enforced it. That is
 * not a hypothetical: the token migration reached zero deep imports, zero
 * arbitrary radii and one hand-rolled table, and then **two separate merges in
 * two days** arrived carrying `px-4.5`, `text-[13.5px]` and eleven deep imports
 * — branches cut before the migration and merged after it, by authors doing
 * nothing wrong. A design system does not hold because a codemod ran once. It
 * holds because something fails when the old shape returns.
 *
 * **This is that something, and it is deliberately the only one.** There is no
 * eslint rule to add alongside it: `eslint.config.js` is three lines of
 * tseslint-recommended, no plugin expresses "don't hand-roll a toolbar", and
 * writing one is a project. A source-assertion test costs nothing in a suite
 * that already runs, and has two precedents in this tree — `editor/tokens.test.ts`
 * reads CSS as text, `foundations/foundations-dev-only.test.ts` greps the built
 * bundle. Do not add a second mechanism.
 *
 * ## How the allowlist works, and why there are two assertions
 *
 * Every rule below is already violated somewhere — this landed at the start of
 * the retrofit, not the end. `ALLOW` names the files that were already
 * offending when the guard went in, so the guard can be strict about everything
 * else from day one.
 *
 * The second assertion is the design. It fails when an allowlisted file is
 * *clean*, which means finishing a page forces the same commit to delete its
 * allowlist line. "Delete what you replace", expressed as a test. Without it,
 * entries rot and the list stops meaning anything, which is how a list of known
 * exceptions becomes a list of exceptions nobody has read.
 *
 * So: **the allowlist only ever shrinks.** A wave's definition of done is N
 * fewer lines in it. Two entries are permanent and say so in place.
 *
 * Two kinds of rule live here. The **textual** ones match a token anywhere in
 * the scanned tree and carry the seeded allowlist. The **structural** ones are
 * scoped to a named list of pages and express a shape rather than a token —
 * they land with the wave that makes them true, so each goes in with an
 * **empty** allowlist. A rule that starts out allowed everywhere teaches
 * nothing.
 *
 * `listing-shell-header` is the first, and it is the wave it came from: every
 * listing renders its own `PageHeader` and none calls `usePageHeader`. It has
 * a second enforcement behind it that costs nothing — `PageHeaderState` no
 * longer has an `action` field at all, so the shell bar cannot hold a page's
 * primary even if someone wants it to.
 *
 * `components/ui/` is never scanned. The primitives are where the raw markup is
 * supposed to live — that is the whole point, and a rule that forbade it
 * there would forbid the library existing.
 */

import { readFileSync } from 'node:fs';
import { globSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

/**
 * A raw element or class the primitives already cover.
 *
 * `raw-table` deliberately does not name `thead`, `tbody` or `tr`: `Table`
 * composes with those, and the benchmark writes them itself. A hand-rolled
 * `<table>`, `<th>` or `<td>` is the violation.
 *
 * `field-class` matches the **identifier**, not a class string, so
 * `` `${fieldClass} w-auto` `` cannot evade it by interpolation.
 *
 * There was a `deprecated-grid` rule here for `DETAIL_GRID_COLUMNS`. It is gone
 * because the export is: with nothing to import, a reference fails typecheck
 * before it reaches a test, and a locally re-declared one is what
 * `private-frame` is for. A rule that cannot fire teaches nothing and reads as
 * coverage.
 */
const RULES: Record<string, RegExp> = {
  'raw-table': /<(?:table|th|td)[\s>]/,
  'bare-label': /<label[\s>]/,
  'raw-textarea': /<textarea[\s>]/,
  'raw-input': /<input[\s>]/,
  'field-class': /\bfieldClass\b/,
  'arbitrary-type': /\btext-\[[^\]]+\]/,
  'arbitrary-radius': /\brounded-\[[^\]]+\]/,
  'raw-hex': /#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b/,
  'tailwind-palette':
    /\b(?:text|bg|border|ring|fill|stroke|from|to|via)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b/,
  'deep-ui-import': /from '(?:\.\.?\/)+components\/ui\/[a-z-]+'/,
  'private-frame': /^const (?:DETAIL|LIST)_[A-Z_]+\s*=/m,
  'inline-grid-cols': /gridTemplateColumns/,
  'loading-text': />\s*Loading[….]/,
  /* A tinted box's edge, spelled by hand. Six components were drawing one and
     no two agreed — `--warn` at 34%, `--warn-ink` at 30%, at 35%, a flat
     `--line`, a private `FRAME` string. `noticeBox(tone)` is the one answer;
     this is what stops a seventh. */
  'banner-edge': /border-(?:warn|danger|good|running)(?:-ink)?\/\d/,
};

/**
 * Every page the `/foundations/list` benchmark governs, by route.
 *
 * Named rather than globbed: `src/pages/*.tsx` also holds detail pages, drawers
 * and section components, and a rule that cannot tell a listing from a drawer
 * either fires on the drawer or is written so loosely it fires on nothing. A
 * new listing is one line here, and a listing missing from this list is the one
 * failure mode — which the "names a file that is not scanned" assertion below
 * catches when a page is renamed, not when one is forgotten.
 *
 * `TrustPage` is a hub, not a collection — no records, no filter axis. It is in
 * this list because the header rule applies to it identically: its title and
 * its "Add a rule" primary belong to the page, not to the app chrome.
 */
const LISTING_PAGES = [
  'src/pages/agents/AgentsPage.tsx',
  'src/pages/assets/AssetsPage.tsx',
  'src/pages/BudgetsPage.tsx',
  'src/pages/credentials/CredentialsPage.tsx',
  'src/pages/EvalsPage.tsx',
  'src/pages/ExtensionsPage.tsx',
  'src/pages/FeedbackPage.tsx',
  'src/pages/flows/FlowsPage.tsx',
  'src/pages/knowledge/KnowledgePage.tsx',
  'src/pages/MemoriesPage.tsx',
  'src/pages/models/ModelCollectionsPage.tsx',
  'src/pages/models/ModelsPage.tsx',
  'src/pages/ObservabilityPage.tsx',
  'src/pages/personas/PersonasPage.tsx',
  'src/pages/ProposalsPage.tsx',
  'src/pages/RunsPage.tsx',
  'src/pages/SearchPage.tsx',
  'src/pages/SkillsPage.tsx',
  'src/pages/TemplatesPage.tsx',
  'src/pages/ToolsPage.tsx',
  'src/pages/TrustPage.tsx',
  'src/pages/widgets/WidgetsPage.tsx',
];

/**
 * Every page the `/foundations/form` benchmark governs — the editable ones. A
 * read-only detail page (`RunDetailPage`) has no `StickyActionBar` and nothing
 * for `no-save-in-bar` to say.
 */
const EDITABLE_DETAIL_PAGES = [
  'src/pages/agents/AgentDetailPage.tsx',
  /* `/agents/new` — the same form before the record exists. It has no
     `StickyActionBar` (nothing saved to be dirty against), which `no-save-in-bar`
     reads as conforming, and it carries the `back:` header the same way. */
  'src/pages/agents/AgentNewPage.tsx',
  'src/pages/assets/AssetDetailPage.tsx',
  /* `/assets/new` — the upload page. The one create page here that is not
     one-form-one-record: it makes an asset per file, so it has no
     `StickyActionBar` either, which `no-save-in-bar` reads as conforming. */
  'src/pages/assets/AssetNewPage.tsx',
  /* `/credentials/:id/edit` and `/credentials/new` — the two `SlidePanel`s
     `CredentialsPage` used to open over itself, as the pages they should have
     been. The create page has no `StickyActionBar`, same as `/agents/new`. */
  'src/pages/credentials/CredentialEditPage.tsx',
  'src/pages/credentials/CredentialNewPage.tsx',
  /* `/evals/:id` — the four panels that used to share `/evals`'s master/detail
     column. It has no `StickyActionBar`: every control on it commits on change
     rather than into a draft, so there is nothing to be dirty against, which
     `no-save-in-bar` reads as conforming. */
  'src/pages/EvalSuiteDetailPage.tsx',
  'src/pages/knowledge/KnowledgeDetailPage.tsx',
  /* `/knowledge/new` — the create wizard, as the page it should have been. */
  'src/pages/knowledge/KnowledgeNewPage.tsx',
  'src/pages/mcp/McpServerDetailPage.tsx',
  /* `/tools/servers/new` — the connect form, before the server exists. */
  'src/pages/mcp/McpServerNewPage.tsx',
  'src/pages/models/ModelCollectionDetailPage.tsx',
  /* `/model-collections/new` — the same form before the collection exists.
     No `StickyActionBar` (nothing saved to be dirty against), same as
     `/agents/new`. */
  'src/pages/models/ModelCollectionNewPage.tsx',
  'src/pages/models/ModelDetailPage.tsx',
  /* `/models/new` — the same form before the profile exists. */
  'src/pages/models/ModelNewPage.tsx',
  'src/pages/personas/PersonaDetailPage.tsx',
  /* `/personas/new` — the same form before the persona exists. */
  'src/pages/personas/PersonaNewPage.tsx',
  'src/pages/PolicyDetailPage.tsx',
  'src/pages/SkillDetailPage.tsx',
  /* `/skills/new` — the same form before the record exists. */
  'src/pages/SkillNewPage.tsx',
  'src/pages/widgets/WidgetDetailPage.tsx',
  /* `/widgets/new` — the same form before the record exists. */
  'src/pages/widgets/WidgetNewPage.tsx',
];

/**
 * The `actions={…}` a `StickyActionBar` is given, braces balanced.
 *
 * Scoped to that one prop, not the whole element, because the bar's `left` is
 * exactly where "Save failed." belongs — the message about the save that did
 * not happen. It is a Save **button in the cluster** that is the violation, and
 * the cluster is `actions`.
 *
 * Balanced-brace rather than a regex: the prop spans ~15 lines of JSX with
 * nested elements, ternaries and their own braces, and a lazy `.*?}` stops at
 * the first inner one. Same scan as `editor/tokens.test.ts` uses on CSS blocks.
 *
 * Comments come out before matching. A rule about code should not read prose —
 * the comment explaining *why* Save is not here contained the word "Save", and
 * the first draft of this rule failed all four pages on it.
 */
function withoutComments(src: string): string {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
}

function stickyBarActions(src: string): string {
  const bar = src.indexOf('<StickyActionBar');
  if (bar === -1) return '';
  const start = src.indexOf('actions={', bar);
  if (start === -1) return '';
  let depth = 0;
  for (let i = src.indexOf('{', start); i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}' && --depth === 0) return src.slice(start, i + 1);
  }
  return src.slice(start);
}

/**
 * The opening `<PageHeader …>` tag, braces balanced.
 *
 * Same reason as `stickyBarActions`: the tag spans a dozen lines of JSX whose
 * `actions={…}` contains its own `>` characters inside arrow functions and
 * comparisons, so "up to the first `>`" stops in the middle of the props. Depth
 * counting is what makes the terminator the tag's own.
 */
function pageHeaderTag(src: string): string {
  const open = src.indexOf('<PageHeader');
  if (open === -1) return '';
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') depth--;
    else if (src[i] === '>' && depth === 0) return src.slice(open, i + 1);
  }
  return src.slice(open);
}

/**
 * The labels a page's Sort chip offers (`SORT_OPTIONS`), which are the names
 * of its sortable columns. Read from the array literal only, so a `label:` on
 * some other option list doesn't count.
 */
function sortLabels(src: string): string[] {
  const start = src.search(/\bconst SORT_OPTIONS\b/);
  if (start === -1) return [];
  const end = src.indexOf('];', start);
  const block = src.slice(start, end === -1 ? undefined : end);
  return [...block.matchAll(/\blabel:\s*'([^']+)'/g)].map((match) => match[1]);
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * A rule about a page's shape rather than a token in it, scoped to the pages it
 * governs. Each lands with the wave that makes it true and an **empty**
 * allowlist, so it never has to ratchet down.
 */
const STRUCTURAL: Record<string, { files: string[]; offends: (src: string) => boolean }> = {
  /* A listing owns its header: an in-page `PageHeader` with the title, the lede
     and the one primary, and no `usePageHeader` handing any of that up to the
     shell bar. Both halves matter — a page that renders the hero *and* still
     calls the hook gets two `<h1>`s, one from `page-header.tsx` and one from
     `AppShell`, silently. */
  'listing-shell-header': {
    files: LISTING_PAGES,
    offends: (src) => !/<PageHeader[\s/>]/.test(src) || /usePageHeader\(/.test(src),
  },
  /* The title row pins. A listing is the longest scroll in the product, and its
     primary — the one button that adds to the collection — used to be reachable
     only by scrolling back to the top of it. `sticky` narrows the hero to a bar
     on the way down, keeping the two things still doing work down there: which
     collection you are in, and the button that adds to it.

     Only this row. There is deliberately no companion rule pinning the toolbar
     or the tabs: a second sticky bar has to agree on an offset that changes the
     moment this one condenses, and three stacked bars leave a card grid reading
     through a letterbox. */
  'listing-sticky-header': {
    files: LISTING_PAGES,
    offends: (src) => !/\bsticky\b/.test(pageHeaderTag(src)),
  },
  /* A listing is capped, and capped on the same measure as the record it opens.
     Every one of these pages used to start `<div className="p-8">` — padding
     and no cap — while the detail page one click away stopped at
     `DETAIL_PAGE_WRAPPER`'s 1280px. On a wide monitor that is a grid running to
     2200px handing over to a form two-thirds as wide, with the toolbar you just
     used several hundred pixels right of the hero you land on.

     Matched by the constant rather than by its class string: the arithmetic
     that keeps the two page types on one measure lives in `list-layout.ts` with
     the comment explaining it, and a page that re-types the classes has copied
     the number without the reason. `private-frame` catches the other half —
     a locally re-declared `LIST_*` constant. */
  'listing-frame': {
    files: LISTING_PAGES,
    offends: (src) => !/\bLIST_PAGE_FRAME\b/.test(src),
  },
  /* A lede that explains, and a link for everything it does not.

     The lede is one sentence. It used to be as many as it took, because there
     was nowhere to send anyone — `grep -i "learn more"` returned nothing at all
     across this tree — so the prose grew to carry the whole explanation, and
     the pages that took it furthest ran past 30 words. Three wrapped lines,
     pinned above the longest scroll in the product, saying what one line and a
     link say better. `docs` is the other half of that trade, and a listing that
     shortens its lede without adding one has only deleted the explanation.

     Scoped to the `<PageHeader>` tag: `docs` is a hero slot, and a docs link
     somewhere further down the page is a different thing.

     The sentence count is deliberately not enforced. "One sentence" is a
     judgement about copy — periods appear in `/v1`, in `SKILL.md`, in an
     ellipsis — and a rule that counted them would fail on prose it should not
     while still passing a 40-word sentence with no full stop in the middle. The
     link is the part a machine can check. */
  'listing-docs-link': {
    files: LISTING_PAGES,
    offends: (src) => !/\bdocs=/.test(pageHeaderTag(src)),
  },
  /* A listing's state is a link. A page that filters, sorts and pages its rows
     (`useListPipeline`) keeps search, sort, filters, tab and page in the URL
     through `useListState`, so a reload, the Back button and a shared link all
     land on the same list. Local `useState` for those is the shape this
     replaced: everything lost on refresh. (The old page-slice `useSort` hook is
     deleted, so typecheck already stops a page bringing it back.) */
  'listing-list-state': {
    files: LISTING_PAGES,
    offends: (src) => /useListPipeline\(/.test(src) && !/useListState\(/.test(src),
  },
  /* A column the Sort chip can order by is a header you can click. A plain
     `<Th>Runs</Th>` beside a chip offering "Runs" is the defect this came from:
     columns users expect to click, and nothing happens. */
  'listing-sortable-headers': {
    files: LISTING_PAGES,
    offends: (src) =>
      sortLabels(src).some((label) =>
        new RegExp(`<Th\\b[^>]*>\\s*${escapeRegExp(label)}\\s*</Th>`).test(src),
      ),
  },
  /* Save belongs in the sticky hero, where it is on screen before you have made
     a change. A `StickyActionBar` holding one too is the shape this replaced:
     the primary action of the page arriving only once you have dirtied the
     form, and only at the bottom of the window. The bar keeps the
     unsaved-changes notice and Discard, which is what its name says it is.

     Scoped to the bar's `actions` cluster rather than the file or even the
     whole element — see `stickyBarActions`. */
  'no-save-in-bar': {
    files: EDITABLE_DETAIL_PAGES,
    offends: (src) => /Sav(?:e|ing)/.test(withoutComments(stickyBarActions(src))),
  },
  /* A detail page's `<h1>` is the record's name, in its own hero. The shell
     bar's title becomes the "← Skills" back link instead of a second heading —
     which is what `back` does, and forgetting it gives the page two `<h1>`s. */
  'detail-shell-header': {
    files: EDITABLE_DETAIL_PAGES,
    offends: (src) => !/usePageHeader\(\{[^}]*\bback:/.test(src),
  },
  /* The hero carries a back control of its own, on the title line.

     This reverses what the detail-page skill said until this wave — "never
     render an in-page back link", on the grounds that the shell bar's link is
     enough. What that bar has since become (`07a20f1`) is a breadcrumb: 13px,
     grey, and deliberately no longer title-sized, because at that size it
     competed with the page's own `<h1>`. It says where the record sits. It is
     still required by `detail-shell-header` above and it is still the leave
     guard's exit — what it is not is *near*, and "take me back" is a different
     question from "where am I".

     Scoped to the `<PageHeader>` tag rather than the file: a `Back to skills`
     button in a not-found state is a recovery action, not a hero control, and
     a file-wide match would read it as conformance. */
  'detail-hero-back': {
    files: [...EDITABLE_DETAIL_PAGES, 'src/pages/RunDetailPage.tsx'],
    offends: (src) => !/\bback=\{/.test(pageHeaderTag(src)),
  },
};

/**
 * Files already offending when this guard landed. **Only ever remove lines.**
 *
 * It was seeded at 141 file×rule entries, which *was* the retrofit's plan: each
 * wave's definition of done was "N fewer lines here", and the second assertion
 * per rule is what made that binding rather than aspirational.
 *
 * Two categories are permanent and say so in place: the `raw-hex` entries
 * (below) and the native-`<select>` files under `field-class` — `fieldClass` is
 * exported for exactly that case and `Select` does not cover every one, so that
 * rule does not reach zero. Do not chase it there.
 */
const ALLOW: Record<string, string[]> = {
  'raw-table': [
    'src/components/skills/SkillDiff.tsx',
    'src/trust/TrustTimeline.tsx',
  ],
  'bare-label': [
    'src/components/attachments/AgentConfigSections.tsx',
    'src/components/attachments/AttachmentPicker.tsx',
    'src/components/attachments/PickerDialog.tsx',
    'src/components/knowledge/ExtensionConfigForm.tsx',
    'src/components/knowledge/SearchPlayground.tsx',
    'src/editor/members/CrewChatPanel.tsx',
    'src/editor/run/LiveStatusChip.tsx',
    // The multi-options checklist, moved out of ParamPanel.
    'src/editor/params/FieldRow.tsx',
    'src/editor/chat/HumanCards.tsx',
    'src/pages/flows/FlowsPage.tsx',
    // The add-document form and settings sections, moved out of KnowledgeDetailPage.
    'src/pages/knowledge/AddDocumentForm.tsx',
    'src/pages/knowledge/KnowledgeSettings.tsx',
    'src/pages/mcp/McpServerToolsSection.tsx',
    'src/pages/ToolDetailDrawer.tsx',
  ],
  'raw-textarea': [
    'src/components/instructions/InstructionsEditor.tsx',
    'src/components/fields/param-fields.tsx',
    'src/components/skills/SkillImportDialog.tsx',
    'src/editor/code/CodeGenSection.tsx',
    // The step's note, in the Advanced card moved out of ParamPanel.
    'src/editor/params/AdvancedSettingsCard.tsx',
    'src/editor/params/FieldRow.tsx',
    'src/editor/chat/HumanCards.tsx',
    // The add-document form and settings sections, moved out of KnowledgeDetailPage.
    'src/pages/knowledge/AddDocumentForm.tsx',
    'src/pages/knowledge/KnowledgeSettings.tsx',
    'src/pages/MemoriesPage.tsx',
    'src/pages/ToolDetailDrawer.tsx',
  ],
  'raw-input': [
    'src/components/attachments/AttachmentPicker.tsx',
    // A hidden file picker behind the Import button, as in ImportSourceDialog.
    'src/components/evals/CaseFileActions.tsx',
    'src/components/attachments/PickerDialog.tsx',
    'src/components/knowledge/ExtensionConfigForm.tsx',
    'src/components/knowledge/SearchPlayground.tsx',
    'src/components/skills/SkillImportDialog.tsx',
    'src/components/templates/ImportSourceDialog.tsx',
    'src/components/upload/Dropzone.tsx',
    // A hidden file picker behind the Upload photo button, as in CaseFileActions.
    'src/pages/AccountPage.tsx',
    'src/editor/CommandPalette.tsx',
    // The global ⌘K palette's borderless query line, the same as the editor's.
    'src/layouts/GlobalSearch.tsx',
    'src/editor/CataloguePicker.tsx',
    'src/editor/params/ModelPickerControl.tsx',
    'src/editor/params/NodeSettingsSection.tsx',
    // The field controls and setting rows, moved out of ParamPanel.
    'src/editor/params/FieldRow.tsx',
    // The package and allowed-website rows, moved out of ParamPanel.
    'src/editor/params/NetworkControl.tsx',
    'src/editor/params/PackagesControl.tsx',
    'src/editor/chat/ChatBubbles.tsx',
    'src/pages/agents/AgentDetailPage.tsx',
    'src/pages/flows/EditorIdentity.tsx',
    // The hidden file picker behind Re-upload…, moved out of KnowledgeDetailPage.
    'src/pages/knowledge/KnowledgeDocumentsTable.tsx',
    // The add-document form and settings sections, moved out of KnowledgeDetailPage.
    'src/pages/knowledge/AddDocumentForm.tsx',
    'src/pages/knowledge/KnowledgeSettings.tsx',
    'src/pages/mcp/McpServerDetailPage.tsx',
    'src/pages/ToolDetailDrawer.tsx',
  ],
  'field-class': [
    'src/components/templates/ImportWizard.tsx',
    'src/editor/FlowSettingsDialog.tsx',
    /* The same control as the line above it: the variable-type picker, over
       the same `VARIABLE_TYPES`, offered inline on the lint notice instead of
       in the dialog. A 104px, h-7 native select inside a step panel — the case
       the note above says `fieldClass` is exported for — and one that has to
       look like the dialog's, since they declare the same thing. */
    'src/editor/steppanel/UndeclaredVariablesNotice.tsx',
    'src/editor/history/VersionHistoryDialog.tsx',
    'src/pages/flows/FlowsPage.tsx',
    'src/pages/RunDetailPage.tsx',
    'src/pages/SettingsPage.tsx',
  ],
  /* Empty and staying that way: the scale is six steps and only six. */
  'arbitrary-type': [],
  'arbitrary-radius': [],
  /* All permanent, and all the same kind of thing: a hex that is not a theme
     colour.
       - `AppShell` and `AuthLayout` — `fill`/`stroke="#fff"` inside the brand
         mark. White on the logo, which does not follow the theme.
       - the widget builder's `DEFAULT_ACCENT` used to be here, for the same
         reason — a colour the *customer* picks, data with a hex shape rather
         than a token, shipped into someone else's stylesheet. It now lives in
         `src/lib/api/widgets.ts` beside the rest of the widget domain, which this
         glob does not scan, so the entry is gone rather than moved.
       - `editor/brand-marks/*` — the same reasoning as `AppShell`'s
         logo, at canvas scale: eight vendored, official multicolour SVGs
         (Slack, Gmail, GitHub, Telegram, Notion, Google Sheets, PostgreSQL,
         AWS). Their colours are the brand, not the theme — recolouring them
         would be the bug, not the fix (and AWS's mark is CC BY-ND, so it
         legally can't be altered at all — see that file's header). */
  'raw-hex': [
    /* A QR code is black on white in every theme: a scanner needs that
       contrast, so its two colours are fixed, not tokens. */
    'src/components/account/QrCode.tsx',
    'src/components/auth/AuthLayout.tsx',
    'src/editor/brand-marks/aws.tsx',
    'src/editor/brand-marks/github.tsx',
    'src/editor/brand-marks/gmail.tsx',
    'src/editor/brand-marks/google-sheets.tsx',
    'src/editor/brand-marks/notion.tsx',
    'src/editor/brand-marks/postgresql.tsx',
    'src/editor/brand-marks/slack.tsx',
    'src/editor/brand-marks/telegram.tsx',
  ],
  /* Empty: the barrel is the only door into `components/ui`. */
  'deep-ui-import': [],
  /* Empty and staying that way: the five private forks of the detail frame are
     gone, and this is what keeps a sixth from appearing. */
  'private-frame': [],
  /* Empty: `DETAIL_GRID` is a class, and no page inlines its columns. */
  'inline-grid-cols': [],
  /* Structural rules land with the wave that makes them true, so this stays
     empty — there is nothing to ratchet down. */
  'listing-shell-header': [],
  'listing-sticky-header': [],
  'listing-frame': [],
  /* Empty. It landed with one entry — `KnowledgeDetailPage`, whose own wave was
     four waves out — and the ratchet failed by name until that wave deleted the
     line. Which is the whole design working, on the one case it was written
     for. */
  'no-save-in-bar': [],
  'detail-shell-header': [],
  /* What is left is not a banner: a monogram tile's ring, a settings page's
     danger well, a step card's tone and the drawer header's warn *button* —
     which folds into the primitives with the rest of that cluster. Each is
     a box that happens to be tinted rather than a callout, and each is one
     entry away from being reviewed rather than assumed. */
  'banner-edge': [
    'src/editor/canvas/CanvasRunDrawer.tsx',
    'src/editor/steppanel/StepCard.tsx',
    'src/pages/SettingsPage.tsx',
  ],
  'loading-text': [
    'src/components/runs/AgentTracePanel.tsx',
    'src/editor/history/VersionHistoryDialog.tsx',
    'src/pages/DashboardPage.tsx',
    'src/pages/flows/FlowEditorPage.tsx',
    'src/pages/SettingsPage.tsx',
    'src/trust/wizard/PickChecksStep.tsx',
  ],};

/** Everything the two benchmarks govern, minus the library and the specimens. */
const FILES = globSync('src/{pages,layouts,trust,editor,components}/**/*.tsx')
  // A test asserting `getByText('Loading…')` is not a violation.
  .filter((file) => !/\.test\.tsx?$/.test(file))
  // Specimen pages print off-scale type *as* the specimen.
  .filter((file) => !file.startsWith('src/pages/foundations/'))
  // Where the raw markup is supposed to be.
  .filter((file) => !file.startsWith('src/components/ui/'))
  .sort();

function offenders(rule: string): string[] {
  const structural = STRUCTURAL[rule];
  if (structural) {
    return structural.files.filter((file) => structural.offends(readFileSync(file, 'utf8')));
  }
  const pattern = RULES[rule];
  return FILES.filter((file) => pattern.test(readFileSync(file, 'utf8')));
}

const RULE_IDS = [...Object.keys(RULES), ...Object.keys(STRUCTURAL)];

describe('page conformance', () => {
  it('scans a plausible number of files', () => {
    // A glob that silently matches nothing would make every rule below pass.
    expect(FILES.length).toBeGreaterThan(100);
  });

  it.each(RULE_IDS)('%s: no offender outside the allowlist', (rule) => {
    const allowed = new Set(ALLOW[rule] ?? []);
    expect(offenders(rule).filter((file) => !allowed.has(file))).toEqual([]);
  });

  /* The ratchet. An allowlisted file that is now clean must lose its line in
     the same commit that cleaned it — otherwise the list rots into a set of
     exceptions nobody has read. */
  it.each(RULE_IDS)('%s: allowlist holds no file that is already clean', (rule) => {
    const current = new Set(offenders(rule));
    expect((ALLOW[rule] ?? []).filter((file) => !current.has(file))).toEqual([]);
  });

  it('allowlist names no rule that does not exist', () => {
    const known = new Set(RULE_IDS);
    expect(Object.keys(ALLOW).filter((rule) => !known.has(rule))).toEqual([]);
  });

  /* A structural rule is only as good as its file list. Rename a page without
     renaming it here and the rule quietly stops covering it — which reads as a
     pass, the worst way for a guard to fail. */
  it.each(Object.keys(STRUCTURAL))('%s: names only files the scan sees', (rule) => {
    const scanned = new Set(FILES);
    expect(STRUCTURAL[rule].files.filter((file) => !scanned.has(file))).toEqual([]);
  });
});
