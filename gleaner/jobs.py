"""Job queue with live events. Jobs run in lanes so browser work stays one-at-a-time and paced."""

from __future__ import annotations

import asyncio
import random
import re
import time
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from .awake import keep_awake
from .browser import BrowserManager
from .library import Library

LANES = ("browser", "network", "local")
USER_AGENT = "Gleaner/1.0 (personal offline reader; https://github.com/gleaner-app/gleaner)"
RICH_MARKUP_RE = re.compile(r"\[/?[a-z ]*\]")


class JobCancelled(Exception):
    pass


@dataclass
class Job:
    id: str
    kind: str
    lane: str
    title: str
    params: dict[str, Any]
    status: str = "queued"          # queued | running | challenge | done | failed | cancelled
    item_id: str | None = None
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    total: int = 0
    done: int = 0
    failed: int = 0
    units: list[str] = field(default_factory=list)          # labels for the stalk row, in order
    unit_state: dict[str, str] = field(default_factory=dict)  # label -> pending|active|ok|skip|fail
    status_text: str = ""
    countdown_until: float | None = None
    countdown_label: str = ""
    challenge: str | None = None
    log: list[dict[str, Any]] = field(default_factory=list)
    result: str = ""
    error: str = ""

    def snapshot(self, with_log: bool = True) -> dict[str, Any]:
        data = {k: getattr(self, k) for k in self.__dataclass_fields__ if k not in ("log", "params")}
        data["params"] = {k: v for k, v in self.params.items() if k in ("url", "start", "end", "query", "formats")}
        data["log"] = self.log[-60:] if with_log else []
        data["now"] = time.time()
        return data


class JobUI:
    """Implements the UI interface the core engine expects (log, countdown, challenge …) by emitting events."""

    def __init__(self, job: Job, manager: "JobManager") -> None:
        self.job = job
        self.manager = manager

    def _emit(self) -> None:
        self.manager.publish(self.job)

    def log(self, message: Any, level: str = "info") -> None:
        text = getattr(message, "renderable", message)
        text = RICH_MARKUP_RE.sub("", str(text)).replace("\\[", "[")
        if "✗" in text or level == "error":
            level = "error"
        elif "✓" in text:
            level = "ok"
        elif "↻" in text or level == "warn":
            level = "warn"
        self.job.log.append({"t": time.time(), "level": level, "text": text.strip()})
        if len(self.job.log) > 400:
            del self.job.log[:100]
        self._emit()

    def bell(self) -> None:  # the web UI plays its own sound on challenge events
        pass

    def set_status(self, description: str, info: str = "") -> None:
        text = RICH_MARKUP_RE.sub("", description)
        self.job.status_text = f"{text} {info}".strip()
        self._emit()

    def set_total(self, total: int) -> None:
        self.job.total = total
        self._emit()

    def advance(self, info: str = "") -> None:
        self._emit()

    async def countdown(self, seconds: float, label: str) -> None:
        seconds = max(0.0, seconds)
        self.job.countdown_until = time.time() + seconds
        self.job.countdown_label = RICH_MARKUP_RE.sub("", label)
        self._emit()
        try:
            await asyncio.sleep(seconds)
        finally:
            self.job.countdown_until = None
            self.job.countdown_label = ""
            self._emit()

    def challenge_started(self, reason: str) -> None:
        self.job.challenge = reason
        self.job.status = "challenge"
        self.log(f"Action needed in your browser: {reason}. Complete the check there; Gleaner continues by itself.", "warn")

    def challenge_cleared(self) -> None:
        self.job.challenge = None
        self.job.status = "running"
        self.log("✓ Check cleared — continuing.")

    # ---- stalk row helpers
    def set_units(self, labels: list[str], states: dict[str, str] | None = None) -> None:
        self.job.units = labels
        self.job.unit_state = {label: (states or {}).get(label, "pending") for label in labels}
        self.job.total = len(labels)
        self._emit()

    def unit(self, label: str, state: str) -> None:
        previous = self.job.unit_state.get(label)
        self.job.unit_state[label] = state
        if state in ("ok", "skip") and previous not in ("ok", "skip"):
            self.job.done += 1
        if state == "fail" and previous != "fail":
            self.job.failed += 1
        if previous == "fail" and state in ("ok", "skip"):
            self.job.failed = max(0, self.job.failed - 1)   # a later retry succeeded
        self._emit()


class JobContext:
    """Everything a runner needs: library, browser, HTTP client, pacing and the UI."""

    def __init__(self, job: Job, manager: "JobManager") -> None:
        self.job = job
        self.manager = manager
        self.library: Library = manager.library
        self.browser: BrowserManager = manager.browser
        self.ui = JobUI(job, manager)
        self.settings = manager.library.settings()
        self._last_request: float | None = None
        self._http: httpx.AsyncClient | None = None

    async def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True,
                                           timeout=httpx.Timeout(30.0, read=120.0))
        return self._http

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    def delay_for(self, key: str) -> float:
        delays = self.settings.get("delays", {})
        base = float(delays.get(key, 1.0))
        if base >= 5:
            # never go below the configured delay: add 0..jitter seconds on top
            return base + random.uniform(0, float(self.settings.get("jitter", 0)))
        return max(0.0, base * random.uniform(0.8, 1.2))

    async def pace(self, key: str, label: str) -> None:
        """Sleep between requests (never before the first one)."""
        if self._last_request is not None:
            wait = self.delay_for(key)
            if wait >= 1.5:
                await self.ui.countdown(wait, label)
            else:
                await asyncio.sleep(wait)
        self._last_request = time.monotonic()


Runner = Callable[[JobContext], Awaitable[None]]


class JobManager:
    def __init__(self, library: Library, browser: BrowserManager) -> None:
        self.library = library
        self.browser = browser
        self.jobs: dict[str, Job] = {}
        self.order: list[str] = []
        self.queues: dict[str, asyncio.Queue[str]] = {}
        self.runners: dict[str, Runner] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._workers: list[asyncio.Task[None]] = []

    def start(self) -> None:
        for lane in LANES:
            self.queues[lane] = asyncio.Queue()
            self._workers.append(asyncio.create_task(self._worker(lane)))

    async def stop(self) -> None:
        for task in list(self.tasks.values()) + self._workers:
            task.cancel()

    # ---------------------------------------------------------------- events
    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self.subscribers.discard(queue)

    def publish(self, job: Job) -> None:
        event = {"type": "job", "job": job.snapshot()}
        self.broadcast(event)

    def broadcast(self, event: dict[str, Any]) -> None:
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    # ---------------------------------------------------------------- jobs
    def submit(self, kind: str, lane: str, title: str, params: dict[str, Any], runner: Runner,
               item_id: str | None = None) -> Job:
        job = Job(id=uuid.uuid4().hex[:10], kind=kind, lane=lane, title=title, params=params, item_id=item_id)
        self.jobs[job.id] = job
        self.order.append(job.id)
        self.runners[job.id] = runner
        if len(self.order) > 200:
            for old in self.order[:-200]:
                if self.jobs[old].status in ("done", "failed", "cancelled"):
                    self.jobs.pop(old, None)
                    self.runners.pop(old, None)
            self.order = [j for j in self.order if j in self.jobs]
        self.queues[lane].put_nowait(job.id)
        self.publish(job)
        return job

    def list(self) -> list[dict[str, Any]]:
        return [self.jobs[j].snapshot(with_log=False) for j in reversed(self.order) if j in self.jobs]

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        if job.status == "queued":
            job.status = "cancelled"
            job.finished = time.time()
            self.publish(job)
            return True
        task = self.tasks.get(job_id)
        if task is not None:
            task.cancel()
            return True
        return False

    def busy_item(self, item_id: str) -> bool:
        return any(j.item_id == item_id and j.status in ("queued", "running", "challenge") for j in self.jobs.values())

    async def _worker(self, lane: str) -> None:
        queue = self.queues[lane]
        while True:
            job_id = await queue.get()
            job = self.jobs.get(job_id)
            if job is None or job.status != "queued":
                continue
            task = asyncio.create_task(self._run(job))
            self.tasks[job.id] = task
            try:
                await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                cancelling = getattr(current, "cancelling", None)  # Python 3.11+
                if current is not None and (cancelling() if cancelling else current.cancelled()):
                    raise  # the worker itself is stopping, not just this job
            finally:
                self.tasks.pop(job.id, None)

    def _cleanup_empty_item(self, job: Job) -> None:
        """If a job created an item but saved nothing into it, don't leave an empty shell in the library."""
        if not job.item_id or job.status == "done" and job.done:
            return
        try:
            item = self.library.get(job.item_id)
        except KeyError:
            return
        if job.started and item.created < job.started - 1:
            return  # existed before this job
        has_text = bool(self.library.chapter_numbers(item.id))
        has_files = any(f.get("saved") for f in item.data.get("files", [])) or (item.kind in ("files", "media", "podcast") and item.data.get("files"))
        if not has_text and not has_files:
            self.library.delete(item.id)
            job.item_id = None

    async def _run(self, job: Job) -> None:
        ctx = JobContext(job, self)
        keep_awake.acquire()   # stop the computer from sleeping while this job runs
        job.status = "running"
        job.started = time.time()
        self.publish(job)
        try:
            await self.runners[job.id](ctx)
            job.status = "done"
            if not job.result:
                job.result = f"Finished: {job.done} done" + (f", {job.failed} failed" if job.failed else "")
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.result = "Stopped. Everything saved so far is kept."
        except Exception as exc:  # noqa: BLE001 - surface every failure in the UI
            job.status = "failed"
            job.error = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
            ctx.ui.log(f"✗ {job.error}", "error")
            ctx.ui.log(traceback.format_exc(limit=3), "debug")
        finally:
            keep_awake.release()
            self._cleanup_empty_item(job)
            job.finished = time.time()
            job.countdown_until = None
            job.challenge = None
            await ctx.close()
            self.publish(job)
            self.broadcast({"type": "library"})
