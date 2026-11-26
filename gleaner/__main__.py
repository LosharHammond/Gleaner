"""Command line entry point.

    python -m gleaner                 start the app and open it in your browser
    python -m gleaner --port 8000     use another port
    python -m gleaner check           check followed items for new content and download it, then exit
                                      (for Windows Task Scheduler / cron)
"""

from __future__ import annotations

import argparse
import asyncio
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .library import Library, default_library_root


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex((host, port)) != 0


async def run_check(library: Library) -> int:
    from .browser import BrowserManager
    from .jobs import JobManager
    from .registry import submit

    browser = BrowserManager(library)
    manager = JobManager(library, browser)
    manager.start()
    submit(manager, "check", {"download": True}, title="Scheduled update")
    await asyncio.sleep(1)
    while any(j.status in ("queued", "running", "challenge") for j in manager.jobs.values()):
        await asyncio.sleep(2)
    for job_id in manager.order:
        job = manager.jobs[job_id]
        print(f"[{job.status}] {job.title}: {job.result or job.error}")
    await manager.stop()
    await browser.shutdown()
    return 0 if all(j.status == "done" for j in manager.jobs.values()) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gleaner", description="Gleaner — your personal web collector.")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "check"])
    parser.add_argument("--port", type=int, default=7878)
    parser.add_argument("--library", type=Path, default=None, help=f"library folder (default: {default_library_root()})")
    parser.add_argument("--no-browser", action="store_true", help="don't open the app in your browser")
    parser.add_argument("--version", action="version", version=f"Gleaner {__version__}")
    args = parser.parse_args(argv)
    library = Library(args.library)

    if args.command == "check":
        return asyncio.run(run_check(library))

    import uvicorn

    from .server import create_app

    host = "127.0.0.1"
    url = f"http://{host}:{args.port}/"
    if not port_free(host, args.port):
        print(f"Gleaner already seems to be running — opening {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    print(f"Gleaner {__version__}\n  App:     {url}\n  Library: {library.root}\n  Stop:    press Ctrl+C in this window\n")
    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(1.2), webbrowser.open(url)), daemon=True).start()
    uvicorn.run(create_app(library), host=host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
