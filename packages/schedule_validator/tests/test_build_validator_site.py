"""Release consistency for the browser validator's wheel manifest."""

import importlib.util
import json
import threading
import urllib.request
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "build_validator_site", Path(__file__).resolve().parents[1] / "tools" / "build_site.py"
)
assert spec is not None and spec.loader is not None
site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site)


def test_default_site_paths_are_inside_package():
    package_dir = Path(__file__).resolve().parents[1]
    assert site.PACKAGE_DIR == package_dir
    assert site.DEFAULT_OUT == package_dir / "web" / "wheels"
    assert site.DEFAULT_PYODIDE_DIR == package_dir / "web" / "pyodide"
    assert (package_dir / "web" / "index.html").is_file()


def _fake_build(monkeypatch, content):
    def run(args):
        destination = args[args.index("-w") + 1] if "-w" in args else args[args.index("-d") + 1]
        if "wheel" in args:
            (site.Path(destination) / "schedule_validator-0.1.0-py3-none-any.whl").write_bytes(content)
        else:
            (site.Path(destination) / "dependency-1.0-py3-none-any.whl").write_bytes(b"dependency")

    monkeypatch.setattr(site, "_run", run)
    monkeypatch.setattr(site, "_package_version", lambda: "0.1.0")


def test_build_keeps_content_addressed_wheels_from_previous_release(tmp_path, monkeypatch):
    out = tmp_path / "wheels"
    _fake_build(monkeypatch, b"old validator")
    old = site.build(out, build_isolation=False)
    _fake_build(monkeypatch, b"new validator")
    new = site.build(out, build_isolation=False)

    old_wheel = next(item for item in old["wheels"] if item["file"].startswith("schedule_validator"))
    new_wheel = next(item for item in new["wheels"] if item["file"].startswith("schedule_validator"))
    assert old_wheel["file"] == new_wheel["file"]
    assert old_wheel["sha256"] != new_wheel["sha256"]
    assert (out / "sha256" / old_wheel["sha256"] / old_wheel["file"]).read_bytes() == b"old validator"
    assert (out / "sha256" / new_wheel["sha256"] / new_wheel["file"]).read_bytes() == b"new validator"
    assert (out / new_wheel["file"]).read_bytes() == b"new validator"
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8")) == new
    assert new["content_addressed"] is True


def test_failed_build_preserves_published_release(tmp_path, monkeypatch):
    out = tmp_path / "wheels"
    _fake_build(monkeypatch, b"working validator")
    manifest = site.build(out, build_isolation=False)

    def fail(_args):
        raise RuntimeError("build failed")

    monkeypatch.setattr(site, "_run", fail)
    with pytest.raises(RuntimeError, match="build failed"):
        site.build(out, build_isolation=False)
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8")) == manifest
    for wheel in manifest["wheels"]:
        assert site._sha256(out / "sha256" / wheel["sha256"] / wheel["file"]) == wheel["sha256"]


def test_first_build_retains_existing_legacy_wheels(tmp_path, monkeypatch):
    out = tmp_path / "wheels"
    out.mkdir()
    legacy = out / "schedule_validator-0.1.0-py3-none-any.whl"
    legacy.write_bytes(b"legacy validator")
    old_digest = site._sha256(legacy)
    _fake_build(monkeypatch, b"new validator")
    site.build(out, build_isolation=False)
    assert (out / "sha256" / old_digest / legacy.name).read_bytes() == b"legacy validator"


def test_main_builds_without_starting_server_by_default(monkeypatch):
    events = []
    monkeypatch.setattr(site, "build", lambda out, build_isolation: events.append(("build", out)) or {"wheels": []})
    monkeypatch.setattr(site, "vendor_pyodide", lambda dest: events.append(("vendor", dest)) or 0)
    monkeypatch.setattr(site, "serve_site", lambda path: events.append(("serve", path)) or 0)

    assert site.main([]) == 0
    assert [event[0] for event in events] == ["build", "vendor"]
    assert site.main(["--serve"]) == 0
    assert [event[0] for event in events] == ["build", "vendor", "build", "vendor", "serve"]
    assert events[-1][1] == site.DEFAULT_OUT.parent


def test_serve_rejects_custom_asset_directories_before_build(tmp_path, monkeypatch):
    monkeypatch.setattr(site, "build", lambda *_args, **_kwargs: pytest.fail("build should not run"))
    with pytest.raises(SystemExit) as exc:
        site.main(["--serve", "--out", str(tmp_path)])
    assert exc.value.code == 2


def test_serve_opens_browser_and_serves_only_localhost(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("validator ready", encoding="utf-8")
    results = []
    threads = []
    original_server = site.http.server.ThreadingHTTPServer

    class TestServer(original_server):
        def serve_forever(self):
            def request_and_stop():
                try:
                    with urllib.request.urlopen(results[0], timeout=5) as response:
                        results.append(response.read().decode())
                finally:
                    self.shutdown()

            thread = threading.Thread(target=request_and_stop)
            threads.append(thread)
            thread.start()
            return super().serve_forever(poll_interval=0.01)

    monkeypatch.setattr(site.http.server, "ThreadingHTTPServer", TestServer)
    monkeypatch.setattr(site.webbrowser, "open", lambda url: results.append(url) or True)
    assert site.serve_site(tmp_path, port=0) == 0
    threads[0].join(timeout=5)
    assert results[0].startswith("http://127.0.0.1:")
    assert results[1] == "validator ready"


def test_serve_reports_port_errors(monkeypatch, tmp_path, capsys):
    def fail(_address, _handler):
        raise OSError("address already in use")

    monkeypatch.setattr(site.http.server, "ThreadingHTTPServer", fail)
    monkeypatch.setattr(site.webbrowser, "open", lambda _url: pytest.fail("browser should not open"))
    assert site.serve_site(tmp_path) == 1
    assert "port 8000" in capsys.readouterr().err


@pytest.mark.parametrize("browser_error", [False, True])
def test_serve_keeps_running_if_browser_cannot_open(monkeypatch, tmp_path, capsys, browser_error):
    class TestServer:
        server_address = ("127.0.0.1", 8000)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def serve_forever(self):
            raise KeyboardInterrupt

    def open_browser(_url):
        if browser_error:
            raise site.webbrowser.Error("no browser")
        return False

    monkeypatch.setattr(site.http.server, "ThreadingHTTPServer", lambda *_args: TestServer())
    monkeypatch.setattr(site.webbrowser, "open", open_browser)
    assert site.serve_site(tmp_path) == 0
    captured = capsys.readouterr()
    assert "http://127.0.0.1:8000/" in captured.out
    assert "Could not open the browser automatically" in captured.err
    assert "Local validator stopped" in captured.out
