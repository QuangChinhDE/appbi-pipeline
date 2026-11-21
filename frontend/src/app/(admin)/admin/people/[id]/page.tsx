'use client';

/**
 * One person, as User x Scope x Resource x Action.
 *
 *   Organisation -- which organisation actions they hold
 *   Workspace    -- per workspace, which module actions (or no seat)
 *   Resource     -- per pipeline / source / destination grants they hold
 *
 * No role is chosen anywhere. A template can fill a workspace's checkboxes in
 * one click, and then the checkboxes are the answer.
 */

import * as React from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Copy, Lock, Plus, SlidersHorizontal, UserMinus, X } from 'lucide-react';

import { organizationApi } from '@/lib/api';
import { useCurrentUser } from '@/hooks/use-current-user';
import { toastError, toastSuccess } from '@/hooks/use-toast';
import { useI18n } from '@/providers/LanguageProvider';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Input, Label, Select } from '@/components/ui/Input';
import { ConfirmDialog, Modal } from '@/components/ui/Modal';
import { CardSkeleton, EmptyState, ErrorState } from '@/components/ui/Feedback';
import { Card } from '@/components/layout/PageLayout';
import { PermissionEditor } from '@/components/settings/PermissionEditor';
import {
  OrgActionsEditor, SeatSummary, TemplateSelect,
} from '@/components/settings/AccessParts';
import type { AccessChange, PermissionMap } from '@/lib/types';

export default function AdminPersonPage() {
  const { t, tf } = useI18n();
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const queryClient = useQueryClient();
  const { data: me } = useCurrentUser();

  const userId = params.id;
  const isMe = userId === me?.id;

  const person = useQuery({
    queryKey: ['org-person', userId],
    queryFn: () => organizationApi.person(userId),
  });
  const everybody = useQuery({ queryKey: ['org-people'], queryFn: organizationApi.people });
  const catalog = useQuery({
    queryKey: ['permission-catalog'],
    queryFn: organizationApi.permissionCatalog,
    staleTime: 10 * 60 * 1000,
  });
  const grants = useQuery({
    queryKey: ['org-person-grants', userId],
    queryFn: () => organizationApi.resourceGrants(userId),
  });

  const [copyFrom, setCopyFrom] = React.useState('');
  const [copyOpen, setCopyOpen] = React.useState(false);
  const [offboarding, setOffboarding] = React.useState(false);
  const [report, setReport] = React.useState<AccessChange[] | null>(null);
  const [tuning, setTuning] = React.useState<{
    workspaceId: string; membershipId: string | null; name: string;
  } | null>(null);
  const [draft, setDraft] = React.useState<PermissionMap>({});
  const [removing, setRemoving] = React.useState<{ workspaceId: string; memberId: string;
    name: string } | null>(null);
  const [orgDraft, setOrgDraft] = React.useState<string[] | null>(null);
  const [grantFilter, setGrantFilter] = React.useState('');

  const invalidate = () => {
    for (const key of [['org-person', userId], ['org-people'], ['org-overview'],
                       ['org-workspaces'], ['org-person-grants', userId]]) {
      queryClient.invalidateQueries({ queryKey: key });
    }
  };

  const saveSeat = useMutation({
    mutationFn: async () => {
      if (tuning!.membershipId) {
        await organizationApi.updateWorkspaceMember(
          tuning!.workspaceId, tuning!.membershipId, { permissions: draft });
        return;
      }
      await organizationApi.addWorkspaceMember(tuning!.workspaceId, {
        email: person.data!.email, full_name: person.data!.full_name, permissions: draft,
      });
    },
    onSuccess: () => { invalidate(); setTuning(null); toastSuccess(t('settings.permissionsUpdated')); },
    onError: (caught) => toastError(caught),
  });

  const removeSeat = useMutation({
    mutationFn: () => organizationApi.removeWorkspaceMember(removing!.workspaceId, removing!.memberId),
    onSuccess: () => { invalidate(); setRemoving(null); toastSuccess(t('admin.seatSaved')); },
    onError: (caught) => { setRemoving(null); toastError(caught); },
  });

  const saveOrg = useMutation({
    mutationFn: () => organizationApi.updateOrgActions(person.data!.org_membership_id!, orgDraft!),
    onSuccess: () => { invalidate(); setOrgDraft(null); toastSuccess(t('access.saved')); },
    onError: (caught) => toastError(caught),
  });

  const copy = useMutation({
    mutationFn: () => organizationApi.copyAccess(userId, { from_user_id: copyFrom, mode: 'match' }),
    onSuccess: (result) => {
      invalidate();
      setCopyOpen(false);
      setCopyFrom('');
      setReport(result.changes);
      toastSuccess(t('admin.accessCopied', { n: result.changes.length }));
    },
    onError: (caught) => toastError(caught),
  });

  const offboard = useMutation({
    mutationFn: () => organizationApi.offboard(userId),
    onSuccess: (result) => {
      invalidate();
      setOffboarding(false);
      toastSuccess(result.account_deactivated
        ? t('admin.offboardedAndLocked', { n: result.changes.length })
        : t('admin.offboarded', { n: result.changes.length }));
      router.push('/admin/people');
    },
    onError: (caught) => { setOffboarding(false); toastError(caught); },
  });

  if (person.error) {
    return (
      <ErrorState title={t('common.errorTitle')} message={(person.error as Error).message}
                  onRetry={() => person.refetch()} />
    );
  }
  if (person.isLoading || !person.data) return <CardSkeleton count={3} />;

  const data = person.data;
  const workspaces = everybody.data?.workspaces ?? [];
  const models = (everybody.data?.people ?? [])
    .filter((candidate) => candidate.user_id !== userId && candidate.seats.length > 0);
  const moduleCount = catalog.data?.modules.length ?? 10;
  const myOrg = new Set(me?.organization_permissions ?? []);
  const orgValue = orgDraft ?? data.org_actions ?? [];
  const needle = grantFilter.trim().toLowerCase();
  const visibleGrants = (grants.data ?? []).filter((g) => !needle
    || g.resource_name.toLowerCase().includes(needle)
    || g.workspace_name.toLowerCase().includes(needle)
    || g.resource_type.toLowerCase().includes(needle)
    || g.effective_actions.some((a) => a.includes(needle)));

  return (
    <div className="space-y-4">
      <Link href="/admin/people"
            className="-ml-1 inline-flex items-center gap-1 rounded px-1 py-1 text-caption text-text-tertiary transition-colors hover:text-text-primary">
        <ArrowLeft className="h-3.5 w-3.5" />
        {t('admin.people')}
      </Link>

      <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h1 className="flex flex-wrap items-center gap-2 text-h3 font-strong text-text-primary">
            {data.full_name}
            {isMe && <Badge variant="subtle" size="sm">{t('settings.you')}</Badge>}
            {!data.is_active && <Badge variant="warning" size="sm">{t('admin.disabled')}</Badge>}
          </h1>
          <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-caption text-text-tertiary">
            <span>{data.email}</span>
            {data.auth_provider !== 'password' && <Badge variant="neutral" size="xs">Google</Badge>}
          </p>
        </div>
        {!isMe && (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" onClick={() => setCopyOpen(true)}
                    leadingIcon={<Copy className="h-3.5 w-3.5" />}>
              {t('admin.copyAccess')}
            </Button>
            <Button variant="danger" onClick={() => setOffboarding(true)}
                    leadingIcon={<UserMinus className="h-3.5 w-3.5" />}>
              {t('admin.offboard')}
            </Button>
          </div>
        )}
      </header>

      {report && (
        <Card title={t('admin.whatChanged')}>
          <ul className="space-y-1">
            {report.length === 0 ? (
              <li className="text-caption text-text-tertiary">{t('admin.nothingChanged')}</li>
            ) : report.map((change) => (
              <li key={change.workspace_id + change.action}
                  className="flex flex-wrap items-center gap-2 text-caption">
                <Badge size="xs" variant={change.action === 'removed' ? 'danger'
                  : change.action === 'granted' ? 'success' : 'brand'}>
                  {tf([`admin.change.${change.action}`], change.action)}
                </Badge>
                <span className="text-text-primary">{change.workspace_name}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {/* A. Organisation */}
      <Card title={t('access.scope.org')} description={t('access.scope.orgHint')}>
        {data.org_membership_id === null || !catalog.data ? (
          <p className="text-caption text-text-tertiary">{t('admin.notInOrg')}</p>
        ) : (
          <div className="space-y-3">
            <OrgActionsEditor
              actions={catalog.data.org_actions ?? []}
              value={orgValue}
              mine={myOrg}
              disabled={isMe}
              onChange={setOrgDraft}
            />
            {isMe ? (
              <p className="text-tiny text-text-tertiary">{t('access.reason.self')}</p>
            ) : (
              <div className="flex justify-end gap-2">
                <Button size="sm" variant="ghost" disabled={orgDraft === null}
                        onClick={() => setOrgDraft(null)}>{t('common.cancel')}</Button>
                <Button size="sm" variant="primary" disabled={orgDraft === null}
                        loading={saveOrg.isPending} onClick={() => saveOrg.mutate()}>
                  {t('common.save')}
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>

      {/* B + C. Workspaces and their modules */}
      <Card title={t('access.scope.workspace')} description={t('access.scope.workspaceHint')}
            padded={false}>
        {workspaces.length === 0 ? (
          <EmptyState title={t('admin.noWorkspaces')} compact />
        ) : (
          <ul className="divide-y divide-[rgb(var(--border-line))]">
            {workspaces.map((workspace) => {
              const seat = data.seats.find((s) => s.workspace_id === workspace.id);
              return (
                <li key={workspace.id} data-testid={`seat-${workspace.slug}`}
                    className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
                  <span className="min-w-0 flex-1 basis-60">
                    <span className="block truncate text-caption font-emphasis text-text-primary">
                      {workspace.name}
                    </span>
                    {seat
                      ? <SeatSummary map={seat.permissions} total={moduleCount} />
                      : <span className="text-tiny text-text-quaternary">{t('admin.noSeat')}</span>}
                  </span>
                  {!isMe && catalog.data && (
                    <span className="flex items-center gap-1">
                      <Button
                        size="xs"
                        variant={seat ? 'secondary' : 'outline'}
                        leadingIcon={seat ? <SlidersHorizontal className="h-3 w-3" />
                          : <Plus className="h-3 w-3" />}
                        onClick={() => {
                          setTuning({ workspaceId: workspace.id,
                                      membershipId: seat?.membership_id ?? null,
                                      name: workspace.name });
                          setDraft(seat?.permissions ?? {});
                        }}
                      >
                        {seat ? t('settings.editPermissions') : t('access.addSeat')}
                      </Button>
                      {seat && (
                        <Button size="xs" variant="ghost" aria-label={t('access.removeSeat')}
                                leadingIcon={<X className="h-3 w-3" />}
                                onClick={() => setRemoving({ workspaceId: workspace.id,
                                  memberId: seat.membership_id, name: workspace.name })}>
                          {t('access.removeSeat')}
                        </Button>
                      )}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Card>

      {/* D. Resources */}
      <Card title={t('access.scope.resource')} description={t('access.scope.resourceHint')}
            padded={false}>
        <div className="border-b border-[rgb(var(--border-line))] px-4 py-2.5">
          <Input size="sm" className="max-w-xs" value={grantFilter}
                 placeholder={t('access.filterGrants')} aria-label={t('access.filterGrants')}
                 onChange={(event) => setGrantFilter(event.target.value)} />
        </div>
        {grants.isLoading ? <CardSkeleton count={1} /> : visibleGrants.length === 0 ? (
          <EmptyState title={t('access.noGrants')} compact />
        ) : (
          <table className="w-full text-left" data-testid="person-grants">
            <thead>
              <tr className="border-b border-[rgb(var(--border-line))] bg-surface-2 text-tiny uppercase tracking-[0.08em] text-text-quaternary">
                <th className="px-4 py-2 font-emphasis">{t('access.colResource')}</th>
                <th className="px-3 py-2 font-emphasis">{t('access.colWorkspace')}</th>
                <th className="px-3 py-2 font-emphasis">{t('access.colActions')}</th>
                <th className="px-3 py-2 font-emphasis">{t('access.expires')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[rgb(var(--border-line))]">
              {visibleGrants.map((g) => (
                <tr key={`${g.workspace_id}:${g.resource_id}`}>
                  <td className="px-4 py-2.5 text-caption">
                    <span className="flex items-center gap-1.5">
                      {g.access_mode === 'restricted' && <Lock className="h-3 w-3 text-text-tertiary" />}
                      <span className="font-emphasis text-text-primary">{g.resource_name}</span>
                      <span className="text-tiny text-text-quaternary">
                        {tf([`module.${g.resource_type.toLowerCase()}s`], g.resource_type)}
                      </span>
                    </span>
                  </td>
                  <td className="px-3 py-2.5 text-caption text-text-secondary">{g.workspace_name}</td>
                  <td className="px-3 py-2.5">
                    <span className="flex flex-wrap gap-1">
                      {g.expired ? <Badge size="xs" variant="danger">{t('access.expired')}</Badge>
                        : g.effective_actions.map((a) => (
                          <Badge key={a} size="xs" variant="subtle">{tf([`perm.action.${a}`], a)}</Badge>
                        ))}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 text-tiny text-text-tertiary">
                    {g.expires_at ? g.expires_at.slice(0, 10) : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <Modal
        open={copyOpen}
        onClose={() => setCopyOpen(false)}
        title={t('admin.copyAccess')}
        description={t('admin.copyAccessBody', { name: data.full_name })}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setCopyOpen(false)}>
              {t('common.cancel')}
            </Button>
            <Button variant="primary" size="sm" loading={copy.isPending}
                    disabled={!copyFrom} onClick={() => copy.mutate()}>
              {t('admin.copyAccess')}
            </Button>
          </>
        }
      >
        <div className="space-y-2">
          <Label htmlFor="copy-from" required>{t('admin.copyFrom')}</Label>
          <Select id="copy-from" value={copyFrom}
                  onChange={(event) => setCopyFrom(event.target.value)}>
            <option value="">{t('admin.pickAPerson')}</option>
            {models.map((candidate) => (
              <option key={candidate.user_id} value={candidate.user_id}>
                {candidate.full_name} — {t('admin.inCount', { n: candidate.seats.length })}
              </option>
            ))}
          </Select>
          <p className="text-tiny leading-relaxed text-text-quaternary">
            {t('admin.copyAccessWarning')}
          </p>
        </div>
      </Modal>

      <Modal
        open={Boolean(tuning)}
        onClose={() => setTuning(null)}
        size="xl"
        title={t('admin.tuneIn', { workspace: tuning?.name ?? '' })}
        description={t('admin.tuneBody', { name: data.full_name })}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setTuning(null)}>
              {t('common.cancel')}
            </Button>
            <Button variant="primary" size="sm" loading={saveSeat.isPending}
                    onClick={() => saveSeat.mutate()} data-testid="seat-save">
              {t('common.save')}
            </Button>
          </>
        }
      >
        {tuning && catalog.data && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-tiny text-text-tertiary">{t('template.hint')}</p>
              <TemplateSelect catalog={catalog.data} className="w-64" onPick={setDraft} />
            </div>
            <PermissionEditor catalog={catalog.data} value={draft} onChange={setDraft} />
          </div>
        )}
      </Modal>

      <ConfirmDialog
        open={Boolean(removing)}
        onClose={() => setRemoving(null)}
        onConfirm={() => removeSeat.mutate()}
        loading={removeSeat.isPending}
        destructive
        title={t('access.removeSeat')}
        confirmLabel={t('access.removeSeat')}
        message={t('access.removeSeatBody', { name: data.full_name,
                                              workspace: removing?.name ?? '' })}
      />

      <ConfirmDialog
        open={offboarding}
        onClose={() => setOffboarding(false)}
        onConfirm={() => offboard.mutate()}
        loading={offboard.isPending}
        destructive
        title={t('admin.offboardTitle', { name: data.full_name })}
        confirmLabel={t('admin.offboard')}
        message={t('admin.offboardBody', { name: data.full_name, n: data.seats.length })}
      />
    </div>
  );
}
