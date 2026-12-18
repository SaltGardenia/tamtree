/**
 * Skills v1.1 / DoD-1 — describe a skill, edit the draft, save it, and
 * attach it to an agent, over the live dev stack (`make infra`, API + Vite,
 * `uv run tamtree worker`).
 *
 * **Why a fresh registrant.** The whole walk needs a model that returns one
 * exact SKILL.md, and the only deterministic model this stack has is the `fake`
 * provider — whose reply is scripted by a `mock_response` param on the profile
 * (`tamtree_ai.providers.models._litellm_params`). Making that the *default* profile is
 * the simplest way to drive the dialog without wrestling a Radix select, and
 * doing it in a throwaway workspace keeps the seeded dev workspace's own
 * default model alone (`escalation-crew.spec.ts` / `p94-templates.spec.ts`
 * precedent). Everything this spec creates therefore lives in a workspace
 * nothing else reads.
 *
 * **Which generator branch this covers, and which it does not.** This exercises
 * the *builtin* branch (`skillgen_gateway._generate_builtin`) end to end: real
 * router call, real unwrap, real `_validate`, real create + scan funnel. The
 *  flow branch (`TAMTREE_SKILL_GENERATOR_FLOW_ID`) is **not** driven here
 * — the phase plan suggested seeding a stub flow for it, but that env var is
 * read at API start-up while the flow it names can only be created afterwards,
 * so a spec cannot set it up without restarting the server mid-run. That branch
 * is covered instead by six tests in
 * `packages/server/tests/test_skillgen_api.py` (`..._the_configured_flow_
 * replaces_the_builtin_generator` and friends), including the trigger input,
 * the output-key contract and the "misconfigured is an error, never a silent
 * fallback" rule.
 *
 * Run with `--workers=1`, like the other stack specs.
 */

import { expect, test, type Page } from '@playwright/test';

const STAMP = Date.now();
const USER = {
  name: 'Skill Generator Verifier',
  email: `skills-generate-${STAMP}@example.com`,
  password: 'tamtree dev sandbox',
};
const CSRF = { 'X-Tamtree-Client': 'studio' };

/** Unstamped on purpose. The workspace is registered fresh for every run, so
 *  the name needs no uniqueness — and a timestamp in it would be scanned as
 *  content and correctly earn a `near_threshold_entropy` advisory, which would
 *  turn the "Looks safe" assertion below into a test of the stamp. */
const SKILL_NAME = 'refund-window';
const AGENT_NAME = `Skills E2E Agent ${STAMP}`;

/**
 * What the scripted model "writes". Every paragraph and list item is ONE line,
 * exactly as `GENERATE_SYSTEM_PROMPT`'s few-shot example teaches — that shape
 * is what lets the draft open in the formatted editor instead of raw markdown,
 * and asserting the toggle below is what keeps the prompt honest about
 * it. A soft-wrapped fixture here would pass a weaker test than the product
 * claims.
 */
const GENERATED = `---
name: ${SKILL_NAME}
description: Use when a customer asks for a refund on an EU order and you need the 14-day rule.
---

# Refunds in the EU store

Check the delivery date before anything else, because the 14-day window runs from delivery and not from the order being placed.

Then follow these rules:

- Inside the window, refund in full and do not ask the customer to justify it.
- Outside the window, offer store credit and say plainly that the window has passed.

Never promise a refund date that is not already visible in the order record.
`;

const TYPED_LINE = 'Escalate anything over 500 EUR to a human.';

async function registerFreshUser(page: Page) {
  await page.goto('/register');
  await page.getByLabel('Name').fill(USER.name);
  await page.getByLabel('Email').fill(USER.email);
  await page.getByLabel('Password').fill(USER.password);
  await page.getByRole('button', { name: 'Create account' }).click();
  await page.waitForURL('**/dashboard');
}

/** The one model this workspace has, scripted to return `GENERATED` verbatim.
 *  `mock_response` is passed through `params` untouched — `_litellm_params`
 *  only `setdefault`s its own fallback. */
async function seedScriptedGenerator(page: Page) {
  const response = await page.request.post('/api/models', {
    headers: CSRF,
    data: {
      name: 'Fake (skill generator)',
      provider: 'fake',
      model: 'fakemodel',
      is_default: true,
      params: { mock_response: GENERATED },
    },
  });
  expect(response.ok(), await response.text()).toBeTruthy();
}

const rawToggle = (scope: Page) => scope.getByRole('button', { name: 'Raw markdown' });
const instructions = (scope: Page) => scope.getByRole('textbox', { name: 'Instructions' });

/** The listing card for one skill. `EntityCard` is a plain `<div>` whose title
 *  is a *stretched* `<Link>` — so the card's own text (provenance, attachment
 *  count) is a sibling of that link, not inside it. Walk up to the card root,
 *  the `galleryCard` idiom from `escalation-crew.spec.ts`. */
const skillCard = (page: Page, name: string) =>
  page
    .getByRole('link', { name, exact: true })
    .locator('xpath=ancestor::div[contains(@class,"shadow-card")]')
    .first();

test('Generate a skill from a prompt, edit the draft, save it, and attach it', async ({ page }) => {
  await registerFreshUser(page);
  await seedScriptedGenerator(page);

  // -- describe it ----------------------------------------------------
  // A fresh registrant's workspace is *not* empty — onboarding seeds a few
  // skills and agents — so this asserts on its own skill by name throughout
  // rather than on list totals or an empty state.
  await page.goto('/skills');
  await expect(page.getByRole('heading', { name: 'Skills' })).toBeVisible();
  await page.getByRole('button', { name: 'New skill' }).click();

  // `/skills/new` is a page, not a modal, and there is no blank-vs-describe
  // fork any more: the form is on screen and the generator fills it in.
  await page.waitForURL('**/skills/new');
  await page
    .getByLabel('What should this skill teach your agents?')
    .fill(
      'How to answer a refund request for our EU store, including the 14-day window and what to do when it has passed.',
    );
  await page.getByRole('button', { name: /Generate draft/ }).click();

  // -- the draft, which does not exist yet -----------------------
  await expect(page.getByText('AI-generated draft — review it, then create')).toBeVisible();
  await expect(page.getByLabel('Name')).toHaveValue(SKILL_NAME);
  await expect(page.getByLabel('When should agents use this?')).toHaveValue(/14-day rule/);
  // Nothing is stored until Save — the draft is text in the browser.
  const listed = await page.request.get('/api/skills').then((response) => response.json());
  expect(listed.items.map((item: { name: string }) => item.name)).not.toContain(SKILL_NAME);

  // -- tweak it in the formatted editor -------------------------------
  // the claim in one assertion: a generated body survives the WYSIWYG
  // serializer, so the draft opens formatted rather than as raw markdown.
  await expect(rawToggle(page)).toHaveAttribute('aria-pressed', 'false');
  await expect(instructions(page).getByRole('heading', { name: 'Refunds in the EU store' })).toBeVisible();
  await expect(instructions(page).locator('ul li')).toHaveCount(2);

  await instructions(page).click();
  await page.keyboard.press('ControlOrMeta+End');
  await page.keyboard.press('Enter');
  await page.keyboard.type(TYPED_LINE);
  await expect(instructions(page).getByText(TYPED_LINE)).toBeVisible();

  // -- and flip to markdown and back, losing nothing -------------------
  await rawToggle(page).click();
  await expect(rawToggle(page)).toHaveAttribute('aria-pressed', 'true');
  const markdown = await instructions(page).inputValue();
  expect(markdown).toContain('# Refunds in the EU store');
  expect(markdown).toContain(TYPED_LINE);
  // The body only — frontmatter is the two fields above it, not editor text.
  expect(markdown).not.toContain('name:');

  await rawToggle(page).click();
  await expect(rawToggle(page)).toHaveAttribute('aria-pressed', 'false');
  await expect(instructions(page).getByText(TYPED_LINE)).toBeVisible();

  // -- save: an ordinary create, scanned like anything else ------
  await page.getByRole('button', { name: 'Create skill' }).click();
  await page.waitForURL(/\/skills\/[0-9a-f-]{36}$/);
  await expect(page.getByRole('heading', { name: SKILL_NAME })).toBeVisible();

  // The interim verdict lands on the create response; the async
  // `SkillScanWorkflow` may still upgrade it, so poll rather than snapshot.
  await expect(page.getByText('Checked', { exact: true }).first()).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText('Looks safe')).toBeVisible();
  // Provenance records which way in this was.
  await expect(page.getByText('AI-generated').first()).toBeVisible();

  // What was saved is what the user last saw, typed line included.
  const saved = await page.request.get('/api/skills').then((response) => response.json());
  const created = saved.items.find((item: { name: string }) => item.name === SKILL_NAME);
  expect(created, 'the generated skill should exist after Save').toBeTruthy();
  expect(created.source.kind).toBe('generated');

  // -- attach it to an agent ------------------------------------------
  await page.goto('/agents');
  await page.getByRole('button', { name: 'New agent' }).click();
  // `/agents/new` is the detail page's own form: the Name field is `#name`, and
  // instructions are the WYSIWYG editor rather than a plain textarea. This spec
  // is about attaching a skill, so it leaves the server's default instructions.
  await page.fill('#name', AGENT_NAME);
  await page.getByRole('button', { name: 'Create agent' }).click();
  await page.waitForURL('**/agents/*');

  const skillsSection = page
    .locator('main')
    .locator('section.scroll-mt-20', { has: page.getByRole('heading', { name: /^Skills/ }) });
  await skillsSection.getByRole('button', { name: /Add skill/ }).click();

  const picker = page.getByRole('dialog', { name: 'Add skills' });
  await expect(picker).toBeVisible();
  const option = picker.locator('label', { hasText: SKILL_NAME });
  await expect(option).toBeVisible();
  await option.locator('input').check();
  await picker.getByRole('button', { name: /^Add 1 skill$/ }).click();
  await expect(picker).toBeHidden();

  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByRole('region', { name: 'Unsaved changes' })).toBeHidden();

  // Persisted, not just staged.
  await page.reload();
  await expect(skillsSection.getByRole('button', { name: `Remove ${SKILL_NAME}` })).toBeVisible();

  // And the skill's own card knows it is in use, and how it got here.
  await page.goto('/skills');
  const card = skillCard(page, SKILL_NAME);
  await expect(card).toBeVisible();
  await expect(card.getByText('attached to 1 agent')).toBeVisible();
  await expect(card.getByText('AI-generated')).toBeVisible();
});
