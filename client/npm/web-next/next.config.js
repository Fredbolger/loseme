const fs = require('fs');
const path = require('path');

// Version stamp (VER-001): the root VERSION (LOSEME_VERSION_FILE in the
// image) and the commit the build comes from (LOSEME_COMMIT, else unknown),
// inlined into the bundle as LOSEME_WEB_VERSION and LOSEME_WEB_COMMIT.
function readVersion() {
  const file = process.env.LOSEME_VERSION_FILE || path.join(__dirname, '../../../VERSION');
  try {
    return fs.readFileSync(file, 'utf8').trim() || 'unknown';
  } catch {
    return 'unknown';
  }
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  env: {
    LOSEME_WEB_VERSION: readVersion(),
    LOSEME_WEB_COMMIT: process.env.LOSEME_COMMIT || 'unknown',
  },
  // This app must run on the SAME device/container that owns the source files,
  // exactly like the old FastAPI client (client/web/main.py + preview_proxy.py).
  // Do not deploy this as a shared/centralized server unless LOSEME_HOST_ROOT
  // points at storage genuinely reachable from this process.
};

module.exports = nextConfig;
