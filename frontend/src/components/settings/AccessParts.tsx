'use client';

import * as React from 'react';

import { Checkbox, Select } from '@/components/ui/Input';
import type { PermissionCatalog, PermissionMap } from '@/lib/types';
import { useI18n } from '@/providers/LanguageProvider';

/**
 * Small pieces shared by every screen that grants access.
 *
 * Nothing here knows a role. A template fills checkboxes once and is gone; an
 * organisation grant is a list of actions; a seat is a map of module actions.
 */

/** Literal keys, so the i18n coverage check sees each one. */
const TEMPLATE_KEYS: Record<string, string> = {
  OWNER: 'template.OWNER',
  DATA_ADMIN: 'template.DATA_ADMIN',
  CONNECTOR_DEV: 'template.CONNECTOR_DEV',
  OPERATOR: 'template.OPERATOR',
  ANALYST: 'template.ANALYST',
  AUDITOR: 'template.AUDITOR',
};

const ORG_ACTION_KEYS: Record<string, { label: string; hint: string }> = {
  view: { label: 'orgAction.view', hint: 'orgAction.view.hint' },
  edit: { label: 'orgAction.edit', hint: 'orgAction.edit.hint' },
  create: { label: 'orgAction.create', hint: 'orgAction.create.hint' },
  delete: { label: 'orgAction.delete', hint: 'orgAction.delete.hint' },
  admin: { label: 'orgAction.admin', hint: 'orgAction.admin.hint' },
  access_all_workspaces: {
    label: 'orgAction.access_all_workspaces', hint: 'orgAction.access_all_workspaces.hint',
  },
};

/** "Fill from a template" -- a one-shot quick fill, never a stored role. */
export function TemplateSelect({
  catalog, onPick, className,
}: {
  catalog: PermissionCatalog;
  onPick: (map: PermissionMap) => void;
  className?: string;
}) {
  const { t } = useI18n();
  const templates = catalog.templates ?? catalog.presets;
  return (
    <Select
      size="sm"
      className={className}
      value=""
      aria-label={t('template.fillFrom')}
      data-testid="template-select"
      onChange={(event) => {
        const map = templates[event.target.value];
        if (map) onPick({ ...map });
      }}
    >
      <option value="">{t('template.fillFrom')}</option>
      {Object.keys(templates).map((id) => (
        <option key={id} value={id}>{TEMPLATE_KEYS[id] ? t(TEMPLATE_KEYS[id]) : id}</option>
      ))}
    </Select>
  );
}

/** Checkboxes for the organisation actions. */
export function OrgActionsEditor({
  actions, value, mine, disabled, onChange,
}: {
  /** Every action an organisation grant may carry (from the catalogue). */
  actions: string[];
  value: string[];
  /** The editor's own organisation actions: nobody grants what they lack. */
  mine: Set<string>;
  disabled?: boolean;
  onChange: (next: string[]) => void;
}) {
  const { t } = useI18n();
  const held = new Set(value);
  const toggle = (action: string, on: boolean) => {
    const next = new Set(held);
    if (on) { next.add(action); next.add('view'); } else { next.delete(action); }
    if (!on && action === 'view') next.clear();
    onChange(actions.filter((a) => next.has(a)));
  };
  return (
    <ul className="divide-y divide-[rgb(var(--border-line))] rounded-lg border border-[rgb(var(--border-strong))]">
      {actions.map((action) => {
        const keys = ORG_ACTION_KEYS[action];
        const locked = disabled || !mine.has(action);
        return (
          <li key={action} className="flex items-start gap-3 px-3 py-2.5"
              title={!disabled && !mine.has(action) ? t('access.reason.notMine') : undefined}>
            <Checkbox
              checked={held.has(action)}
              disabled={locked}
              onChange={(on) => toggle(action, on)}
              aria-label={keys ? t(keys.label) : action}
            />
            <span className="min-w-0">
              <span className="block text-caption font-emphasis text-text-primary">
                {keys ? t(keys.label) : action}
              </span>
              {keys && (
                <span className="block text-tiny leading-relaxed text-text-tertiary">
                  {t(keys.hint)}
                </span>
              )}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** Organisation actions as short badges' text. */
export function useOrgActionLabel() {
  const { t } = useI18n();
  return (action: string) => (ORG_ACTION_KEYS[action] ? t(ORG_ACTION_KEYS[action].label) : action);
}

/** "5 of 10 modules · pipelines: view, operate" -- what a seat holds, at a glance. */
export function SeatSummary({ map, total }: { map: PermissionMap; total: number }) {
  const { t, tf } = useI18n();
  const modules = Object.entries(map).filter(([, actions]) => actions.length > 0);
  const pipelines = map.pipelines ?? [];
  return (
    <span className="block text-tiny leading-relaxed text-text-tertiary">
      <span className="font-emphasis text-text-secondary">
        {t('access.modulesHeld', { n: modules.length, total })}
      </span>
      {pipelines.length > 0 && (
        <>
          {' · '}
          {tf(['module.pipelines'], 'pipelines')}:{' '}
          {pipelines.map((a) => tf([`perm.action.${a}`], a)).join(', ')}
        </>
      )}
    </span>
  );
}
