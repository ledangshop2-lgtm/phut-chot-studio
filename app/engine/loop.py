"""Thread-safe lifecycle for the background asyncio/Playwright loop."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future, TimeoutError
from typing import Any, Coroutine


class EngineLoop:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lifecycle = threading.RLock()
        self._stopping = False
        self._startup_error: BaseException | None = None

    def start(self) -> None:
        with self._lifecycle:
            if self._thread and self._thread.is_alive():
                if self._stopping:
                    raise RuntimeError('EngineLoop is still stopping')
                return
            self._ready.clear()
            self._startup_error = None
            self._stopping = False
            self.loop = None
            self._thread = threading.Thread(target=self._run, name='engine-loop', daemon=True)
            self._thread.start()
            if not self._ready.wait(timeout=10):
                self._stopping = True
                raise RuntimeError('EngineLoop startup timed out')
            if self._startup_error is not None:
                raise RuntimeError('EngineLoop could not start') from self._startup_error

    def _run(self) -> None:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop
        except BaseException as exc:
            self._startup_error = exc
            self._ready.set()
            return
        # Mark ready from inside the running loop, not before run_forever.
        loop.call_soon(self._ready.set)
        try:
            if self._stopping:
                return
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    def submit(self, coro: Coroutine) -> Future:
        with self._lifecycle:
            if self._stopping or self.loop is None or not self.loop.is_running():
                coro.close()
                raise RuntimeError('EngineLoop is not running')
            try:
                return asyncio.run_coroutine_threadsafe(coro, self.loop)
            except BaseException:
                coro.close()
                raise

    def run(self, coro: Coroutine, timeout: float | None = None) -> Any:
        if threading.current_thread() is self._thread:
            coro.close()
            raise RuntimeError('Cannot block EngineLoop from its own thread')
        future = self.submit(coro)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise

    def stop(self) -> None:
        with self._lifecycle:
            self._stopping = True
            if self.loop and self.loop.is_running():
                self.loop.call_soon_threadsafe(self.loop.stop)
            thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=10)
