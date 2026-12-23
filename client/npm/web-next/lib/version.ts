/**
 * Versions of the web client and the server (VER-001) and the protocol
 * check between them (VER-002).
 *
 * WEB_PROTOCOL must equal PROTOCOL in core/loseme_core/version.py;
 * tests/test_version.py fails when they differ.
 */
export const WEB_PROTOCOL = 1;

/** Inlined at build time by next.config.js from VERSION and LOSEME_COMMIT. */
export const WEB_VERSION = process.env.LOSEME_WEB_VERSION || 'unknown';
export const WEB_COMMIT = process.env.LOSEME_WEB_COMMIT || 'unknown';

/** GET /version of the server. */
export interface BuildInfo {
  version: string;
  commit: string;
  protocol: number;
}

export const WEB_BUILD: BuildInfo = {
  version: WEB_VERSION,
  commit: WEB_COMMIT,
  protocol: WEB_PROTOCOL,
};

/** "0.12 (4d56f41)" */
export function versionLabel(info: Pick<BuildInfo, 'version' | 'commit'>): string {
  return `${info.version} (${info.commit})`;
}

/** The header text: the web client's version and the server's, if known. */
export function versionsLine(web: BuildInfo, server: BuildInfo | undefined): string {
  const serverPart = server ? versionLabel(server) : 'unknown';
  return `web ${versionLabel(web)} · server ${serverPart}`;
}

/** A warning naming both versions when the protocols differ, else null. */
export function protocolWarning(web: BuildInfo, server: BuildInfo | undefined): string | null {
  if (!server || server.protocol === web.protocol) return null;
  return (
    `This web client ${versionLabel(web)} speaks protocol ${web.protocol}, ` +
    `the server ${versionLabel(server)} protocol ${server.protocol}. ` +
    `Deploy matching versions; some pages may not work until then.`
  );
}
