'use client';

/**
 * Everybody, and everywhere they can reach.
 *
 * A workspace's member list answers "who is in here". The organisation's
 * member list answers "who is in the organisation". Neither answers "where can
 * this person go" — which is the question actually asked when somebody changes
 * team, or leaves, and answering it meant opening every workspace in turn.
 *
 * So the grid is the page: one row per person, one column per workspace, and
 * the cell is the seat -- the module actions held there, summarised. Editing
 * happens on the person page, where each scope is shown in full. No role is
 * chosen anywhere: authority is the actions granted.
 */

import * as React from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { ShieldCheck, UserPlus } from 'lucide-react';

import { authApi, organizationApi } from '@/lib/api';
import { cn } from '@/lib/utils';
import { useCurrentUser } from '@/hooks/use-current-user';
import { useI18n } from '@/providers/LanguageProvider';
import { Badge } from '@/components/ui/Badge';
import { Input } from '@/components/ui/Input';
import { EmptyState, ErrorState, TableSkeleton } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Card } from '@/components/layout/PageLayout';
import { AddPersonDialog } from '@/components/settings/AddPersonDialog';
import { SeatSummary, useOrgActionLabel } from '@/components/settings/AccessParts';
import type { WorkspaceSeat } from '@/lib/types';

export default function AdminPeoplePage() {
  const { t } = useI18n();
  const orgLabel = useOrgActionLabel();
  const { data: me } = useCurrentUser();
  const [filter, setFilter] = React.useState('');
  const [adding, setAdding] = React.useState(false);

  // Whether an invited account can sign in without a password at all.
  const authConfig = useQuery({
    queryKey: ['auth-config'],
    queryFn: authApi.config,
    staleTime: Infinity,
    retry: false,
  });

  const people = useQuery({
    queryKey: ['org-people'],
    queryFn: organizationApi.people,
  });

  if (people.error) {
    return (
      <ErrorState
        title={t('common.errorTitle')}
        message={(people.error as Error).message}
        onRetry={() => people.refetch()}
      />
    );
  }

  const workspaces = people.data?.workspaces ?? [];
  const needle = filter.trim().toLowerCase();
  const rows = (people.data?.people ?? []).filter((person) =>
    !needle
    || person.full_name.toLowerCase().includes(needle)
    || person.email.toLowerCase().includes(needle));

  // A seat carries the membership id the endpoints address, so a cell edit
  // needs no extra lookup. Indexed once here rather than searched on every
  // cell render -- a grid of forty people by eight workspaces renders 320 of
  // them.
  const seatIndex = new Map<string, WorkspaceSeat>();
  for (const person of people.data?.people ?? []) {
    for (const seat of person.seats) {
      seatIndex.set(`${person.user_id}:${seat.workspace_id}`, seat);
    }
  }

  return (
    <div className="space-y-4">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h1 className="text-h3 font-strong text-text-primary">{t('admin.peopleTitle')}</h1>
          <p className="mt-1 max-w-2xl text-caption text-text-tertiary">
            {t('admin.peopleSubtitle')}
          </p>
        </div>
        {/* Onboarding starts with a person, not with a workspace. It used to
            start with picking a workspace, which is the wrong end of the
            sentence an administrator is actually saying. */}
        <Button variant="primary" onClick={() => setAdding(true)}
                leadingIcon={<UserPlus className="h-3.5 w-3.5" />}>
          {t('admin.addPerson')}
        </Button>
      </header>

      <div className="w-full lg:max-w-xs">
        <Input
          size="sm"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          placeholder={t('admin.findPerson')}
          aria-label={t('admin.findPerson')}
        />
      </div>

      <Card padded={false}>
        {people.isLoading ? (
          <TableSkeleton rows={5} columns={4} />
        ) : rows.length === 0 ? (
          <EmptyState title={t('admin.nobodyFound')} compact />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left">
              <thead>
                <tr className="border-b border-[rgb(var(--border-line))] bg-surface-2 text-tiny uppercase tracking-[0.08em] text-text-quaternary">
                  <th scope="col" className="min-w-[220px] px-4 py-2.5 font-emphasis">
                    {t('settings.colUser')}
                  </th>
                  <th scope="col" className="w-44 px-3 py-2.5 font-emphasis">
                    {t('access.scope.org')}
                  </th>
                  {workspaces.map((workspace) => (
                    <th key={workspace.id} scope="col"
                        className="w-48 px-3 py-2.5 font-emphasis">
                      <Link
                        href={`/admin/workspaces/${workspace.id}`}
                        className="block truncate hover:text-brand"
                        title={workspace.name}
                      >
                        {workspace.name}
                      </Link>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-[rgb(var(--border-line))]">
                {rows.map((person) => {
                  const isMe = person.user_id === me?.id;
                  return (
                    <tr key={person.user_id} className="align-top">
                      <td className="px-4 py-2.5">
                        <span className="flex flex-wrap items-center gap-1.5">
                          <Link
                            href={`/admin/people/${person.user_id}`}
                            className="text-caption font-emphasis text-text-primary hover:text-brand"
                          >
                            {person.full_name}
                          </Link>
                          {isMe && (
                            <Badge variant="subtle" size="xs">{t('settings.you')}</Badge>
                          )}
                          {!person.is_active && (
                            <Badge variant="warning" size="xs">{t('admin.disabled')}</Badge>
                          )}
                          {person.auth_provider !== 'password' && (
                            <Badge variant="neutral" size="xs">Google</Badge>
                          )}
                        </span>
                        <span className="block text-tiny text-text-quaternary">
                          {person.email}
                        </span>
                      </td>

                      <td className="px-3 py-2.5">
                        {person.org_actions === null ? (
                          <span className="text-tiny text-text-quaternary">
                            {t('admin.notInOrg')}
                          </span>
                        ) : (
                          <span className="flex flex-wrap gap-1">
                            {person.org_actions.filter((a) => a !== 'view').length === 0 ? (
                              <Badge variant="neutral" size="xs">{orgLabel('view')}</Badge>
                            ) : person.org_actions.filter((a) => a !== 'view').map((a) => (
                              <Badge key={a} variant="subtle" size="xs">{orgLabel(a)}</Badge>
                            ))}
                          </span>
                        )}
                      </td>

                      {workspaces.map((workspace) => {
                        const seat = seatIndex.get(`${person.user_id}:${workspace.id}`);
                        return (
                          <td key={workspace.id} className="px-3 py-2.5">
                            {seat ? (
                              <Link href={`/admin/people/${person.user_id}`}
                                    className="block rounded hover:bg-surface-2"
                                    aria-label={t('admin.seatFor', {
                                      name: person.full_name, workspace: workspace.name,
                                    })}>
                                <SeatSummary map={seat.permissions} total={10} />
                              </Link>
                            ) : (
                              <span className="text-tiny text-text-quaternary">
                                {t('admin.noSeat')}
                              </span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <p className="flex items-start gap-2 text-tiny leading-relaxed text-text-quaternary">
        <ShieldCheck className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
        <span className={cn('max-w-3xl')}>{t('admin.peopleFootnote')}</span>
      </p>

      <AddPersonDialog
        open={adding}
        onClose={() => setAdding(false)}
        workspaces={workspaces}
        people={people.data?.people ?? []}
        googleAvailable={Boolean(authConfig.data?.google)}
      />
    </div>
  );
}
