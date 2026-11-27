/**
 * The project somebody last had open, per workspace and per browser.
 *
 * A convenience only: the Transform list uses it to open the workbench you
 * were in, so it lives in localStorage and every read tolerates its absence.
 */

export function lastProjectKey(workspaceId: string | undefined): string {
  return `appbi:tf:last:${workspaceId ?? ''}`;
}

export function rememberLastProject(workspaceId: string | undefined, projectId: string): void {
  try {
    window.localStorage.setItem(lastProjectKey(workspaceId), projectId);
  } catch {
    // Storage blocked: the list simply will not skip ahead.
  }
}
