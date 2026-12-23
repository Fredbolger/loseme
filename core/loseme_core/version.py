"""Version, build commit and protocol number (NO-TICKET.version-stamp).

All parts share one version, the root `VERSION` of the repository they were
built from (VER-001). The commit comes from `LOSEME_COMMIT`, set from a
build argument in the images. `PROTOCOL` changes only when the API between
server, worker and web client changes incompatibly (VER-002); the web
client's copy is `client/npm/web-next/lib/version.ts` (`WEB_PROTOCOL`),
and a test checks that both agree.
"""
import os
from pathlib import Path
from typing import Dict, Optional

PROTOCOL = 1

UNKNOWN = "unknown"


def _version_file() -> Optional[Path]:
    """`LOSEME_VERSION_FILE` (set in the images), else the repository's
    `VERSION` when running from a checkout."""
    configured = os.environ.get("LOSEME_VERSION_FILE")
    candidates = [Path(configured)] if configured else []
    candidates.append(Path(__file__).resolve().parents[2] / "VERSION")
    return next((p for p in candidates if p.is_file()), None)


def version() -> str:
    path = _version_file()
    if path is None:
        return UNKNOWN
    return path.read_text().strip() or UNKNOWN


def commit() -> str:
    return os.environ.get("LOSEME_COMMIT", "").strip() or UNKNOWN


def build_info() -> Dict[str, object]:
    """{"version", "commit", "protocol"} of this part (VER-001)."""
    return {"version": version(), "commit": commit(), "protocol": PROTOCOL}
