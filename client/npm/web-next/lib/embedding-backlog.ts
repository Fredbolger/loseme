import type { EmbeddingStatus, IndexingRunSummary } from './types';

// Texts for the embedding backlog (NO-TICKET.pending-embedding-status):
// the dashboard tile (QUEUE-008) and the run card lines (RUNS-004). Pure,
// so Vitest can cover them without rendering components.

/** When a worker last asked for work, relative to `now`. */
export function lastClaimPhrase(lastClaimAt: string | null, now: Date): string {
  if (!lastClaimAt) return 'no worker since server start';
  const at = new Date(lastClaimAt);
  const minutes = Math.floor((now.getTime() - at.getTime()) / 60_000);
  if (Number.isNaN(minutes)) return 'no worker since server start';
  if (minutes < 1) return 'worker last asked just now';
  if (minutes < 60) return `worker last asked ${minutes} minute${minutes === 1 ? '' : 's'} ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `worker last asked ${hours} hour${hours === 1 ? '' : 's'} ago`;
  return `worker last asked on ${at.toLocaleDateString('de-DE', { day: 'numeric', month: 'short' })}`;
}

export interface BacklogTile {
  value: number;
  detail: string;
}

/** The dashboard tile: parts waiting for a worker, plus a line with the
 * parts being embedded and the last worker contact. */
export function backlogTile(status: EmbeddingStatus, now: Date): BacklogTile {
  return {
    value: status.waiting,
    detail: `${status.embedding} being embedded · ${lastClaimPhrase(status.last_claim_at, now)}`,
  };
}

/** Lines under a run card's counters. Servers before RUNS-004 send no
 * counts; then there are no lines. */
export function runBacklogLines(
  run: Pick<IndexingRunSummary, 'status' | 'waiting_part_count' | 'failed_part_count'>,
): string[] {
  const lines: string[] = [];
  const waiting = run.waiting_part_count ?? 0;
  const failed = run.failed_part_count ?? 0;
  if (run.status === 'running' && waiting > 0) lines.push(`Waiting for embedding: ${waiting}`);
  if (failed > 0) lines.push(`Failed: ${failed}`);
  return lines;
}
