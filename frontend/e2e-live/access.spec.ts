import { expect, test, type Page } from '@playwright/test';

/**
 * Private-by-default, teams and projects, against the REAL stack.
 *
 * Unlike the golden flows, nothing is mocked: real sign-in, real API, real
 * database. So it runs only when pointed at a running stack with seeded people:
 *
 *   E2E_PASSWORD=... docker compose exec -T -e E2E_PASSWORD api python - seed \
 *     < backend/scripts/e2e_access_seed.py          # prints E2E_SEED as JSON
 *   E2E_BASE_URL=http://127.0.0.1:<frontend port> E2E_SEED='<json>' E2E_PASSWORD=... \
 *     npx playwright test -c e2e-live/playwright.config.ts
 *   docker compose exec -T api python - clean < backend/scripts/e2e_access_seed.py
 *
 * The seed makes a workspace of its own that keeps new rows private, an
 * administrator, Alice and Bob, and a source and destination Alice created.
 */

if (!process.env.E2E_SEED || !process.env.E2E_PASSWORD || !process.env.E2E_BASE_URL) {
  // Not a skip: this suite has nothing to test without a seeded live stack,
  // and saying so loudly beats passing vacuously.
  throw new Error('access.spec.ts needs E2E_BASE_URL, E2E_SEED and E2E_PASSWORD (see the header)');
}
const seed = JSON.parse(process.env.E2E_SEED);
const password = process.env.E2E_PASSWORD;
const ws = `/workspaces/${seed.workspace_id}`;
const team = `Pilot ${seed.tag}`;
const renamed = `Pilot team ${seed.tag}`;
const project = `Finance ${seed.tag}`;

test.describe.configure({ mode: 'serial' });

async function signIn(page: Page, email: string) {
  await page.context().clearCookies();
  await page.goto('/login');
  await page.locator('#email').fill(email);
  await page.locator('#password').fill(password);
  await page.locator('button[type="submit"]').click();
  // The app lands on /workspaces and picks the workspace client-side.
  await page.waitForURL((url) => !url.pathname.startsWith('/login'), { timeout: 20_000 });
}

async function shareWithTeam(page: Page, name: string) {
  await page.getByTestId('share-principal-type').selectOption('team');
  const choice = page.getByTestId('share-team');
  const value = await choice.locator('option', { hasText: name }).getAttribute('value');
  await choice.selectOption(value ?? '');
  await page.getByRole('button', { name: 'View only' }).click();
  await page.getByTestId('share-add').click();
  await expect(page.getByTestId(`grant-team-${name}`)).toBeVisible();
}

test('the switch is on, and only an administrator can change it', async ({ page }) => {
  await signIn(page, seed.admin_email);
  await page.goto(`${ws}/settings/workspace`);
  const toggle = page.getByRole('switch', { name: /private by default/i });
  await expect(toggle).toHaveAttribute('aria-checked', 'true');
  await expect(toggle).toBeEnabled();

  await signIn(page, seed.alice_email);
  await page.goto(`${ws}/settings/workspace`);
  await expect(page.getByRole('switch', { name: /private by default/i })).toBeDisabled();
});

test('a private source is invisible to another member', async ({ page }) => {
  await signIn(page, seed.bob_email);
  await page.goto(`${ws}/sources`);
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  await expect(page.getByText(seed.source_name)).toHaveCount(0);
  await page.goto(`${ws}/sources/${seed.source_id}`);
  await expect(page.getByRole('heading', { name: seed.source_name })).toHaveCount(0);

  await signIn(page, seed.alice_email);
  await page.goto(`${ws}/sources/${seed.source_id}`);
  await expect(page.getByRole('heading', { name: seed.source_name })).toBeVisible();
  await expect(page.getByTestId('restricted-badge')).toBeVisible();
  await expect(page.getByTestId('actor-share')).toBeVisible();
});

test('an administrator makes a team with Bob, renames it, and makes a project', async ({ page }) => {
  await signIn(page, seed.admin_email);
  await page.goto(`${ws}/settings/teams`);
  await page.getByTestId('team-new').click();
  await page.locator('#team-name').fill(team);
  await page.getByRole('checkbox', { name: new RegExp(`Bob ${seed.tag}`) }).check();
  await page.getByTestId('team-save').click();
  await expect(page.getByTestId(`team-${team}`)).toBeVisible();

  // Renaming went through PATCH, which once returned a list and set members on no team.
  await page.getByTestId(`team-${team}`).getByRole('button', { name: /edit/i }).click();
  await page.locator('#team-name').fill(renamed);
  await page.getByTestId('team-save').click();
  await expect(page.getByTestId(`team-${renamed}`)).toBeVisible();
  await expect(page.getByTestId(`team-${renamed}`)).toContainText(`Bob ${seed.tag}`);

  await page.getByTestId('project-new').click();
  await page.locator('#project-name').fill(project);
  await page.getByTestId('project-save').click();
  await expect(page.getByTestId(`project-${project}`)).toBeVisible();

  await signIn(page, seed.alice_email);
  await page.goto(`${ws}/settings/teams`);
  await expect(page.getByTestId('team-new')).toHaveCount(0);
});

test('Alice shares her source with the team, and Bob sees it', async ({ page }) => {
  await signIn(page, seed.alice_email);
  await page.goto(`${ws}/sources/${seed.source_id}`);
  await page.getByTestId('actor-share').click();
  await expect(page.getByTestId('share-dialog')).toBeVisible();
  // Filing is an administrator's decision.
  await expect(page.getByTestId('share-project')).toBeDisabled();
  await shareWithTeam(page, renamed);

  await signIn(page, seed.bob_email);
  await page.goto(`${ws}/sources`);
  await expect(page.getByText(seed.source_name)).toBeVisible();
  await page.goto(`${ws}/sources/${seed.source_id}`);
  await expect(page.getByRole('heading', { name: seed.source_name })).toBeVisible();
  // View only: Bob cannot share it on.
  await expect(page.getByTestId('actor-share')).toHaveCount(0);
  await page.goto(`${ws}/destinations`);
  await expect(page.getByText(seed.destination_name)).toHaveCount(0);
});

test('an administrator files the destination in the project and grants the team', async ({ page }) => {
  await signIn(page, seed.admin_email);
  await page.goto(`${ws}/destinations/${seed.destination_id}`);
  await page.getByTestId('actor-share').click();
  const select = page.getByTestId('share-project');
  await expect(select).toBeEnabled();
  const value = await select.locator('option', { hasText: project }).getAttribute('value');
  await select.selectOption(value ?? '');
  await expect(select).toHaveValue(value ?? '');
  await page.keyboard.press('Escape');

  await page.goto(`${ws}/settings/teams`);
  await page.getByTestId(`project-${project}`).getByRole('button', { name: /share/i }).click();
  await expect(page.getByTestId('share-dialog')).toBeVisible();
  await expect(page.getByTestId('share-project')).toHaveCount(0);
  await shareWithTeam(page, renamed);

  await signIn(page, seed.bob_email);
  await page.goto(`${ws}/destinations`);
  await expect(page.getByText(seed.destination_name)).toBeVisible();
});

test('deleting the team takes Bob\'s access away', async ({ page }) => {
  await signIn(page, seed.admin_email);
  await page.goto(`${ws}/settings/teams`);
  await page.getByTestId(`team-${renamed}`).getByRole('button', { name: /delete/i }).click();
  await page.getByRole('dialog').getByRole('button', { name: /delete/i }).click();
  await expect(page.getByTestId(`team-${renamed}`)).toHaveCount(0);

  await signIn(page, seed.bob_email);
  await page.goto(`${ws}/sources`);
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  await expect(page.getByText(seed.source_name)).toHaveCount(0);
  await page.goto(`${ws}/destinations`);
  await expect(page.getByText(seed.destination_name)).toHaveCount(0);
});
