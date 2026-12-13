import { test } from '@playwright/test';

const SHOTS = process.env.SHOT_DIR ?? '/tmp/hero';
test.use({ viewport: { width: 390, height: 844 }, colorScheme: 'dark' });

test('hero on a phone, across pages', async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto('/login');
  await page.fill('#email', 'dev@tamtree.local');
  await page.fill('#password', 'tamtree dev sandbox');
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
  const kbs = (await (await page.request.get('/api/knowledge-bases')).json()).items as { id: string; chunk_count: number }[];
  const big = [...kbs].sort((a, b) => b.chunk_count - a.chunk_count)[0];
  const agents = (await (await page.request.get('/api/agents')).json()).items as { id: string }[];
  const pages: [string, string][] = [
    ['kb-detail', `/knowledge/${big.id}`],
    ['knowledge', '/knowledge'],
    ['attach', '/knowledge/attach'],
    ['agents', '/agents'],
    ...(agents[0] ? ([['agent-detail', `/agents/${agents[0].id}`]] as [string, string][]) : []),
    ['vector-stores', '/settings/vector-stores'],
  ];
  for (const [name, path] of pages) {
    await page.goto(path);
    await page.waitForTimeout(2000);
    await page.screenshot({ path: `${SHOTS}/${name}.png` });
  }
});
