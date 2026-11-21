import { expect, test, type Page } from '@playwright/test';

/**
 * Per-pipeline access, as the pipeline page renders it for three people.
 *
 *   A -- view + operate        sync and the switch work; delete is locked
 *   B -- view only             sees it, cannot sync or toggle
 *   C -- no access             the API answers 404, nothing of it renders
 *
 * The page must draw exactly what the server resolved in `available_actions`
 * and never re-derive permissions in the browser. The server side of each rule
 * (404 vs 403, module ceiling, revocation) is tested against the backend;
 * this locks the UI's half.
 */

const WS = 'c25eb1b9-3b5c-4173-a877-ff639880a535';
const P1 = '7d1c2f9e-0000-4000-8000-000000000001';

const pipeline = (actions: string[]) => ({
  id: P1, name: 'Shop orders to warehouse', description: null, status: 'ACTIVE',
  health: { level: 'HEALTHY', code: 'HEALTHY', label: 'Healthy', last_checked_at: null, message: null },
  source: { id: 's1', name: 'Shop DB', connector_key: 'source-postgres', icon: null },
  destination: { id: 'd1', name: 'Warehouse', connector_key: 'destination-postgres', icon: null },
  schedule: { type: 'MANUAL' }, next_run_at: null, last_run: null, stream_count: 0,
  owner: null, created_at: '2026-11-01T00:00:00Z', updated_at: '2026-11-01T00:00:00Z',
  version: 1, available_actions: actions, access_mode: 'restricted',
  streams: [], metrics: {}, recent_runs: [], active_schema_snapshot_id: null,
  schema_snapshot_at: null, schema_change_pending: false, needs_review_reason: null,
  namespace_format: null, stream_prefix: null, overlap_policy: 'SKIP',
});

async function openAs(page: Page, actions: string[] | null) {
  const me = {
    id: 'user-1', email: 'someone@appbi.local', full_name: 'Someone', locale: 'en',
    is_platform_admin: false,
    workspace: { id: WS, name: 'AppBI Data Team', slug: 'default' },
    workspaces: [{ id: WS, name: 'AppBI Data Team', slug: 'default', role: null }],
    role: null, permissions: { pipelines: ['view', 'operate'] }, levels: {},
    organization: { id: 'org-1', name: 'Default organization' },
    organization_permissions: ['view'], password_change_required: false,
    engine_capabilities: {},
  };
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const json = (body: unknown, status = 200) => route.fulfill({ status, json: body });
    if (path.endsWith('/auth/me')) return json(me);
    if (path.endsWith('/auth/config')) {
      return json({ password: true, google: false, google_client_id: '',
                    google_domains: [], default_locale: 'en' });
    }
    if (path.endsWith(`/pipelines/${P1}`)) {
      return actions === null
        ? json({ error: { code: 'PIPELINE_NOT_IN_WORKSPACE', message: 'Not found',
                          category: 'NOT_FOUND' } }, 404)
        : json(pipeline(actions));
    }
    if (path.endsWith('/alerts/unread-count')) return json({ unread: 0 });
    return json({ items: [], page: { total: 0 }, summary: {} });
  });
  await page.goto(`/workspaces/${WS}/pipelines/${P1}`);
}

test.describe('Per-pipeline access on the pipeline page', () => {
  test('A (view + operate): can sync and toggle, cannot delete or share', async ({ page }) => {
    await openAs(page, ['RUN_NOW', 'PAUSE']);
    await expect(page.getByTestId('restricted-badge')).toBeVisible();
    await expect(page.getByTestId('pipeline-sync')).toBeEnabled();
    await expect(page.getByTestId('pipeline-enabled')).toBeEnabled();
    await expect(page.getByTestId('pipeline-share')).toHaveCount(0);
    await page.goto(`/workspaces/${WS}/pipelines/${P1}?tab=settings`);
    await expect(page.getByRole('button', { name: /delete/i }).last()).toBeDisabled();
  });

  test('B (view only): sees it, every operate control is locked', async ({ page }) => {
    await openAs(page, []);
    await expect(page.getByRole('heading', { name: 'Shop orders to warehouse' })).toBeVisible();
    await expect(page.getByTestId('pipeline-sync')).toBeDisabled();
    await expect(page.getByTestId('pipeline-enabled')).toBeDisabled();
    await expect(page.getByTestId('pipeline-share')).toHaveCount(0);
  });

  test('C (no access): a direct URL renders nothing of the pipeline', async ({ page }) => {
    test.setTimeout(45_000);
    await openAs(page, null);
    // The query gives up after its retries; whatever it renders then must
    // carry nothing of the pipeline.
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(8_000);
    await expect(page.getByText('Shop orders to warehouse')).toHaveCount(0);
    await expect(page.getByTestId('restricted-badge')).toHaveCount(0);
    await expect(page.getByTestId('pipeline-sync')).toHaveCount(0);
  });

  test('manage_access shows Share; reload keeps the same controls', async ({ page }) => {
    await openAs(page, ['RUN_NOW', 'PAUSE', 'EDIT', 'DELETE', 'MANAGE_ACCESS']);
    await expect(page.getByTestId('pipeline-share')).toBeVisible();
    await page.reload();
    await expect(page.getByTestId('pipeline-share')).toBeVisible();
    await expect(page.getByTestId('pipeline-sync')).toBeEnabled();
  });
});
