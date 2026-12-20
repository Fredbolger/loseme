/**
 * A random version-4 UUID for client-side IDs (SEARCH-005).
 *
 * Browsers offer crypto.randomUUID only in secure contexts (HTTPS or
 * localhost); the client is also opened over plain HTTP from other devices
 * of the home network. crypto.getRandomValues is available in every context.
 */
export function newId(): string {
  const c = globalThis.crypto;
  if (typeof c.randomUUID === 'function') return c.randomUUID();

  const bytes = c.getRandomValues(new Uint8Array(16));
  // Both indices exist in a 16-byte array.
  bytes[6] = (bytes[6]! & 0x0f) | 0x40; // version 4
  bytes[8] = (bytes[8]! & 0x3f) | 0x80; // RFC 4122 variant
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
