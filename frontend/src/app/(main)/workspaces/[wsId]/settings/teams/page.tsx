'use client';

/**
 * Teams and projects for this workspace.
 *
 * A team is a named set of members that a resource can be shared with in one
 * grant. A project is a folder for sources, destinations and pipelines whose
 * own access list reaches everything filed under it. The server enforces who
 * may change either; this screen only hides what the caller cannot use.
 */

import * as React from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FolderOpen, Pencil, Plus, Share2, Trash2, UsersRound } from 'lucide-react';

import { projectApi, teamApi, workspaceApi } from '@/lib/api';
import { qk } from '@/lib/queryKeys';
import type { Project, Team } from '@/lib/types';
import { useWorkspaceId } from '@/hooks/use-current-user';
import { usePermissions } from '@/hooks/use-permissions';
import { toastError, toastSuccess } from '@/hooks/use-toast';
import { useI18n } from '@/providers/LanguageProvider';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Checkbox, Input, Label, Textarea } from '@/components/ui/Input';
import { ConfirmDialog, Modal } from '@/components/ui/Modal';
import { EmptyState, ErrorState, Spinner } from '@/components/ui/Feedback';
import { Card, PageListLayout } from '@/components/layout/PageLayout';
import { SettingsTabs } from '@/components/layout/SettingsTabs';
import { ShareDialog } from '@/components/settings/ShareDialog';

export default function TeamsAndProjectsPage() {
  const { t } = useI18n();
  const { can } = usePermissions();
  const editable = can('members', 'edit');

  return (
    <PageListLayout title={t('settings.workspace')} searchable={false}
                    description={t('teams.subtitle')}>
      <SettingsTabs active="teams" />
      <div className="max-w-3xl space-y-4">
        <TeamsCard editable={editable} />
        <ProjectsCard editable={editable} />
      </div>
    </PageListLayout>
  );
}

// ── teams ──────────────────────────────────────────────────────────────────

function TeamsCard({ editable }: { editable: boolean }) {
  const { t } = useI18n();
  const workspaceId = useWorkspaceId();
  const queryClient = useQueryClient();
  const teams = useQuery({ queryKey: qk.teams(workspaceId), queryFn: teamApi.list });

  const [editing, setEditing] = React.useState<Team | 'new' | null>(null);
  const [deleting, setDeleting] = React.useState<Team | null>(null);

  const remove = useMutation({
    mutationFn: (id: string) => teamApi.remove(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] });
      toastSuccess(t('teams.deleted'));
      setDeleting(null);
    },
    onError: (caught) => toastError(caught),
  });

  return (
    <Card
      title={t('teams.title')}
      description={t('teams.hint')}
      action={editable ? (
        <Button size="sm" variant="primary" leadingIcon={<Plus className="h-3.5 w-3.5" />}
                onClick={() => setEditing('new')} data-testid="team-new">
          {t('teams.new')}
        </Button>
      ) : undefined}
    >
      {teams.error ? (
        <ErrorState title={t('common.errorTitle')} message={(teams.error as Error).message}
                    error={teams.error} onRetry={() => teams.refetch()} />
      ) : teams.isLoading ? (
        <Spinner label={t('common.loading')} />
      ) : (teams.data ?? []).length === 0 ? (
        <EmptyState compact icon={UsersRound} title={t('teams.empty')}
                    description={t('teams.emptyHint')} />
      ) : (
        <ul className="divide-y divide-[rgb(var(--border-line))] rounded-lg border border-[rgb(var(--border-strong))]">
          {(teams.data ?? []).map((team) => (
            <li key={team.id} className="flex flex-wrap items-start justify-between gap-2 p-3"
                data-testid={`team-${team.name}`}>
              <div className="min-w-0">
                <p className="flex items-center gap-1.5 text-caption font-strong text-text-primary">
                  {team.name}
                  <Badge variant="subtle" size="xs">
                    {t('access.memberCount', { count: team.members.length })}
                  </Badge>
                </p>
                {team.description && (
                  <p className="mt-0.5 text-tiny text-text-tertiary">{team.description}</p>
                )}
                {team.members.length > 0 && (
                  <p className="mt-1 truncate text-tiny text-text-secondary">
                    {team.members.map((m) => m.full_name || m.email).join(', ')}
                  </p>
                )}
              </div>
              {editable && (
                <div className="flex flex-shrink-0 items-center gap-1">
                  <Button size="xs" variant="ghost" onClick={() => setEditing(team)}
                          leadingIcon={<Pencil className="h-3.5 w-3.5" />}>
                    {t('common.edit')}
                  </Button>
                  <Button size="xs" variant="ghost" onClick={() => setDeleting(team)}
                          aria-label={t('common.delete')}
                          leadingIcon={<Trash2 className="h-3.5 w-3.5" />}>
                    {t('common.delete')}
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      {editing && (
        <TeamDialog team={editing === 'new' ? null : editing} onClose={() => setEditing(null)} />
      )}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && remove.mutate(deleting.id)}
        title={t('teams.deleteTitle')}
        message={t('teams.deleteBody', { name: deleting?.name ?? '' })}
        confirmLabel={t('common.delete')}
        destructive
        loading={remove.isPending}
      />
    </Card>
  );
}

function TeamDialog({ team, onClose }: { team: Team | null; onClose: () => void }) {
  const { t } = useI18n();
  const workspaceId = useWorkspaceId();
  const queryClient = useQueryClient();
  const members = useQuery({ queryKey: qk.members(workspaceId), queryFn: workspaceApi.members });

  const [name, setName] = React.useState(team?.name ?? '');
  const [description, setDescription] = React.useState(team?.description ?? '');
  const [userIds, setUserIds] = React.useState<string[]>(
    team?.members.map((m) => m.user_id) ?? []);

  const save = useMutation({
    mutationFn: async () => {
      const body = { name: name.trim(), description: description.trim() || null };
      const saved = team ? await teamApi.update(team.id, body) : await teamApi.create(body);
      return teamApi.setMembers(saved.id, userIds);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] });
      toastSuccess(t('teams.saved'));
      onClose();
    },
    // A 409 NAME_TAKEN carries its own message.
    onError: (caught) => toastError(caught),
  });

  const toggle = (userId: string, on: boolean) =>
    setUserIds((prev) => (on ? [...prev, userId] : prev.filter((id) => id !== userId)));

  return (
    <Modal
      open
      onClose={onClose}
      title={team ? t('teams.editTitle') : t('teams.new')}
      footer={(
        <>
          <Button variant="ghost" size="sm" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button variant="primary" size="sm" loading={save.isPending}
                  disabled={!name.trim()} onClick={() => save.mutate()} data-testid="team-save">
            {t('common.save')}
          </Button>
        </>
      )}
    >
      <div className="space-y-3">
        <div>
          <Label htmlFor="team-name" required>{t('teams.name')}</Label>
          <Input id="team-name" value={name} onChange={(event) => setName(event.target.value)} />
        </div>
        <div>
          <Label htmlFor="team-description">{t('teams.description')}</Label>
          <Textarea id="team-description" rows={2} value={description}
                    onChange={(event) => setDescription(event.target.value)} />
        </div>
        <div>
          <Label>{t('teams.members')}</Label>
          {members.error ? (
            <ErrorState title={t('common.errorTitle')} message={(members.error as Error).message}
                        error={members.error} onRetry={() => members.refetch()} />
          ) : members.isLoading ? (
            <Spinner label={t('common.loading')} />
          ) : (members.data ?? []).length === 0 ? (
            <EmptyState compact title={t('teams.noMembers')} />
          ) : (
            <div className="max-h-64 space-y-1.5 overflow-y-auto rounded-lg border border-[rgb(var(--border-strong))] p-2">
              {(members.data ?? []).map((m) => (
                <Checkbox
                  key={m.user_id}
                  checked={userIds.includes(m.user_id)}
                  onChange={(on) => toggle(m.user_id, on)}
                  label={(
                    <span>
                      {m.full_name}{' '}
                      <span className="text-text-tertiary">{m.email}</span>
                    </span>
                  )}
                  aria-label={m.full_name || m.email}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </Modal>
  );
}

// ── projects ───────────────────────────────────────────────────────────────

function ProjectsCard({ editable }: { editable: boolean }) {
  const { t } = useI18n();
  const workspaceId = useWorkspaceId();
  const queryClient = useQueryClient();
  const projects = useQuery({ queryKey: qk.projects(workspaceId), queryFn: projectApi.list });

  const [editing, setEditing] = React.useState<Project | 'new' | null>(null);
  const [deleting, setDeleting] = React.useState<Project | null>(null);
  const [sharing, setSharing] = React.useState<Project | null>(null);

  const remove = useMutation({
    mutationFn: (id: string) => projectApi.remove(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] });
      toastSuccess(t('projects.deleted'));
      setDeleting(null);
    },
    onError: (caught) => toastError(caught),
  });

  return (
    <Card
      title={t('projects.title')}
      description={t('projects.hint')}
      action={editable ? (
        <Button size="sm" variant="primary" leadingIcon={<Plus className="h-3.5 w-3.5" />}
                onClick={() => setEditing('new')} data-testid="project-new">
          {t('projects.new')}
        </Button>
      ) : undefined}
    >
      {projects.error ? (
        <ErrorState title={t('common.errorTitle')} message={(projects.error as Error).message}
                    error={projects.error} onRetry={() => projects.refetch()} />
      ) : projects.isLoading ? (
        <Spinner label={t('common.loading')} />
      ) : (projects.data ?? []).length === 0 ? (
        <EmptyState compact icon={FolderOpen} title={t('projects.empty')}
                    description={t('projects.emptyHint')} />
      ) : (
        <ul className="divide-y divide-[rgb(var(--border-line))] rounded-lg border border-[rgb(var(--border-strong))]">
          {(projects.data ?? []).map((project) => (
            <li key={project.id} className="flex flex-wrap items-start justify-between gap-2 p-3"
                data-testid={`project-${project.name}`}>
              <div className="min-w-0">
                <p className="text-caption font-strong text-text-primary">{project.name}</p>
                {project.description && (
                  <p className="mt-0.5 text-tiny text-text-tertiary">{project.description}</p>
                )}
                <div className="mt-1.5 flex flex-wrap gap-1">
                  <Badge variant="subtle" size="xs">
                    {t('projects.countSources', { count: project.counts.SOURCE ?? 0 })}
                  </Badge>
                  <Badge variant="subtle" size="xs">
                    {t('projects.countDestinations', { count: project.counts.DESTINATION ?? 0 })}
                  </Badge>
                  <Badge variant="subtle" size="xs">
                    {t('projects.countPipelines', { count: project.counts.PIPELINE ?? 0 })}
                  </Badge>
                </div>
              </div>
              <div className="flex flex-shrink-0 items-center gap-1">
                <Button size="xs" variant="ghost" onClick={() => setSharing(project)}
                        leadingIcon={<Share2 className="h-3.5 w-3.5" />}>
                  {t('access.share')}
                </Button>
                {editable && (
                  <>
                    <Button size="xs" variant="ghost" onClick={() => setEditing(project)}
                            leadingIcon={<Pencil className="h-3.5 w-3.5" />}>
                      {t('common.edit')}
                    </Button>
                    <Button size="xs" variant="ghost" onClick={() => setDeleting(project)}
                            aria-label={t('common.delete')}
                            leadingIcon={<Trash2 className="h-3.5 w-3.5" />}>
                      {t('common.delete')}
                    </Button>
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {editing && (
        <ProjectDialog project={editing === 'new' ? null : editing}
                       onClose={() => setEditing(null)} />
      )}
      {sharing && (
        <ShareDialog open onClose={() => setSharing(null)} resourceType="PROJECT"
                     resourceId={sharing.id} resourceName={sharing.name} />
      )}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && remove.mutate(deleting.id)}
        title={t('projects.deleteTitle')}
        message={t('projects.deleteBody', { name: deleting?.name ?? '' })}
        confirmLabel={t('common.delete')}
        destructive
        loading={remove.isPending}
      />
    </Card>
  );
}

function ProjectDialog({ project, onClose }: { project: Project | null; onClose: () => void }) {
  const { t } = useI18n();
  const workspaceId = useWorkspaceId();
  const queryClient = useQueryClient();
  const [name, setName] = React.useState(project?.name ?? '');
  const [description, setDescription] = React.useState(project?.description ?? '');

  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: description.trim() || null };
      return project ? projectApi.update(project.id, body) : projectApi.create(body);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] });
      toastSuccess(t('projects.saved'));
      onClose();
    },
    onError: (caught) => toastError(caught),
  });

  return (
    <Modal
      open
      onClose={onClose}
      title={project ? t('projects.editTitle') : t('projects.new')}
      footer={(
        <>
          <Button variant="ghost" size="sm" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button variant="primary" size="sm" loading={save.isPending}
                  disabled={!name.trim()} onClick={() => save.mutate()} data-testid="project-save">
            {t('common.save')}
          </Button>
        </>
      )}
    >
      <div className="space-y-3">
        <div>
          <Label htmlFor="project-name" required>{t('projects.name')}</Label>
          <Input id="project-name" value={name} onChange={(event) => setName(event.target.value)} />
        </div>
        <div>
          <Label htmlFor="project-description">{t('projects.description')}</Label>
          <Textarea id="project-description" rows={2} value={description}
                    onChange={(event) => setDescription(event.target.value)} />
        </div>
      </div>
    </Modal>
  );
}
