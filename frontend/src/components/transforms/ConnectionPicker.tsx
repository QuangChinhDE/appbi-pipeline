'use client';

/**
 * Choose a warehouse key, or enter a new one.
 *
 * An existing connection is the first and usually only thing offered: each
 * one already knows which system it is, so asking "which system?" first was a
 * question with no new information in it -- and showed an adapter version
 * nobody choosing a warehouse needs. The system is asked only when it is
 * genuinely unknown: when a new connection is being made, or none exists yet.
 */

import * as React from 'react';
import { Check, CircleAlert, KeyRound, Loader2, Plus, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { ApiError, transformApi } from '@/lib/api';
import type { TransformSystem, WarehouseConnection } from '@/lib/types';
import { cn } from '@/lib/utils';
import { useI18n } from '@/providers/LanguageProvider';

interface ConnectionPickerProps {
  systems: TransformSystem[];
  connections: WarehouseConnection[];
  value: string | null;
  onChange: (connectionId: string) => void;
  onCreated: () => void;
  disabled?: boolean;
}

export function ConnectionPicker({
  systems, connections, value, onChange, onCreated, disabled,
}: ConnectionPickerProps) {
  const { t } = useI18n();
  const [system, setSystem] = React.useState<string | null>(
    systems.length === 1 ? systems[0].connector_key : null,
  );
  const [creating, setCreating] = React.useState(false);
  // With nothing to pick from, making one is the only way forward.
  const making = creating || connections.length === 0;
  const labelOf = (key: string) =>
    systems.find((item) => item.connector_key === key)?.label ?? key;

  return (
    <div className="space-y-3">
      {!making && (
        <div>
          <div className="mb-1.5 flex items-center justify-between">
            <p className="text-caption font-emphasis text-text-primary">{t('tf.conn.pick')}</p>
            <Button
              variant="ghost" size="xs" disabled={disabled}
              onClick={() => setCreating(true)}
              leadingIcon={<Plus className="h-3 w-3" />}
            >
              {t('tf.conn.new')}
            </Button>
          </div>
            <ul className="space-y-1">
              {connections.map((connection) => (
                <li key={connection.id}>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => onChange(connection.id)}
                    className={cn(
                      'flex w-full items-center gap-2 rounded-md border px-3 py-2 text-left',
                      value === connection.id
                        ? 'border-brand bg-brand/5'
                        : 'border-[rgb(var(--border-line))] hover:bg-surface-2',
                    )}
                  >
                    <KeyRound className="h-4 w-4 shrink-0 text-text-tertiary" />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-caption font-emphasis text-text-primary">
                        {connection.name}
                      </p>
                      <p className="truncate text-tiny text-text-tertiary">
                        {labelOf(connection.connector_key)}
                        {connection.account ? ` · ${connection.account}` : ''}
                      </p>
                    </div>
                    {connection.verification_status === 'FAILED' && (
                      <CircleAlert
                        className="h-3.5 w-3.5 shrink-0 text-danger"
                        aria-label={t('tf.conn.unusable')}
                      />
                    )}
                    {value === connection.id && (
                      <Check className="h-4 w-4 shrink-0 text-brand" />
                    )}
                  </button>
                </li>
              ))}
            </ul>
        </div>
      )}

      {making && (
        <div className="space-y-3">
          {connections.length === 0 && (
            <p className="rounded-md bg-surface-2 px-3 py-2.5 text-caption text-text-secondary">
              {t('tf.conn.noneYet')}
            </p>
          )}
          {/* Only here is the kind of system an open question. One system:
              nothing to ask. */}
          {systems.length > 1 && (
            <div>
              <p className="mb-1.5 text-caption font-emphasis text-text-primary">
                {t('tf.conn.warehouse')}
              </p>
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {systems.map((item) => (
                  <button
                    key={item.connector_key}
                    type="button"
                    disabled={disabled}
                    onClick={() => setSystem(item.connector_key)}
                    className={cn(
                      'rounded-lg border p-3 text-left text-small font-emphasis text-text-primary transition-colors',
                      'disabled:cursor-not-allowed disabled:opacity-50',
                      system === item.connector_key
                        ? 'border-brand bg-brand/5'
                        : 'border-[rgb(var(--border-line))] hover:bg-surface-2',
                    )}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>
          )}
          {system && (
            <NewConnectionForm
              key={system}
              system={systems.find((item) => item.connector_key === system)!}
              onCancel={connections.length ? () => setCreating(false) : undefined}
              onCreated={(connection) => {
                setCreating(false);
                onCreated();
                onChange(connection.id);
              }}
            />
          )}
        </div>
      )}
    </div>
  );
}

function NewConnectionForm({
  system, onCancel, onCreated,
}: {
  system: TransformSystem;
  /** Absent when there is nothing to go back to. */
  onCancel?: () => void;
  onCreated: (connection: WarehouseConnection) => void;
}) {
  const { t } = useI18n();
  const [method, setMethod] = React.useState(system.auth_methods[0]);
  const [saving, setSaving] = React.useState(false);
  const [fields, setFields] = React.useState<Record<string, string>>({});

  const set = (key: string) => (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
    setFields((current) => ({ ...current, [key]: event.target.value }));

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    try {
      // Checked against the warehouse before it is kept: a connection nobody
      // can use is worse in a list than absent from one, because it looks like
      // a working choice.
      const created = await transformApi.createConnection({
        connector_key: system.connector_key,
        name: fields.name ?? '',
        auth_method: method,
        project_id: fields.project_id,
        dataset_location: fields.dataset_location,
        credentials_json: fields.credentials_json,
        host: fields.host,
        port: fields.port ? Number(fields.port) : undefined,
        database: fields.database,
        username: fields.username,
        password: fields.password,
        ssl_mode: fields.ssl_mode,
      });
      toast.success(t('tf.conn.savedToast', { name: created.name }));
      onCreated(created);
    } catch (error) {
      toast.error(
        error instanceof ApiError ? error.message : t('tf.conn.saveFailed'),
      );
    } finally {
      setSaving(false);
    }
  };

  const isBigQuery = system.connector_key === 'destination-bigquery';

  return (
    <form
      onSubmit={submit}
      className="space-y-2.5 rounded-md border border-[rgb(var(--border-line))] p-3"
    >
      <p className="text-caption font-emphasis text-text-primary">
        {t('tf.conn.newFor', { system: system.label })}
      </p>

      {system.auth_methods.length > 1 && (
        <div className="flex gap-1.5">
          {system.auth_methods.map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setMethod(item)}
              className={cn(
                'rounded-sm px-2 py-1 text-tiny transition-colors',
                method === item
                  ? 'bg-brand text-text-inverse'
                  : 'bg-surface-2 text-text-secondary hover:bg-surface-3',
              )}
            >
              {item === 'service_account' ? t('tf.conn.serviceKey')
                : item === 'oauth' ? t('tf.conn.googleSignIn') : t('tf.conn.password')}
            </button>
          ))}
        </div>
      )}

      <Field label={t('tf.conn.label')}>
        <Input
          value={fields.name ?? ''} onChange={set('name')}
          placeholder={t('tf.conn.analyticsWarehouse')} required size="sm"
        />
      </Field>

      {isBigQuery ? (
        <>
          <Field label="Project ID">
            <Input
              value={fields.project_id ?? ''} onChange={set('project_id')}
              placeholder="my-gcp-project" size="sm"
            />
          </Field>
          <Field label={t('tf.conn.datasetLocation')} hint={t('tf.conn.locationExample')}>
            <Input
              value={fields.dataset_location ?? ''} onChange={set('dataset_location')}
              placeholder="US" size="sm"
            />
          </Field>
          {method === 'service_account' && (
            <Field label="Service account JSON">
              <textarea
                value={fields.credentials_json ?? ''}
                onChange={set('credentials_json')}
                rows={4}
                required
                spellCheck={false}
                placeholder='{"type": "service_account", …}'
                className={cn(
                  'w-full rounded-md border border-[rgb(var(--border-line))] bg-surface-0',
                  'px-2 py-1.5 font-mono text-tiny text-text-primary',
                  'placeholder:text-text-quaternary focus:outline-none focus:ring-1 focus:ring-brand/40',
                )}
              />
            </Field>
          )}
        </>
      ) : (
        <>
          <div className="grid grid-cols-3 gap-2">
            <div className="col-span-2">
              <Field label="Host">
                <Input value={fields.host ?? ''} onChange={set('host')} size="sm" required />
              </Field>
            </div>
            <Field label="Port">
              <Input
                value={fields.port ?? ''} onChange={set('port')}
                placeholder="5432" size="sm" inputMode="numeric"
              />
            </Field>
          </div>
          <Field label="Database">
            <Input value={fields.database ?? ''} onChange={set('database')} size="sm" required />
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label={t('tf.conn.account')}>
              <Input value={fields.username ?? ''} onChange={set('username')} size="sm" required />
            </Field>
            <Field label={t('tf.conn.password')}>
              <Input
                type="password" value={fields.password ?? ''} onChange={set('password')}
                size="sm" required
              />
            </Field>
          </div>
        </>
      )}

      <div className="flex justify-end gap-2 pt-1">
        {onCancel && (
          <Button variant="ghost" size="sm" type="button" onClick={onCancel}>
            {t('tf.conn.cancel')}
          </Button>
        )}
        <Button
          variant="primary" size="sm" type="submit" loading={saving}
          leadingIcon={saving
            ? <Loader2 className="h-3 w-3 animate-spin" />
            : <RefreshCw className="h-3 w-3" />}
        >
          {t('tf.conn.testSave')}
        </Button>
      </div>
    </form>
  );
}

function Field({
  label, hint, children,
}: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-caption text-text-secondary">{label}</span>
      {children}
      {hint && <span className="mt-0.5 block text-tiny text-text-quaternary">{hint}</span>}
    </label>
  );
}
