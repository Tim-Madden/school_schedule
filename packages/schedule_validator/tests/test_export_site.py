import importlib.util
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "export_site", Path(__file__).resolve().parents[1] / "tools/export_site.py"
)
assert spec is not None and spec.loader is not None
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout.decode().strip()


@pytest.fixture
def source_repo(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init")
    (repo / "packages/schedule_validator/src/schedule_validator").mkdir(parents=True)
    (repo / "packages/schedule_validator/src/schedule_validator/__init__.py").write_text("committed\n")
    (repo / "packages/schedule_validator/README.md").write_text("validator\n")
    (repo / "packages/schedule_validator/LICENSE.txt").write_text("validator license\n")
    (repo / "solver.py").write_text("private solver\n")
    (repo / ".env").write_text("private environment\n")
    git(repo, "add", "packages", "solver.py")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "snapshot")
    return repo


def test_exports_only_committed_validator_files_without_history(source_repo, tmp_path):
    validator = source_repo / "packages/schedule_validator"
    (validator / "src/schedule_validator/__init__.py").write_text("uncommitted\n")
    (validator / "untracked.py").write_text("untracked\n")
    destination = tmp_path / "export"

    commit, count = exporter.export_snapshot(source_repo, "HEAD", destination)

    assert commit == git(source_repo, "rev-parse", "HEAD")
    assert count == 3
    assert (destination / "packages/schedule_validator/src/schedule_validator/__init__.py").read_text() == "committed\n"
    assert (destination / "packages/schedule_validator/LICENSE.txt").read_text() == "validator license\n"
    assert not (destination / "packages/schedule_validator/untracked.py").exists()
    assert not (destination / "solver.py").exists()
    assert not (destination / ".env").exists()
    assert not (destination / ".git").exists()
    assert ".env\n" in (destination / ".gitignore").read_text()


def test_rejects_unapproved_tracked_file_before_creating_output(source_repo, tmp_path):
    private = source_repo / "packages/schedule_validator/.env"
    private.write_text("private\n")
    git(source_repo, "add", "packages/schedule_validator/.env")
    git(source_repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "private file")
    destination = tmp_path / "export"

    with pytest.raises(ValueError, match="Unapproved validator file"):
        exporter.export_snapshot(source_repo, "HEAD", destination)
    assert not destination.exists()


def test_rejects_existing_output_and_source_repository(source_repo, tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep").write_text("preserve")
    with pytest.raises(ValueError, match="not an exporter-managed directory"):
        exporter.export_snapshot(source_repo, "HEAD", existing)
    with pytest.raises(ValueError, match="outside the source repository"):
        exporter.export_snapshot(source_repo, "HEAD", source_repo / "export")
    assert (existing / "keep").read_text() == "preserve"


def test_updates_managed_files_and_preserves_cloudflare_config(source_repo, tmp_path):
    destination = tmp_path / "export"
    exporter.export_snapshot(source_repo, "HEAD", destination)
    config = destination / "packages/schedule_validator/web/wrangler.jsonc"
    config.parent.mkdir(parents=True)
    config.write_text("cloudflare config")
    (source_repo / "packages/schedule_validator/README.md").unlink()
    (source_repo / "packages/schedule_validator/src/schedule_validator/__init__.py").write_text("new version\n")
    git(source_repo, "add", "-A", "packages")
    git(source_repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "update")

    exporter.export_snapshot(source_repo, "HEAD", destination)

    assert not (destination / "packages/schedule_validator/README.md").exists()
    exported_source = destination / "packages/schedule_validator/src/schedule_validator/__init__.py"
    assert exported_source.read_text() == "new version\n"
    assert config.read_text() == "cloudflare config"


def test_rejects_local_changes_without_modifying_other_files(source_repo, tmp_path):
    destination = tmp_path / "export"
    exporter.export_snapshot(source_repo, "HEAD", destination)
    readme = destination / "packages/schedule_validator/README.md"
    readme.write_text("local change\n")
    manifest = (destination / exporter.MANIFEST_NAME).read_bytes()

    with pytest.raises(ValueError, match="locally modified"):
        exporter.export_snapshot(source_repo, "HEAD", destination)
    assert readme.read_text() == "local change\n"
    assert (destination / exporter.MANIFEST_NAME).read_bytes() == manifest


def test_rejects_new_file_collision(source_repo, tmp_path):
    destination = tmp_path / "export"
    exporter.export_snapshot(source_repo, "HEAD", destination)
    new_file = "packages/schedule_validator/src/schedule_validator/new.py"
    (destination / new_file).write_text("local file\n")
    (source_repo / new_file).write_text("committed file\n")
    git(source_repo, "add", new_file)
    git(source_repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "new file")

    with pytest.raises(ValueError, match="overwrite an existing file"):
        exporter.export_snapshot(source_repo, "HEAD", destination)
    assert (destination / new_file).read_text() == "local file\n"


def test_accepts_windows_line_endings_in_exported_text(source_repo, tmp_path):
    destination = tmp_path / "export"
    exporter.export_snapshot(source_repo, "HEAD", destination)
    readme = destination / "packages/schedule_validator/README.md"
    readme.write_bytes(b"validator\r\n")
    exporter.export_snapshot(source_repo, "HEAD", destination)
    assert readme.read_bytes() == b"validator\n"


def test_rejects_invalid_revision_without_creating_output(source_repo, tmp_path):
    destination = tmp_path / "export"
    with pytest.raises(subprocess.CalledProcessError):
        exporter.export_snapshot(source_repo, "not-a-revision", destination)
    assert not destination.exists()
