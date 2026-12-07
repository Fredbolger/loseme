/** Query key of the indexing runs list (see hooks/useRuns.ts). */
export const RUNS_LIST_QUERY_KEY = ['runs', 'list'] as const;

interface Invalidator {
  invalidateQueries: (filters: { queryKey: readonly unknown[] }) => Promise<unknown>;
}

/**
 * After a scan was queued: notify the user and refresh what the scan changes.
 * The runs list is refreshed too (RUNS-001): a scan that skips only unchanged
 * documents can finish within a second, and without a refresh it looks as if
 * nothing happened.
 */
export function onScanQueued(
  qc: Invalidator,
  vars: { sourceId: string; forceReprocess: boolean },
  notify: (message: string) => void,
): void {
  notify(vars.forceReprocess ? 'Queued (forced re-index)' : 'Scan queued');
  qc.invalidateQueries({ queryKey: ['documents'] });
  qc.invalidateQueries({ queryKey: RUNS_LIST_QUERY_KEY });
}
