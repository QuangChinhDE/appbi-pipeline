import { expect, test, type Page, type Request } from '@playwright/test';

import recorded from './fixtures/transform-workbench.json';

/**
 * Transform, as a data analyst meets it.
 *
 *   landing       the workbench you were last in, once per browser session
 *   create        a name is the only question; the rest waits under Advanced
 *   Preview       locked, and saying why, without "view data"
 *   readiness     a key that cannot write says so before the first Build
 *   logs          a Preview's log is its rows; not even asked for without the grant
 *   schedule      changing it needs OPERATE, as the server enforces
 *
 * Payloads were recorded from a running workbench and given fixed fictional
 * ids (`fixtures/transform-workbench.json`); each test changes only what it is
 * about. The server half of every rule is locked by
 * `backend/tests/test_transform_onboarding_integration.py`.
 */

const WS = 'c25eb1b9-3b5c-4173-a877-ff639880a535';
const P = recorded.detail.id;
const DEV = recorded.detail.default_environment_id as string;

type Options = {
  transformPermissions?: string[];
  canOperate?: boolean;
  readiness?: { status: string; reason: string | null; schema_name: string };
  canViewLogs?: boolean;
  projects?: typeof recorded.list.items;
  connections?: unknown[];
  preview?: Record<string, unknown>;
};

async function stub(page: Page, options: Options = {}) {
  const transformPermissions = options.transformPermissions
    ?? ['view', 'view_data', 'edit'];
  const me = {
    id: 'user-1', email: 'analyst@appbi.local', full_name: 'An Analyst', locale: 'en',
    is_platform_admin: false,
    workspace: { id: WS, name: 'AppBI Data Team', slug: 'default' },
    workspaces: [{ id: WS, name: 'AppBI Data Team', slug: 'default', role: null }],
    role: null, permissions: { transforms: transformPermissions }, levels: {},
    organization: { id: 'org-1', name: 'Default organization' },
    organization_permissions: ['view'], password_change_required: false,
    engine_capabilities: {},
  };
  const detail = {
    ...recorded.detail,
    permissions: {
      ...recorded.detail.permissions,
      can_edit: transformPermissions.includes('edit'),
      can_operate: options.canOperate ?? false,
      can_delete: false, can_reset: false,
    },
  };
  const invocation = {
    ...recorded.invocation,
    actions: { ...recorded.invocation.actions, can_view_logs: options.canViewLogs ?? true },
    ...(options.preview ? { preview: options.preview } : {}),
  };
  const readiness = {
    environment_id: DEV,
    ...(options.readiness ?? { status: 'WRITABLE', reason: null, schema_name: 'shop_dev_u1' }),
  };
  const projects = options.projects ?? recorded.list.items;

  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/api\/v1/, '');
    const method = route.request().method();
    const json = (body: unknown, status = 200) => route.fulfill({ status, json: body });

    if (path === '/auth/me') return json(me);
    if (path === '/auth/config') {
      return json({ password: true, google: false, google_client_id: '',
                    google_domains: [], default_locale: 'en' });
    }
    if (path === '/alerts/unread-count') return json({ unread: 0 });

    if (path === '/transforms/systems') {
      return json([{ connector_key: 'destination-postgres', label: 'PostgreSQL',
                     auth_methods: ['password'], adapter: 'dbt-postgres',
                     adapter_version: '1.11.0', dbt_core: '1.12.3' }]);
    }
    if (path === '/transforms/connections') return json(options.connections ?? []);
    if (path === '/transforms' && method === 'GET') {
      return json({ items: projects, page: { total: projects.length, limit: 50, offset: 0 } });
    }
    if (path === '/transforms' && method === 'POST') return json(detail, 201);

    const base = `/transforms/${P}`;
    if (path === base) return json(detail);
    if (path === `${base}/environments/${DEV}/readiness`) return json(readiness);
    if (path === `${base}/environments`) return json(detail.environments);
    if (path === `${base}/files`) return json(recorded.files);
    if (path === `${base}/files/content` && method === 'PUT') {
      return json({
        revision_id: recorded.file.revision_id, revision_number: 9, content_hash: 'h',
        file_count: 13, saved_paths: [recorded.file.path], parse_invocation_id: null,
      });
    }
    if (path === `${base}/files/content`) return json(recorded.file);
    if (path === `${base}/invocations` && method === 'POST') return json(invocation, 202);
    if (path === `${base}/problems`) return json(recorded.problems);
    if (path === `${base}/completions`) return json(recorded.completions);
    if (path === `${base}/resources/facets`) return json(recorded.facets);
    if (path === `${base}/resources`) return json(recorded.resources);
    if (path === `${base}/lineage`) return json(recorded.lineage);
    if (path === `${base}/releases`) return json(recorded.releases);
    if (path === `${base}/publish-plan`) return json(recorded.publish_plan);
    if (path === `${base}/file-templates`) return json(recorded.templates);
    if (path === `${base}/invocations`) return json(recorded.invocations);
    if (path.endsWith('/logs')) {
      return json({ invocation_id: invocation.id, lines: ['{"show": []}'],
                    next_cursor: 1, has_more: false, total_lines: 1 });
    }
    if (path.startsWith('/transform-invocations/')) return json(invocation);
    return json({ items: [], page: { total: 0 }, summary: {} });
  });
}

async function openModel(page: Page) {
  await page.goto(`/workspaces/${WS}/transforms/${P}`);
  await page.getByText('mart_channel_performance.sql').first().click();
  await expect(page.locator('header').getByRole('button', { name: 'Preview' })).toBeVisible();
}

const previewButton = (page: Page) =>
  page.locator('header').getByRole('button', { name: 'Preview' });

test.describe('Landing', () => {
  test('opens the project you were last in, once per session', async ({ page }) => {
    await stub(page);
    await page.addInitScript(([ws, id]) => {
      window.localStorage.setItem(`appbi:tf:last:${ws}`, id);
    }, [WS, P]);

    await page.goto(`/workspaces/${WS}/transforms`);
    await expect(page).toHaveURL(new RegExp(`/transforms/${P}$`));

    // "Back to the list" must stay on the list, not bounce straight back.
    await page.getByRole('link', { name: 'Back to the list' }).click();
    await expect(page).toHaveURL(new RegExp('/transforms$'));
    await expect(page.getByText(recorded.list.items[1].name)).toBeVisible();
  });

  test('a single project needs no memory to open', async ({ page }) => {
    await stub(page, { projects: [recorded.list.items[0]] });
    await page.goto(`/workspaces/${WS}/transforms`);
    await expect(page).toHaveURL(new RegExp(`/transforms/${P}$`));
  });

  test('several projects and no memory stay on the list', async ({ page }) => {
    await stub(page);
    await page.goto(`/workspaces/${WS}/transforms`);
    await expect(page.getByText(recorded.list.items[1].name)).toBeVisible();
    await expect(page).toHaveURL(new RegExp('/transforms$'));
  });
});

test.describe('Creating a project', () => {
  test('asks for a name; per-person schemas are on unless declined', async ({ page }) => {
    await stub(page, {
      connections: [{
        id: 'conn-1', name: 'Analytics warehouse', connector_key: 'destination-postgres',
        auth_method: 'password', destination_id: null, destination_name: null,
        account: 'analyst@warehouse', catalogs: [], is_default: false,
        verification_status: 'OK', verification_message: null, last_verified_at: null,
      }],
    });
    await page.goto(`/workspaces/${WS}/transforms/new`);
    await page.getByRole('button', { name: 'Continue' }).click();

    // One system, one connection: nothing to choose, so nothing blocks.
    await expect(page.getByRole('button', { name: 'Continue' })).toBeEnabled();
    await page.getByRole('button', { name: 'Continue' }).click();

    await expect(page.getByText('Project name', { exact: true })).toBeVisible();
    await expect(page.getByText('dbt project name', { exact: true })).toHaveCount(0);

    await page.getByRole('button', { name: 'Advanced options' }).click();
    await expect(page.getByText('dbt project name', { exact: true })).toBeVisible();
    await expect(page.getByRole('checkbox', { name: /separate schema per person/ })).toBeChecked();

    await page.getByPlaceholder('Sales analytics').fill('Channel attribution');
    const created = page.waitForRequest(
      (request) => request.url().endsWith('/api/v1/transforms') && request.method() === 'POST');
    await page.getByRole('button', { name: 'Create the project' }).click();
    const body = (await created).postDataJSON();
    expect(body).toMatchObject({
      name: 'Channel attribution', connection_id: 'conn-1', per_user_schemas: true,
    });
  });
});

test.describe('Preview needs the data grant', () => {
  test('without view_data it is locked and says why', async ({ page }) => {
    await stub(page, { transformPermissions: ['view', 'edit'] });
    await openModel(page);
    await expect(previewButton(page)).toBeDisabled();
    await expect(previewButton(page)).toHaveAttribute('title', /needs permission to view Transform data/);
  });

  test('with view_data it runs', async ({ page }) => {
    await stub(page);
    await openModel(page);
    await expect(previewButton(page)).toBeEnabled();
    await expect(previewButton(page)).not.toHaveAttribute('title', /.+/);
    const run = page.waitForRequest((request) =>
      request.url().endsWith(`/transforms/${P}/invocations`) && request.method() === 'POST');
    await previewButton(page).click();
    expect((await run).postDataJSON()).toMatchObject({ command: 'show' });
  });
});

test.describe('Where builds land', () => {
  test('a key that cannot create the schema is named before anything runs', async ({ page }) => {
    await stub(page, { readiness: {
      status: 'NOT_WRITABLE', reason: 'TRANSFORM_DATABASE_NO_CREATE_SCHEMA',
      schema_name: 'shop_dev_u1',
    } });
    await page.goto(`/workspaces/${WS}/transforms/${P}`);
    const banner = page.getByRole('status').filter({ hasText: 'shop_dev_u1' });
    await expect(banner).toBeVisible();
    await expect(banner).toContainText('cannot create schemas');
  });

  test('an existing schema without CREATE gets its own wording', async ({ page }) => {
    await stub(page, { readiness: {
      status: 'NOT_WRITABLE', reason: 'TRANSFORM_SCHEMA_NO_CREATE', schema_name: 'shop_dev',
    } });
    await page.goto(`/workspaces/${WS}/transforms/${P}`);
    await expect(page.getByRole('status').filter({ hasText: 'shop_dev' }))
      .toContainText('cannot create tables in the schema');
  });

  for (const status of ['WRITABLE', 'UNKNOWN']) {
    test(`${status} shows no warning`, async ({ page }) => {
      await stub(page, { readiness: { status, reason: null, schema_name: 'shop_dev_u1' } });
      await page.goto(`/workspaces/${WS}/transforms/${P}`);
      await expect(page.getByText(recorded.detail.name).first()).toBeVisible();
      await expect(page.getByRole('status').filter({ hasText: 'shop_dev_u1' })).toHaveCount(0);
    });
  }
});

test.describe("A Preview's log is its rows", () => {
  for (const [canViewLogs, asked] of [[false, false], [true, true]] as const) {
    test(`can_view_logs=${canViewLogs}: log ${asked ? 'is' : 'is not'} requested`, async ({ page }) => {
      await stub(page, { canViewLogs });
      const logRequests: Request[] = [];
      page.on('request', (request) => {
        if (request.url().includes('/logs')) logRequests.push(request);
      });
      await page.goto(`/workspaces/${WS}/transforms/${P}`);
      await page.getByRole('button', { name: 'Logs', exact: true }).click();
      await page.waitForTimeout(1500);
      expect(logRequests.length > 0).toBe(asked);
    });
  }
});

test.describe('Schedules are operated, not authored', () => {
  for (const [canOperate, enabled] of [[false, false], [true, true]] as const) {
    test(`can_operate=${canOperate}: save is ${enabled ? 'enabled' : 'locked'}`, async ({ page }) => {
      await stub(page, { canOperate });
      await page.goto(`/workspaces/${WS}/transforms/${P}`);
      await page.locator('header').getByRole('button', { name: /Schedule/ }).click();
      const save = page.getByRole('button', { name: 'Save the schedule' });
      const why = page.getByText('Changing the schedule needs the Transform operate permission');
      if (enabled) {
        await expect(save).toBeEnabled();
        await expect(why).toHaveCount(0);
      } else {
        await expect(save).toBeDisabled();
        // A greyed-out Save with no reason reads as a broken form.
        await expect(why).toBeVisible();
      }
    });
  }
});

// Found by driving the real app by hand (2026-11-28).

test.describe('Saving', () => {
  test('Ctrl+S in the editor saves once', async ({ page }) => {
    // The editor and the page both answered the shortcut; the two concurrent
    // saves raced for one revision number and the loser showed a 409.
    await stub(page);
    const saves: Request[] = [];
    page.on('request', (request) => {
      if (request.url().includes('/files/content') && request.method() === 'PUT') saves.push(request);
    });
    await openModel(page);
    await page.locator('.cm-content').first().click();
    await page.keyboard.press('End');
    await page.keyboard.type(' -- edited');
    await page.keyboard.press('Control+s');
    await expect.poll(() => saves.length).toBe(1);
    await page.waitForTimeout(1000);
    expect(saves.length).toBe(1);
  });
});

test.describe('Preview', () => {
  test("shows columns in the query's order, not the stored key order", async ({ page }) => {
    // The rows come back from JSONB with keys sorted by length; `columns`
    // carries the SELECT's order.
    const show = recorded.invocation.preview as { node: string; show: unknown[] };
    const columns = ['channel', 'device', 'sessions', 'events', 'purchases', 'conversion_rate'];
    await stub(page, { preview: { ...show, columns } });
    await openModel(page);
    await previewButton(page).click();
    const headers = page.locator('thead th');
    await expect(headers.first()).toHaveText('channel');
    expect(await headers.allInnerTexts()).toEqual(columns);
  });
});

test.describe('Project list', () => {
  test('a draft never published says "Not published" once, not twice', async ({ page }) => {
    const draft = {
      ...recorded.list.items[0], has_unpublished_changes: true, active_release: null,
    } as unknown as (typeof recorded.list.items)[number];
    await stub(page, { projects: [draft, recorded.list.items[1]] });
    await page.addInitScript((ws) => window.sessionStorage.setItem(`appbi:tf:landed:${ws}`, '1'), WS);
    await page.goto(`/workspaces/${WS}/transforms`);
    const row = page.getByRole('listitem').filter({ hasText: draft.name });
    await expect(row).toBeVisible();
    await expect(row.getByText('Not published', { exact: true })).toHaveCount(1);
  });
});

test.describe('Workbench copy', () => {
  test('the command bar suggests a command without naming a model that is not there', async ({ page }) => {
    await stub(page);
    await page.goto(`/workspaces/${WS}/transforms/${P}`);
    await expect(page.getByPlaceholder(/Type a dbt command/)).toBeVisible();
    await expect(page.getByPlaceholder('dbt build --select +fct_orders')).toHaveCount(0);
  });

  test('the docs action reads in the interface language', async ({ page }) => {
    await stub(page);
    await page.goto(`/workspaces/${WS}/transforms/${P}`);
    await page.locator('header button').last().click();
    await expect(page.getByText('Generate the catalog and the docs')).toBeVisible();
    await expect(page.getByText('Sinh catalog')).toHaveCount(0);
  });
});
