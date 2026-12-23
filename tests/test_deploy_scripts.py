"""Release and deploy scripts (NO-TICKET.registry-deploy).

DEPLOY-001: scripts/release refuses uncommitted changes, builds four images
tagged <VERSION>-<commit> and pushes all but the worker. The scripts run in
a temporary git repository with a fake `docker` on PATH that logs its calls
and the image variables it was given.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
COMPOSE_FILES = ["docker-compose.server.yml", "docker-compose.client.yml", "docker-compose.worker.yml"]

FAKE_DOCKER = """#!/usr/bin/env bash
echo "docker $* | registry=${LOSEME_REGISTRY:-} tag=${LOSEME_TAG:-} commit=${LOSEME_COMMIT:-}" >> "$FAKE_LOG"
"""


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def checkout(tmp_path):
    """A committed copy of the release script, VERSION and Compose files."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(REPO / "scripts/release", repo / "scripts/release")
    for name in COMPOSE_FILES:
        shutil.copy(REPO / name, repo / name)
    (repo / "VERSION").write_text("0.12\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


@pytest.fixture
def fake_bin(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    return bin_dir


def _release(checkout, fake_bin, tmp_path, **env):
    log = tmp_path / "docker.log"
    log.touch()
    result = subprocess.run(
        ["bash", str(checkout / "scripts/release")],
        cwd=checkout, capture_output=True, text=True,
        env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "FAKE_LOG": str(log),
             "LOSEME_REGISTRY": "registry.lan/owner/", **env},
    )
    return result, log.read_text().splitlines()


def _commit(checkout):
    return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=checkout,
                          capture_output=True, text=True, check=True).stdout.strip()


class TestRelease:

    def test_refuses_uncommitted_changes_and_builds_nothing(self, checkout, fake_bin, tmp_path):
        (checkout / "VERSION").write_text("0.13\n")
        (checkout / "new_file.py").write_text("x = 1\n")

        result, calls = _release(checkout, fake_bin, tmp_path)

        assert result.returncode != 0
        assert "uncommitted changes" in result.stderr
        assert "VERSION" in result.stderr and "new_file.py" in result.stderr
        assert calls == []

    def test_builds_four_images_and_pushes_all_but_the_worker(self, checkout, fake_bin, tmp_path):
        tag = f"0.12-{_commit(checkout)}"

        result, calls = _release(checkout, fake_bin, tmp_path)

        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().splitlines()[-1] == tag
        suffix = f"| registry=registry.lan/owner/ tag={tag} commit={tag.split('-')[1]}"
        assert calls == [
            f"docker compose -f docker-compose.server.yml build server {suffix}",
            f"docker compose -f docker-compose.client.yml build {suffix}",
            f"docker compose -f docker-compose.worker.yml build {suffix}",
            f"docker compose -f docker-compose.server.yml push server {suffix}",
            f"docker compose -f docker-compose.client.yml push {suffix}",
        ]

    def test_adds_the_trailing_slash_to_the_registry(self, checkout, fake_bin, tmp_path):
        result, calls = _release(checkout, fake_bin, tmp_path, LOSEME_REGISTRY="registry.lan/owner")

        assert result.returncode == 0, result.stderr
        assert all("registry=registry.lan/owner/ " in call for call in calls)

    def test_needs_a_registry(self, checkout, fake_bin, tmp_path):
        result, calls = _release(checkout, fake_bin, tmp_path, LOSEME_REGISTRY="")

        assert result.returncode != 0
        assert "LOSEME_REGISTRY" in result.stderr
        assert calls == []


# --- Compose files take registry and tag from the environment ---------------

def _compose_images(path, env):
    """The image of every service, with variables substituted as Compose would."""
    if shutil.which("docker") is None:
        pytest.skip("docker not installed")
    result = subprocess.run(
        ["docker", "compose", "-f", str(path), "config", "--images"],
        cwd=path.parent, capture_output=True, text=True,
        env={**{k: v for k, v in os.environ.items() if not k.startswith("LOSEME_")}, **env},
    )
    assert result.returncode == 0, result.stderr
    return sorted(result.stdout.split())


@pytest.fixture
def compose_dir(tmp_path):
    """The Compose files with empty env files next to them, as on a fresh machine."""
    for name in COMPOSE_FILES:
        shutil.copy(REPO / name, tmp_path / name)
    for env_file in (".env.server", ".env.client", ".env.worker"):
        (tmp_path / env_file).touch()
    return tmp_path


class TestComposeImages:

    def test_local_latest_images_without_variables(self, compose_dir):
        env = {"LOSEME_HOST_ROOT": "/tmp"}
        assert _compose_images(compose_dir / "docker-compose.server.yml", env) == [
            "loseme-server:latest", "qdrant/qdrant"]
        assert _compose_images(compose_dir / "docker-compose.client.yml", env) == [
            "loseme-client-npm:latest", "loseme-ingest-sidecar:latest"]
        assert _compose_images(compose_dir / "docker-compose.worker.yml", env) == ["loseme-worker:latest"]

    def test_registry_and_tag_from_the_environment(self, compose_dir):
        env = {"LOSEME_HOST_ROOT": "/tmp", "LOSEME_REGISTRY": "registry.lan/owner/", "LOSEME_TAG": "0.12-4d56f41"}
        assert _compose_images(compose_dir / "docker-compose.server.yml", env) == [
            "qdrant/qdrant", "registry.lan/owner/loseme-server:0.12-4d56f41"]
        assert _compose_images(compose_dir / "docker-compose.client.yml", env) == [
            "registry.lan/owner/loseme-client-npm:0.12-4d56f41",
            "registry.lan/owner/loseme-ingest-sidecar:0.12-4d56f41"]
        # The worker is never pushed: tagged, but without the registry.
        assert _compose_images(compose_dir / "docker-compose.worker.yml", env) == ["loseme-worker:0.12-4d56f41"]

    def test_no_core_service(self, compose_dir):
        for name in COMPOSE_FILES:
            assert "core:" not in (compose_dir / name).read_text().replace("loseme_core", "")
