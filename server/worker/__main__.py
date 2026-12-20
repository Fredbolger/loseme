"""python -m worker: drain the server's embedding queue (WORKER-001).

Configured by environment variables only (WORKER-004); see
`worker/config.py` and the README section "GPU embedding worker".
"""
import argparse
import logging

import httpx


def build_worker(config):
    """The worker with the configured chunker and model, as the server's
    in-process ingestion builds them (WORKER-002)."""
    from loseme_core.config import EMBEDDING_MODEL
    from wiring import build_chunker, build_embedding_provider
    from worker.client import EmbeddingClient
    from worker.loop import Worker

    chunker = build_chunker()
    embedder = build_embedding_provider()
    identity = {"model": EMBEDDING_MODEL,
                "chunker": {"name": str(chunker.name), "version": str(chunker.version)}}
    http = httpx.Client(base_url=config.api_url, timeout=120.0)
    return Worker(EmbeddingClient(http, config.api_key, identity), chunker, embedder, config)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m worker",
        description="Claim document parts from the LoSeMe server, chunk and embed them, "
                    "and submit the results. Configured by LOSEME_* environment variables.",
    )
    parser.add_argument("--once", action="store_true",
                        help="claim and process one batch, then exit")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from worker.config import WorkerConfig
    worker = build_worker(WorkerConfig.from_env())
    if args.once:
        worker.run_once()
    else:
        worker.run()


if __name__ == "__main__":
    main()
