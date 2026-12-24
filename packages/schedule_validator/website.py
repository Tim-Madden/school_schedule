"""Launch the validator website manager or run a website task from the command line."""

from __future__ import annotations

import argparse
import json
import queue
import runpy
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PACKAGE_DIR / "tools"))

import build_site  # noqa: E402
import export_site  # noqa: E402


def configured_export_dir(repo_root: Path) -> Path:
    config_path = repo_root / "config.py"
    if config_path.is_file():
        config = runpy.run_path(str(config_path))
        if "VALIDATOR_EXPORT_DIR" in config:
            return Path(config["VALIDATOR_EXPORT_DIR"]).expanduser()
    return Path.home() / "validator-export"


DEFAULT_EXPORT = configured_export_dir(PACKAGE_DIR.parents[1])


def export_status(destination: Path) -> str:
    if not destination.exists():
        return f"Export folder: {destination}\nNot exported yet."
    export_site._previous_files(destination)
    manifest = json.loads((destination / export_site.MANIFEST_NAME).read_text(encoding="utf-8"))
    commit = manifest.get("commit")
    if not isinstance(commit, str) or not commit:
        raise ValueError(f"Invalid commit in export manifest: {destination / export_site.MANIFEST_NAME}")
    result = f"Export folder: {destination}\nLast exported commit: {commit}"
    if not (destination / ".git").exists():
        return result + "\nGit: not initialized. Review the export, then create a separate Git repository."
    changes = export_site._git(destination, "status", "--short", "--untracked-files=normal").decode(
        "utf-8", errors="replace"
    ).strip()
    return result + (f"\nGit changes to review:\n{changes}" if changes else "\nGit: clean.")


def export_validator(destination: Path, revision: str = "HEAD") -> str:
    changes = export_site._git(
        export_site.REPO_ROOT, "status", "--short", "--untracked-files=normal", "--", str(export_site.PACKAGE_PATH)
    ).decode("utf-8", errors="replace").strip()
    commit, count = export_site.export_snapshot(export_site.REPO_ROOT, revision, destination)
    warning = "\nUncommitted validator changes were not exported." if changes else ""
    return (
        f"Exported {count} committed validator files from {commit}.\n"
        f"Destination: {destination}\nReview all changes before committing or pushing.{warning}"
    )


def error_message(exc: BaseException) -> str:
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        detail = exc.stderr.decode(errors="replace").strip()
        return f"{exc}\n{detail}"
    return f"{type(exc).__name__}: {exc}"


def start_local_site(port: int = 8000):
    result = build_site.main([])
    if result:
        raise RuntimeError(f"Site build failed with exit code {result}")
    server = build_site.create_site_server(build_site.DEFAULT_OUT.parent, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        thread.start()
    except RuntimeError:
        server.server_close()
        raise
    return server


def scale_gui_fonts(root) -> None:
    from tkinter import font

    for name in font.names(root):
        named_font = font.nametofont(name, root=root)
        named_font.configure(size=int(named_font.cget("size")) * 2)


def launch_gui() -> int:
    try:
        import tkinter as tk
        from tkinter import font, messagebox, scrolledtext, ttk
    except ImportError as exc:
        print(f"Desktop manager requires tkinter: {exc}", file=sys.stderr)
        return 1

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Could not open desktop manager: {exc}", file=sys.stderr)
        return 1
    root.title("Schedule Validator Website")
    root.geometry(f"{min(1200, root.winfo_screenwidth())}x{min(800, root.winfo_screenheight() - 80)}")
    scale_gui_fonts(root)
    ttk.Style(root).configure(".", font="TkDefaultFont")
    title_font = font.Font(
        root=root, family=font.nametofont("TkDefaultFont", root=root).actual("family"), size=28, weight="bold"
    )
    events: queue.Queue = queue.Queue()
    destination = tk.StringVar(value=str(DEFAULT_EXPORT))
    state = {"busy": False, "server": None}

    frame = ttk.Frame(root, padding=12)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Schedule Validator Website", font=title_font).pack(anchor="w")
    ttk.Label(frame, text="Local testing and committed validator-only exports").pack(anchor="w", pady=(0, 10))
    ttk.Label(frame, text="Export folder:").pack(anchor="w")
    ttk.Entry(frame, textvariable=destination).pack(fill="x", pady=(0, 10))
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    buttons.columnconfigure(0, weight=1)
    buttons.columnconfigure(1, weight=1)
    output = scrolledtext.ScrolledText(frame, wrap="word", height=16, state="disabled", font="TkFixedFont")
    output.pack(fill="both", expand=True, pady=(12, 0))

    def show(message: str) -> None:
        output.configure(state="normal")
        output.insert("end", message.rstrip() + "\n\n")
        output.see("end")
        output.configure(state="disabled")

    def path() -> Path:
        value = destination.get().strip()
        if not value:
            raise ValueError("Enter an export folder.")
        return Path(value).expanduser()

    def update_buttons() -> None:
        busy = state["busy"]
        build_button.configure(state="disabled" if busy or state["server"] else "normal")
        stop_button.configure(state="normal" if not busy and state["server"] else "disabled")
        export_button.configure(state="disabled" if busy else "normal")
        status_button.configure(state="disabled" if busy else "normal")

    def start_task(label, action) -> None:
        state["busy"] = True
        update_buttons()
        show(label)

        def run() -> None:
            try:
                events.put(("result", action()))
            except (Exception, SystemExit) as exc:
                events.put(("error", error_message(exc)))
            finally:
                events.put(("done", None))

        threading.Thread(target=run, daemon=True).start()

    def build_and_launch() -> None:
        start_task(
            "Building the site. The first build downloads dependencies; see the terminal for details.",
            lambda: ("server", start_local_site()),
        )

    def stop_site() -> None:
        server = state["server"]
        if server:
            server.shutdown()
            server.server_close()
            state["server"] = None
            show("Local site stopped.")
            update_buttons()

    def export() -> None:
        try:
            target = path()
        except ValueError as exc:
            show(error_message(exc))
            return
        start_task("Exporting committed HEAD; uncommitted changes are not included.", lambda: export_validator(target))

    def show_status() -> None:
        try:
            target = path()
        except ValueError as exc:
            show(error_message(exc))
            return
        start_task("Checking export status...", lambda: export_status(target))

    def process_events() -> None:
        while True:
            try:
                kind, value = events.get_nowait()
            except queue.Empty:
                break
            if kind == "result":
                if isinstance(value, tuple) and value[0] == "server":
                    state["server"] = value[1]
                    url = f"http://127.0.0.1:{value[1].server_address[1]}/"
                    show(f"Local site is running at {url}\nKeep this window open while testing.")
                    try:
                        if not webbrowser.open(url):
                            show(f"Browser did not open. Open {url} manually.")
                    except webbrowser.Error as exc:
                        show(f"Could not open browser: {exc}\nOpen {url} manually.")
                else:
                    show(value)
            elif kind == "error":
                show(f"Task failed: {value}")
            else:
                state["busy"] = False
                update_buttons()
        root.after(100, process_events)

    def close() -> None:
        if state["busy"]:
            messagebox.showwarning("Task running", "Wait for the current task to finish before closing.")
            return
        stop_site()
        root.destroy()

    build_button = ttk.Button(buttons, text="Build and open local site", command=build_and_launch)
    build_button.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 6))
    stop_button = ttk.Button(buttons, text="Stop local site", command=stop_site)
    stop_button.grid(row=0, column=1, sticky="ew", pady=(0, 6))
    export_button = ttk.Button(buttons, text="Export validator", command=export)
    export_button.grid(row=1, column=0, sticky="ew", padx=(0, 6))
    status_button = ttk.Button(buttons, text="Export status", command=show_status)
    status_button.grid(row=1, column=1, sticky="ew")
    update_buttons()
    show("Exports use committed Git revisions only. Nothing is committed, pushed, or sent to Cloudflare.")
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(100, process_events)
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("gui", help="Open the desktop manager (default)")
    commands.add_parser("serve", help="Build and serve the site locally")
    export_parser = commands.add_parser("export", help="Export committed validator files")
    export_parser.add_argument("--destination", type=Path, default=DEFAULT_EXPORT)
    export_parser.add_argument("--revision", default="HEAD")
    status_parser = commands.add_parser("status", help="Show export and Git status")
    status_parser.add_argument("--destination", type=Path, default=DEFAULT_EXPORT)
    args = parser.parse_args(argv)
    try:
        if args.command in (None, "gui"):
            return launch_gui()
        if args.command == "serve":
            return build_site.main(["--serve"])
        if args.command == "export":
            print(export_validator(args.destination.expanduser(), args.revision))
        else:
            print(export_status(args.destination.expanduser()))
    except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError) as exc:
        print(f"Website task failed: {error_message(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
