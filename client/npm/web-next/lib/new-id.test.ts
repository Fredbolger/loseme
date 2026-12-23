import { afterEach, describe, expect, it, vi } from 'vitest';
import { newId } from './new-id';

// SEARCH-005: over plain HTTP at a non-localhost address the browser offers
// no crypto.randomUUID (secure contexts only); IDs must still be created.
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('newId', () => {
  it('returns distinct version-4 UUIDs without crypto.randomUUID', () => {
    vi.stubGlobal('crypto', {
      getRandomValues: globalThis.crypto.getRandomValues.bind(globalThis.crypto),
    });
    expect(globalThis.crypto.randomUUID).toBeUndefined();

    const ids = Array.from({ length: 100 }, () => newId());
    for (const id of ids) expect(id).toMatch(UUID_V4);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it('uses crypto.randomUUID where the browser offers it', () => {
    const fixed = '123e4567-e89b-42d3-a456-426614174000';
    vi.stubGlobal('crypto', {
      randomUUID: () => fixed,
      getRandomValues: globalThis.crypto.getRandomValues.bind(globalThis.crypto),
    });
    expect(newId()).toBe(fixed);
  });
});
