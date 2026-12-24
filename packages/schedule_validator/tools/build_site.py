"""Build the static validator site's Python runtime and wheels.

Usage (from the repo root, with the class_sched_solver conda python):

    python packages/schedule_validator/tools/build_site.py [--serve] [--out PATH] [--pyodide-dir PATH]

Produces in ``--out``:
  * the ``schedule_validator`` wheel built from ``packages/schedule_validator``;
  * pinned pure-Python dependency wheels that Pyodide does not ship (pandera, openpyxl, ...);
  * ``manifest.json`` (file names + sha256, package and Pyodide versions) read by ``worker.js``.

Produces in ``--pyodide-dir`` a self-hosted copy of the Pyodide runtime plus the Pyodide packages the validator
needs, so the site makes no third-party requests (works behind tracker blockers and allows a ``'self'``-only CSP).
Downloads are verified against ``pyodide-lock.json`` and reused on later builds.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PACKAGE_DIR / "web" / "wheels"
DEFAULT_PYODIDE_DIR = PACKAGE_DIR / "web" / "pyodide"

# Keep in sync with web/tests/package.json.
PYODIDE_VERSION = "314.0.8"
PYODIDE_PYTHON = "3.14"
PYODIDE_CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/"
PYODIDE_CORE_FILES = ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]
MAX_SITE_FILE_BYTES = 25 * 1024 * 1024  # Cloudflare Pages per-file limit

# Shipped with Pyodide; loaded with pyodide.loadPackage().
PYODIDE_PACKAGES = ["micropip", "pandas", "numpy", "pydantic", "python-dateutil", "packaging", "typing-extensions"]

# Not shipped with Pyodide; vendored as pure-Python wheels and installed with micropip (deps=False).
VENDORED_WHEELS = [
    "pandera==0.32.1",
    "openpyxl==3.1.5",
    "et_xmlfile==2.0.0",
    "typeguard==4.6.0",
    "typing_inspect==0.9.0",
    "mypy_extensions==1.1.0",
]


def _run(args: list[str]) -> None:
    print("+", " ".join(args), flush=True)
    subprocess.run(args, check=True)


def _package_version() -> str:
    text = (PACKAGE_DIR / "src" / "schedule_validator" / "_version.py").read_text(encoding="utf-8")
    match = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", text)
    if not match:
        raise SystemExit("Could not read __version__ from _version.py")
    return match.group(1)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        shutil.copyfile(source, temp_path)
        temp_path.replace(destination)
    finally:
        temp_path.unlink(missing_ok=True)


def _retain_wheel(source: Path, out: Path) -> str:
    digest = _sha256(source)
    destination = out / "sha256" / digest / source.name
    if not destination.exists() or _sha256(destination) != digest:
        _atomic_copy(source, destination)
    return digest


def build(out: Path, *, build_isolation: bool) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="validator-build-", dir=out.parent) as temp:
        staged = Path(temp)
        wheel_cmd = [sys.executable, "-m", "pip", "wheel", str(PACKAGE_DIR), "--no-deps", "-w", str(staged)]
        if not build_isolation:
            wheel_cmd.append("--no-build-isolation")
        _run(wheel_cmd)

        _run([
            sys.executable, "-m", "pip", "download", *VENDORED_WHEELS,
            "--no-deps", "--only-binary=:all:", "--python-version", PYODIDE_PYTHON, "-d", str(staged),
        ])

        version = _package_version()
        wheels = sorted(staged.glob("*.whl"))
        not_pure = [w.name for w in wheels if not w.name.endswith("-none-any.whl")]
        if not_pure:
            raise SystemExit(f"Non pure-Python wheels cannot run in Pyodide: {not_pure}")
        validator = [w.name for w in wheels if w.name.startswith(f"schedule_validator-{version}-")]
        if len(validator) != 1:
            raise SystemExit(f"Expected exactly one schedule_validator {version} wheel, found {validator}")

        for existing in out.glob("*.whl"):
            _retain_wheel(existing, out)
        wheel_entries = [{"file": w.name, "sha256": _retain_wheel(w, out)} for w in wheels]
        manifest = {
            "package": "schedule_validator",
            "package_version": version,
            "pyodide_version": PYODIDE_VERSION,
            "pyodide_packages": PYODIDE_PACKAGES,
            "validator_wheel": validator[0],
            "content_addressed": True,
            "wheels": wheel_entries,
        }
        # Keep the original paths for clients running an older worker.
        for wheel in wheels:
            _atomic_copy(wheel, out / wheel.name)
        manifest_file = staged / "manifest.json"
        manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        _atomic_copy(manifest_file, out / "manifest.json")
        return manifest


def _download(url: str, dest: Path) -> None:
    print(f"  downloading {url}", flush=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as response, tmp.open("wb") as fh:  # noqa: S310 (fixed https URL)
        while chunk := response.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)


def _package_closure(lock: dict, roots: list[str]) -> list[dict]:
    packages = {name.lower().replace("_", "-"): info for name, info in lock["packages"].items()}
    seen: dict[str, dict] = {}

    def walk(name: str) -> None:
        key = name.lower().replace("_", "-")
        if key in seen:
            return
        if key not in packages:
            raise SystemExit(f"Pyodide {PYODIDE_VERSION} does not ship '{name}'")
        seen[key] = packages[key]
        for dep in packages[key]["depends"]:
            walk(dep)

    for root in roots:
        walk(root)
    return [seen[k] for k in sorted(seen)]


def vendor_pyodide(dest: Path) -> int:
    """Self-host the Pyodide runtime + required packages in ``dest`` (cached between builds)."""
    marker = dest / ".pyodide-version"
    if dest.exists() and (not marker.exists() or marker.read_text().strip() != PYODIDE_VERSION):
        for stale in dest.iterdir():
            if stale.is_file():
                stale.unlink()
    dest.mkdir(parents=True, exist_ok=True)

    for name in PYODIDE_CORE_FILES:
        if not (dest / name).exists():
            _download(PYODIDE_CDN + name, dest / name)
    lock = json.loads((dest / "pyodide-lock.json").read_text(encoding="utf-8"))

    wanted = _package_closure(lock, PYODIDE_PACKAGES)
    for info in wanted:
        path = dest / info["file_name"]
        if path.exists() and _sha256(path) == info["sha256"]:
            continue
        _download(PYODIDE_CDN + info["file_name"], path)
        if _sha256(path) != info["sha256"]:
            path.unlink()
            raise SystemExit(f"Checksum mismatch for {info['file_name']}")

    keep = set(PYODIDE_CORE_FILES) | {info["file_name"] for info in wanted} | {marker.name}
    for extra in dest.iterdir():
        if extra.is_file() and extra.name not in keep:
            extra.unlink()
    too_big = [p.name for p in dest.iterdir() if p.stat().st_size > MAX_SITE_FILE_BYTES]
    if too_big:
        raise SystemExit(f"Files exceed the 25 MiB static-host limit: {too_big}")
    marker.write_text(PYODIDE_VERSION + "\n")
    return len(wanted)


def create_site_server(site_dir: Path, port: int = 8000) -> http.server.ThreadingHTTPServer:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site_dir))
    return http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)


def serve_site(site_dir: Path, port: int = 8000) -> int:
    try:
        server = create_site_server(site_dir, port)
    except OSError as exc:
        print(f"Could not start the local validator on port {port}: {exc}", file=sys.stderr)
        return 1

    with server:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        print(f"Validator ready at {url} (press Ctrl+C to stop).", flush=True)
        try:
            opened = webbrowser.open(url)
        except webbrowser.Error as exc:
            print(f"Could not open the browser automatically: {exc}", file=sys.stderr)
        else:
            if not opened:
                print(f"Could not open the browser automatically; open {url} yourself.", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nLocal validator stopped.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory for wheels + manifest.json")
    parser.add_argument(
        "--pyodide-dir", type=Path, default=DEFAULT_PYODIDE_DIR, help="Output directory for the self-hosted Pyodide"
    )
    parser.add_argument(
        "--build-isolation", action="store_true", help="Build the wheel in an isolated env (needs network)"
    )
    parser.add_argument("--serve", action="store_true", help="Serve the built site locally and open a browser")
    args = parser.parse_args(argv)
    if args.serve and (
        args.out.resolve() != DEFAULT_OUT.resolve() or args.pyodide_dir.resolve() != DEFAULT_PYODIDE_DIR.resolve()
    ):
        parser.error("--serve requires the default wheels and Pyodide output directories")
    manifest = build(args.out.resolve(), build_isolation=args.build_isolation)
    print(f"Wrote {len(manifest['wheels'])} wheels + manifest.json to {args.out}")
    count = vendor_pyodide(args.pyodide_dir.resolve())
    print(f"Self-hosted Pyodide {PYODIDE_VERSION} runtime + {count} packages in {args.pyodide_dir}")
    if args.serve:
        return serve_site(DEFAULT_OUT.parent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
