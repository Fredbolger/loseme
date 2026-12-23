import { describe, it, expect } from 'vitest';
import { backlogTile, lastClaimPhrase, runBacklogLines } from './embedding-backlog';

const NOW = new Date('2026-12-23T12:00:00Z');

function minutesBefore(minutes: number): string {
  return new Date(NOW.getTime() - minutes * 60_000).toISOString();
}

// QUEUE-008: the dashboard shows waiting and embedding parts and the last claim.
describe('backlogTile', () => {
  it('shows 2 waiting parts and a claim 5 minutes ago', () => {
    const tile = backlogTile(
      { waiting: 2, embedding: 0, paused: 0, failed: 0, last_claim_at: minutesBefore(5) },
      NOW,
    );
    expect(tile.value).toBe(2);
    expect(tile.detail).toBe('0 being embedded · worker last asked 5 minutes ago');
  });

  it('shows the parts being embedded', () => {
    const tile = backlogTile(
      { waiting: 0, embedding: 16, paused: 0, failed: 0, last_claim_at: minutesBefore(0) },
      NOW,
    );
    expect(tile.detail).toBe('16 being embedded · worker last asked just now');
  });

  it('says so when no worker asked since the server started', () => {
    const tile = backlogTile(
      { waiting: 3, embedding: 0, paused: 0, failed: 0, last_claim_at: null },
      NOW,
    );
    expect(tile.detail).toBe('0 being embedded · no worker since server start');
  });
});

describe('lastClaimPhrase', () => {
  it.each([
    [0.5, 'worker last asked just now'],
    [1, 'worker last asked 1 minute ago'],
    [59, 'worker last asked 59 minutes ago'],
    [60, 'worker last asked 1 hour ago'],
    [150, 'worker last asked 2 hours ago'],
  ])('%s minutes ago', (minutes, phrase) => {
    expect(lastClaimPhrase(minutesBefore(minutes), NOW)).toBe(phrase);
  });

  it('gives the date after a day', () => {
    expect(lastClaimPhrase(minutesBefore(3 * 24 * 60), NOW)).toMatch(/^worker last asked on 20\. Dez/);
  });

  it('treats a missing or unreadable time as no worker', () => {
    expect(lastClaimPhrase(null, NOW)).toBe('no worker since server start');
    expect(lastClaimPhrase('not a time', NOW)).toBe('no worker since server start');
  });
});

// RUNS-004: run cards show waiting and failed parts.
describe('runBacklogLines', () => {
  it('shows waiting and failed parts of a running run', () => {
    expect(runBacklogLines({ status: 'running', waiting_part_count: 4, failed_part_count: 1 }))
      .toEqual(['Waiting for embedding: 4', 'Failed: 1']);
  });

  it('shows nothing for a completed run without failed parts', () => {
    expect(runBacklogLines({ status: 'completed', waiting_part_count: 0, failed_part_count: 0 }))
      .toEqual([]);
  });

  it('shows failed parts of a completed run', () => {
    expect(runBacklogLines({ status: 'completed', waiting_part_count: 0, failed_part_count: 2 }))
      .toEqual(['Failed: 2']);
  });

  it('shows no waiting line for a run that is not running', () => {
    expect(runBacklogLines({ status: 'interrupted', waiting_part_count: 7, failed_part_count: 0 }))
      .toEqual([]);
  });

  it('shows nothing when the server sends no counts', () => {
    expect(runBacklogLines({ status: 'running' })).toEqual([]);
  });
});
