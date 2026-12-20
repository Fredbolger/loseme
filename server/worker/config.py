"""Worker configuration from environment variables (WORKER-004).

The embedding model, chunker and CUDA switch are read by `loseme_core.config`
(`LOSEME_EMBEDDING_MODEL`, `LOSEME_CHUNKER`, `LOSEME_USE_CUDA`) exactly as
the server reads them.
"""
import os
from dataclasses import dataclass
from typing import Mapping, Optional

DEFAULT_API_URL = "http://localhost:8000"
DEFAULT_BATCH_SIZE = 16
DEFAULT_LEASE_SECONDS = 600
DEFAULT_POLL_SECONDS = 30.0


@dataclass(frozen=True)
class WorkerConfig:
    api_url: str = DEFAULT_API_URL
    api_key: str = ""
    batch_size: int = DEFAULT_BATCH_SIZE
    lease_seconds: int = DEFAULT_LEASE_SECONDS
    poll_seconds: float = DEFAULT_POLL_SECONDS

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "WorkerConfig":
        env = os.environ if env is None else env
        return cls(
            api_url=env.get("LOSEME_API_URL", DEFAULT_API_URL).rstrip("/"),
            api_key=env.get("LOSEME_API_KEY", "").strip(),
            batch_size=int(env.get("LOSEME_WORKER_BATCH_SIZE", DEFAULT_BATCH_SIZE)),
            lease_seconds=int(env.get("LOSEME_WORKER_LEASE_SECONDS", DEFAULT_LEASE_SECONDS)),
            poll_seconds=float(env.get("LOSEME_WORKER_POLL_SECONDS", DEFAULT_POLL_SECONDS)),
        )
