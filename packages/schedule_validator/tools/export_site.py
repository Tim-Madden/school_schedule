"""Export a committed validator snapshot without the rest of the repository or its Git history."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_PATH = PurePosixPath("packages/schedule_validator")
MANIFEST_NAME = ".validator-export.json"
EXPORT_GITIGNORE = """\
__pycache__/
*.py[cod]
.pytest_cache/
build/
*.egg-info/
.env
.env.*
.dev.vars*
*.xlsx
*.csv
.wrangler/
packages/schedule_validator/web/wheels/
packages/schedule_validator/web/pyodide/
packages/schedule_validator/web/tests/node_modules/
"""


def _allowed(path: PurePosixPath) -> bool:
    parts = path.parts
    if ".." in parts or "\\" in str(path):
        return False
    if path in {
        PurePosixPath("README.md"),
        PurePosixPath("LICENSE.txt"),
        PurePosixPath("pyproject.toml"),
        PurePosixPath("website.py"),
        PurePosixPath("tools/build_site.py"),
        PurePosixPath("tools/export_site.py"),
        PurePosixPath("web/_headers"),
        PurePosixPath("web/index.html"),
        PurePosixPath("web/app.css"),
        PurePosixPath("web/app.js"),
        PurePosixPath("web/worker.js"),
        PurePosixPath("web/fonts/OFL.txt"),
    }:
        return True
    return (
        len(parts) >= 2
        and (
            (parts[0] in {"src", "tests"} and path.suffix == ".py")
            or (parts[:2] == ("web", "fonts") and len(parts) == 3 and path.suffix == ".woff2")
            or (parts[:2] == ("web", "tests") and len(parts) == 3 and path.suffix in {".mjs", ".json"})
        )
    )


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def _digest(path: PurePosixPath, content: bytes) -> str:
    if path.suffix != ".woff2":
        content = content.replace(b"\r\n", b"\n")
    return hashlib.sha256(content).hexdigest()


def _target(destination: Path, path: PurePosixPath) -> Path:
    target = destination
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError(f"Export path is a symbolic link: {target}")
    if not target.resolve().is_relative_to(destination.resolve()):
        raise ValueError(f"Export path escapes destination: {target}")
    return target


def _previous_files(destination: Path) -> dict[PurePosixPath, str]:
    manifest_path = destination / MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"Existing destination is not an exporter-managed directory: {destination}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
        raise ValueError(f"Invalid export manifest: {manifest_path}")
    previous = {}
    for name, digest in manifest["files"].items():
        path = PurePosixPath(name)
        if not path.is_relative_to(PACKAGE_PATH) or not _allowed(path.relative_to(PACKAGE_PATH)):
            raise ValueError(f"Unapproved path in export manifest: {name}")
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid digest in export manifest: {name}")
        previous[path] = digest
    if not previous:
        raise ValueError(f"Empty export manifest: {manifest_path}")
    return previous


def export_snapshot(repo: Path, revision: str, destination: Path) -> tuple[str, int]:
    if destination.is_symlink():
        raise ValueError(f"Destination cannot be a symbolic link: {destination}")
    if destination.resolve().is_relative_to(repo.resolve()):
        raise ValueError("Destination must be outside the source repository")
    updating = destination.exists()
    if updating and not destination.is_dir():
        raise ValueError(f"Destination is not a directory: {destination}")
    previous = _previous_files(destination) if updating else {}
    commit = _git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
    tree = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", f"{PACKAGE_PATH}/")
    files = []
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, _ = metadata.split(b" ", 2)
        path = PurePosixPath(raw_path.decode("utf-8"))
        relative = path.relative_to(PACKAGE_PATH)
        if mode not in {b"100644", b"100755"} or kind != b"blob" or not _allowed(relative):
            raise ValueError(f"Unapproved validator file in {commit}: {path}")
        files.append(path)
    if not files:
        raise ValueError(f"No validator files found in revision {commit}")

    contents = {path: _git(repo, "show", f"{commit}:{path}") for path in files}
    for path, digest in previous.items():
        target = _target(destination, path)
        if not target.is_file() or _digest(path, target.read_bytes()) != digest:
            raise ValueError(f"Previously exported file is missing or locally modified: {target}")
    for path in contents.keys() - previous.keys():
        target = _target(destination, path)
        if target.exists() or target.is_symlink():
            raise ValueError(f"New export file would overwrite an existing file: {target}")

    if not updating:
        destination.mkdir(parents=True)
        (destination / ".gitignore").write_text(EXPORT_GITIGNORE, encoding="utf-8")
    for path, content in contents.items():
        target = _target(destination, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    for path in previous.keys() - contents.keys():
        _target(destination, path).unlink()
    manifest = {"version": 1, "commit": commit, "files": {str(p): _digest(p, c) for p, c in contents.items()}}
    (destination / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return commit, len(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Validator-only export directory (created if needed)")
    parser.add_argument("--revision", default="HEAD", help="Committed Git revision to export (default: HEAD)")
    args = parser.parse_args(argv)
    try:
        commit, count = export_snapshot(REPO_ROOT, args.revision, args.destination)
    except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            detail = exc.stderr.decode(errors="replace").strip()
        else:
            detail = str(exc)
        print(f"Export failed: {detail}", file=sys.stderr)
        return 1
    print(f"Exported {count} committed validator files from {commit} to {args.destination}")
    print("Review the export and its Git diff; nothing was committed or pushed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
