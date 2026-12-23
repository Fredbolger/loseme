import { describe, it, expect } from 'vitest';
import { protocolWarning, versionLabel, versionsLine, type BuildInfo } from './version';

const WEB: BuildInfo = { version: '0.12', commit: '4d56f41', protocol: 1 };
const SERVER: BuildInfo = { version: '0.12', commit: '9b6f55d', protocol: 1 };

// VER-001: the web client shows its own version and the server's.
describe('versionLabel', () => {
  it('shows version and commit', () => {
    expect(versionLabel(WEB)).toBe('0.12 (4d56f41)');
  });

  it('shows an unknown commit', () => {
    expect(versionLabel({ version: '0.12', commit: 'unknown' })).toBe('0.12 (unknown)');
  });
});

describe('versionsLine', () => {
  it('names the web client and the server', () => {
    expect(versionsLine(WEB, SERVER)).toBe('web 0.12 (4d56f41) · server 0.12 (9b6f55d)');
  });

  it('says unknown while the server has not answered', () => {
    expect(versionsLine(WEB, undefined)).toBe('web 0.12 (4d56f41) · server unknown');
  });
});

// VER-002: a protocol mismatch shows a warning naming both versions.
describe('protocolWarning', () => {
  it('is null when the protocols match', () => {
    expect(protocolWarning(WEB, SERVER)).toBeNull();
  });

  it('is null while the server version is unknown', () => {
    expect(protocolWarning(WEB, undefined)).toBeNull();
  });

  it('names both versions and protocols when they differ', () => {
    const server = { version: '0.13', commit: 'abc1234', protocol: 2 };
    const warning = protocolWarning(WEB, server);
    expect(warning).toContain('0.12 (4d56f41)');
    expect(warning).toContain('protocol 1');
    expect(warning).toContain('0.13 (abc1234)');
    expect(warning).toContain('protocol 2');
  });
});
