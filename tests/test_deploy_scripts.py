"""Release and deploy scripts (NO-TICKET.registry-deploy).

DEPLOY-001: scripts/release refuses uncommitted changes, builds four images
tagged <VERSION>-<commit> and pushes all but the worker. The scripts run in
a temporary git repository with a fake `docker` on PATH that logs its calls
and the image variables it was given.

DEPLOY-002, DEPLOY-003: scripts/deploy checks the registry, copies the
Compose files and scripts/nas-host.sh to the NAS directory and runs it
there. Fake `scp` copies into a local "NAS" directory, fake `ssh` runs the
command locally, fake `docker` logs its calls (and writes the backup file a
`tar czf` would), fake `curl` answers `/version` from a file.
"""
import json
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

    def test_drops_a_scheme_from_the_registry(self, checkout, fake_bin, tmp_path):
        result, calls = _release(checkout, fake_bin, tmp_path, LOSEME_REGISTRY="https://registry.lan/owner")

        assert result.returncode == 0, result.stderr
        assert calls and all("registry=registry.lan/owner/ " in call for call in calls)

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

    def test_client_ports_from_the_environment(self, compose_dir):
        def published(env):
            if shutil.which("docker") is None:
                pytest.skip("docker not installed")
            result = subprocess.run(
                ["docker", "compose", "-f", "docker-compose.client.yml", "config", "--format", "json"],
                cwd=compose_dir, capture_output=True, text=True,
                env={**{k: v for k, v in os.environ.items() if not k.startswith("LOSEME_")},
                     "LOSEME_HOST_ROOT": "/tmp", **env},
            )
            assert result.returncode == 0, result.stderr
            services = json.loads(result.stdout)["services"]
            return {name: [p["published"] for p in services[name]["ports"]] for name in ("client", "ingest-sidecar")}

        assert published({}) == {"client": ["3000"], "ingest-sidecar": ["3001"]}
        assert published({"LOSEME_CLIENT_PORT": "3100", "LOSEME_SIDECAR_PORT": "3101"}) == {
            "client": ["3100"], "ingest-sidecar": ["3101"]}

    def test_no_core_service(self, compose_dir):
        for name in COMPOSE_FILES:
            assert "core:" not in (compose_dir / name).read_text().replace("loseme_core", "")


# --- DEPLOY-002, DEPLOY-003: deploy, backup, rollback -------------------------

FAKE_DEPLOY_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
if [ "$1" = manifest ]; then
  case "$*" in *"$FAKE_MISSING_TAG"*) [ -n "$FAKE_MISSING_TAG" ] && exit 1 ;; esac
fi
if [ "$1" = run ]; then
  for arg in "$@"; do
    case "$arg" in
      *:/out) out_dir="${arg%:/out}" ;;
      /out/*.tar.gz) touch "$out_dir/${arg#/out/}" ;;
    esac
  done
fi
if [ "$1" = compose ] && [[ " $* " == *" logs "* ]]; then
  echo "server | model loading failed"
fi
exit 0
"""

FAKE_SSH = """#!/usr/bin/env bash
echo "ssh $*" >> "$FAKE_LOG"
shift
bash -c "$*"
"""

FAKE_SCP = """#!/usr/bin/env bash
echo "scp $*" >> "$FAKE_LOG"
args=()
for a in "$@"; do [ "$a" = -q ] || args+=("$a"); done
dest="${args[-1]#*:}"
unset 'args[-1]'
cp "${args[@]}" "$dest"
"""

FAKE_CURL = """#!/usr/bin/env bash
cat "$FAKE_VERSION_FILE" 2>/dev/null || exit 7
"""

OLD_TAG = "0.12-4d56f41"
NEW_TAG = "0.13-9b6f55d"


def _exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def deploy_env(tmp_path):
    """A checkout with the deploy scripts, a NAS directory running OLD_TAG, fakes on PATH."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    for name in ("scripts/deploy", "scripts/nas-host.sh", *COMPOSE_FILES):
        shutil.copy(REPO / name, repo / name)
    (repo / "VERSION").write_text("0.13\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")

    nas = tmp_path / "nas"
    (nas / "backups").mkdir(parents=True)
    (nas / ".env").write_text(f"COMPOSE_PROJECT_NAME=loseme\nLOSEME_HOST_ROOT=/srv/files\nLOSEME_TAG={OLD_TAG}\n")
    (nas / ".env.server").write_text("LOSEME_API_KEY=x\n")
    (nas / ".env.client").write_text("LOSEME_API_KEY=x\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _exe(bin_dir / "docker", FAKE_DEPLOY_DOCKER)
    _exe(bin_dir / "ssh", FAKE_SSH)
    _exe(bin_dir / "scp", FAKE_SCP)
    _exe(bin_dir / "curl", FAKE_CURL)

    log = tmp_path / "calls.log"
    log.touch()
    version_file = tmp_path / "version.json"
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("LOSEME_")},
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_LOG": str(log), "FAKE_NAS_DIR": str(nas), "FAKE_VERSION_FILE": str(version_file),
        "FAKE_MISSING_TAG": "",
        "LOSEME_REGISTRY": "registry.lan/owner/", "LOSEME_NAS_SSH": "nas", "LOSEME_NAS_DIR": str(nas),
        "LOSEME_DEPLOY_WAIT_SECONDS": "1", "LOSEME_DEPLOY_POLL_SECONDS": "0.1",
    }

    class Env:
        pass
    e = Env()
    e.repo, e.nas, e.log, e.env, e.version_file = repo, nas, log, env, version_file

    def serve(tag):
        version, commit = tag.split("-")
        version_file.write_text(f'{{"version":"{version}","commit":"{commit}","protocol":1}}')
    e.serve = serve

    def run(*args, **extra):
        result = subprocess.run(["bash", str(repo / "scripts/deploy"), *args], cwd=repo,
                                capture_output=True, text=True, env={**env, **extra})
        return result, log.read_text().splitlines()
    e.run = run
    e.backups = lambda: sorted(p.name for p in (nas / "backups").iterdir())
    e.tag_in_env = lambda: [l for l in (nas / ".env").read_text().splitlines() if l.startswith("LOSEME_TAG=")]
    return e


def _index(calls, fragment):
    return next(i for i, call in enumerate(calls) if fragment in call)


class TestDeploy:

    def test_backs_up_then_starts_the_new_tag(self, deploy_env):
        deploy_env.serve(NEW_TAG)

        result, calls = deploy_env.run("nas", NEW_TAG)

        assert result.returncode == 0, result.stderr + result.stdout
        assert f"deployed {NEW_TAG}" in result.stdout
        backups = deploy_env.backups()
        assert len(backups) == 1 and backups[0].endswith(f"-{OLD_TAG}.tar.gz")
        assert deploy_env.tag_in_env() == [f"LOSEME_TAG={NEW_TAG}"]
        assert "LOSEME_HOST_ROOT=/srv/files" in (deploy_env.nas / ".env").read_text()
        pull, down = _index(calls, " pull"), _index(calls, " down")
        backup, up = _index(calls, "tar czf"), _index(calls, " up -d")
        assert pull < down < backup < up
        assert "loseme_metadata:/backup/metadata:ro" in calls[backup]
        assert "loseme_qdrant_data:/backup/qdrant_data:ro" in calls[backup]
        # The Compose files and the helper were copied to the NAS.
        for name in ("docker-compose.server.yml", "docker-compose.client.yml", "nas-host.sh"):
            assert (deploy_env.nas / name).exists()

    def test_defaults_to_the_tag_of_the_checkout(self, deploy_env):
        commit = _commit(deploy_env.repo)
        deploy_env.serve(f"0.13-{commit}")

        result, _ = deploy_env.run("nas")

        assert result.returncode == 0, result.stderr + result.stdout
        assert deploy_env.tag_in_env() == [f"LOSEME_TAG=0.13-{commit}"]

    def test_missing_tag_changes_nothing(self, deploy_env):
        env_before = (deploy_env.nas / ".env").read_text()

        result, calls = deploy_env.run("nas", NEW_TAG, FAKE_MISSING_TAG=NEW_TAG)

        assert result.returncode != 0
        assert "not in the registry" in result.stderr
        assert not any(c.startswith(("ssh", "scp")) for c in calls)
        assert not any(c.startswith("docker compose") for c in calls)
        assert deploy_env.backups() == []
        assert (deploy_env.nas / ".env").read_text() == env_before

    def test_keeps_the_five_newest_backups(self, deploy_env):
        for day in range(1, 6):
            (deploy_env.nas / "backups" / f"2026120{day}T000000Z-0.11-aaaaaaa.tar.gz").touch()
        deploy_env.serve(NEW_TAG)

        result, _ = deploy_env.run("nas", NEW_TAG)

        assert result.returncode == 0, result.stderr + result.stdout
        backups = deploy_env.backups()
        assert len(backups) == 5
        assert "20261201T000000Z-0.11-aaaaaaa.tar.gz" not in backups
        assert any(b.endswith(f"-{OLD_TAG}.tar.gz") for b in backups)

    def test_timeout_shows_logs_and_the_rollback_command(self, deploy_env):
        deploy_env.serve(OLD_TAG)   # the new server never reports its version

        result, calls = deploy_env.run("nas", NEW_TAG)

        assert result.returncode != 0
        assert f"did not report {NEW_TAG}" in result.stderr
        assert "model loading failed" in result.stderr
        assert f"scripts/deploy nas {OLD_TAG} --restore" in result.stderr
        assert any("logs --tail 30 server" in c for c in calls)

    def test_backups_go_to_the_backup_dir_from_env(self, deploy_env, tmp_path):
        backup_dir = tmp_path / "backup-disk" / "loseme"
        backup_dir.mkdir(parents=True)
        with open(deploy_env.nas / ".env", "a") as env_file:
            env_file.write(f"LOSEME_BACKUP_DIR={backup_dir}\n")
        deploy_env.serve(NEW_TAG)

        result, calls = deploy_env.run("nas", NEW_TAG)

        assert result.returncode == 0, result.stderr + result.stdout
        assert [p.name.endswith(f"-{OLD_TAG}.tar.gz") for p in backup_dir.iterdir()] == [True]
        assert deploy_env.backups() == []
        assert f"{backup_dir}:/out" in calls[_index(calls, "tar czf")]

    def test_deploy_drops_a_scheme_from_the_registry(self, deploy_env):
        deploy_env.serve(NEW_TAG)

        result, calls = deploy_env.run("nas", NEW_TAG, LOSEME_REGISTRY="https://registry.lan/owner")

        assert result.returncode == 0, result.stderr + result.stdout
        assert f"docker manifest inspect --insecure registry.lan/owner/loseme-server:{NEW_TAG}" in calls

    def test_scheme_in_the_nas_env_changes_nothing(self, deploy_env):
        with open(deploy_env.nas / ".env", "a") as env_file:
            env_file.write("LOSEME_REGISTRY=https://registry.lan/owner/\n")
        env_before = (deploy_env.nas / ".env").read_text()

        result, calls = deploy_env.run("nas", NEW_TAG)

        assert result.returncode != 0
        assert "must not start with http" in result.stderr
        assert not any(c.startswith(("docker compose", "docker run")) for c in calls)
        assert (deploy_env.nas / ".env").read_text() == env_before

    def test_unreadable_env_file_changes_nothing(self, deploy_env):
        (deploy_env.nas / ".env.server").unlink()

        result, calls = deploy_env.run("nas", NEW_TAG)

        assert result.returncode != 0
        assert ".env.server is missing or not readable" in result.stderr
        assert not any(c.startswith(("docker compose", "docker run")) for c in calls)

    def test_first_deploy_makes_no_backup(self, deploy_env):
        (deploy_env.nas / ".env").write_text("COMPOSE_PROJECT_NAME=loseme\n")
        deploy_env.serve(NEW_TAG)

        result, calls = deploy_env.run("nas", NEW_TAG)

        assert result.returncode == 0, result.stderr + result.stdout
        assert deploy_env.backups() == []
        assert not any("tar czf" in c for c in calls)
        assert deploy_env.tag_in_env() == [f"LOSEME_TAG={NEW_TAG}"]


class TestRollback:

    def test_restore_unpacks_the_newest_backup_of_the_target_tag(self, deploy_env):
        # The NAS runs NEW_TAG, deployed over OLD_TAG, which left two backups.
        (deploy_env.nas / ".env").write_text(f"COMPOSE_PROJECT_NAME=loseme\nLOSEME_TAG={NEW_TAG}\n")
        (deploy_env.nas / "backups" / f"20261220T000000Z-{OLD_TAG}.tar.gz").touch()
        (deploy_env.nas / "backups" / f"20261222T000000Z-{OLD_TAG}.tar.gz").touch()
        deploy_env.serve(OLD_TAG)

        result, calls = deploy_env.run("nas", OLD_TAG, "--restore")

        assert result.returncode == 0, result.stderr + result.stdout
        backup, restore, up = _index(calls, "tar czf"), _index(calls, "tar xzf"), _index(calls, " up -d")
        assert backup < restore < up
        assert f"/in/20261222T000000Z-{OLD_TAG}.tar.gz" in calls[restore]
        assert "loseme_metadata:/restore/metadata" in calls[restore]
        assert "loseme_qdrant_data:/restore/qdrant_data" in calls[restore]
        assert any(b.endswith(f"-{NEW_TAG}.tar.gz") for b in deploy_env.backups())
        assert deploy_env.tag_in_env() == [f"LOSEME_TAG={OLD_TAG}"]

    def test_restore_without_a_backup_changes_nothing(self, deploy_env):
        (deploy_env.nas / ".env").write_text(f"COMPOSE_PROJECT_NAME=loseme\nLOSEME_TAG={NEW_TAG}\n")
        env_before = (deploy_env.nas / ".env").read_text()

        result, calls = deploy_env.run("nas", OLD_TAG, "--restore")

        assert result.returncode != 0
        assert f"no backup taken while {OLD_TAG}" in result.stderr
        assert not any(c.startswith(("docker compose", "docker run")) for c in calls)
        assert (deploy_env.nas / ".env").read_text() == env_before
        assert deploy_env.backups() == []

    def test_rollback_without_restore_keeps_the_data(self, deploy_env):
        (deploy_env.nas / ".env").write_text(f"COMPOSE_PROJECT_NAME=loseme\nLOSEME_TAG={NEW_TAG}\n")
        (deploy_env.nas / "backups" / f"20261222T000000Z-{OLD_TAG}.tar.gz").touch()
        deploy_env.serve(OLD_TAG)

        result, calls = deploy_env.run("nas", OLD_TAG)

        assert result.returncode == 0, result.stderr + result.stdout
        assert not any("tar xzf" in c for c in calls)
        assert deploy_env.tag_in_env() == [f"LOSEME_TAG={OLD_TAG}"]
