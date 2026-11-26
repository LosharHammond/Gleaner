"""Keep the computer from sleeping while downloads run. The screen may still turn off.

Windows: SetThreadExecutionState · macOS: caffeinate · Linux: systemd-inhibit (when available).
Everything here is best-effort: if a mechanism isn't available, downloads still work as before.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import threading

# Chrome switches that stop it from slowing down or freezing pages when the window is hidden,
# minimised or the screen is off.
CHROME_BACKGROUND_FLAGS = [
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
]

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


class KeepAwake:
    """Reference-counted 'don't sleep' switch: on while at least one job holds it."""

    def __init__(self) -> None:
        self._count = 0
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def active(self) -> bool:
        return self._count > 0

    def acquire(self) -> None:
        with self._lock:
            self._count += 1
            if self._count == 1:
                self._on()

    def release(self) -> None:
        with self._lock:
            self._count = max(0, self._count - 1)
            if self._count == 0:
                self._off()

    def __enter__(self) -> "KeepAwake":
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    # ------------------------------------------------------------------ platform specifics
    def _on(self) -> None:
        system = platform.system()
        try:
            if system == "Windows":
                # The flag belongs to the thread that sets it, so a small helper thread holds it.
                self._stop.clear()
                self._thread = threading.Thread(target=self._windows_hold, daemon=True, name="gleaner-keep-awake")
                self._thread.start()
            elif system == "Darwin" and shutil.which("caffeinate"):
                self._proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif shutil.which("systemd-inhibit"):
                self._proc = subprocess.Popen(
                    ["systemd-inhibit", "--what=sleep:idle", "--who=Gleaner", "--why=Downloading", "--mode=block",
                     "sleep", "infinity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError):
            self._proc = None

    def _windows_hold(self) -> None:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
        self._stop.wait()
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS)

    def _off(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread = None
        if self._proc is not None:
            try:
                self._proc.terminate()
            except OSError:
                pass
            self._proc = None


keep_awake = KeepAwake()
