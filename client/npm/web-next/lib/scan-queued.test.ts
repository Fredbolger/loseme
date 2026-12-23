import { describe, it, expect } from 'vitest';
import { onScanQueued, RUNS_LIST_QUERY_KEY } from './scan-queued';

// RUNS-001: a queued scan refreshes the runs list, with or without forced re-processing.
function fakeQueryClient() {
  const invalidated: unknown[][] = [];
  return {
    invalidated,
    invalidateQueries: (filters: { queryKey: readonly unknown[] }) => {
      invalidated.push([...filters.queryKey]);
      return Promise.resolve();
    },
  };
}

describe('onScanQueued', () => {
  for (const forceReprocess of [false, true]) {
    it(`invalidates the runs list (forceReprocess=${forceReprocess})`, () => {
      const qc = fakeQueryClient();
      const messages: string[] = [];

      onScanQueued(qc, { sourceId: 's1', forceReprocess }, (m) => messages.push(m));

      expect(qc.invalidated).toContainEqual([...RUNS_LIST_QUERY_KEY]);
      expect(qc.invalidated).toContainEqual(['documents']);
      expect(messages).toEqual([forceReprocess ? 'Queued (forced re-index)' : 'Scan queued']);
    });
  }

  it('uses the key the runs list query is registered under', () => {
    expect(RUNS_LIST_QUERY_KEY).toEqual(['runs', 'list']);
  });
});
