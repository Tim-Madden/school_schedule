import importlib.util
import json
import subprocess
import urllib.request
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("website", Path(__file__).resolve().parents[1] / "website.py")
assert spec is not None and spec.loader is not None
website = importlib.util.module_from_spec(spec)
spec.loader.exec_module(website)


def test_export_directory_uses_config_if_present(tmp_path):
    desired = tmp_path / "chosen-export"
    (tmp_path / "config.py").write_text(f"VALIDATOR_EXPORT_DIR = {str(desired)!r}\n", encoding="utf-8")
    assert website.configured_export_dir(tmp_path) == desired


def test_export_directory_defaults_when_config_or_setting_is_absent(tmp_path):
    assert website.configured_export_dir(tmp_path) == Path.home() / "validator-export"
    (tmp_path / "config.py").write_text("OTHER_SETTING = True\n", encoding="utf-8")
    assert website.configured_export_dir(tmp_path) == Path.home() / "validator-export"


def test_export_directory_reports_invalid_config(tmp_path):
    (tmp_path / "config.py").write_text("raise RuntimeError('invalid config')\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="invalid config"):
        website.configured_export_dir(tmp_path)


def test_status_before_export(tmp_path):
    status = website.export_status(tmp_path / "export")
    assert "Not exported yet" in status


def test_status_shows_commit_and_git_changes(tmp_path):
    destination = tmp_path / "export"
    destination.mkdir()
    (destination / website.export_site.MANIFEST_NAME).write_text(
        json.dumps(
            {
                "version": 1,
                "commit": "abc123",
                "files": {"packages/schedule_validator/README.md": "a" * 64},
            }
        )
    )
    assert "Git: not initialized" in website.export_status(destination)
    subprocess.run(["git", "-C", str(destination), "init"], check=True, capture_output=True)
    status = website.export_status(destination)
    assert "abc123" in status
    assert "Git changes to review" in status
    assert website.export_site.MANIFEST_NAME in status


def test_export_warns_about_uncommitted_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(website.export_site, "_git", lambda *_args: b" M packages/schedule_validator/README.md")
    monkeypatch.setattr(website.export_site, "export_snapshot", lambda *_args: ("abc123", 3))
    result = website.export_validator(tmp_path / "export")
    assert "abc123" in result
    assert "Uncommitted validator changes were not exported" in result


def test_local_site_builds_serves_and_stops(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("site is ready", encoding="utf-8")
    builds = []
    monkeypatch.setattr(website.build_site, "main", lambda args: builds.append(args) or 0)
    monkeypatch.setattr(website.build_site, "DEFAULT_OUT", tmp_path / "wheels")
    server = website.start_local_site(port=0)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/", timeout=5) as response:
            assert response.read() == b"site is ready"
    finally:
        server.shutdown()
        server.server_close()
    assert builds == [[]]


def test_local_site_does_not_start_after_failed_build(monkeypatch):
    monkeypatch.setattr(website.build_site, "main", lambda _args: 1)
    with pytest.raises(RuntimeError, match="exit code 1"):
        website.start_local_site(port=0)


def test_gui_fonts_double_positive_and_pixel_sizes(monkeypatch):
    from tkinter import font

    class FakeFont:
        def __init__(self, size):
            self.size = size

        def cget(self, option):
            assert option == "size"
            return self.size

        def configure(self, *, size):
            self.size = size

    fonts = {"default": FakeFont(9), "fixed": FakeFont(-12)}
    root = object()
    monkeypatch.setattr(font, "names", lambda window: fonts if window is root else {})
    monkeypatch.setattr(font, "nametofont", lambda name, root: fonts[name])
    website.scale_gui_fonts(root)
    assert fonts["default"].size == 18
    assert fonts["fixed"].size == -24


def test_cli_dispatch_and_errors(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(website.build_site, "main", lambda args: calls.append(args) or 0)
    assert website.main(["serve"]) == 0
    assert calls == [["--serve"]]
    assert website.main(["status", "--destination", str(tmp_path / "missing")]) == 0
    assert "Not exported yet" in capsys.readouterr().out
    monkeypatch.setattr(website, "export_validator", lambda *_args: (_ for _ in ()).throw(ValueError("conflict")))
    assert website.main(["export"]) == 1
    assert "conflict" in capsys.readouterr().err


def test_invalid_manifest_is_reported(tmp_path):
    destination = tmp_path / "export"
    destination.mkdir()
    (destination / website.export_site.MANIFEST_NAME).write_text("{}")
    with pytest.raises(ValueError, match="Invalid export manifest"):
        website.export_status(destination)
