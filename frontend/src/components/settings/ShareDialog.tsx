'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FolderOpen, Lock, Trash2, Users, UsersRound } from 'lucide-react';
import * as React from 'react';

import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ErrorState, Spinner } from '@/components/ui/Feedback';
import { Checkbox, Input, Select } from '@/components/ui/Input';
import { Modal } from '@/components/ui/Modal';
import { useWorkspaceId } from '@/hooks/use-current-user';
import { usePermissions } from '@/hooks/use-permissions';
import { toastError, toastSuccess } from '@/hooks/use-toast';
import { accessApi, projectApi } from '@/lib/api';
import { qk } from '@/lib/queryKeys';
import type { AccessMode, ResourceGrantEntry, ShareableResource, Team } from '@/lib/types';
import { cn } from '@/lib/utils';
import { useI18n } from '@/providers/LanguageProvider';

/**
 * Who can reach one resource, and what each person may do on it.
 *
 * Everything shown comes from the server: the actions this resource accepts,
 * each person's module ceiling, what a grant actually yields after that
 * ceiling. The dialog renders and submits; the API decides. Roles never
 * appear -- a person is listed with the actions they hold here.
 */

/** Display order. Only those the server lists as grantable are offered. */
const ACTION_ORDER = [
  'view', 'operate', 'edit', 'view_data', 'reset', 'manage_credentials', 'delete',
  'manage_access',
] as const;

/** Quick fills. They tick boxes once; nothing stores them. */
const PRESETS: { id: string; labelKey: string; actions: string[] }[] = [
  { id: 'view', labelKey: 'access.preset.view', actions: ['view'] },
  { id: 'operate', labelKey: 'access.preset.operate', actions: ['view', 'operate'] },
  { id: 'edit', labelKey: 'access.preset.edit', actions: ['view', 'operate', 'edit'] },
];

/** Literal keys, so the i18n coverage check can see every one. */
const ACTION_LABEL_KEYS: Record<string, string> = {
  view: 'access.action.view',
  operate: 'access.action.operate',
  edit: 'access.action.edit',
  view_data: 'access.action.view_data',
  reset: 'access.action.reset',
  manage_credentials: 'access.action.manage_credentials',
  delete: 'access.action.delete',
  manage_access: 'access.action.manage_access',
};

export function ShareDialog({
  open, onClose, resourceType, resourceId, resourceName,
}: {
  open: boolean;
  onClose: () => void;
  resourceType: ShareableResource;
  resourceId: string;
  resourceName: string;
}) {
  const { t } = useI18n();
  const workspaceId = useWorkspaceId();
  const queryClient = useQueryClient();
  const key = ['workspace', workspaceId, 'resource-access', resourceType, resourceId];

  const access = useQuery({
    queryKey: key,
    queryFn: () => accessApi.get(resourceType, resourceId),
    enabled: open,
  });
  const candidates = useQuery({
    queryKey: [...key, 'candidates'],
    queryFn: () => accessApi.candidates(resourceType, resourceId),
    enabled: open,
  });
  const teamCandidates = useQuery({
    queryKey: [...key, 'team-candidates'],
    queryFn: () => accessApi.teamCandidates(resourceType, resourceId),
    enabled: open,
  });
  // A project has no mode and cannot itself be filed under a project.
  const isProject = resourceType === 'PROJECT';
  const projects = useQuery({
    queryKey: qk.projects(workspaceId),
    queryFn: projectApi.list,
    enabled: open && !isProject,
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] });

  const setMode = useMutation({
    mutationFn: (mode: AccessMode) => accessApi.setMode(resourceType, resourceId, mode),
    onSuccess: () => { refresh(); toastSuccess(t('access.saved')); },
    onError: (caught) => toastError(caught),
  });
  const putGrant = useMutation({
    mutationFn: (body: { userId: string; actions: string[]; expiresAt: string | null }) =>
      accessApi.putGrant(resourceType, resourceId, body.userId,
                         { actions: body.actions, expires_at: body.expiresAt }),
    onSuccess: () => { refresh(); toastSuccess(t('access.saved')); },
    onError: (caught) => toastError(caught),
  });
  const putTeamGrant = useMutation({
    mutationFn: (body: { teamId: string; actions: string[]; expiresAt: string | null }) =>
      accessApi.putTeamGrant(resourceType, resourceId, body.teamId,
                             { actions: body.actions, expires_at: body.expiresAt }),
    onSuccess: () => { refresh(); toastSuccess(t('access.saved')); },
    onError: (caught) => toastError(caught),
  });
  const revoke = useMutation({
    mutationFn: (userId: string) => accessApi.revoke(resourceType, resourceId, userId),
    onSuccess: () => { refresh(); toastSuccess(t('access.revoked')); },
    onError: (caught) => toastError(caught),
  });
  const revokeTeam = useMutation({
    mutationFn: (teamId: string) => accessApi.revokeTeam(resourceType, resourceId, teamId),
    onSuccess: () => { refresh(); toastSuccess(t('access.revoked')); },
    onError: (caught) => toastError(caught),
  });
  const { can } = usePermissions();
  const canFile = can('members', 'edit');
  const setProject = useMutation({
    mutationFn: (projectId: string | null) =>
      accessApi.setProject(resourceType, resourceId, projectId),
    onSuccess: () => { refresh(); toastSuccess(t('access.saved')); },
    onError: (caught) => toastError(caught),
  });

  const [principal, setPrincipal] = React.useState<'user' | 'team'>('user');
  const [adding, setAdding] = React.useState('');
  const [newActions, setNewActions] = React.useState<string[]>(['view']);
  const [newExpiry, setNewExpiry] = React.useState('');

  const data = access.data;
  const grantable = ACTION_ORDER.filter((a) => data?.grantable_actions.includes(a));
  const mine = new Set(data?.my_actions ?? []);
  const granted = new Set(data?.grants.map((g) => g.principal_id) ?? []);
  const pickable = (candidates.data ?? []).filter((c) => !c.is_me && !granted.has(c.user_id));
  const pickableTeams = (teamCandidates.data ?? []).filter((team) => !granted.has(team.id));
  const teamsById = new Map<string, Team>(
    (teamCandidates.data ?? []).map((team) => [team.id, team]));
  const chosen = principal === 'user'
    ? candidates.data?.find((c) => c.user_id === adding) : undefined;
  const restricted = isProject || data?.access_mode === 'restricted';
  const busy = putGrant.isPending || revoke.isPending
    || putTeamGrant.isPending || revokeTeam.isPending;
  const resetAdd = () => { setAdding(''); setNewActions(['view']); setNewExpiry(''); };

  const actionLabel = (action: string) =>
    (ACTION_LABEL_KEYS[action] ? t(ACTION_LABEL_KEYS[action]) : action);

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      title={t('access.title', { name: resourceName })}
      description={t('access.description')}
    >
      {access.isLoading && <Spinner label={t('common.loading')} />}
      {access.error && (
        <ErrorState title={t('common.errorTitle')} message={(access.error as Error).message}
                    error={access.error} onRetry={() => access.refetch()} />
      )}
      {data && (
        <div className="space-y-5" data-testid="share-dialog">
          {/* General access: inherit or restricted. A project has no mode. */}
          {!isProject && (
          <section>
            <h3 className="mb-2 text-caption font-strong text-text-primary">
              {t('access.generalAccess')}
            </h3>
            <div className="grid gap-2 sm:grid-cols-2" role="radiogroup">
              {(['inherit', 'restricted'] as const).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  role="radio"
                  aria-checked={data.access_mode === mode}
                  disabled={setMode.isPending}
                  data-testid={`access-mode-${mode}`}
                  onClick={() => data.access_mode !== mode && setMode.mutate(mode)}
                  className={cn(
                    'flex items-start gap-2 rounded-lg border p-3 text-left transition-colors',
                    data.access_mode === mode
                      ? 'border-brand bg-brand-container'
                      : 'border-stroke-interactive hover:border-stroke-interactive-strong',
                  )}
                >
                  {mode === 'restricted'
                    ? <Lock className="mt-0.5 h-4 w-4 flex-shrink-0 text-text-secondary" aria-hidden />
                    : <Users className="mt-0.5 h-4 w-4 flex-shrink-0 text-text-secondary" aria-hidden />}
                  <span>
                    <span className="block text-caption font-strong text-text-primary">
                      {mode === 'restricted' ? t('access.mode.restricted') : t('access.mode.inherit')}
                    </span>
                    <span className="mt-0.5 block text-tiny leading-relaxed text-text-tertiary">
                      {mode === 'restricted'
                        ? t('access.mode.restricted.hint') : t('access.mode.inherit.hint')}
                    </span>
                  </span>
                </button>
              ))}
            </div>
          </section>
          )}

          {/* Project: filing a row under one also makes it restricted. */}
          {!isProject && (
            <section>
              <h3 className="mb-2 flex items-center gap-1.5 text-caption font-strong text-text-primary">
                <FolderOpen className="h-4 w-4 text-text-secondary" aria-hidden />
                {t('access.project')}
              </h3>
              <Select
                aria-label={t('access.project')}
                value={data.project?.id ?? ''}
                // Filing is an administrator's decision (the server refuses
                // anyone else): it hands the row to the project's grants.
                disabled={!canFile || setProject.isPending || projects.isLoading}
                onChange={(event) => setProject.mutate(event.target.value || null)}
                data-testid="share-project"
              >
                <option value="">{t('access.noProject')}</option>
                {/* Keep the current project listed even if the list lacks it. */}
                {data.project && !(projects.data ?? []).some((p) => p.id === data.project?.id) && (
                  <option value={data.project.id}>{data.project.name}</option>
                )}
                {(projects.data ?? []).map((p) => (
                  <option key={p.id} value={p.id}>{p.name}</option>
                ))}
              </Select>
              <p className="mt-1 text-tiny text-text-tertiary">{t('access.projectHint')}</p>
            </section>
          )}

          {/* Add a person or a team. */}
          <section>
            <h3 className="mb-2 text-caption font-strong text-text-primary">
              {t('access.addPersonOrTeam')}
            </h3>
            {!restricted && (
              <p className="mb-2 text-tiny text-text-tertiary">{t('access.inheritNote')}</p>
            )}
            <div className="space-y-3 rounded-lg border border-[rgb(var(--border-strong))] p-3">
              <div className="grid gap-2 sm:grid-cols-[8rem_minmax(0,1fr)_11rem]">
                <Select
                  aria-label={t('access.principalType')}
                  value={principal}
                  onChange={(event) => {
                    setPrincipal(event.target.value === 'team' ? 'team' : 'user');
                    setAdding('');
                  }}
                  data-testid="share-principal-type"
                >
                  <option value="user">{t('access.principal.user')}</option>
                  <option value="team">{t('access.principal.team')}</option>
                </Select>
                {principal === 'user' ? (
                  <Select
                    aria-label={t('access.person')}
                    value={adding}
                    onChange={(event) => setAdding(event.target.value)}
                    data-testid="share-person"
                  >
                    <option value="">{t('access.choosePerson')}</option>
                    {pickable.map((c) => (
                      <option key={c.user_id} value={c.user_id}>
                        {c.full_name} — {c.email}
                      </option>
                    ))}
                  </Select>
                ) : (
                  <Select
                    aria-label={t('access.team')}
                    value={adding}
                    onChange={(event) => setAdding(event.target.value)}
                    data-testid="share-team"
                  >
                    <option value="">{t('access.chooseTeam')}</option>
                    {pickableTeams.map((team) => (
                      <option key={team.id} value={team.id}>
                        {team.name} ({t('access.memberCount', { count: team.members.length })})
                      </option>
                    ))}
                  </Select>
                )}
                <Input
                  type="date"
                  aria-label={t('access.expires')}
                  value={newExpiry}
                  onChange={(event) => setNewExpiry(event.target.value)}
                />
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="mr-1 text-tiny text-text-tertiary">{t('access.quickFill')}</span>
                {PRESETS.filter((p) => p.actions.every((a) => grantable.includes(a as never)))
                  .map((preset) => (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => setNewActions(preset.actions.filter((a) => mine.has(a)))}
                      className="rounded-full border border-stroke-interactive px-2 py-0.5 text-tiny text-text-secondary hover:border-stroke-interactive-strong"
                    >
                      {t(preset.labelKey)}
                    </button>
                  ))}
              </div>
              <ActionChecks
                grantable={grantable}
                value={newActions}
                mine={mine}
                ceiling={chosen ? new Set(chosen.ceiling) : null}
                onChange={setNewActions}
                label={actionLabel}
                t={t}
              />
              {chosen && newActions.some((a) => !chosen.ceiling.includes(a)) && (
                <p className="text-tiny text-warning">
                  {t('access.cappedWarning', {
                    actions: newActions.filter((a) => !chosen.ceiling.includes(a))
                      .map(actionLabel).join(', '),
                  })}
                </p>
              )}
              <div className="flex justify-end">
                <Button
                  size="sm"
                  variant="primary"
                  disabled={!adding || newActions.length === 0}
                  loading={putGrant.isPending || putTeamGrant.isPending}
                  data-testid="share-add"
                  onClick={() => (principal === 'team'
                    ? putTeamGrant.mutate(
                      { teamId: adding, actions: newActions, expiresAt: toIso(newExpiry) },
                      { onSuccess: resetAdd },
                    )
                    : putGrant.mutate(
                      { userId: adding, actions: newActions, expiresAt: toIso(newExpiry) },
                      { onSuccess: resetAdd },
                    ))}
                >
                  {t('access.grant')}
                </Button>
              </div>
            </div>
          </section>

          {/* Who has access now. */}
          <section>
            <h3 className="mb-2 text-caption font-strong text-text-primary">
              {t('access.peopleAndTeams', { count: data.grants.length })}
            </h3>
            {data.grants.length === 0 ? (
              <p className="rounded-lg border border-dashed border-[rgb(var(--border-strong))] p-4 text-center text-caption text-text-tertiary">
                {restricted ? t('access.emptyRestricted') : t('access.emptyInherit')}
              </p>
            ) : (
              <ul className="divide-y divide-[rgb(var(--border-line))] rounded-lg border border-[rgb(var(--border-strong))]">
                {data.grants.map((grant) => (
                  <GrantRow
                    key={grant.id}
                    grant={grant}
                    team={grant.team_id ? teamsById.get(grant.team_id) : undefined}
                    grantable={grantable}
                    mine={mine}
                    busy={busy}
                    onSave={(actions, expiresAt) => (grant.principal_type === 'team'
                      ? putTeamGrant.mutate({ teamId: grant.principal_id, actions, expiresAt })
                      : putGrant.mutate({ userId: grant.principal_id, actions, expiresAt }))}
                    onRevoke={() => (grant.principal_type === 'team'
                      ? revokeTeam.mutate(grant.principal_id)
                      : revoke.mutate(grant.principal_id))}
                    label={actionLabel}
                    t={t}
                  />
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </Modal>
  );
}

function toIso(date: string): string | null {
  // A date picked as "until 30/12" means through the end of that day, local.
  return date ? new Date(`${date}T23:59:59`).toISOString() : null;
}

function ActionChecks({
  grantable, value, mine, ceiling, onChange, label, t,
}: {
  grantable: readonly string[];
  value: string[];
  mine: Set<string>;
  ceiling: Set<string> | null;
  onChange: (next: string[]) => void;
  label: (action: string) => string;
  t: (key: string, vars?: Record<string, string | number>) => string;
}) {
  const toggle = (action: string, on: boolean) => {
    const next = new Set(value);
    if (on) { next.add(action); next.add('view'); } else { next.delete(action); }
    if (!on && action === 'view') next.clear();
    onChange(ACTION_ORDER.filter((a) => next.has(a)));
  };
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 sm:grid-cols-4">
      {grantable.map((action) => {
        // You cannot hand out what you do not hold yourself.
        const notMine = !mine.has(action);
        const overCeiling = ceiling !== null && !ceiling.has(action);
        return (
          <span key={action} title={notMine ? t('access.reason.notMine') : overCeiling
            ? t('access.reason.ceiling') : undefined}>
            <Checkbox
              checked={value.includes(action)}
              disabled={notMine}
              onChange={(on) => toggle(action, on)}
              label={<span className={cn(overCeiling && 'line-through decoration-warning')}>
                {label(action)}</span>}
              aria-label={label(action)}
            />
          </span>
        );
      })}
    </div>
  );
}

function GrantRow({
  grant, team, grantable, mine, busy, onSave, onRevoke, label, t,
}: {
  grant: ResourceGrantEntry;
  team?: Team;
  grantable: readonly string[];
  mine: Set<string>;
  busy: boolean;
  onSave: (actions: string[], expiresAt: string | null) => void;
  onRevoke: () => void;
  label: (action: string) => string;
  t: (key: string, vars?: Record<string, string | number>) => string;
}) {
  const isTeam = grant.principal_type === 'team';
  const [editing, setEditing] = React.useState(false);
  const [actions, setActions] = React.useState(grant.actions);
  const [expiry, setExpiry] = React.useState(grant.expires_at ? grant.expires_at.slice(0, 10) : '');
  React.useEffect(() => {
    setActions(grant.actions);
    setExpiry(grant.expires_at ? grant.expires_at.slice(0, 10) : '');
  }, [grant.actions, grant.expires_at]);

  return (
    <li className="p-3"
        data-testid={isTeam ? `grant-team-${grant.full_name}` : `grant-${grant.email}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="flex items-center gap-1.5 truncate text-caption font-strong text-text-primary">
            {isTeam && (
              <UsersRound className="h-3.5 w-3.5 flex-shrink-0 text-text-secondary" aria-hidden />
            )}
            {grant.full_name ?? grant.email}
            {isTeam && <Badge variant="subtle" size="xs">{t('access.principal.team')}</Badge>}
          </p>
          <p className="truncate text-tiny text-text-tertiary">
            {isTeam
              ? (team ? t('access.memberCount', { count: team.members.length }) : null)
              : grant.email}
          </p>
          <div className="mt-1.5 flex flex-wrap items-center gap-1">
            {grant.expired ? (
              <Badge variant="danger" size="xs">{t('access.expired')}</Badge>
            ) : grant.effective_actions.map((a) => (
              <Badge key={a} variant="subtle" size="xs">{label(a)}</Badge>
            ))}
            {grant.capped_actions.map((a) => (
              <Badge key={a} variant="warning" size="xs" title={t('access.reason.ceiling')}>
                {label(a)} · {t('access.capped')}
              </Badge>
            ))}
            {grant.expires_at && !grant.expired && (
              <span className="text-tiny text-text-tertiary">
                {t('access.until', { date: grant.expires_at.slice(0, 10) })}
              </span>
            )}
          </div>
        </div>
        <div className="flex flex-shrink-0 items-center gap-1">
          <Button size="xs" variant="ghost" onClick={() => setEditing((v) => !v)}>
            {editing ? t('common.cancel') : t('access.change')}
          </Button>
          <Button size="xs" variant="ghost" disabled={busy} onClick={onRevoke}
                  aria-label={t('access.revoke')} leadingIcon={<Trash2 className="h-3.5 w-3.5" />}>
            {t('access.revoke')}
          </Button>
        </div>
      </div>
      {editing && (
        <div className="mt-3 space-y-2 rounded-md bg-surface-2 p-2">
          <ActionChecks grantable={grantable} value={actions} mine={mine} ceiling={null}
                        onChange={setActions} label={label} t={t} />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Input type="date" className="w-44" aria-label={t('access.expires')} value={expiry}
                   onChange={(event) => setExpiry(event.target.value)} />
            <Button size="xs" variant="primary" disabled={busy || actions.length === 0}
                    onClick={() => { onSave(actions, toIso(expiry)); setEditing(false); }}>
              {t('common.save')}
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}
