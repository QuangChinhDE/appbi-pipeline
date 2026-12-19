/**
 * Product API client.
 *
 * The FE never calls the engine — everything goes through /api/v1 (guardrail 1).
 * Errors always arrive in the normalized envelope, so `ApiError` carries the
 * remediation action a screen turns into its primary CTA.
 */

import type {
  AccessCandidate, AccessMode, PersonResourceGrant, ResourceAccess, ShareableResource,
  UserResourceGrant,
  AccessChangeReport,
  AuthMethods,
  OrgPersonCreate,
  OrganizationOverview,
  OrganizationPeople,
  PersonAcrossWorkspaces,
  PermissionCatalog,
  PermissionMap,
  GenerateModelRequest, WarehouseColumns,
  Actor, ActorDetail, ActorTestResult, AlertPolicy, AlertPolicyWrite, AlertRule, AppNotification,
  AuditEvent, NotificationChannel, NotificationChannelWrite,
  BuilderAIChangeResult, BuilderAIPlan, BuilderAISession, BuilderAISource,
  BuilderDefinition, BuilderIconKey, BuilderProject, BuilderProjectDetail, BuilderTestResult, Connector,
  ConnectorDetail, CurrentUser, EngineStatus, Member, MonitoringResponse, Overview, Paginated,
  ConnectionStateView, Pipeline, PipelineDetail, Run, RunDetail, RunLogPage, SchemaDiff,
  SchemaSnapshot, ScheduleConfig, WorkspaceSettings, WorkspaceSummary,
  OrganizationSummary, OrgMember,
  // Transform V2: a project of dbt files, its artifacts, and its Git binding.
  CompiledCode, Completions, DocEntry, FileContent, FileTemplate, FileTree,
  GitBranch, GitCommitResult, GitDiff, GitPullResult, GitStatus,
  InvocationRequest, PublishPlan, PublishResult, RepositoryInspectResult,
  ResourceDetail, ResourceFacets, ResourcePage, SaveResult,
  SqlImportAnalysis, SqlImportDecision, SqlImportFile, SqlImportResult,
  Transform,
  TransformDetail, TransformEnvironment, TransformEnvironmentReadiness, TransformInvocation,
  TransformInvocationDetail, TransformLineage, TransformLogPage,
  TransformProblems, TransformRelease, TransformSearch, TransformSystem,
  WarehouseBrowse, WarehouseConnection,
  Project, Team,
} from './types';

const BASE = '/api/v1';

export interface CompatibilityMatrix {
  product_version: string;
  engine: {
    type: string;
    version: string | null;
    adapter_contract_version: string;
    reachable: boolean;
  };
  connectors: Record<string, {
    image: string;
    certification: string;
    spec_source: string;
    last_refreshed_at: string | null;
  }>;
}

export interface ErrorConstraint {
  type: string;
  id: string;
  name: string;
}

export interface ErrorEnvelope {
  code: string;
  message: string;
  category: string;
  trace_id: string;
  remediation?: { action: string; resource_id?: string };
  technical_message?: string;
  constraints?: ErrorConstraint[];
  details?: Record<string, unknown>;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly category: string;
  readonly traceId: string;
  readonly remediation?: { action: string; resource_id?: string };
  readonly technicalMessage?: string;
  readonly constraints?: ErrorConstraint[];
  readonly details?: Record<string, unknown>;

  constructor(status: number, envelope: ErrorEnvelope) {
    super(envelope.message);
    this.name = 'ApiError';
    this.status = status;
    this.code = envelope.code;
    this.category = envelope.category;
    this.traceId = envelope.trace_id;
    this.remediation = envelope.remediation;
    this.technicalMessage = envelope.technical_message;
    this.constraints = envelope.constraints;
    this.details = envelope.details;
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

function withQuery(path: string, query?: Query): string {
  if (!query) return `${BASE}${path}`;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `${BASE}${path}?${qs}` : `${BASE}${path}`;
}

/**
 * Which workspace a request is about, taken from the URL.
 *
 * It used to come from a claim inside the session cookie, which made the
 * workspace a piece of hidden state: two browser tabs shared one, a link to a
 * pipeline opened whichever workspace you happened to be in last, and the back
 * button could not undo a switch because nothing in the address had changed.
 *
 * The API has accepted `X-Workspace-Id` all along -- the browser simply never
 * sent it. Now the route segment sets this, so the address bar is the answer
 * and the cookie is only a memory of where to go when there is no address.
 */
let activeWorkspaceId: string | null = null;

export function setActiveWorkspace(id: string | null): void {
  activeWorkspaceId = id;
}

export function getActiveWorkspace(): string | null {
  return activeWorkspaceId;
}

async function request<T>(
  method: string,
  path: string,
  options: { body?: unknown; query?: Query; headers?: Record<string, string> } = {},
): Promise<T> {
  const response = await fetch(withQuery(path, options.query), {
    method,
    credentials: 'include',
    headers: {
      ...(options.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(activeWorkspaceId ? { 'X-Workspace-Id': activeWorkspaceId } : {}),
      ...options.headers,
    },
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    cache: 'no-store',
  });

  if (response.status === 204) return undefined as T;

  const text = await response.text();
  const payload = text ? JSON.parse(text) : null;

  if (!response.ok) {
    const envelope: ErrorEnvelope = payload?.error ?? {
      code: 'NETWORK_ERROR',
      message: 'Could not reach the server.',
      category: 'UNKNOWN',
      trace_id: '',
    };
    throw new ApiError(response.status, envelope);
  }
  return payload as T;
}

const get = <T>(path: string, query?: Query) => request<T>('GET', path, { query });
const post = <T>(path: string, body?: unknown, extra?: { query?: Query; headers?: Record<string, string> }) =>
  request<T>('POST', path, { body, ...extra });
const patch = <T>(path: string, body?: unknown) => request<T>('PATCH', path, { body });
const put = <T>(path: string, body?: unknown) => request<T>('PUT', path, { body });
const del = <T>(path: string, query?: Query) => request<T>('DELETE', path, { query });

// ── auth ───────────────────────────────────────────────────────────────────
export const authApi = {
  /** What this deployment offers. Asked before anybody has signed in, so the
   *  page can show the right controls instead of guessing. */
  config: () => get<AuthMethods>('/auth/config'),
  login: (email: string, password: string) =>
    post<CurrentUser>('/auth/login', { email, password }),
  /** The ID token Google Identity Services hands the page. Verified on the
   *  server against Google's keys -- the browser is not trusted about who it
   *  is, only about passing the token along. */
  google: (credential: string) => post<CurrentUser>('/auth/google', { credential }),
  logout: () => post<{ ok: boolean }>('/auth/logout'),
  me: () => get<CurrentUser>('/auth/me'),
  // Returns a fresh session: changing the password revokes every token issued
  // before it, including the caller's own.
  changePassword: (currentPassword: string, newPassword: string) =>
    post<CurrentUser>('/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    }),
  switchWorkspace: (workspaceId: string) =>
    post<CurrentUser>(`/auth/switch-workspace/${workspaceId}`),
};

// ── workspace ──────────────────────────────────────────────────────────────
export const workspaceApi = {
  settings: () => get<WorkspaceSettings>('/workspace/settings'),
  updateSettings: (body: Partial<WorkspaceSettings>) =>
    patch<WorkspaceSettings>('/workspace/settings', body),
  members: () => get<Member[]>('/workspace/members'),
  invite: (body: {
    email: string; full_name: string; template?: string;
    // Optional since Google sign-in arrived: an account for somebody who signs
    // in with Google needs no password.
    password?: string;
    permissions?: PermissionMap;
  }) => post<Member>('/workspace/members', body),
  /** Store an exact map. */
  updatePermissions: (memberId: string, permissions: PermissionMap) =>
    patch<Member>(`/workspace/members/${memberId}`, { permissions }),
  removeMember: (memberId: string) => del<void>(`/workspace/members/${memberId}`),
  /** Modules, their actions, their levels and the presets -- served, not
   *  compiled in, so the editor cannot drift from what the API enforces. */
  permissionCatalog: () => get<PermissionCatalog>('/workspace/permission-catalog'),
};

// ── organisation: the tenant that owns workspaces ──────────────────────────
export const organizationApi = {
  get: () => get<OrganizationSummary>('/organization'),
  // The two questions no workspace-scoped screen can answer: which workspace
  // needs somebody today, and where can one person go.
  overview: () => get<OrganizationOverview>('/organization/overview'),
  // The workspace-scoped catalogue answers for whichever workspace the
  // session is in, which is the wrong question in a console that edits
  // permissions in workspaces the caller is not standing in.
  permissionCatalog: () => get<PermissionCatalog>('/organization/permission-catalog'),
  people: () => get<OrganizationPeople>('/organization/people'),
  person: (userId: string) =>
    get<PersonAcrossWorkspaces>(`/organization/people/${userId}`),
  // Onboarding is one decision made once. Spelling it as one invitation per
  // workspace is how the third workspace gets forgotten.
  addPerson: (body: OrgPersonCreate) =>
    post<PersonAcrossWorkspaces>('/organization/people', body),
  copyAccess: (userId: string, body: { from_user_id: string; mode?: string }) =>
    post<AccessChangeReport>(`/organization/people/${userId}/copy-access`, body),
  /** Every seat and the organisation row, in one action, with a report of what
   *  went — "removed" and "removed from the two places I remembered" look the
   *  same otherwise. */
  offboard: (userId: string) =>
    del<AccessChangeReport>(`/organization/people/${userId}`),
  rename: (name: string) => patch<OrganizationSummary>('/organization', { name }),
  workspaces: () => get<WorkspaceSummary[]>('/organization/workspaces'),
  createWorkspace: (body: { name: string; slug: string; timezone?: string }) =>
    post<WorkspaceSummary>('/organization/workspaces', body),
  deleteWorkspace: (id: string) => del<void>(`/organization/workspaces/${id}`),
  members: () => get<OrgMember[]>('/organization/members'),
  invite: (body: { email: string; full_name: string; actions?: string[]; template?: string;
                    password: string }) =>
    post<OrgMember>('/organization/members', body),
  /** Store exactly these organisation actions. */
  updateOrgActions: (memberId: string, actions: string[]) =>
    patch<OrgMember>(`/organization/members/${memberId}`, { actions }),
  resourceGrants: (userId: string) =>
    get<PersonResourceGrant[]>(`/organization/people/${userId}/resource-grants`),
  removeMember: (memberId: string) => del<void>(`/organization/members/${memberId}`),

  // Seats in a *named* workspace, addressed by id rather than by whichever
  // workspace the session happens to be using. Without these, putting somebody
  // into a second workspace meant switching into it first.
  workspaceMembers: (workspaceId: string) =>
    get<Member[]>(`/organization/workspaces/${workspaceId}/members`),
  addWorkspaceMember: (workspaceId: string, body: {
    email: string; full_name: string; template?: string;
    password?: string; permissions?: PermissionMap;
  }) => post<Member>(`/organization/workspaces/${workspaceId}/members`, body),
  updateWorkspaceMember: (workspaceId: string, memberId: string, body: {
    template?: string; permissions?: PermissionMap;
  }) => patch<Member>(`/organization/workspaces/${workspaceId}/members/${memberId}`, body),
  removeWorkspaceMember: (workspaceId: string, memberId: string) =>
    del<void>(`/organization/workspaces/${workspaceId}/members/${memberId}`),
};

// ── per-resource access ────────────────────────────────────────────────────
const resourcePath = (type: ShareableResource, id: string) => `/resources/${type}/${id}/access`;

export const accessApi = {
  get: (type: ShareableResource, id: string) => get<ResourceAccess>(resourcePath(type, id)),
  candidates: (type: ShareableResource, id: string) =>
    get<AccessCandidate[]>(`${resourcePath(type, id)}/candidates`),
  setMode: (type: ShareableResource, id: string, accessMode: AccessMode) =>
    put<ResourceAccess>(`${resourcePath(type, id)}/mode`, { access_mode: accessMode }),
  putGrant: (type: ShareableResource, id: string, userId: string,
             body: { actions: string[]; expires_at?: string | null }) =>
    put<ResourceAccess>(`${resourcePath(type, id)}/grants/${userId}`, body),
  revoke: (type: ShareableResource, id: string, userId: string) =>
    del<void>(`${resourcePath(type, id)}/grants/${userId}`),
  teamCandidates: (type: ShareableResource, id: string) =>
    get<Team[]>(`${resourcePath(type, id)}/team-candidates`),
  putTeamGrant: (type: ShareableResource, id: string, teamId: string,
                 body: { actions: string[]; expires_at?: string | null }) =>
    put<ResourceAccess>(`${resourcePath(type, id)}/team-grants/${teamId}`, body),
  revokeTeam: (type: ShareableResource, id: string, teamId: string) =>
    del<void>(`${resourcePath(type, id)}/team-grants/${teamId}`),
  /** File the row under a project (which also makes it restricted), or unfile it. */
  setProject: (type: ShareableResource, id: string, projectId: string | null) =>
    put<ResourceAccess>(`/resources/${type}/${id}/project`, { project_id: projectId }),
  /** One person's per-resource grants in the current workspace. */
  grantsOf: (userId: string) => get<UserResourceGrant[]>(`/resources/grants/${userId}`),
};

// ── teams and projects ─────────────────────────────────────────────────────
export const teamApi = {
  list: () => get<Team[]>('/teams'),
  create: (body: { name: string; description?: string | null }) => post<Team>('/teams', body),
  update: (id: string, body: { name?: string; description?: string | null }) =>
    patch<Team>(`/teams/${id}`, body),
  setMembers: (id: string, userIds: string[]) =>
    put<Team>(`/teams/${id}/members`, { user_ids: userIds }),
  remove: (id: string) => del<void>(`/teams/${id}`),
};

export const projectApi = {
  list: () => get<Project[]>('/projects'),
  create: (body: { name: string; description?: string | null }) => post<Project>('/projects', body),
  update: (id: string, body: { name?: string; description?: string | null }) =>
    patch<Project>(`/projects/${id}`, body),
  remove: (id: string) => del<void>(`/projects/${id}`),
};

// ── connector builder ──────────────────────────────────────────────────────
export const builderApi = {
  list: () => get<BuilderProject[]>('/builder/projects'),
  detail: (id: string) => get<BuilderProjectDetail>(`/builder/projects/${id}`),
  create: (body: { name: string; description?: string; icon?: BuilderIconKey }) =>
    post<BuilderProjectDetail>('/builder/projects', body),
  update: (id: string, body: { name?: string; description?: string; icon?: BuilderIconKey; definition?: BuilderDefinition }) =>
    patch<BuilderProjectDetail>(`/builder/projects/${id}`, body),
  remove: (id: string) => del<void>(`/builder/projects/${id}`),
  test: (id: string, body: { stream_name?: string; config?: Record<string, unknown>; test_session_id?: string | null }) =>
    post<BuilderTestResult>(`/builder/projects/${id}/test`, body),
  publish: (id: string) => post<BuilderProjectDetail>(`/builder/projects/${id}/publish`),
  manifest: (id: string) => get<Record<string, unknown>>(`/builder/projects/${id}/manifest`),
  manifestYaml: async (id: string) => {
    const response = await fetch(`/api/v1/builder/projects/${id}/manifest.yaml`, {
      credentials: 'include', cache: 'no-store',
    });
    if (!response.ok) throw new Error('manifest');
    return response.text();
  },
  importManifest: (id: string, manifest: string) =>
    post<BuilderProjectDetail>(`/builder/projects/${id}/import`, { manifest }),
};

async function requestForm<T>(method: string, path: string, body: FormData): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    method, credentials: 'include', body, cache: 'no-store',
  });
  const text = await response.text();
  const payload = text ? JSON.parse(text) : null;
  if (!response.ok) {
    throw new ApiError(response.status, payload?.error ?? {
      code: 'NETWORK_ERROR', message: 'Could not reach the server.',
      category: 'UNKNOWN', trace_id: '',
    });
  }
  return payload as T;
}

export const builderAiApi = {
  uploadSource: (file: File, projectId?: string) => {
    const form = new FormData();
    form.set('file', file);
    if (projectId) form.set('project_id', projectId);
    return requestForm<BuilderAISource>('POST', '/builder/ai/sources', form);
  },
  addUrl: (url: string, projectId?: string) =>
    post<BuilderAISource>('/builder/ai/sources/url', { url, project_id: projectId }),
  removeSource: (id: string) => del<void>(`/builder/ai/sources/${id}`),
  analyzeSource: (id: string) =>
    post<{ source: BuilderAISource; knowledge: Record<string, unknown> }>(`/builder/ai/sources/${id}/analyze`),
  createPlan: (sourceIds: string[], intent?: string) =>
    post<BuilderAIPlan>('/builder/ai/plans', { source_ids: sourceIds, intent }),
  removePlan: (id: string) => del<void>(`/builder/ai/plans/${id}`),
  createProject: (
    planId: string,
    review: {
      name: string;
      description: string;
      icon: import('./types').BuilderIconKey;
      streams: { source_name: string; name: string; enabled: boolean }[];
    },
  ) => post<BuilderProjectDetail>('/builder/projects/from-plan', {
    plan_id: planId, ...review,
  }),
  session: (projectId: string) =>
    get<BuilderAISession>(`/builder/projects/${projectId}/ai/session`),
  changeSet: (projectId: string, changeSetId: string) =>
    get<import('./types').BuilderAIChangeSet>(
      `/builder/projects/${projectId}/ai/change-sets/${changeSetId}`,
    ),
  apply: (projectId: string, changeSetId: string) =>
    post<BuilderAIChangeResult>(
      `/builder/projects/${projectId}/ai/change-sets/${changeSetId}/apply`,
    ),
  reject: (projectId: string, changeSetId: string) =>
    post<BuilderAIChangeResult>(
      `/builder/projects/${projectId}/ai/change-sets/${changeSetId}/reject`,
    ),
  undo: (projectId: string, changeSetId: string) =>
    post<BuilderAIChangeResult>(
      `/builder/projects/${projectId}/ai/change-sets/${changeSetId}/undo`,
    ),
  chat: async (
    projectId: string,
    body: { message: string; stream_name?: string; section?: string; test_run_id?: string },
    onEvent: (event: 'progress' | 'final', data: Record<string, unknown>) => void,
  ) => {
    const response = await fetch(`${BASE}/builder/projects/${projectId}/ai/chat`, {
      method: 'POST', credentials: 'include', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!response.ok || !response.body) {
      const payload = await response.json().catch(() => null);
      throw new ApiError(response.status, payload?.error ?? {
        code: 'NETWORK_ERROR', message: 'Could not reach the server.',
        category: 'UNKNOWN', trace_id: '',
      });
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() ?? '';
      for (const block of blocks) {
        const event = block.split('\n').find((line) => line.startsWith('event:'))?.slice(6).trim();
        const raw = block.split('\n').find((line) => line.startsWith('data:'))?.slice(5).trim();
        if (!event || !raw) continue;
        const data = JSON.parse(raw) as Record<string, unknown>;
        if (event === 'error') {
          throw new ApiError(502, data as unknown as ErrorEnvelope);
        }
        if (event === 'progress' || event === 'final') onEvent(event, data);
      }
      if (done) break;
    }
  },
};

// ── connector OAuth ────────────────────────────────────────────────────────
// The refresh token never comes back here. `start` returns a consent URL, the
// provider redirects to the API, and the page is handed an opaque grant id
// which the wizard passes to the save call.
export const oauthApi = {
  providers: () =>
    get<{ connector_key: string; provider: string; label: string; scopes: string[] }[]>(
      '/oauth/providers'),
  start: (connectorKey: string) =>
    post<{ authorize_url: string; state: string }>(`/oauth/${connectorKey}/start`),
  grant: (grantId: string) =>
    get<{
      id: string; connector_key: string; provider: string;
      account_label: string; consumed: boolean;
    }>(`/oauth/grant/${grantId}`),
};

// ── connectors ─────────────────────────────────────────────────────────────
export const connectorApi = {
  list: (query?: {
    type?: string;
    q?: string;
    category?: string;
    /** Only what this deployment offers. The create wizard sets this; the
     *  admin catalogue deliberately does not. */
    selectable?: string;
  }) =>
    get<Connector[]>('/connectors', query),
  detail: (connectorKey: string) => get<ConnectorDetail>(`/connectors/${connectorKey}`),
  refresh: (connectorKey?: string) =>
    post<{ result: Record<string, string> }>('/admin/connectors/refresh', undefined, {
      query: { connector_key: connectorKey },
    }),
  setCertification: (connectorKey: string, certification: string, reason?: string) =>
    post<ConnectorDetail>(`/admin/connectors/${connectorKey}/certification`, undefined, {
      query: { certification, reason },
    }),
  pin: (connectorKey: string, version: string) =>
    post<ConnectorDetail>(`/admin/connectors/${connectorKey}/pin`, undefined, { query: { version } }),
  compatibility: () => get<CompatibilityMatrix>('/admin/compatibility'),
};

// ── sources / destinations ─────────────────────────────────────────────────
export interface ActorListQuery {
  q?: string;
  connector_key?: string;
  health?: string;
  status?: string;
  usage?: string;
  limit?: number;
  offset?: number;
}

export interface ActorWritePayload {
  name: string;
  connector_key: string;
  description?: string | null;
  configuration: Record<string, unknown>;
  credentials: Record<string, unknown>;
  test_before_save: boolean;
  check_token?: string | null;
  /**
   * Opaque handle to a completed OAuth consent. The refresh token behind it is
   * held server-side and never passes through this client.
   */
  oauth_grant_id?: string | null;
}

function actorApi(base: 'sources' | 'destinations') {
  return {
    list: (query?: ActorListQuery) => get<Paginated<Actor>>(`/${base}`, query as Query),
    detail: (id: string) => get<ActorDetail>(`/${base}/${id}`),
    create: (body: ActorWritePayload) => post<ActorDetail>(`/${base}`, body),
    update: (
      id: string,
      body: Partial<ActorWritePayload> & { version?: number; test_before_save?: boolean },
    ) => patch<ActorDetail>(`/${base}/${id}`, body),
    testDraft: (body: {
      connector_key: string;
      configuration: Record<string, unknown>;
      credentials: Record<string, unknown>;
    }) => post<ActorTestResult>(`/${base}/test`, body),
    test: (id: string) => post<ActorTestResult>(`/${base}/${id}/test`),
    enable: (id: string) => post<ActorDetail>(`/${base}/${id}/enable`),
    disable: (id: string) => post<ActorDetail>(`/${base}/${id}/disable`),
    duplicate: (id: string, name?: string) =>
      post<ActorDetail>(`/${base}/${id}/duplicate`, name ? { name } : {}),
    remove: (id: string, force = false) => del<void>(`/${base}/${id}`, { force }),
    pipelines: (id: string) =>
      get<{ id: string; name: string; status: string; next_run_at: string | null }[]>(
        `/${base}/${id}/pipelines`,
      ),
  };
}

export const sourceApi = {
  ...actorApi('sources'),
  discover: (id: string, force = false) =>
    post<SchemaSnapshot>(`/sources/${id}/discover`, undefined, { query: { force } }),
  schema: (id: string) => get<SchemaSnapshot | null>(`/sources/${id}/schema`),
};

export const destinationApi = actorApi('destinations');

// ── pipelines ──────────────────────────────────────────────────────────────
export const pipelineApi = {
  list: (query?: {
    q?: string; status?: string; health?: string; source_id?: string;
    destination_id?: string; limit?: number; offset?: number;
  }) => get<Paginated<Pipeline>>('/pipelines', query as Query),
  detail: (id: string) => get<PipelineDetail>(`/pipelines/${id}`),
  create: (body: unknown) => post<PipelineDetail>('/pipelines', body),
  update: (id: string, body: unknown) => patch<PipelineDetail>(`/pipelines/${id}`, body),
  enable: (id: string) => post<PipelineDetail>(`/pipelines/${id}/enable`),
  pause: (id: string) => post<PipelineDetail>(`/pipelines/${id}/pause`),
  remove: (id: string) => del<void>(`/pipelines/${id}`),
  rediscover: (id: string) => post<SchemaSnapshot>(`/pipelines/${id}/rediscover`),
  schemaDiff: (id: string) => get<SchemaDiff>(`/pipelines/${id}/schema-diff`),
  // The data dictionary: set one field's meaning, in one locale. Empty text
  // reverts to the connector default. The override is the source's, not the
  // pipeline's, so every pipeline on that source sees it.
  setDefinition: (id: string, body: {
    stream: string; path: string; locale: 'en' | 'vi'; description: string;
  }) => put<PipelineDetail>(`/pipelines/${id}/dictionary`, body),
  // Lazy on purpose: the answer comes from the engine, and the settings page
  // has to render whether or not the engine is reachable.
  state: (id: string) => get<ConnectionStateView>(`/pipelines/${id}/state`),
  // PUT, not PATCH: the body is the whole cursor. Sending a subset would drop
  // the streams it omits, which reads as "those streams reset" on the next run.
  setState: (id: string, state: Record<string, unknown>[]) =>
    put<ConnectionStateView>(`/pipelines/${id}/state`, { state }),
  approveSchema: (id: string, snapshotId: string, dropRemoved = true) =>
    post<PipelineDetail>(`/pipelines/${id}/schema-approve`, {
      snapshot_id: snapshotId,
      drop_removed_streams: dropRemoved,
    }),
  run: (id: string, idempotencyKey?: string) =>
    post<Run>(`/pipelines/${id}/runs`, undefined, {
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
    }),
  previewSchedule: (schedule: ScheduleConfig) =>
    post<{ description: string; timezone: string; next_runs: string[] }>(
      '/pipelines/schedule/preview',
      schedule,
    ),
};

// ── transforms (dbt projects) ──────────────────────────────────────────────
//
// One method per route, grouped the way the workbench consumes them. The
// grouping matters: each group is a React Query boundary, so opening a project
// does not fetch every file and a 5,000-resource project can lazy-load.
export const transformApi = {
  // projects
  list: (query?: { search?: string; limit?: number; offset?: number }) =>
    get<Paginated<Transform>>('/transforms', query as Query),
  detail: (id: string) => get<TransformDetail>(`/transforms/${id}`),
  create: (body: {
    name: string; description?: string; connection_id: string;
    source?: 'NEW' | 'GIT' | 'UPLOAD';
    dbt_project_name?: string;
    development_schema?: string; production_schema?: string;
    source_schema?: string; per_user_schemas?: boolean; with_examples?: boolean;
    repo_url?: string; branch?: string; subdirectory?: string; token?: string;
    auto_pull?: boolean; interval_minutes?: number;
  }) => post<TransformDetail>('/transforms', body),
  update: (id: string, body: {
    name?: string; description?: string; timezone?: string;
    schedule_type?: string; schedule_config?: Record<string, unknown>;
    schedule_command?: Record<string, unknown>;
  }) => patch<TransformDetail>(`/transforms/${id}`, body),
  remove: (id: string) => del<void>(`/transforms/${id}`),
  exportUrl: (id: string, releaseId?: string) =>
    `/api/v1/transforms/${id}/export${releaseId ? `?release_id=${releaseId}` : ''}`,

  // systems and connections
  systems: () => get<TransformSystem[]>('/transforms/systems'),
  connections: (connectorKey?: string) =>
    get<WarehouseConnection[]>('/transforms/connections',
      connectorKey ? { connector_key: connectorKey } : undefined),
  createConnection: (body: {
    connector_key: string; name: string; auth_method: string;
    project_id?: string; dataset_location?: string; credentials_json?: string;
    host?: string; port?: number; database?: string;
    username?: string; password?: string; ssl_mode?: string;
    oauth_grant_id?: string;
  }) => post<WarehouseConnection>('/transforms/connections', body),
  updateConnection: (id: string, body: {
    name?: string; project_id?: string; dataset_location?: string;
    credentials_json?: string; host?: string; port?: number; database?: string;
    username?: string; password?: string; ssl_mode?: string;
  }) => patch<WarehouseConnection>(`/transforms/connections/${id}`, body),
  /** Re-check a stored key. Failure comes back as a verdict, not an error. */
  verifyConnection: (id: string) =>
    post<WarehouseConnection>(`/transforms/connections/${id}/verify`, {}),
  removeConnection: (id: string) => del<void>(`/transforms/connections/${id}`),
  startOauth: (connectorKey: string) =>
    post<{ authorize_url: string; state: string }>(`/oauth/${connectorKey}/start`),
  oauthGrant: (grantId: string) => get<{
    id: string; connector_key: string; provider: string;
    account_label: string; consumed: boolean;
  }>(`/oauth/grant/${grantId}`),
  browseWarehouse: (
    connectionId: string,
    options: { catalog?: string; schema?: string } = {},
  ) => {
    const query = new URLSearchParams();
    if (options.catalog) query.set('catalog', options.catalog);
    if (options.schema) query.set('schema', options.schema);
    const suffix = query.toString();
    return get<WarehouseBrowse>(
      `/transforms/connections/${connectionId}/warehouse${suffix ? `?${suffix}` : ''}`,
    );
  },

  browseWarehouseColumns: (
    connectionId: string,
    options: { schema: string; table: string; catalog?: string },
  ) => {
    const query = new URLSearchParams({
      schema: options.schema, table: options.table,
    });
    if (options.catalog) query.set('catalog', options.catalog);
    return get<WarehouseColumns>(
      `/transforms/connections/${connectionId}/warehouse/columns?${query}`,
    );
  },

  /** Writes a staging model plus its source and model YAML as one revision. */
  generateModel: (id: string, body: GenerateModelRequest) =>
    post<SaveResult>(`/transforms/${id}/generate-model`, body),

  // environments
  environments: (id: string) =>
    get<TransformEnvironment[]>(`/transforms/${id}/environments`),
  /** Asked of the catalogue, never by writing: can my builds land here? */
  environmentReadiness: (id: string, environmentId: string) =>
    get<TransformEnvironmentReadiness>(
      `/transforms/${id}/environments/${environmentId}/readiness`),
  updateEnvironment: (id: string, environmentId: string, body: {
    name?: string; connection_id?: string; target_name?: string;
    schema_name?: string; schema_strategy?: 'STATIC' | 'PER_USER';
    schema_prefix?: string; schema_suffix?: string; threads?: number;
    vars?: Record<string, unknown>;
  }) => patch<TransformEnvironment>(
    `/transforms/${id}/environments/${environmentId}`, body),

  // files -- the canonical project
  files: (id: string) => get<FileTree>(`/transforms/${id}/files`),
  fileContent: (id: string, path: string, revisionId?: string) => {
    const query = new URLSearchParams({ path });
    if (revisionId) query.set('revision_id', revisionId);
    return get<FileContent>(`/transforms/${id}/files/content?${query.toString()}`);
  },
  fileRawUrl: (id: string, path: string) =>
    `/api/v1/transforms/${id}/files/raw?path=${encodeURIComponent(path)}`,
  /** Every write names the revision it was based on; a stale one is a 409. */
  saveFile: (id: string, body: {
    path: string; content: string; expected_revision_id?: string | null;
  }) => put<SaveResult>(`/transforms/${id}/files/content`, body),
  /** Save All: one revision and one parse, not one per file. */
  saveBatch: (id: string, body: {
    changes: { path: string; content?: string | null; from_path?: string | null }[];
    expected_revision_id?: string | null;
  }) => post<SaveResult>(`/transforms/${id}/files/batch`, body),
  createFile: (id: string, body: {
    path: string; content?: string; template?: string;
    expected_revision_id?: string | null;
  }) => post<SaveResult>(`/transforms/${id}/files`, body),
  moveFile: (id: string, body: {
    from_path: string; to_path: string; expected_revision_id?: string | null;
  }) => post<SaveResult>(`/transforms/${id}/files/move`, body),
  deleteFiles: (id: string, body: {
    paths: string[]; expected_revision_id?: string | null;
  }) => post<SaveResult>(`/transforms/${id}/files/delete`, body),
  fileTemplates: (id: string) =>
    get<FileTemplate[]>(`/transforms/${id}/file-templates`),

  // resources -- read out of manifest.json, never inferred
  resources: (id: string, query?: {
    resource_type?: string[]; search?: string; tag?: string; package?: string;
    path?: string; materialized?: string; group?: string;
    /** Defaults true server-side: hides resources installed packages own. */
    own_only?: boolean;
    scope?: 'DRAFT' | 'RELEASE'; limit?: number; offset?: number;
  }) => get<ResourcePage>(`/transforms/${id}/resources`, query as Query),
  resourceFacets: (id: string, scope: 'DRAFT' | 'RELEASE' = 'DRAFT') =>
    get<ResourceFacets>(`/transforms/${id}/resources/facets`, { scope }),
  resourceDetail: (id: string, uniqueId: string, scope: 'DRAFT' | 'RELEASE' = 'DRAFT') =>
    get<ResourceDetail>(`/transforms/${id}/resources/detail`,
      { unique_id: uniqueId, scope }),
  lineage: (id: string, options?: {
    focus?: string; upstream?: number; downstream?: number;
    full?: boolean; scope?: 'DRAFT' | 'RELEASE'; max_nodes?: number;
  }) => get<TransformLineage>(`/transforms/${id}/lineage`, options as Query),
  compiled: (id: string, uniqueId: string) =>
    get<CompiledCode>(`/transforms/${id}/compiled`, { unique_id: uniqueId }),
  problems: (id: string) => get<TransformProblems>(`/transforms/${id}/problems`),
  completions: (id: string) => get<Completions>(`/transforms/${id}/completions`),
  docs: (id: string, query?: {
    search?: string; resource_type?: string[]; scope?: 'DRAFT' | 'RELEASE';
    limit?: number;
  }) => get<DocEntry[]>(`/transforms/${id}/docs`, query as Query),
  search: (id: string, q: string, options?: {
    include_content?: boolean; limit?: number;
  }) => get<TransformSearch>(`/transforms/${id}/search`, { q, ...options } as Query),

  // invocations -- one structured dbt command, never a shell string
  run: (id: string, body: InvocationRequest) =>
    post<TransformInvocation>(`/transforms/${id}/invocations`, body),
  invocations: (id: string, query?: {
    command?: string[]; status?: string[]; environment_id?: string;
    trigger_type?: string; limit?: number; offset?: number;
  }) => get<Paginated<TransformInvocation>>(
    `/transforms/${id}/invocations`, query as Query),
  invocation: (invocationId: string) =>
    get<TransformInvocationDetail>(`/transform-invocations/${invocationId}`),
  cancel: (invocationId: string) =>
    post<TransformInvocation>(`/transform-invocations/${invocationId}/cancel`, {}),
  /** Re-runs the same revision, release, environment and command. */
  retry: (invocationId: string) =>
    post<TransformInvocation>(`/transform-invocations/${invocationId}/retry`, {}),
  logs: (invocationId: string, cursor = 0, limit = 500) =>
    get<TransformLogPage>(`/transform-invocations/${invocationId}/logs`,
      { cursor, limit } as Query),

  // releases -- an immutable project revision production may execute
  publishPlan: (id: string) => get<PublishPlan>(`/transforms/${id}/publish-plan`),
  publish: (id: string, body: { notes?: string | null; activate?: boolean }) =>
    post<PublishResult>(`/transforms/${id}/releases`, body),
  releases: (id: string) => get<TransformRelease[]>(`/transforms/${id}/releases`),
  activateRelease: (id: string, releaseId: string) =>
    post<TransformRelease>(`/transforms/${id}/releases/${releaseId}/activate`, {}),
  /** Puts a release's files back in the editor. Does not change what is live. */
  restoreRelease: (id: string, releaseId: string) =>
    post<TransformDetail>(`/transforms/${id}/releases/${releaseId}/restore`, {}),

  // git -- two-way, on the same files dbt runs
  inspectRepository: (body: {
    repo_url: string; branch?: string; subdirectory?: string; token?: string;
  }) => post<RepositoryInspectResult>('/transforms/inspect-repository', body),

  // Importing existing SQL. Two calls with no state between them: the first
  // says what the upload would become, the second does it -- and works every
  // structural fact out again from the same SQL rather than trusting this.
  analyseSqlImport: (body: {
    files: SqlImportFile[];
    project_id?: string;
    connection_id?: string;
    source_schema?: string;
  }) => post<SqlImportAnalysis>('/transforms/sql-import/analyse', body),
  applySqlImport: (body: {
    files: SqlImportFile[];
    decisions: SqlImportDecision[];
    project_id?: string;
    name?: string;
    connection_id?: string;
    development_schema?: string;
    production_schema?: string;
    source_schema?: string;
    verify?: boolean;
  }) => post<SqlImportResult>('/transforms/sql-import/apply', body),
  gitStatus: (id: string, checkRemote = false) =>
    get<GitStatus>(`/transforms/${id}/git/status`,
      checkRemote ? { check_remote: true } : undefined),
  gitDiff: (id: string, path: string) =>
    get<GitDiff>(`/transforms/${id}/git/diff`, { path }),
  gitPull: (id: string, body?: { force?: boolean; discard_local?: boolean }) =>
    post<GitPullResult>(`/transforms/${id}/git/pull`, body ?? {}),
  gitCommit: (id: string, body: { message: string; paths?: string[] | null }) =>
    post<GitCommitResult>(`/transforms/${id}/git/commit`, body),
  gitBranches: (id: string) => get<GitBranch[]>(`/transforms/${id}/git/branches`),
  gitCheckout: (id: string, body: { branch: string; discard_local?: boolean }) =>
    post<GitPullResult & { branch: string }>(`/transforms/${id}/git/checkout`, body),
  configureGit: (id: string, body: {
    branch?: string; subdirectory?: string; token?: string;
    auto_pull?: boolean; interval_minutes?: number;
  }) => put<GitStatus>(`/transforms/${id}/git`, body),
};

export const runApi = {
  list: (query?: {
    type?: string; pipeline_id?: string; transform_id?: string; status?: string;
    trigger_type?: string; error_category?: string;
    since?: string; until?: string; limit?: number; offset?: number;
  }) => get<Paginated<Run>>('/runs', query as Query),
  detail: (id: string) => get<RunDetail>(`/runs/${id}`),
  cancel: (id: string) => post<RunDetail>(`/runs/${id}/cancel`),
  retry: (id: string) => post<RunDetail>(`/runs/${id}/retry`),
  logs: (id: string, cursor = 0, limit = 500) =>
    get<RunLogPage>(`/runs/${id}/logs`, { cursor, limit }),
};

// ── monitoring / alerts / audit ────────────────────────────────────────────
export const opsApi = {
  overview: () => get<Overview>('/overview'),
  monitoring: () => get<MonitoringResponse>('/monitoring'),
  engineStatus: () => get<EngineStatus>('/engine/status'),
  alertRules: () => get<AlertRule[]>('/alerts/rules'),
  createRule: (body: unknown) => post<AlertRule>('/alerts/rules', body),
  updateRule: (id: string, body: unknown) => patch<AlertRule>(`/alerts/rules/${id}`, body),
  deleteRule: (id: string) => del<void>(`/alerts/rules/${id}`),
  alertPolicies: () => get<AlertPolicy[]>('/alerts/policies'),
  setPolicy: (alertClass: string, body: AlertPolicyWrite) =>
    put<AlertPolicy>(`/alerts/policies/${alertClass}`, body),
  channels: () => get<NotificationChannel[]>('/alerts/channels'),
  createChannel: (body: NotificationChannelWrite) =>
    post<NotificationChannel>('/alerts/channels', body),
  updateChannel: (id: string, body: NotificationChannelWrite) =>
    patch<NotificationChannel>(`/alerts/channels/${id}`, body),
  deleteChannel: (id: string) => del<void>(`/alerts/channels/${id}`),
  testChannel: (id: string) =>
    post<{ ok: boolean; message: string | null }>(`/alerts/channels/${id}/test`),
  notifications: (query?: { status?: string; limit?: number }) =>
    get<AppNotification[]>('/alerts/notifications', query as Query),
  unreadCount: () => get<{ count: number }>('/alerts/unread-count'),
  acknowledge: (notificationId?: string) =>
    post<{ ok: boolean; message: string | null }>(
      '/alerts/notifications/acknowledge',
      undefined,
      { query: { notification_id: notificationId } },
    ),
  audit: (query?: {
    action?: string; resource_type?: string; resource_id?: string; actor_id?: string;
    since?: string; limit?: number; offset?: number;
  }) => get<Paginated<AuditEvent>>('/audit', query as Query),
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return 'Unknown error.';
}
