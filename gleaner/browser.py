"""Starts/attaches to the user's Chrome (or a Playwright profile) and keeps one shared session."""

from __future__ import annotations

import asyncio
import os
import platform
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError

from .awake import CHROME_BACKGROUND_FLAGS
from .core import BrowserSession, SessionError, chrome_launch_help
from .library import Library


def chrome_profile_dir() -> Path:
    if platform.system() == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "wtr-chrome"
    return Path.home() / ".wtr-chrome"


def find_browser_executable() -> str | None:
    system = platform.system()
    if system == "Windows":
        candidates = []
        for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(key)
            if root:
                candidates += [Path(root) / "Google/Chrome/Application/chrome.exe",
                               Path(root) / "Microsoft/Edge/Application/msedge.exe"]
    elif system == "Darwin":
        candidates = [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                      Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    else:
        candidates = [Path(p) for p in ("/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium",
                                        "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge")]
    for path in candidates:
        if path.exists():
            return str(path)
    return None


def cdp_listening(cdp_url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{cdp_url.rstrip('/')}/json/version", timeout=2) as resp:
            return resp.status == 200
    except OSError:
        return False


def launch_debug_chrome(cdp_url: str) -> str:
    """Start Chrome/Edge with remote debugging on a dedicated profile. Returns the executable used."""
    exe = find_browser_executable()
    if exe is None:
        raise SessionError("Could not find Chrome or Edge on this computer. Install Google Chrome, then try again.")
    port = cdp_url.rsplit(":", 1)[-1].strip("/") or "9222"
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={chrome_profile_dir()}", "--no-first-run",
            *CHROME_BACKGROUND_FLAGS, "about:blank"]
    flags = 0
    if platform.system() == "Windows":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
                     start_new_session=platform.system() != "Windows")
    return exe


class BrowserManager:
    """One Playwright connection shared by every browser-based job."""

    def __init__(self, library: Library) -> None:
        self.library = library
        self._pw: Playwright | None = None
        self._pw_cm: Any = None
        self._browser: Browser | None = None
        self.session: BrowserSession | None = None
        self.lock = asyncio.Lock()
        self.last_error: str | None = None

    def status(self) -> dict[str, Any]:
        settings = self.library.settings()
        connected = bool(self.session and not self.session.page.is_closed()
                         and (self._browser is None or self._browser.is_connected()))
        return {
            "connected": connected,
            "mode": settings["browser_mode"],
            "cdp_url": settings["cdp_url"],
            "chrome_listening": cdp_listening(settings["cdp_url"]) if settings["browser_mode"] == "cdp" else None,
            "executable": find_browser_executable(),
            "error": self.last_error,
        }

    async def _playwright(self) -> Playwright:
        if self._pw is None:
            self._pw_cm = async_playwright()
            self._pw = await self._pw_cm.__aenter__()
        return self._pw

    async def ensure(self) -> BrowserSession:
        async with self.lock:
            if self.session and not self.session.page.is_closed() and (self._browser is None or self._browser.is_connected()):
                return self.session
            await self._drop()
            settings = self.library.settings()
            pw = await self._playwright()
            try:
                if settings["browser_mode"] == "profile":
                    profile = self.library.root / ".browser-profile"
                    context = await pw.chromium.launch_persistent_context(str(profile), headless=False, no_viewport=True,
                                                                          args=CHROME_BACKGROUND_FLAGS)
                    page = context.pages[0] if context.pages else await context.new_page()
                    self.session = BrowserSession(context, page, "profile", True)
                else:
                    cdp_url = settings["cdp_url"]
                    if not cdp_listening(cdp_url):
                        if not settings.get("auto_start_chrome", True):
                            raise SessionError(f"Chrome isn't running with remote debugging on {cdp_url}.\n\n{chrome_launch_help()}")
                        launch_debug_chrome(cdp_url)
                        for _ in range(40):
                            await asyncio.sleep(0.5)
                            if cdp_listening(cdp_url):
                                break
                        else:
                            raise SessionError("Chrome was started but didn't open its debugging port. Close every "
                                               "window of the Gleaner Chrome profile and try again.")
                    browser = await pw.chromium.connect_over_cdp(cdp_url, timeout=15_000)
                    self._browser = browser
                    context = browser.contexts[0] if browser.contexts else await browser.new_context()
                    page = await context.new_page()
                    self.session = BrowserSession(context, page, "cdp", False)
            except PlaywrightError as exc:
                self.last_error = str(exc).splitlines()[0]
                raise SessionError(f"Couldn't open the browser: {self.last_error}") from exc
            except SessionError as exc:
                self.last_error = str(exc).splitlines()[0]
                raise
            self.last_error = None
            self.session.reopen = self._reopen
            return self.session

    async def _reopen(self) -> BrowserSession:
        """Used by a job whose browser was closed: reconnect (relaunching Chrome if allowed)."""
        await self._drop()
        return await self.ensure()

    async def _drop(self) -> None:
        if self.session is not None:
            await self.session.close()
        self.session = None
        self._browser = None

    async def shutdown(self) -> None:
        await self._drop()
        if self._pw_cm is not None:
            try:
                await self._pw_cm.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001 - best effort on shutdown
                pass
        self._pw = None
        self._pw_cm = None
