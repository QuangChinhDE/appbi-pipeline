'use client';

import * as React from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, Pencil, Plus, Send, Trash2 } from 'lucide-react';

import { opsApi } from '@/lib/api';
import { qk } from '@/lib/queryKeys';
import type { AlertPolicy, NotificationChannel, NotificationChannelWrite } from '@/lib/types';
import { useWorkspaceId } from '@/hooks/use-current-user';
import { usePermissions } from '@/hooks/use-permissions';
import { toastError, toastSuccess } from '@/hooks/use-toast';
import { useI18n } from '@/providers/LanguageProvider';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/Button';
import { Input, Label, Select, Toggle } from '@/components/ui/Input';
import { Modal } from '@/components/ui/Modal';
import { Card } from '@/components/layout/PageLayout';
import { EmptyState, ErrorState, TableSkeleton } from '@/components/ui/Feedback';

const MODES = ['IMMEDIATE', 'CONFIRM', 'OFF'] as const;
const SEVERITIES = ['INFO', 'WARNING', 'ERROR', 'CRITICAL'] as const;

/** Format an ISO instant in the reader's locale as `HH:MM dd/mm/yyyy`. */
function formatWhen(iso: string, locale: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(locale === 'vi' ? 'vi-VN' : 'en-GB', {
    hour: '2-digit', minute: '2-digit',
    day: '2-digit', month: '2-digit', year: 'numeric',
  });
}

export function DeliveryPanel() {
  const { t } = useI18n();
  const workspaceId = useWorkspaceId();
  const queryClient = useQueryClient();
  const { can } = usePermissions();
  const canEdit = can('alerts', 'edit');

  const policies = useQuery({
    queryKey: qk.alertPolicies(workspaceId),
    queryFn: opsApi.alertPolicies,
  });
  const channels = useQuery({
    queryKey: qk.notificationChannels(workspaceId),
    queryFn: opsApi.channels,
  });

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] });

  const setPolicy = useMutation({
    mutationFn: ({ cls, mode, enabled }: { cls: string; mode: string; enabled: boolean }) =>
      opsApi.setPolicy(cls, { delivery_mode: mode, enabled }),
    onSuccess: () => { toastSuccess(t('alerts.delivery.policySaved')); invalidate(); },
    onError: (caught) => toastError(caught),
  });

  return (
    <div className="space-y-6">
      {/* ── policy by error class ───────────────────────────────── */}
      <section>
        <h3 className="text-caption font-strong text-text-primary">
          {t('alerts.delivery.policyTitle')}
        </h3>
        <p className="mt-0.5 mb-3 text-tiny text-text-tertiary">
          {t('alerts.delivery.policyDesc')}
        </p>
        {policies.error ? (
          <ErrorState title={t('common.errorTitle')} message={(policies.error as Error).message}
                      error={policies.error} onRetry={() => policies.refetch()} />
        ) : policies.isLoading ? (
          <TableSkeleton rows={6} columns={2} />
        ) : (
          <Card padded={false}>
            <ul className="divide-y divide-[rgb(var(--border-line))]">
              {(policies.data ?? []).map((policy) => (
                <PolicyRow
                  key={policy.alert_class}
                  policy={policy}
                  disabled={!canEdit || setPolicy.isPending}
                  onPick={(mode) =>
                    setPolicy.mutate({
                      cls: policy.alert_class,
                      mode,
                      enabled: mode !== 'OFF',
                    })}
                />
              ))}
            </ul>
          </Card>
        )}
      </section>

      {/* ── outbound channels ───────────────────────────────────── */}
      <ChannelsSection
        channels={channels.data ?? []}
        loading={channels.isLoading}
        error={channels.error}
        onRetry={() => channels.refetch()}
        onChanged={invalidate}
      />
    </div>
  );
}

function PolicyRow({
  policy, disabled, onPick,
}: {
  policy: AlertPolicy;
  disabled: boolean;
  onPick: (mode: string) => void;
}) {
  const { t } = useI18n();
  const active = policy.enabled ? policy.delivery_mode : 'OFF';
  return (
    <li className="flex items-center justify-between gap-4 px-4 py-3">
      <div className="min-w-0">
        <p className="text-caption font-emphasis text-text-primary">
          {t(`alerts.class.${policy.alert_class}`)}
        </p>
        <p className="mt-0.5 text-tiny text-text-tertiary">
          {t(`alerts.classDesc.${policy.alert_class}`)}
        </p>
      </div>
      <div className="flex flex-shrink-0 overflow-hidden rounded-md border border-[rgb(var(--border-strong))]">
        {MODES.map((mode) => (
          <button
            key={mode}
            type="button"
            disabled={disabled}
            onClick={() => onPick(mode)}
            className={cn(
              'px-2.5 py-1 text-tiny transition-colors disabled:opacity-50',
              active === mode
                ? 'bg-brand text-white'
                : 'bg-surface-1 text-text-secondary hover:bg-surface-2',
            )}
          >
            {t(`alerts.mode.${mode}`)}
          </button>
        ))}
      </div>
    </li>
  );
}

function ChannelsSection({
  channels, loading, error, onRetry, onChanged,
}: {
  channels: NotificationChannel[];
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  onChanged: () => void;
}) {
  const { t, locale } = useI18n();
  const { can } = usePermissions();
  const [adding, setAdding] = React.useState(false);
  const [editing, setEditing] = React.useState<NotificationChannel | null>(null);

  const del = useMutation({
    mutationFn: (id: string) => opsApi.deleteChannel(id),
    onSuccess: () => { toastSuccess(t('alerts.delivery.channelDeleted')); onChanged(); },
    onError: (caught) => toastError(caught),
  });
  const test = useMutation({
    mutationFn: (id: string) => opsApi.testChannel(id),
    onSuccess: () => toastSuccess(t('alerts.delivery.testSent')),
    onError: (caught) => toastError(caught),
  });
  const toggle = useMutation({
    mutationFn: ({ ch, enabled }: { ch: NotificationChannel; enabled: boolean }) =>
      opsApi.updateChannel(ch.id, {
        name: ch.name, min_severity: ch.min_severity,
        send_recovery: ch.send_recovery, enabled,
      }),
    onSuccess: onChanged,
    onError: (caught) => toastError(caught),
  });

  // One mutation instance serves every row, so `isPending` alone would spin the
  // button on *every* channel at once -- which read as "nothing happened on the
  // one I clicked". Gate the busy state on the id the mutation is actually
  // running for.
  const testingId = test.isPending ? test.variables : null;
  const deletingId = del.isPending ? del.variables : null;
  const togglingId = toggle.isPending ? toggle.variables?.ch.id : null;

  return (
    <section>
      <div className="mb-3 flex items-start justify-between gap-4">
        <div>
          <h3 className="text-caption font-strong text-text-primary">
            {t('alerts.delivery.channelsTitle')}
          </h3>
          <p className="mt-0.5 text-tiny text-text-tertiary">
            {t('alerts.delivery.channelsDesc')}
          </p>
        </div>
        {can('alerts', 'create') && (
          <Button size="xs" variant="secondary"
                  leadingIcon={<Plus className="h-3.5 w-3.5" />}
                  onClick={() => setAdding(true)}>
            {t('alerts.delivery.addWebhook')}
          </Button>
        )}
      </div>

      {error ? (
        <ErrorState title={t('common.errorTitle')} message={(error as Error).message}
                    error={error} onRetry={onRetry} />
      ) : loading ? (
        <TableSkeleton rows={2} columns={3} />
      ) : channels.length === 0 ? (
        <Card><EmptyState icon={Send} title={t('alerts.delivery.noChannels')}
                          description={t('alerts.delivery.noChannelsBody')} compact /></Card>
      ) : (
        <Card padded={false}>
          <ul className="divide-y divide-[rgb(var(--border-line))]">
            {channels.map((ch) => (
              <li key={ch.id} className="flex items-center justify-between gap-4 px-4 py-3">
                <div className="min-w-0">
                  <p className="text-caption font-emphasis text-text-primary">{ch.name}</p>
                  <p className="mt-0.5 text-tiny text-text-tertiary">
                    {t('alerts.delivery.minSeverity')}: {t(`alerts.severity.${ch.min_severity}`)}
                    {ch.send_recovery && ` · ${t('alerts.delivery.sendRecovery')}`}
                  </p>
                  {ch.last_error ? (
                    <p className="mt-0.5 text-tiny text-danger">
                      {t('alerts.delivery.lastError')}: {ch.last_error}
                    </p>
                  ) : ch.last_delivery_at ? (
                    <p className="mt-0.5 flex items-center gap-1 text-tiny text-success">
                      <CheckCircle2 className="h-3 w-3 flex-shrink-0" aria-hidden />
                      {t('alerts.delivery.lastSent')}: {formatWhen(ch.last_delivery_at, locale)}
                    </p>
                  ) : null}
                </div>
                <div className="flex flex-shrink-0 items-center gap-2">
                  {can('alerts', 'operate') && (
                    <Button size="xs" variant="ghost" loading={testingId === ch.id}
                            onClick={() => test.mutate(ch.id)}>
                      {t('alerts.delivery.test')}
                    </Button>
                  )}
                  {can('alerts', 'edit') && (
                    <Button size="xs" variant="ghost"
                            onClick={() => setEditing(ch)}
                            aria-label={t('common.edit')}>
                      <Pencil className="h-3.5 w-3.5 text-text-tertiary" />
                    </Button>
                  )}
                  <Toggle
                    checked={ch.enabled}
                    disabled={!can('alerts', 'edit') || togglingId === ch.id}
                    onChange={(enabled) => toggle.mutate({ ch, enabled })}
                    hideLabel
                    label={ch.name}
                  />
                  {can('alerts', 'delete') && (
                    <Button size="xs" variant="ghost" loading={deletingId === ch.id}
                            onClick={() => del.mutate(ch.id)}
                            aria-label={t('common.delete')}>
                      <Trash2 className="h-3.5 w-3.5 text-text-tertiary" />
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {adding && <ChannelForm onClose={() => setAdding(false)} onSaved={onChanged} />}
      {editing && (
        <ChannelForm channel={editing} onClose={() => setEditing(null)} onSaved={onChanged} />
      )}
    </section>
  );
}

function ChannelForm({
  channel, onClose, onSaved,
}: {
  channel?: NotificationChannel;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useI18n();
  const isEdit = channel != null;
  const [form, setForm] = React.useState<NotificationChannelWrite>({
    name: channel?.name ?? '',
    // The URL is a secret and is never echoed back, so on edit it starts blank
    // and an empty value means "keep the stored one".
    url: '',
    min_severity: channel?.min_severity ?? 'ERROR',
    send_recovery: channel?.send_recovery ?? true,
    enabled: channel?.enabled ?? true,
  });

  const save = useMutation({
    mutationFn: (body: NotificationChannelWrite) =>
      isEdit ? opsApi.updateChannel(channel!.id, body) : opsApi.createChannel(body),
    onSuccess: () => { toastSuccess(t('alerts.delivery.channelSaved')); onSaved(); onClose(); },
    onError: (caught) => toastError(caught),
  });

  // On create the URL is required; on edit it is optional (blank keeps it).
  const valid = form.name.trim().length > 0
    && (isEdit || (form.url ?? '').trim().length > 0);

  return (
    <Modal open onClose={onClose}
           title={isEdit ? t('alerts.delivery.editWebhook') : t('alerts.delivery.addWebhook')}>
      <div className="space-y-4">
        <div>
          <Label htmlFor="ch-name" required>{t('alerts.delivery.name')}</Label>
          <Input id="ch-name" value={form.name}
                 onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </div>
        <div>
          <Label htmlFor="ch-url" required={!isEdit}>{t('alerts.delivery.url')}</Label>
          <Input id="ch-url" value={form.url ?? ''}
                 placeholder={isEdit ? '••••••••••••••••••••' : 'https://platform.base.vn/webhook/…'}
                 onChange={(e) => setForm({ ...form, url: e.target.value })} />
          {isEdit && (
            <p className="mt-1 text-tiny text-text-tertiary">{t('alerts.delivery.urlStored')}</p>
          )}
        </div>
        <div>
          <Label htmlFor="ch-sev">{t('alerts.delivery.minSeverity')}</Label>
          <Select id="ch-sev" value={form.min_severity}
                  onChange={(e) => setForm({ ...form, min_severity: e.target.value })}>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>{t(`alerts.severity.${s}`)}</option>
            ))}
          </Select>
        </div>
        <Toggle
          checked={form.send_recovery}
          onChange={(send_recovery) => setForm({ ...form, send_recovery })}
          label={t('alerts.delivery.sendRecovery')}
        />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onClick={onClose}>{t('alerts.delivery.cancel')}</Button>
          <Button variant="primary" disabled={!valid} loading={save.isPending}
                  onClick={() => save.mutate(form)}>
            {isEdit ? t('alerts.delivery.save') : t('alerts.delivery.add')}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
