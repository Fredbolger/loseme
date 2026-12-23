'use client';

import { useQuery } from '@tanstack/react-query';
import { api } from '@/lib/api-client';
import type { BuildInfo } from '@/lib/version';

/** The server's version, commit and protocol (VER-001, VER-002). */
export function useServerVersion() {
  return useQuery({
    queryKey: ['server', 'version'],
    queryFn: () => api.get<BuildInfo>('/version'),
    refetchInterval: 5 * 60_000,
  });
}
